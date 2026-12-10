"""Buttons that release the pedestrian and driveway outputs of the monitor."""
from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .gate import (
    LOCK_DRIVEWAY,
    LOCK_PEDESTRIAN,
    GateBusyError,
    GateController,
    GateCooldownError,
    GateError,
    GateNotSentError,
    GateOpener,
    GateOutcomeUnknownError,
)

GATES = (
    (LOCK_PEDESTRIAN, "open_pedestrian", "mdi:door-open"),
    (LOCK_DRIVEWAY, "open_driveway", "mdi:gate-open"),
)

ERROR_KEYS = {
    GateBusyError: "gate_busy",
    GateCooldownError: "gate_cooldown",
    GateNotSentError: "gate_not_sent",
    GateOutcomeUnknownError: "gate_outcome_unknown",
}


async def async_setup_entry(hass, entry, async_add_entities):
    backend = hass.data[DOMAIN][entry.entry_id]
    controller = GateController(GateOpener(backend))  # Shared: one press at a time.
    async_add_entities(
        ViewDoorGateButton(backend, controller, lock_number, key, icon)
        for lock_number, key, icon in GATES
    )


class ViewDoorGateButton(ButtonEntity):
    _attr_has_entity_name = True

    def __init__(self, backend, controller, lock_number, translation_key, icon):
        self._controller = controller
        self._lock_number = lock_number
        self._attr_translation_key = translation_key
        self._attr_icon = icon
        self._attr_unique_id = f"{backend.info.identifier}_gate_{lock_number}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, backend.info.identifier)})

    async def async_press(self) -> None:
        """Send one opening command; never retried automatically."""
        try:
            await self.hass.async_add_executor_job(self._controller.press, self._lock_number)
        except GateError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=ERROR_KEYS.get(type(exc), "gate_outcome_unknown"),
            ) from exc
