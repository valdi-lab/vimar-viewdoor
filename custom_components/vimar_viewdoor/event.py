"""Doorbell rings from the picture archive, and an unverified call candidate."""
from datetime import timedelta
import logging
from time import monotonic

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from .backend import AuthenticationError, CertificateChangedError
from .const import CONF_RING_INTERVAL, DEFAULT_RING_INTERVAL, DOMAIN, MIN_RING_INTERVAL
from .ring import RingWatcher

_LOGGER = logging.getLogger(__name__)

# Both camera sessions may report the same notification.
DUPLICATE_WINDOW = 3.0

async def async_setup_entry(hass, entry, async_add_entities):
    backend = hass.data[DOMAIN][entry.entry_id]
    found = [ViewDoorCallCandidate(entry, backend)]
    interval = entry.options.get(CONF_RING_INTERVAL, DEFAULT_RING_INTERVAL)
    if interval and backend.archive is not None:
        found.append(ViewDoorRing(entry, backend, max(MIN_RING_INTERVAL, interval)))
    async_add_entities(found)

class ViewDoorRing(EventEntity):
    """A new picture in the monitor's archive, checked periodically."""
    _attr_has_entity_name = True
    _attr_translation_key = 'ring'
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = ['ring']
    _attr_should_poll = False

    def __init__(self, entry, backend, interval):
        self._entry = entry
        self._interval = interval
        self._watcher = RingWatcher(backend.archive, self._interval)
        self._checking = False
        self._failures = 0
        self._skip = 0
        self._stop = None
        self._attr_unique_id = f'{backend.info.identifier}_ring'
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, backend.info.identifier)})

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._stop = async_track_time_interval(
            self.hass, self._check, timedelta(seconds=self._interval))

    async def async_will_remove_from_hass(self):
        self._stop_checks()
        await super().async_will_remove_from_hass()

    def _stop_checks(self):
        if self._stop is not None:
            self._stop()
            self._stop = None

    async def _check(self, _now):
        if self._checking:
            return  # The previous check is still waiting for the monitor.
        if self._skip:
            self._skip -= 1
            return
        self._checking = True
        try:
            new = await self.hass.async_add_executor_job(
                self._watcher.poll, dt_util.now().date())
        except (AuthenticationError, CertificateChangedError) as exc:
            # Never repeat a rejected password against the monitor.
            _LOGGER.error('Ring detection stopped: %s', type(exc).__name__)
            self._stop_checks()
            self._entry.async_start_reauth(self.hass)
            return
        except Exception as exc:  # noqa: BLE001 - a failed check must not stop the next ones
            self._failures += 1
            self._skip = min(2 ** self._failures - 1, 7)  # Fewer checks while it is unreachable.
            if self._failures == 1:
                _LOGGER.warning('Ring detection: the monitor does not answer (%s)',
                                type(exc).__name__)
            return
        finally:
            self._checking = False
        if self._failures:
            _LOGGER.info('Ring detection: the monitor answers again')
            self._failures = 0
        if new and self._stop is not None:  # Not removed while waiting.
            self._trigger_event('ring', {
                'picture_time': new[0].start.isoformat(), 'channel': new[0].channel,
                'pictures': len(new)})
            self.async_write_ha_state()

class ViewDoorCallCandidate(EventEntity):
    _attr_has_entity_name = True
    _attr_name = 'Call candidate (experimental)'
    _attr_event_types = ['call_candidate']
    _attr_icon = 'mdi:doorbell-video'
    _attr_should_poll = False

    def __init__(self, entry, backend):
        self._backend = backend
        self._last_seen = {}  # channel -> time of the last accepted candidate
        self._attr_unique_id = f'{backend.info.identifier}_call_candidate'
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, backend.info.identifier)})
        self._attr_extra_state_attributes = {
            'verified': False,
            'monitoring_scope': 'Active camera previews only; initial ring delivery unknown',
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        for backend in self._backend.cameras:
            backend.call_observer = self._received_from_thread

    def _received_from_thread(self, candidate):
        self.hass.add_job(self._received, candidate)

    @callback
    def _received(self, candidate):
        now = monotonic()
        last = self._last_seen.get(candidate.channel)
        if last is not None and now - last < DUPLICATE_WINDOW:
            return
        self._last_seen[candidate.channel] = now
        self._trigger_event('call_candidate', {'channel': candidate.channel, 'verified': False})
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self):
        for backend in self._backend.cameras:
            backend.call_observer = None
        await super().async_will_remove_from_hass()
