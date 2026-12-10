"""Vimar View Door local camera integration."""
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
from .const import CONF_CHANNEL, CONF_FINGERPRINT, CONF_STREAM, DOMAIN, RELAY_CHECK_SECONDS
from .gate import GateController, GateOpener

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BUTTON, Platform.CAMERA, Platform.EVENT, Platform.LOCK]


def _archive_dir(hass: HomeAssistant, entry_id: str) -> Path:
    return Path(hass.config.path(".storage", DOMAIN, entry_id, "archive"))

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
    backend.gate_controller = GateController(GateOpener(backend))
    try:
        store = ArchiveStore(backend, _archive_dir(hass, entry.entry_id))
        await hass.async_add_executor_job(store.prune)
        backend.archive = store
    except Exception:  # noqa: BLE001 - the picture archive must never block camera and gates
        _LOGGER.warning("Picture archive disabled", exc_info=True)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = backend

    async def check_idle(_now):
        await hass.async_add_executor_job(backend.close_if_idle)
        if backend.on_relay_check is not None:
            await backend.on_relay_check()

    async def shutdown(_event):
        await hass.async_add_executor_job(backend.close)

    entry.async_on_unload(async_track_time_interval(
        hass, check_idle, timedelta(seconds=RELAY_CHECK_SECONDS)))
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await hass.async_add_executor_job(backend.close)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    backend = hass.data[DOMAIN].pop(entry.entry_id)
    await hass.async_add_executor_job(backend.close)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the cached archive pictures together with the monitor."""
    await hass.async_add_executor_job(
        lambda: shutil.rmtree(_archive_dir(hass, entry.entry_id), ignore_errors=True))
