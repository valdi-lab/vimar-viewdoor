"""Gate release: byte-identical to antnic's verified sequence, single attempt only."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor'


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


g = load('viewdoor_gate_test', 'gate.py')
b = load('viewdoor_backend_gate_test', 'backend.py')
FIXTURE = json.loads((Path(__file__).parent / 'fixtures/antnic_unlock.json').read_text())
CASES = FIXTURE['cases']


class Recorder:
    """Fake monitor: records every I/O step in the fixture's event format."""

    def __init__(self, reply=b'\x00' * 32, fail_connect=False, fail_send_at=None,
                 fail_key=False, fail_cgi=False):
        self.events = []
        self.reply = reply
        self.fail_connect = fail_connect
        self.fail_send_at = fail_send_at
        self.fail_key = fail_key
        self.fail_cgi = fail_cgi
        self.sends = 0
        self.host = '192.0.2.10'
        self.auth_code = FIXTURE['auth_code']
        self.relay_active = False

    # Backend side.
    def request_stream_key(self):
        self.events.append({'type': 'cgi', 'command': 'get.device.streamkey'})
        if self.fail_key:
            raise OSError('no key')
        return FIXTURE['key'].encode('ascii')

    def request_open_door(self, channel, lock_number):
        self.events.append({'type': 'cgi', 'command': 'set.device.opendoor'})
        if self.fail_cgi:
            raise OSError('cgi failed')
        return '0'

    # Socket side.
    def connect(self, address, timeout):
        if self.fail_connect:
            raise ConnectionRefusedError()
        self.events.append({'type': 'connect', 'port': address[1]})
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.events.append({'type': 'close'})
        return False

    def sendall(self, data):
        self.sends += 1
        if self.fail_send_at == self.sends:
            raise BrokenPipeError()
        self.events.append({'type': 'send', 'hex': bytes(data).hex()})

    def recv(self, size):
        self.events.append({'type': 'recv'})
        return self.reply

    def sleep(self, seconds):
        self.events.append({'type': 'sleep', 'seconds': seconds})


def opener_for(recorder):
    return g.GateOpener(recorder, connect=recorder.connect,
                        clock=lambda: FIXTURE['timestamp'], sleep=recorder.sleep)


def without_cgi_content(events):
    return [{k: v for k, v in e.items() if k != 'content'} for e in events]


@pytest.mark.parametrize('case', CASES, ids=lambda c: f"lock{c['lock_number']}")
def test_unlock_sequence_is_byte_identical_to_antnic(case):
    recorder = Recorder()
    opener_for(recorder).open(case['lock_number'])
    assert recorder.events == without_cgi_content(case['events'])


@pytest.mark.parametrize('case', CASES, ids=lambda c: f"lock{c['lock_number']}")
def test_open_door_cgi_content_matches_antnic(case, monkeypatch):
    backend = b.ViewDoorBackend('192.0.2.10', '1234')
    assert backend.auth_code == FIXTURE['auth_code']
    sent = []

    def fake_cgi(command, content=None):
        sent.append((command, content))
        return ET.fromstring('<envelope><body><error>0</error><content/></body></envelope>')

    monkeypatch.setattr(backend, 'cgi_request', fake_cgi)
    assert backend.request_open_door(case['channel'], case['lock_number']) == '0'
    (command, content), = sent
    expected = next(e for e in case['events'] if e.get('command') == 'set.device.opendoor')
    assert command == expected['command']
    assert {'tag': content.tag, 'attrib': dict(content.attrib),
            'children': [[c.tag, c.text] for c in content]} == expected['content']


def test_stream_key_request_parses_32_byte_key(monkeypatch):
    backend = b.ViewDoorBackend('192.0.2.10', '1234')
    sent = []

    def fake_cgi(command, content=None):
        sent.append((command, content))
        return ET.fromstring(f"<envelope><body><error>0</error><content><key>{FIXTURE['key']}"
                             '</key></content></body></envelope>')

    monkeypatch.setattr(backend, 'cgi_request', fake_cgi)
    assert backend.request_stream_key() == FIXTURE['key'].encode()
    assert sent[0][0] == 'get.device.streamkey'
    assert sent[0][1].get('class') == 'com.quvii.qvweb.device.bean.requset.Content'


def test_short_stream_key_is_rejected(monkeypatch):
    backend = b.ViewDoorBackend('192.0.2.10', '1234')
    monkeypatch.setattr(backend, 'cgi_request', lambda *a, **k: ET.fromstring(
        '<envelope><body><error>0</error><content><key>short</key></content></body></envelope>'))
    with pytest.raises(ValueError):
        backend.request_stream_key()


def test_missing_stream_key_sends_nothing():
    recorder = Recorder(fail_key=True)
    with pytest.raises(g.GateNotSentError):
        opener_for(recorder).open(1)
    assert [e['type'] for e in recorder.events] == ['cgi']


def test_refused_connection_sends_nothing():
    recorder = Recorder(fail_connect=True)
    with pytest.raises(g.GateNotSentError):
        opener_for(recorder).open(1)
    assert not any(e['type'] == 'send' for e in recorder.events)


def test_rejected_handshake_never_sends_unlock():
    recorder = Recorder(reply=b'busy')
    with pytest.raises(g.GateNotSentError):
        opener_for(recorder).open(1)
    assert [e['type'] for e in recorder.events].count('send') == 1  # Handshake only.
    assert not any(e.get('command') == 'set.device.opendoor' for e in recorder.events)


def test_failed_press_logs_the_failing_step(caplog):
    recorder = Recorder(reply=b'busy')
    with caplog.at_level('WARNING'), pytest.raises(g.GateNotSentError):
        opener_for(recorder).open(1)
    message = caplog.text
    assert 'reply of 4 bytes' in message and 'GateNotSentError' in message
    assert FIXTURE['auth_code'] not in message and FIXTURE['key'] not in message


def test_interrupted_unlock_is_unknown_and_not_repeated():
    recorder = Recorder(fail_send_at=2)
    with pytest.raises(g.GateOutcomeUnknownError):
        opener_for(recorder).open(2)
    types = [e['type'] for e in recorder.events]
    assert types.count('connect') == 1 and types.count('send') == 1
    assert not any(e.get('command') == 'set.device.opendoor' for e in recorder.events)


def test_cgi_failure_after_unlock_still_counts_as_sent():
    recorder = Recorder(fail_cgi=True)
    opener_for(recorder).open(1)  # No exception: the relay command already left.
    assert [e['type'] for e in recorder.events][-2:] == ['sleep', 'close']


@pytest.mark.parametrize('lock_number', [0, 3, True])
def test_unsupported_output_sends_nothing(lock_number):
    recorder = Recorder()
    with pytest.raises(g.GateNotSentError):
        opener_for(recorder).open(lock_number)
    assert recorder.events == []


class CountingOpener:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def open(self, lock_number):
        self.calls.append(lock_number)
        if self.error:
            raise self.error


def test_controller_cooldown_covers_both_outputs_and_failures():
    now = [100.0]
    opener = CountingOpener(error=g.GateOutcomeUnknownError('x'))
    controller = g.GateController(opener, cooldown=5.0, clock=lambda: now[0])
    with pytest.raises(g.GateOutcomeUnknownError):
        controller.press(1)
    now[0] += 1
    with pytest.raises(g.GateCooldownError):
        controller.press(2)  # Other output, failed first attempt: still blocked.
    assert opener.calls == [1]
    now[0] += 5
    opener.error = None
    controller.press(2)
    assert opener.calls == [1, 2]


def test_controller_rejects_overlapping_press():
    controller = g.GateController(CountingOpener())
    controller._lock.acquire()
    try:
        with pytest.raises(g.GateBusyError):
            controller.press(1)
    finally:
        controller._lock.release()
    assert controller.opener.calls == []
