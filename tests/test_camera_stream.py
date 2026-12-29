"""HA camera must not reuse a stream bound to a closed relay (needs homeassistant)."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip('homeassistant')
sys.path.insert(0, str(Path(__file__).parents[1]))

from custom_components.vimar_viewdoor import camera as camera_module  # noqa: E402

OLD_URL = 'rtsp://127.0.0.1:1111/live'
NEW_URL = 'rtsp://127.0.0.1:2222/live'


def make_camera(live_url):
    backend = SimpleNamespace(
        info=SimpleNamespace(identifier='id', model='IDS9457AW', firmware='fw'),
        live_url=lambda: live_url,
        stream_url=lambda: NEW_URL,
        on_relay_check=None,
        peer=None,
    )
    camera = camera_module.ViewDoorCamera(SimpleNamespace(data={'name': 'Door'}), backend)

    async def run_job(func, *args):
        return func(*args)

    camera.hass = SimpleNamespace(async_add_executor_job=run_job)
    camera.async_write_ha_state = MagicMock()
    return camera


def old_stream(source=OLD_URL):
    return SimpleNamespace(source=source, stop=AsyncMock())


def test_stream_bound_to_closed_relay_is_dropped_before_creation():
    camera = make_camera(live_url=None)
    stale = old_stream()
    camera.stream = stale
    seen = {}

    async def fake_super_create(self):
        seen['stream_at_creation'] = self.stream
        return 'new stream'

    with patch.object(camera_module.Camera, 'async_create_stream', fake_super_create):
        result = asyncio.run(camera.async_create_stream())

    stale.stop.assert_awaited_once()
    assert seen['stream_at_creation'] is None  # HA will call stream_source() again.
    assert result == 'new stream'


def test_stream_bound_to_another_relay_is_dropped():
    camera = make_camera(live_url=NEW_URL)
    stale = old_stream(OLD_URL)
    camera.stream = stale
    with patch.object(camera_module.Camera, 'async_create_stream', AsyncMock(return_value='s')):
        asyncio.run(camera.async_create_stream())
    stale.stop.assert_awaited_once()


def test_stream_bound_to_live_relay_is_kept():
    camera = make_camera(live_url=OLD_URL)
    current = old_stream(OLD_URL)
    camera.stream = current
    with patch.object(camera_module.Camera, 'async_create_stream', AsyncMock(return_value=current)):
        assert asyncio.run(camera.async_create_stream()) is current
    current.stop.assert_not_awaited()
    assert camera.stream is current


def test_periodic_check_drops_stream_bound_to_closed_relay():
    # Still images reuse camera.stream without calling async_create_stream().
    camera = make_camera(live_url=None)
    stale = old_stream()
    camera.stream = stale
    asyncio.run(camera.async_drop_stale_stream())
    stale.stop.assert_awaited_once()
    assert camera.stream is None
    camera.async_write_ha_state.assert_called_once()
    assert camera.available  # No stream left that could report itself unavailable.


def test_periodic_check_keeps_stream_of_running_relay():
    camera = make_camera(live_url=OLD_URL)
    current = old_stream(OLD_URL)
    camera.stream = current
    asyncio.run(camera.async_drop_stale_stream())
    current.stop.assert_not_awaited()
    assert camera.stream is current
    camera.async_write_ha_state.assert_not_called()


def test_periodic_check_without_stream_does_nothing():
    camera = make_camera(live_url=None)
    asyncio.run(camera.async_drop_stale_stream())
    camera.async_write_ha_state.assert_not_called()
