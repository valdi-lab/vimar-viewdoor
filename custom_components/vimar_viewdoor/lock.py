"""Lock entities for the pedestrian and driveway outputs, as in antnic/ha-vimar-view-door.

Meant for Apple Home (HomeKit Bridge) and voice assistants, which treat locks
specially (confirmation, PIN, "open the gate"). The outputs only receive a
pulse and the monitor does not report the gate position, so the state is
cosmetic: after a successful command the lock shows unlocked for
AUTO_LOCK_SECONDS, then locked again. Locking sends nothing to the monitor.

The command is the same as the gate buttons and goes through the same
controller: one opening at a time and a shared cooldown, never retried.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity, LockEntityFeature
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later

from .button import async_open_gate
from .const import DOMAIN
from .gate import LOCK_DRIVEWAY, LOCK_PEDESTRIAN

AUTO_LOCK_SECONDS = 5

LOCKS = (
    (LOCK_PEDESTRIAN, "pedestrian_gate", "mdi:door-open"),
    (LOCK_DRIVEWAY, "driveway_gate", "mdi:gate"),
)


async def async_setup_entry(hass, entry, async_add_entities):
    backend = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        ViewDoorGateLock(backend, backend.gate_controller, lock_number, key, icon)
        for lock_number, key, icon in LOCKS
    )


class ViewDoorGateLock(LockEntity):
    _attr_has_entity_name = True
    _attr_entity_registry_enabled_default = False  # Opening is enabled by hand.
    _attr_should_poll = False
    _attr_supported_features = LockEntityFeature.OPEN

    def __init__(self, backend, controller, lock_number, translation_key, icon):
        self._controller = controller
        self._lock_number = lock_number
        self._attr_translation_key = translation_key
        self._attr_icon = icon
        self._attr_unique_id = f"{backend.info.identifier}_lock_{lock_number}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, backend.info.identifier)})
        self._attr_is_locked = True
        self._attr_is_unlocking = False
        self._cancel_relock = None

    async def async_unlock(self, **kwargs: Any) -> None:
        """Send one opening command, then show unlocked for a few seconds."""
        self._stop_relock()
        self._attr_is_unlocking = True
        self.async_write_ha_state()
        opened = False
        try:
            await async_open_gate(self.hass, self._controller, self._lock_number)
            opened = True
        finally:
            self._attr_is_unlocking = False
            self._attr_is_locked = not opened
            self.async_write_ha_state()
        self._cancel_relock = async_call_later(self.hass, AUTO_LOCK_SECONDS, self._relock)

    async def async_open(self, **kwargs: Any) -> None:
        """Same as unlock: the output is a momentary pulse."""
        await self.async_unlock(**kwargs)

    async def async_lock(self, **kwargs: Any) -> None:
        """Only resets the displayed state; nothing is sent to the monitor."""
        self._stop_relock()
        self._attr_is_locked = True
        self._attr_is_unlocking = False
        self.async_write_ha_state()

    @callback
    def _relock(self, _now=None) -> None:
        self._cancel_relock = None
        self._attr_is_locked = True
        self.async_write_ha_state()

    @callback
    def _stop_relock(self) -> None:
        if self._cancel_relock is not None:
            self._cancel_relock()
            self._cancel_relock = None

    async def async_will_remove_from_hass(self) -> None:
        self._stop_relock()
        await super().async_will_remove_from_hass()
