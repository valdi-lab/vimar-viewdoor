"""What the relay and the call observer need from the pinned quii-helper.

The relay tests use a stand-in for the RTSP handle, so these checks run against
the installed library: a future version bump fails here instead of in HA.
"""
import dataclasses
import importlib.util
import inspect
from pathlib import Path
import sys
import threading

import pytest

quii_api = pytest.importorskip('quii_helper.camera.api')
from quii_helper.camera.streaming.rtsp import CameraRtspStream  # noqa: E402
from quii_helper.streaming.h264.live import H264LiveStats  # noqa: E402
from quii_helper.streaming.rtsp.server import RtspH264Server  # noqa: E402

path = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor/backend.py'
spec = importlib.util.spec_from_file_location('viewdoor_backend_contract', path)
b = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = b
spec.loader.exec_module(b)


def test_rtsp_handle_has_what_the_relay_reads():
    fields = {f.name for f in dataclasses.fields(CameraRtspStream)}
    assert {'_thread', 'server', '_error'} <= fields
    for name in ('wait', 'close', 'url', 'stats'):
        assert hasattr(CameraRtspStream, name)
    # A plain method here would make `client_count == 0` always false: the idle
    # relay would never close and the monitor would stay busy.
    assert isinstance(inspect.getattr_static(RtspH264Server, 'client_count'), property)
    assert 'access_units' in H264LiveStats.__annotations__


def test_wait_with_zero_timeout_returns_while_the_producer_runs():
    stop = threading.Event()
    producer = threading.Thread(target=stop.wait, daemon=True)
    producer.start()
    stream = object.__new__(CameraRtspStream)
    stream._lifecycle_lock = threading.RLock()
    stream._thread = producer
    stream._error = None
    try:
        CameraRtspStream.wait(stream, timeout=0)  # Must not raise: relay alive.
        stream._error = RuntimeError('producer failed')
        with pytest.raises(RuntimeError):
            CameraRtspStream.wait(stream, timeout=0)
    finally:
        stop.set()
        producer.join(1)


def test_serve_rtsp_uses_our_connector(monkeypatch, tmp_path):
    captured = {}

    class FakeStream:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            return self

    monkeypatch.setattr(quii_api, 'CameraRtspStream', FakeStream)
    backend = b.ViewDoorBackend('192.0.2.10', '1234', fingerprint='00' * 32, data_dir=tmp_path)
    backend.info = b.DeviceInfo('id', 'IDS9457AW', 'fw', '00' * 32, 'a' * 32)
    camera = backend.create_camera()
    camera.serve_rtsp(host='127.0.0.1', port=0)
    assert captured['connector'] is camera.connector
    assert isinstance(captured['connector'], b.ViewDoorConnector)
    assert captured['audio'] is False and captured['reconnect'] is False
