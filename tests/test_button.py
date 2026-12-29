"""Gate buttons and their translations."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1] / 'custom_components/vimar_viewdoor'
BUTTON_KEYS = {'open_pedestrian', 'open_driveway'}
LOCK_KEYS = {'pedestrian_gate', 'driveway_gate'}
ERROR_KEYS = {'gate_busy', 'gate_cooldown', 'gate_not_sent', 'gate_outcome_unknown',
              'archive_not_loaded', 'archive_unknown_item', 'archive_unavailable',
              'other_camera_in_use'}


@pytest.mark.parametrize('filename', ['strings.json', 'translations/en.json', 'translations/it.json'])
def test_translations_cover_buttons_and_errors(filename):
    data = json.loads((ROOT / filename).read_text(encoding='utf-8'))
    assert set(data['entity']['button']) == BUTTON_KEYS
    assert all(data['entity']['button'][k]['name'] for k in BUTTON_KEYS)
    assert set(data['entity']['lock']) == LOCK_KEYS
    assert all(data['entity']['lock'][k]['name'] for k in LOCK_KEYS)
    assert set(data['exceptions']) == ERROR_KEYS
    assert set(data['config']['step']) == {'user', 'reauth_confirm'}


def test_english_translation_matches_strings():
    strings = json.loads((ROOT / 'strings.json').read_text(encoding='utf-8'))
    english = json.loads((ROOT / 'translations/en.json').read_text(encoding='utf-8'))
    assert strings == english


def load_button_module():
    pytest.importorskip('homeassistant')
    sys.path.insert(0, str(ROOT.parents[1]))
    from custom_components.vimar_viewdoor import button, gate
    return button, gate


class FakeController:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def press(self, lock_number):
        self.calls.append(lock_number)
        if self.error:
            raise self.error


def make_button(module, controller, lock_number=2, key='open_driveway'):
    backend = SimpleNamespace(info=SimpleNamespace(identifier='aabbcc'))
    entity = module.ViewDoorGateButton(backend, controller, lock_number, key, 'mdi:gate-open')

    async def run_job(func, *args):
        return func(*args)

    entity.hass = SimpleNamespace(async_add_executor_job=run_job)
    return entity


def test_button_press_sends_its_output_once():
    button, _ = load_button_module()
    controller = FakeController()
    entity = make_button(button, controller)
    asyncio.run(entity.async_press())
    assert controller.calls == [2]
    assert entity.unique_id == 'aabbcc_gate_2'


@pytest.mark.parametrize('error_name,key', [
    ('GateBusyError', 'gate_busy'),
    ('GateCooldownError', 'gate_cooldown'),
    ('GateNotSentError', 'gate_not_sent'),
    ('GateOutcomeUnknownError', 'gate_outcome_unknown'),
])
def test_button_reports_failures_with_translated_errors(error_name, key):
    button, gate = load_button_module()
    from homeassistant.exceptions import HomeAssistantError
    controller = FakeController(error=getattr(gate, error_name)('detail'))
    entity = make_button(button, controller)
    with pytest.raises(HomeAssistantError) as raised:
        asyncio.run(entity.async_press())
    assert raised.value.translation_key == key
    assert controller.calls == [2]  # Exactly one attempt, no retry.
