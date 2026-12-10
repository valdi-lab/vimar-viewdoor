"""Home Assistant camera for the local Vimar View Door bridge."""
import asyncio

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image
from homeassistant.const import CONF_NAME
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN

async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([ViewDoorCamera(entry, hass.data[DOMAIN][entry.entry_id])])

class ViewDoorCamera(Camera):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, entry, backend):
        super().__init__()
        self._backend = backend
        self._lock = asyncio.Lock()
        self._attr_unique_id = f"{backend.info.identifier}_camera"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, backend.info.identifier)},
            name=entry.data[CONF_NAME], manufacturer="Vimar / Qualvision",
            model=backend.info.model, sw_version=backend.info.firmware,
        )
        self.stream_options = {"rtsp_transport": "tcp"}

    @property
    def use_stream_for_stills(self):
        return True

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._backend.on_relay_check = self.async_drop_stale_stream

    async def async_will_remove_from_hass(self):
        if self._backend.on_relay_check == self.async_drop_stale_stream:
            self._backend.on_relay_check = None
        await super().async_will_remove_from_hass()

    async def async_create_stream(self):
        """Never reuse an HA stream bound to a relay URL that no longer exists."""
        await self.async_drop_stale_stream()
        return await super().async_create_stream()

    async def async_drop_stale_stream(self):
        """Discard HA's stream unless it reads from the currently running relay.

        HA asks for stream_source() only when it creates a stream, and still
        images reuse an existing stream directly, while every relay gets a new
        loopback port. Dropping the stale stream makes HA ask again, which
        starts a fresh relay. Also run periodically by the relay check.
        """
        async with self._lock:
            live_url = await self.hass.async_add_executor_job(self._backend.live_url)
            stale = self.stream
            if stale is not None and stale.source != live_url:
                self.stream = None
            else:
                stale = None
        if stale is not None:
            await stale.stop()
            self.async_write_ha_state()

    async def stream_source(self):
        async with self._lock:
            return await self.hass.async_add_executor_job(self._backend.stream_url)

    async def async_camera_image(self, width=None, height=None):
        source = await self.stream_source()
        return await async_get_image(self.hass, f"-rtsp_transport tcp -i {source}", width=width, height=height)
