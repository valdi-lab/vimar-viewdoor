"""Vimar View Door local camera integration."""
import asyncio
from datetime import timedelta
import logging
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval

from .archive_store import ArchiveStore
from .backend import AuthenticationError, CertificateChangedError, ViewDoorBackend
from .const import (CONF_CHANNEL, CONF_FINGERPRINT, CONF_SECOND_CHANNEL,
                    CONF_SIMULTANEOUS, CONF_STREAM, DEFAULT_SECOND_CHANNEL, DOMAIN, RELAY_CHECK_SECONDS)
from .gate import GateController, GateOpener

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BUTTON, Platform.CAMERA, Platform.EVENT, Platform.LOCK]
# Gate controllers by monitor identifier: not tied to the entry, so a reload
# keeps a press in progress and its cooldown.
GATES_KEY = f"{DOMAIN}_gates"


def _gate_controller(hass: HomeAssistant, backend: ViewDoorBackend) -> GateController:
    controllers = hass.data.setdefault(GATES_KEY, {})
    controller = controllers.get(backend.info.identifier)
    if controller is None:
        controller = controllers[backend.info.identifier] = GateController(GateOpener(backend))
    else:
        controller.opener = GateOpener(backend)  # Current address and password.
    return controller


def _archive_dir(hass: HomeAssistant, entry_id: str) -> Path:
    return Path(hass.config.path(".storage", DOMAIN, entry_id, "archive"))


async def _async_close(hass: HomeAssistant, backend: ViewDoorBackend) -> None:
    """Close the relays of every camera for good."""
    await asyncio.gather(*(hass.async_add_executor_job(item.shutdown)
                           for item in backend.cameras))

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    backend = ViewDoorBackend(
        entry.data[CONF_HOST], entry.data[CONF_PASSWORD],
        fingerprint=entry.data[CONF_FINGERPRINT],
        channel=entry.data.get(CONF_CHANNEL, 1), stream=entry.data.get(CONF_STREAM, 2),
        data_dir=Path(hass.config.path(".storage", DOMAIN, entry.entry_id)),
    )
    try:
        await hass.async_add_executor_job(backend.initialize)
    except AuthenticationError as err:
        raise ConfigEntryAuthFailed("View Door rejected the device password") from err
    except CertificateChangedError as err:
        raise ConfigEntryAuthFailed("The monitor certificate changed; reconfigure the integration") from err
    except (OSError, ValueError, ET.ParseError) as err:
        raise ConfigEntryNotReady("Unable to read the View Door monitor") from err
    # One controller for buttons and locks: one opening at a time, shared cooldown.
    backend.gate_controller = _gate_controller(hass, backend)
    try:
        store = ArchiveStore(backend, _archive_dir(hass, entry.entry_id))
        await hass.async_add_executor_job(store.prune)
        backend.archive = store
    except Exception:  # noqa: BLE001 - the picture archive must never block camera and gates
        _LOGGER.warning("Picture archive disabled", exc_info=True)
    second = entry.options.get(CONF_SECOND_CHANNEL, DEFAULT_SECOND_CHANNEL)
    if second and second != backend.channel:
        # Not contacted here: only when its camera is requested.
        backend.second = ViewDoorBackend(
            entry.data[CONF_HOST], entry.data[CONF_PASSWORD],
            fingerprint=entry.data[CONF_FINGERPRINT], channel=second, stream=2,
            data_dir=backend.data_dir / "camera_2",
        )
        if not entry.options.get(CONF_SIMULTANEOUS, False):
            backend.share_video(backend.second)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = backend

    async def check_idle(_now):
        for item in backend.cameras:
            await hass.async_add_executor_job(item.close_if_idle)
            if item.on_relay_check is not None:
                await item.on_relay_check()

    async def shutdown(_event):
        await _async_close(hass, backend)

    entry.async_on_unload(async_track_time_interval(
        hass, check_idle, timedelta(seconds=RELAY_CHECK_SECONDS)))
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await _async_close(hass, backend)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await _async_close(hass, hass.data[DOMAIN].pop(entry.entry_id))
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the cached archive pictures together with the monitor."""
    await hass.async_add_executor_job(
        lambda: shutil.rmtree(_archive_dir(hass, entry.entry_id), ignore_errors=True))
