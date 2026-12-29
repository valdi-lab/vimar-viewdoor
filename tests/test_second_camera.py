"""Second camera, disabled opening and options in Home Assistant with a fake monitor."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events  # noqa: E402

sys.path.insert(0, str(Path(__file__).parents[1]))

from custom_components.vimar_viewdoor import gate  # noqa: E402
from custom_components.vimar_viewdoor.backend import DeviceInfo, ViewDoorBackend  # noqa: E402
from custom_components.vimar_viewdoor.calls import CallCandidate  # noqa: E402
from custom_components.vimar_viewdoor.const import MAX_SECOND_CHANNEL  # noqa: E402

REAL_STREAM_URL = ViewDoorBackend.stream_url
REAL_CLOSE = ViewDoorBackend.close
DOMAIN = "vimar_viewdoor"
ID = "020000000001"
OPENING = [("button", f"{ID}_gate_1"), ("button", f"{ID}_gate_2"),
           ("lock", f"{ID}_lock_1"), ("lock", f"{ID}_lock_2")]


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def fake():
    """Replace everything that would reach the monitor and record it."""
    state = SimpleNamespace(initialized=[], streams=[], closed=[], unlocks=[], keys=0)

    def initialize(self):
        state.initialized.append(self.channel)
        self.info = DeviceInfo(ID, "Fake", "1", self.fingerprint, "k" * 32)
        return self.info

    def stream_url(self):
        state.streams.append(self.channel)
        return f"rtsp://127.0.0.1:1/{self.channel}"

    def close(self):
        state.closed.append(self.channel)

    def request_stream_key(self):
        state.keys += 1
        return b"k" * 32

    def send_unlock(**kwargs):
        state.unlocks.append(kwargs)
        kwargs["open_door_cgi"]()
        return "0"

    def request_open_door(self, channel, lock_number):
        state.door = (self.channel, channel, lock_number)
        return "0"

    with patch.multiple(ViewDoorBackend, initialize=initialize, stream_url=stream_url,
                        close=close, request_stream_key=request_stream_key,
                        request_open_door=request_open_door), \
            patch.object(gate, "send_unlock", send_unlock):
        yield state


def existing_entry(hass, **options):
    """An entry with the second camera on channel 2, unless told otherwise."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ID, version=1, title="Front Door",
        options={"second_channel": 2, **options},
        data={"name": "Front Door", "host": "192.0.2.10", "password": "918273",
              "certificate_fingerprint": "ab" * 32, "channel": 1, "stream": 2})
    entry.add_to_hass(hass)
    return entry


async def setup_entry(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def entities(hass, entry):
    return {item.unique_id: item for item in
            er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


def camera_entity(hass, entry, unique_id):
    return hass.data["camera"].get_entity(entities(hass, entry)[unique_id].entity_id)


def backends(hass, entry):
    return hass.data[DOMAIN][entry.entry_id].cameras


def live_channel(backend):
    """Channel field of the live-open packet built by the pinned quii-helper."""
    session = backend.create_camera().connector.create_lan_session()
    packet = session._client.build_live_open_packet()
    return int.from_bytes(packet[13:15], "little")


async def test_no_second_camera_by_default(hass, fake):
    entry = existing_entry(hass)
    hass.config_entries.async_update_entry(entry, options={})  # As created by the setup.
    await setup_entry(hass, entry)
    assert f"{ID}_camera_2" not in entities(hass, entry)
    assert [item.channel for item in backends(hass, entry)] == [1]


async def test_existing_entry_gets_second_camera(hass, fake):
    entry = existing_entry(hass)
    registry = er.async_get(hass)
    before = [registry.async_get_or_create(platform, DOMAIN, f"{ID}_{suffix}", config_entry=entry)
              for platform, suffix in (("camera", "camera"), ("event", "call_candidate"))]
    await setup_entry(hass, entry)
    found = entities(hass, entry)
    assert set(found) == {f"{ID}_camera", f"{ID}_camera_2", f"{ID}_call_candidate",
                          *(unique_id for _, unique_id in OPENING)}
    for item in before:
        assert found[item.unique_id].entity_id == item.entity_id
    assert found[f"{ID}_camera_2"].entity_id == "camera.front_door_second_camera"
    # Channel 2 is not contacted at setup, and nothing is opened.
    assert fake.initialized == [1] and not fake.streams
    assert not fake.unlocks and not fake.keys


async def test_each_camera_uses_its_own_channel(hass, fake):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    for suffix, channel in (("camera_2", 2), ("camera", 1)):
        camera = camera_entity(hass, entry, f"{ID}_{suffix}")
        assert await camera.stream_source() == f"rtsp://127.0.0.1:1/{channel}"
    assert fake.streams == [2, 1]
    first, second = backends(hass, entry)
    assert first.data_dir != second.data_dir
    second.info = first.info
    assert [await hass.async_add_executor_job(live_channel, item)
            for item in (first, second)] == [1, 2]


async def test_second_channel_zero_means_one_camera(hass, fake):
    entry = existing_entry(hass, second_channel=0)
    await setup_entry(hass, entry)
    assert f"{ID}_camera" in entities(hass, entry)
    assert f"{ID}_camera_2" not in entities(hass, entry)
    assert [item.channel for item in backends(hass, entry)] == [1]


async def test_opening_is_disabled_by_default(hass, fake):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    for _platform, unique_id in OPENING:
        item = entities(hass, entry)[unique_id]
        assert item.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(item.entity_id) is None


@pytest.mark.parametrize("platform,suffix,service,output",
                         [("button", "gate_2", "press", 2), ("lock", "lock_1", "unlock", 1)])
async def test_enabled_opening_uses_channel_one(hass, fake, platform, suffix, service, output):
    entry = existing_entry(hass, second_channel=5)
    await setup_entry(hass, entry)
    entity_id = entities(hass, entry)[f"{ID}_{suffix}"].entity_id
    er.async_get(hass).async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    camera = camera_entity(hass, entry, f"{ID}_camera_2")
    await camera.stream_source()
    assert not fake.unlocks and not fake.keys  # Neither setup nor reload opens.
    await hass.services.async_call(platform, service, {"entity_id": entity_id}, blocking=True)
    assert [(item["channel"], item["lock_number"]) for item in fake.unlocks] == [(1, output)]
    assert fake.door == (1, 1, output)


async def test_options_reject_same_channel_and_reload_without_opening(hass, fake):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"second_channel": 1})
    assert result["errors"] == {"second_channel": "same_channel"}
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"second_channel": MAX_SECOND_CHANNEL + 1})
    assert not fake.closed
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"second_channel": 4})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"second_channel": 4, "simultaneous_video": False,
                             "ring_interval": 0}
    assert entry.state is ConfigEntryState.LOADED
    assert [item.channel for item in backends(hass, entry)] == [1, 4]
    assert sorted(fake.closed) == [1, 2]  # The old relays are closed.
    assert not fake.streams and not fake.unlocks and not fake.keys


async def test_unload_closes_both_relays(hass, fake):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert sorted(fake.closed) == [1, 2]


@pytest.mark.parametrize("sender", [0, 1])
async def test_call_candidate_from_both_cameras_is_reported_once(hass, fake, sender):
    entry = existing_entry(hass)
    await setup_entry(hass, entry)
    pair = backends(hass, entry)
    entity_id = entities(hass, entry)[f"{ID}_call_candidate"].entity_id
    changes = async_capture_events(hass, "state_changed")

    async def ring(backend, channel, at):
        with patch("custom_components.vimar_viewdoor.event.monotonic", return_value=at):
            backend.call_observer(CallCandidate(channel=channel))
            await hass.async_block_till_done()
        return sum(item.data["entity_id"] == entity_id for item in changes)

    assert await ring(pair[sender], 1, 100.0) == 1
    assert await ring(pair[1 - sender], 1, 102.9) == 1
    assert await ring(pair[1 - sender], 2, 102.9) == 2
    assert await ring(pair[sender], 1, 103.0) == 3
