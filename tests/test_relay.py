"""Relay lifecycle: dead or stalled relays must be replaced, not reused."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

path = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor/backend.py'
spec = importlib.util.spec_from_file_location('viewdoor_backend_relay_test', path)
b = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = b
spec.loader.exec_module(b)


class FakeRelay:
    """Stand-in for quii-helper's CameraRtspStream (only the attributes the relay uses)."""

    def __init__(self, url='rtsp://127.0.0.1:1111/live', clients=0, alive=True, error=None):
        self.url = url
        self.server = SimpleNamespace(client_count=clients)
        self._thread = SimpleNamespace(is_alive=lambda: alive)
        self.access_units = 0
        self.error = error
        self.closed = False

    @property
    def stats(self):
        return {'rtsp_clients': self.server.client_count,
                'h264': {'access_units': self.access_units}}

    def wait(self, timeout=None):
        if self.error is not None:
            raise self.error

    def close(self):
        self.closed = True


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(b, '_monotonic', lambda: now[0])
    return now


@pytest.fixture
def backend(clock):
    backend = b.ViewDoorBackend('192.0.2.10', '1234')
    backend._last_request = clock[0]
    backend._progress = (0, clock[0])
    return backend


def test_relay_whose_producer_failed_is_closed(backend):
    relay = FakeRelay(clients=1, error=ConnectionResetError('monitor closed the session'))
    backend._stream = relay
    assert backend.close_if_idle() is True
    assert relay.closed and backend._stream is None


def test_relay_whose_producer_exited_is_closed(backend):
    relay = FakeRelay(clients=1, alive=False)
    backend._stream = relay
    assert backend.close_if_idle() is True
    assert relay.closed


def test_stalled_relay_is_closed_even_with_clients(backend, clock):
    relay = FakeRelay(clients=1)
    backend._stream = relay
    relay.access_units = 50
    clock[0] += 5
    assert backend.close_if_idle() is False  # Video is flowing.
    clock[0] += b.RELAY_STALL_SECONDS + 1  # No new access units since then.
    assert backend.close_if_idle() is True
    assert relay.closed


def test_flowing_relay_with_clients_stays_open(backend, clock):
    relay = FakeRelay(clients=1)
    backend._stream = relay
    for _ in range(10):
        relay.access_units += 20
        clock[0] += b.RELAY_STALL_SECONDS
        assert backend.close_if_idle() is False
    assert not relay.closed


def test_unused_relay_closes_only_after_idle_time(backend, clock):
    relay = FakeRelay(clients=0)
    backend._stream = relay
    relay.access_units = 10
    clock[0] += b.RELAY_IDLE_SECONDS - 1
    assert backend.close_if_idle() is False
    clock[0] += 2
    assert backend.close_if_idle() is True


def test_live_url_reports_none_after_pruning_dead_relay(backend):
    relay = FakeRelay(alive=False)
    backend._stream = relay
    assert backend.live_url() is None
    assert relay.closed


def test_live_url_keeps_working_relay(backend):
    relay = FakeRelay(clients=1)
    backend._stream = relay
    assert backend.live_url() == relay.url
    assert not relay.closed


def test_stream_url_replaces_dead_relay_with_new_one(backend, monkeypatch):
    dead = FakeRelay(url='rtsp://127.0.0.1:1111/live', alive=False)
    fresh = FakeRelay(url='rtsp://127.0.0.1:2222/live')
    backend._stream = dead
    monkeypatch.setattr(backend, 'initialize', lambda: None)
    monkeypatch.setattr(backend, 'create_camera',
                        lambda: SimpleNamespace(serve_rtsp=lambda **kwargs: fresh))
    assert backend.stream_url() == fresh.url
    assert dead.closed and backend._stream is fresh


def test_close_if_idle_without_relay_reports_nothing_closed(backend):
    assert backend.close_if_idle() is False
