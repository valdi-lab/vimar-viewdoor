"""Ring detection: a new archive picture is a ring; off unless enabled."""
from datetime import date, datetime, timedelta
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry, async_fire_time_changed)

sys.path.insert(0, str(Path(__file__).parents[1]))

from custom_components.vimar_viewdoor.archive_store import ArchiveStore  # noqa: E402
from custom_components.vimar_viewdoor.backend import (  # noqa: E402
    AuthenticationError, DeviceInfo, ViewDoorBackend)
from custom_components.vimar_viewdoor.ring import RingWatcher  # noqa: E402

DOMAIN = "vimar_viewdoor"
ID = "020000000001"
TODAY = date(2026, 12, 29)
YESTERDAY = TODAY - timedelta(days=1)


def picture(name):
    return SimpleNamespace(file_name=name, start=datetime(2026, 12, 29, 10, 0, 0), channel=1)


class Store:
    def __init__(self):
        self.days = {}
        self.calls = []
        self.error = None

    def latest(self, day):
        self.calls.append(day)
        if self.error:
            raise self.error
        return [picture(name) for name in self.days.get(day, [])]


def watcher(interval=10):
    store, clock = Store(), SimpleNamespace(now=1000.0)
    return store, clock, RingWatcher(store, interval, monotonic=lambda: clock.now)


def names(records):
    return [record.file_name for record in records]


def test_first_check_reports_nothing_then_only_new_pictures():
    store, clock, ring = watcher()
    store.days[TODAY] = ["a"]
    assert ring.poll(TODAY) == []
    store.days[TODAY] = ["c", "b", "a"]
    clock.now += 10
    assert names(ring.poll(TODAY)) == ["c", "b"]
    clock.now += 10
    assert ring.poll(TODAY) == []


def test_picture_back_on_the_first_page_is_not_a_ring():
    store, clock, ring = watcher()
    for listing in (["b", "a"], ["c", "b"], ["b", "a"]):
        store.days[TODAY] = listing
        clock.now += 10
        found = names(ring.poll(TODAY))
    assert found == []


def test_ring_across_midnight_is_reported_once():
    store, clock, ring = watcher()
    store.days[YESTERDAY] = ["a"]
    ring.poll(YESTERDAY)
    store.days = {YESTERDAY: ["b", "a"], TODAY: ["c"]}
    clock.now += 10
    assert names(ring.poll(TODAY)) == ["c", "b"]
    store.calls.clear()
    clock.now += 10
    assert ring.poll(TODAY) == [] and store.calls == [TODAY]


@pytest.mark.parametrize("interval,gap,found", [
    (10, 60, ["b"]), (10, 61, []), (300, 900, ["b"]), (300, 901, [])])
def test_old_rings_are_not_reported_after_a_long_silence(interval, gap, found):
    store, clock, ring = watcher(interval)
    store.days[TODAY] = ["a"]
    ring.poll(TODAY)
    store.error = OSError()
    with pytest.raises(OSError):
        ring.poll(TODAY)
    store.error = None
    store.days[TODAY] = ["b", "a"]
    clock.now += gap
    assert names(ring.poll(TODAY)) == found


# --- Home Assistant ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def monitor():
    """Archive listings come from here; nothing reaches a device."""
    state = Store()
    state.names = []

    def initialize(self):
        self.info = DeviceInfo(ID, "Fake", "1", self.fingerprint, "k" * 32)
        return self.info

    def latest(self, day):
        state.calls.append(day)
        if state.error:
            raise state.error
        return [picture(name) for name in state.names]

    with patch.multiple(ViewDoorBackend, initialize=initialize, close=lambda self: None), \
            patch.object(ArchiveStore, "latest", latest):
        yield state


async def setup(hass, **options):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ID, version=1, title="Front Door", options=options,
        data={"name": "Front Door", "host": "192.0.2.10", "password": "918273",
              "certificate_fingerprint": "ab" * 32, "channel": 1, "stream": 2})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def ring_id(hass):
    return er.async_get(hass).async_get_entity_id("event", DOMAIN, f"{ID}_ring")


async def tick(hass, freezer, seconds=10):
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("options", [{}, {"ring_interval": 0}])
async def test_off_by_default_and_the_monitor_is_not_polled(hass, monitor, freezer, options):
    await setup(hass, **options)
    for _ in range(3):
        await tick(hass, freezer, 300)
    assert ring_id(hass) is None and not monitor.calls


async def test_new_picture_becomes_one_ring(hass, monitor, freezer):
    monitor.names = ["a"]
    await setup(hass, ring_interval=10)
    entity_id = ring_id(hass)
    await tick(hass, freezer)
    assert monitor.calls == [dt_util.now().date()]
    assert hass.states.get(entity_id).state == "unknown"
    monitor.names = ["b", "a"]
    await tick(hass, freezer)
    state = hass.states.get(entity_id)
    assert state.attributes["event_type"] == "ring"
    assert state.attributes["device_class"] == "doorbell"
    assert state.attributes["picture_time"] == "2026-12-29T10:00:00"
    assert (state.attributes["channel"], state.attributes["pictures"]) == (1, 1)
    await tick(hass, freezer)
    assert hass.states.get(entity_id).state == state.state


async def test_unreachable_monitor_is_asked_less_often_and_logged_once(hass, monitor, freezer, caplog):
    monitor.error = OSError()
    await setup(hass, ring_interval=10)
    for _ in range(12):
        await tick(hass, freezer)
    assert len(monitor.calls) == 3  # Checks 1, 3 and 7.
    assert caplog.text.count("the monitor does not answer") == 1
    monitor.error = None
    for _ in range(8):
        await tick(hass, freezer)
    assert "the monitor answers again" in caplog.text


async def test_rejected_password_stops_the_checks(hass, monitor, freezer):
    monitor.error = AuthenticationError()
    entry = await setup(hass, ring_interval=10)
    for _ in range(5):
        await tick(hass, freezer)
    assert len(monitor.calls) == 1
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == ["reauth"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unload_stops_the_checks(hass, monitor, freezer):
    entry = await setup(hass, ring_interval=10)
    await tick(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await tick(hass, freezer)
    assert len(monitor.calls) == 1


async def test_enabled_from_the_options(hass, monitor, freezer):
    entry = await setup(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"second_channel": 2, "ring_interval": 301})
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"second_channel": 1, "ring_interval": 4})
    assert result["errors"] == {"second_channel": "same_channel",
                                "ring_interval": "interval_too_short"}
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"second_channel": 2, "ring_interval": 30})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY and ring_id(hass)
    await tick(hass, freezer, 10)
    assert not monitor.calls
    await tick(hass, freezer, 20)
    assert len(monitor.calls) == 1

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        flow["flow_id"], {"second_channel": 2, "ring_interval": 0})
    await hass.async_block_till_done()
    await tick(hass, freezer, 300)
    assert len(monitor.calls) == 1  # Turned off again.
