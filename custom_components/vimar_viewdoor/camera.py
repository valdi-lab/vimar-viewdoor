"""Home Assistant camera for the local Vimar View Door bridge."""
import asyncio
import logging

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image
from homeassistant.const import CONF_NAME
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .backend import OtherCameraInUseError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
# Longest wait for a preview taken from a running relay (one video at a time).
PREVIEW_TIMEOUT = 5

async def async_setup_entry(hass, entry, async_add_entities):
    backend = hass.data[DOMAIN][entry.entry_id]
    cameras = [ViewDoorCamera(entry, backend)]
    if backend.second is not None:
        cameras.append(ViewDoorCamera(entry, backend.second, primary=backend))
        if backend.peer is not None:
            # A preview never runs while a live request decides who gets the video.
            cameras[1]._lock = cameras[0]._lock
    async_add_entities(cameras)

class ViewDoorCamera(Camera):
    _attr_has_entity_name = True
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, entry, backend, *, primary=None):
        """primary is given for the second camera: it holds the monitor metadata."""
        super().__init__()
        self._backend = backend
        self._lock = asyncio.Lock()
        self._second = primary is not None
        self._last_image = None
        info = (primary or backend).info
        if primary is None:
            self._attr_unique_id = f"{info.identifier}_camera"
            self._attr_name = None  # The first camera carries the device name.
        else:
            # Stable even if the channel option changes.
            self._attr_unique_id = f"{info.identifier}_camera_2"
            self._attr_translation_key = "second"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, info.identifier)},
            name=entry.data[CONF_NAME], manufacturer="Vimar / Qualvision",
            model=info.model, sw_version=info.firmware,
        )
        self.stream_options = {"rtsp_transport": "tcp"}

    @property
    def _one_video(self):
        """Two cameras on a monitor assumed to serve one video at a time."""
        return self._backend.peer is not None

    @property
    def use_stream_for_stills(self):
        # HA's stream stills start a relay; with one video they must not.
        return not self._one_video

    async def async_refresh_providers(self, *, write_state=True):
        """Keep WebRTC providers away when probing them would contact the monitor.

        HA finds a provider by calling stream_source() when the entity is added,
        which starts a relay. The second camera must not be contacted at startup,
        and a provider's stills and sessions bypass the one video rule.
        """
        if not (self._second or self._one_video):
            await super().async_refresh_providers(write_state=write_state)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._backend.on_relay_check = self.async_drop_stale_stream

    async def async_will_remove_from_hass(self):
        if self._backend.on_relay_check == self.async_drop_stale_stream:
            self._backend.on_relay_check = None
        await super().async_will_remove_from_hass()

    async def async_create_stream(self):
        """Never reuse an HA stream bound to a relay URL that no longer exists."""
        if self._one_video:
            # A kept stream does not call stream_source(): ask for the video now.
            await self.stream_source()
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
            try:
                return await self.hass.async_add_executor_job(self._backend.stream_url)
            except OtherCameraInUseError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="other_camera_in_use",
                ) from err

    async def async_camera_image(self, width=None, height=None):
        if self._one_video:
            return await self._async_passive_image(width, height)
        source = await self.stream_source()
        return await async_get_image(self.hass, f"-rtsp_transport tcp -i {source}", width=width, height=height)

    async def _async_passive_image(self, width, height):
        """A preview that never starts a relay: running one, or the last image."""
        if self._lock.locked():  # Do not queue previews ahead of a live request.
            return self._last_image
        async with self._lock:
            source = await self.hass.async_add_executor_job(self._backend.live_url)
            if source is None:
                return self._last_image
            try:
                async with asyncio.timeout(PREVIEW_TIMEOUT):
                    image = await async_get_image(
                        self.hass, f"-rtsp_transport tcp -i {source}",
                        width=width, height=height)
            except (HomeAssistantError, OSError, TimeoutError) as err:
                _LOGGER.debug("No preview from the running relay: %s", type(err).__name__)
                image = None
            self._last_image = image or self._last_image
            return self._last_image
