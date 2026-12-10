"""Gate locks: same single command as the buttons, cosmetic state with auto-relock."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor'


def load():
    pytest.importorskip('homeassistant')
    sys.path.insert(0, str(ROOT.parents[1]))
    from custom_components.vimar_viewdoor import gate, lock
    return lock, gate


class FakeController:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def press(self, lock_number):
        self.calls.append(lock_number)
        if self.error:
            raise self.error


class Timers:
    """Stands in for async_call_later: records delays, fires on demand."""

    def __init__(self):
        self.pending = []

    def __call__(self, hass, delay, action):
        timer = {'delay': delay, 'action': action, 'cancelled': False}
        self.pending.append(timer)

        def cancel():
            timer['cancelled'] = True
        return cancel

    def fire(self):
        for timer in [t for t in self.pending if not t['cancelled']]:
            timer['cancelled'] = True
            timer['action'](None)


def make(lock_module, controller, monkeypatch, lock_number=2, key='driveway_gate'):
    timers = Timers()
    monkeypatch.setattr(lock_module, 'async_call_later', timers)
    backend = SimpleNamespace(info=SimpleNamespace(identifier='aabbcc'))
    entity = lock_module.ViewDoorGateLock(backend, controller, lock_number, key, 'mdi:gate')

    async def run_job(func, *args):
        return func(*args)

    entity.hass = SimpleNamespace(async_add_executor_job=run_job)
    states = []
    entity.async_write_ha_state = lambda: states.append(
        'unlocking' if entity.is_unlocking else 'locked' if entity.is_locked else 'unlocked')
    return entity, timers, states


def test_unlock_sends_once_then_relocks_after_five_seconds(monkeypatch):
    lock, gate = load()
    controller = FakeController()
    entity, timers, states = make(lock, controller, monkeypatch)
    assert entity.is_locked and entity.unique_id == 'aabbcc_lock_2'
    assert entity.supported_features & lock.LockEntityFeature.OPEN
    asyncio.run(entity.async_unlock())
    assert controller.calls == [2]
    assert states == ['unlocking', 'unlocked']
    assert [t['delay'] for t in timers.pending] == [lock.AUTO_LOCK_SECONDS] == [5]
    timers.fire()
    assert states[-1] == 'locked' and entity.is_locked


def test_open_is_the_same_command(monkeypatch):
    lock, _ = load()
    controller = FakeController()
    entity, _, states = make(lock, controller, monkeypatch, lock_number=1, key='pedestrian_gate')
    asyncio.run(entity.async_open())
    assert controller.calls == [1] and states[-1] == 'unlocked'


def test_lock_only_resets_the_state(monkeypatch):
    lock, _ = load()
    controller = FakeController()
    entity, timers, states = make(lock, controller, monkeypatch)
    asyncio.run(entity.async_unlock())
    asyncio.run(entity.async_lock())
    assert controller.calls == [2]  # Locking sends nothing.
    assert states[-1] == 'locked' and timers.pending[0]['cancelled']


@pytest.mark.parametrize('error_name,key', [
    ('GateBusyError', 'gate_busy'),
    ('GateCooldownError', 'gate_cooldown'),
    ('GateNotSentError', 'gate_not_sent'),
    ('GateOutcomeUnknownError', 'gate_outcome_unknown'),
])
def test_failure_stays_locked_with_the_button_errors(monkeypatch, error_name, key):
    lock, gate = load()
    from homeassistant.exceptions import HomeAssistantError
    controller = FakeController(error=getattr(gate, error_name)('detail'))
    entity, timers, states = make(lock, controller, monkeypatch)
    with pytest.raises(HomeAssistantError) as raised:
        asyncio.run(entity.async_unlock())
    assert raised.value.translation_key == key
    assert controller.calls == [2]  # Exactly one attempt, no retry.
    assert states == ['unlocking', 'locked'] and not timers.pending


def test_buttons_and_locks_share_one_controller(monkeypatch):
    lock, gate = load()
    from custom_components.vimar_viewdoor import button
    from homeassistant.exceptions import HomeAssistantError
    opener = SimpleNamespace(calls=[], open=lambda n: opener.calls.append(n))
    controller = gate.GateController(opener, clock=lambda: 100.0)
    backend = SimpleNamespace(info=SimpleNamespace(identifier='aabbcc'), gate_controller=controller)
    added = {}

    def collect(name):
        return lambda entities: added.setdefault(name, list(entities))
    hass = SimpleNamespace(data={'vimar_viewdoor': {'entry': backend}})
    entry = SimpleNamespace(entry_id='entry')
    asyncio.run(button.async_setup_entry(hass, entry, collect('button')))
    asyncio.run(lock.async_setup_entry(hass, entry, collect('lock')))
    entities = added['button'] + added['lock']
    assert len(entities) == 4 and all(e._controller is controller for e in entities)

    entity, _, _ = make(lock, controller, monkeypatch)
    asyncio.run(entity.async_unlock())
    pressed = added['button'][0]

    async def run_job(func, *args):
        return func(*args)
    pressed.hass = SimpleNamespace(async_add_executor_job=run_job)
    with pytest.raises(HomeAssistantError) as raised:
        asyncio.run(pressed.async_press())  # Same instant: shared cooldown.
    assert raised.value.translation_key == 'gate_cooldown'
    assert opener.calls == [2]
