"""One video at a time, gate state across reloads and no relay after unload."""
# ruff: noqa: F811  (fixtures imported from test_second_camera)
import asyncio
from datetime import timedelta
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.camera import async_get_image  # noqa: E402
from homeassistant.components.camera.webrtc import (  # noqa: E402
    CameraWebRTCProvider, async_register_webrtc_provider)
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import async_fire_time_changed  # noqa: E402

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from custom_components.vimar_viewdoor import backend as backend_module  # noqa: E402
from custom_components.vimar_viewdoor import camera as camera_module  # noqa: E402
from custom_components.vimar_viewdoor import gate  # noqa: E402
from test_second_camera import (  # noqa: E402,F401
    DOMAIN, ID, REAL_STREAM_URL, backends, camera_entity, custom_integrations,
    entities, existing_entry, fake, setup_entry)

REAL_CLOSE = backend_module.ViewDoorBackend.close


class Monitor:
    """Fake relays on top of the real relay lifecycle; no network."""

    def __init__(self, pair):
        self.started, self.closed, self.relays = [], [], {}
        for backend in pair:
            backend.stream_url = REAL_STREAM_URL.__get__(backend)
            backend.close = REAL_CLOSE.__get__(backend)
            backend.create_camera = self._camera(backend)

    def _camera(self, backend):
        def serve_rtsp(**_kwargs):
            self.started.append(backend.channel)
            relay = SimpleNamespace(
                url=f"rtsp://127.0.0.1:{40000 + len(self.started)}/live", error=None,
                server=SimpleNamespace(client_count=0),
                close=lambda: self.closed.append(backend.channel),
                _thread=SimpleNamespace(is_alive=lambda: True),
                stats={"h264": {"access_units": 0}})

            def wait(timeout):
                if relay.error:
                    raise relay.error

            relay.wait = wait
            self.relays[backend.channel] = relay
            return relay
        return lambda: SimpleNamespace(serve_rtsp=serve_rtsp)


@pytest.fixture
def grabs():
    """ffmpeg snapshots, and a stream worker that only waits to be stopped."""
    sources = []

    async def grab(hass, source, **_kwargs):
        sources.append(source)
        return f"image {len(sources)}".encode()

    def stream_worker(source, options, settings, state, keyframes, quit_event):
        quit_event.wait()

    with patch.object(camera_module, "async_get_image", grab), \
            patch("homeassistant.components.stream.worker.stream_worker", stream_worker):
        yield sources


async def cameras(hass, **options):
    entry = existing_entry(hass, **options)
    await setup_entry(hass, entry)
    pair = backends(hass, entry)
    monitor = Monitor(pair)
    entity = [camera_entity(hass, entry, f"{ID}_camera")]
    if len(pair) == 2:
        entity.append(camera_entity(hass, entry, f"{ID}_camera_2"))
    return entry, monitor, pair, entity


def unclaim(backend):
    backend._last_request -= backend_module.LIVE_CLAIM_SECONDS + 1


async def periodic_check(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def preview(hass, camera):
    try:
        return (await async_get_image(hass, camera.entity_id)).content
    except HomeAssistantError:
        return None


async def test_previews_and_periodic_check_never_start_a_relay(hass, fake, grabs):
    _entry, monitor, _pair, (first, second) = await cameras(hass)
    for camera in (first, second, first, second):
        assert await preview(hass, camera) is None
    assert not monitor.started and not grabs

    await first.async_create_stream()
    assert await preview(hass, first) == b"image 1"  # Its own running relay.
    assert await preview(hass, second) is None
    monitor.relays[1].error = ConnectionResetError("the monitor ended the session")
    for step in range(1, 4):
        await periodic_check(hass, 11 * step)
        assert await preview(hass, first) == b"image 1"  # Last image kept in memory.
        assert await preview(hass, second) is None
    assert first.stream is None
    assert monitor.started == [1] and monitor.closed == [1] and len(grabs) == 1


async def test_live_view_refused_while_the_other_is_watched(hass, fake, grabs):
    _entry, monitor, pair, (first, second) = await cameras(hass)
    stream = await first.async_create_stream()
    monitor.relays[1].server.client_count = 1  # HA's stream worker or a player.
    unclaim(pair[0])
    for request in (second.async_create_stream, second.stream_source):
        with pytest.raises(HomeAssistantError) as caught:
            await request()
        assert caught.value.translation_key == "other_camera_in_use"
    assert monitor.started == [1] and not monitor.closed and first.stream is stream


async def test_live_view_takes_over_an_unwatched_relay(hass, fake, grabs):
    _entry, monitor, pair, (first, second) = await cameras(hass)
    await first.stream_source()
    with pytest.raises(HomeAssistantError):  # Just requested: viewer on its way.
        await second.stream_source()
    unclaim(pair[0])
    await second.stream_source()
    assert monitor.started == [1, 2] and monitor.closed == [1]
    assert not pair[0].live_url() and pair[1].live_url()


async def test_kept_stream_is_protected_again_when_reopened(hass, fake, grabs):
    _entry, monitor, pair, (first, second) = await cameras(hass)
    stream = await first.async_create_stream()
    unclaim(pair[0])
    assert await first.async_create_stream() is stream  # HA reuses it.
    with pytest.raises(HomeAssistantError):
        await second.stream_source()


async def test_simultaneous_requests_leave_one_relay(hass, fake):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    pair = backends(hass, entry)
    monitor = Monitor(pair)
    for item in pair:  # Both requests check the other camera before either starts.
        def slow_check(check=item._yield_video):
            check()
            time.sleep(0.2)
        item._yield_video = slow_check
    results = await asyncio.gather(
        *(hass.async_add_executor_job(item.stream_url) for item in pair),
        return_exceptions=True)
    assert len(monitor.started) == 1
    assert sum(isinstance(item, backend_module.OtherCameraInUseError) for item in results) == 1


@pytest.mark.parametrize("options", [{"simultaneous_video": True}, {"second_channel": 0}])
async def test_original_behaviour_without_the_restriction(hass, fake, grabs, options):
    _entry, monitor, pair, entity = await cameras(hass, **options)
    for camera in entity:
        assert camera.use_stream_for_stills
        await camera.stream_source()
        monitor.relays[camera._backend.channel].server.client_count = 1
    assert monitor.started == [item.channel for item in pair] and not monitor.closed


class Provider(CameraWebRTCProvider):
    domain = "test"

    def async_is_supported(self, stream_source):
        return True

    async def async_handle_async_webrtc_offer(self, camera, offer_sdp, session_id, send_message):
        pass

    async def async_on_webrtc_candidate(self, session_id, candidate):
        pass


@pytest.mark.parametrize("options,probed", [
    ({}, []), ({"simultaneous_video": True}, [1]), ({"second_channel": 0}, [1])])
async def test_webrtc_probe_does_not_contact_the_monitor(hass, fake, options, probed):
    assert await async_setup_component(hass, "camera", {})
    async_register_webrtc_provider(hass, Provider())
    await setup_entry(hass, existing_entry(hass, **options))
    assert fake.streams == probed  # Channel 2 is never contacted at startup.


async def test_reload_keeps_press_in_progress_and_cooldown(hass, fake):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    entity_id = entities(hass, entry)[f"{ID}_gate_1"].entity_id
    er.async_get(hass).async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entered, release, sent = threading.Event(), threading.Event(), []

    def slow_unlock(**kwargs):
        sent.append(kwargs["lock_number"])
        if len(sent) == 1:
            entered.set()
            release.wait(5)
        return "0"

    async def press():
        await hass.services.async_call(
            "button", "press", {"entity_id": entity_id}, blocking=True)

    async def refused(key):
        assert await hass.config_entries.async_reload(entry.entry_id)
        with pytest.raises(HomeAssistantError) as caught:
            await press()
        assert caught.value.translation_key == key

    with patch.object(gate, "send_unlock", slow_unlock):
        running = hass.async_create_task(press())
        assert await hass.async_add_executor_job(entered.wait, 5)
        try:
            await refused("gate_busy")
        finally:
            release.set()
        await running
        await refused("gate_cooldown")
    assert sent == [1]


async def test_no_relay_after_unload(hass, fake):
    entry, monitor, pair, _entity = await cameras(hass, simultaneous_video=True)
    assert await hass.config_entries.async_unload(entry.entry_id)
    for backend in pair:  # A request that was waiting when the entry unloaded.
        with pytest.raises(OSError):
            await hass.async_add_executor_job(backend.stream_url)
    assert not monitor.started


async def test_live_request_waits_for_a_preview_of_the_other_camera(hass, fake, grabs):
    _entry, monitor, pair, (first, second) = await cameras(hass)
    await first.stream_source()
    unclaim(pair[0])
    grabbing, done = asyncio.Event(), asyncio.Event()

    async def slow_grab(hass, source, **_kwargs):
        client = monitor.relays[1].server
        client.client_count = 1  # ffmpeg is a client of the relay while it reads.
        grabbing.set()
        await done.wait()
        client.client_count = 0
        return b"frame"

    with patch.object(camera_module, "async_get_image", slow_grab):
        shot = hass.async_create_task(preview(hass, first))
        await grabbing.wait()
        live = hass.async_create_task(second.stream_source())
        await asyncio.sleep(0.1)
        done.set()
        assert await shot == b"frame"
        assert await live  # Not refused because of the preview.
    assert monitor.started == [1, 2]
