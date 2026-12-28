"""Outage memory and the one-line-per-cause report.

A restart resets ``last_changed`` on every state, so without its own memory the
panel would date each outage from the last boot. Every fixture value is invented.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.file import WriteError
import homeassistant.util.dt as dt_util

from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.health import IntegrationHealth
from custom_components.ha_soc.outages import (
    OUTAGES_STORAGE_KEY,
    OutageTracker,
    devices_without_entities,
    outage_report,
)
from custom_components.ha_soc.risk import RiskEngine
from custom_components.ha_soc.store import HaSocData, HaSocStore
from custom_components.ha_soc.websocket_api import (
    ws_dashboard_summary,
    ws_entity_reliability_list,
)

ISOLATED_CONFIG_DIR = True


@pytest.fixture
async def tracker(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> AsyncGenerator[OutageTracker]:
    started = await _start(hass)
    yield started
    await started.async_stop()


@pytest.fixture
def hub(hass: HomeAssistant) -> MockConfigEntry:
    return _entry(hass, "demo_hub")


async def _start(hass: HomeAssistant) -> OutageTracker:
    started = OutageTracker(hass)
    await started.async_load()
    started.async_start()
    return started


async def _start_health(hass: HomeAssistant, store: HaSocData) -> IntegrationHealth:
    """Start health and let its first sweep finish.

    Stopping cancels the sweep. Cancelled while it looks up a made-up domain, it
    leaves core's loader with a future nobody resolves, and the teardown hangs on it.
    """
    health = IntegrationHealth(hass, store)
    await health.async_start()
    await hass.async_block_till_done(wait_background_tasks=True)
    return health


def _entry(
    hass: HomeAssistant, domain: str, state: ConfigEntryState = ConfigEntryState.LOADED
) -> MockConfigEntry:
    entry = MockConfigEntry(domain=domain, title=domain, state=state)
    entry.add_to_hass(hass)
    return entry


def _device(hass: HomeAssistant, entry: MockConfigEntry, name: str, **kwargs: Any) -> str:
    return (
        dr.async_get(hass)
        .async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(entry.domain, name)}, name=name, **kwargs
        )
        .id
    )


def _entity(
    hass: HomeAssistant,
    entity_id: str,
    entry: MockConfigEntry,
    state: str | None,
    *,
    device_id: str | None = None,
    attributes: dict | None = None,
    **registry: Any,
) -> str:
    domain, object_id = entity_id.split(".")
    created = er.async_get(hass).async_get_or_create(
        domain,
        entry.domain,
        f"uid_{object_id}",
        suggested_object_id=object_id,
        config_entry=entry,
        device_id=device_id,
        **registry,
    )
    if state is not None:
        hass.states.async_set(created.entity_id, state, attributes)
    return created.entity_id


def _row(hass: HomeAssistant, tracker: OutageTracker, entity_id: str) -> dict:
    rows = outage_report(hass, tracker)["entities"]
    return next(row for row in rows if row["entity_id"] == entity_id)


def _since(hass: HomeAssistant, tracker: OutageTracker, entity_id: str) -> tuple[str, bool]:
    row = _row(hass, tracker, entity_id)
    return row["since"], row["since_exact"]


def _lines(hass: HomeAssistant, tracker: OutageTracker) -> list[tuple[str, str, int]]:
    return [
        (line["kind"], line["title"], line["entity_count"])
        for line in outage_report(hass, tracker)["outages"]
    ]


def _dead_devices(
    hass: HomeAssistant, entry: MockConfigEntry, *, out: int, total: int
) -> None:
    for index in range(total):
        device_id = _device(hass, entry, f"plug {index}")
        _entity(
            hass,
            f"switch.plug_{index}",
            entry,
            STATE_UNAVAILABLE if index < out else "on",
            device_id=device_id,
        )


# Memory ---------------------------------------------------------------------


async def test_an_outage_keeps_its_start_across_a_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    sensor = _entity(hass, "sensor.tank", hub, "40")
    before = await _start(hass)
    freezer.tick(60)
    went_down = dt_util.utcnow().isoformat()
    hass.states.async_set(sensor, STATE_UNAVAILABLE)
    freezer.tick(timedelta(hours=3))
    await before.async_stop()
    hass.states.async_remove(sensor)

    # The next boot: this entity has no state until its platform, or core, writes one.
    hass.set_state(CoreState.starting)
    after = await _start(hass)
    await after._async_tick()
    hass.set_state(CoreState.running)
    hass.states.async_set(sensor, STATE_UNAVAILABLE, {"restored": True})
    hass.states.async_set(sensor, STATE_UNKNOWN)
    hass.states.async_set(sensor, STATE_UNAVAILABLE)
    try:
        assert _since(hass, after, sensor) == (went_down, True)
        assert not _row(hass, after, sensor)["settling"]
    finally:
        await after.async_stop()


async def test_a_reading_after_the_restart_ends_the_stored_outage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    sensor = _entity(hass, "sensor.tank", hub, STATE_UNAVAILABLE)
    before = await _start(hass)
    await before.async_stop()
    hass.states.async_remove(sensor)
    freezer.tick(timedelta(hours=3))

    after = await _start(hass)
    hass.states.async_set(sensor, "41")
    freezer.tick(60)
    went_down = dt_util.utcnow().isoformat()
    hass.states.async_set(sensor, STATE_UNAVAILABLE)
    try:
        assert _since(hass, after, sensor) == (went_down, True)
    finally:
        await after.async_stop()


async def test_an_entity_that_recovered_while_the_tracker_was_stopped_starts_afresh(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    sensor = _entity(hass, "sensor.tank", hub, STATE_UNAVAILABLE)
    before = await _start(hass)
    await before.async_stop()
    hass.states.async_set(sensor, "41")

    after = await _start(hass)
    freezer.tick(60)
    went_down = dt_util.utcnow().isoformat()
    hass.states.async_set(sensor, STATE_UNAVAILABLE)
    try:
        assert _since(hass, after, sensor) == (went_down, True)
    finally:
        await after.async_stop()


async def test_an_outage_already_running_when_first_seen_says_at_least(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    sensor = _entity(hass, "sensor.tank", hub, STATE_UNAVAILABLE)
    first_seen = dt_util.utcnow().isoformat()
    freezer.tick(timedelta(hours=1))
    tracker = await _start(hass)
    try:
        assert _since(hass, tracker, sensor) == (first_seen, False)
    finally:
        await tracker.async_stop()


async def test_a_rename_keeps_the_outage(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    sensor = _entity(hass, "sensor.tank", hub, "40")
    hass.states.async_set(sensor, STATE_UNAVAILABLE)
    started = _since(hass, tracker, sensor)
    freezer.tick(timedelta(hours=2))

    er.async_get(hass).async_update_entity(sensor, new_entity_id="sensor.propane")
    hass.states.async_remove(sensor)
    hass.states.async_set("sensor.propane", STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    assert _since(hass, tracker, "sensor.propane") == started


@pytest.mark.parametrize(
    ("entity_id", "ends"), [("button.restart", True), ("sensor.humidity", False)]
)
async def test_unknown_ends_an_outage_only_where_it_is_the_resting_state(
    hass: HomeAssistant,
    tracker: OutageTracker,
    hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    ends: bool,
) -> None:
    _entity(hass, entity_id, hub, STATE_UNAVAILABLE)
    started = _since(hass, tracker, entity_id)
    freezer.tick(timedelta(hours=1))
    hass.states.async_set(entity_id, STATE_UNKNOWN)
    hass.states.async_set(entity_id, STATE_UNAVAILABLE)

    assert (_since(hass, tracker, entity_id) != started) is ends


async def test_an_entity_without_a_registry_entry_is_remembered_too(
    hass: HomeAssistant, tracker: OutageTracker, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set("sensor.yaml_template", "1")
    freezer.tick(60)
    went_down = dt_util.utcnow().isoformat()
    hass.states.async_set("sensor.yaml_template", STATE_UNAVAILABLE)

    assert _since(hass, tracker, "sensor.yaml_template") == (went_down, True)


async def test_the_file_is_written_only_when_the_outages_changed(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry
) -> None:
    sensor = _entity(hass, "sensor.tank", hub, "40")
    writes = 0
    original = HaSocStore._async_write_data

    async def _count(self: HaSocStore, data: dict[str, Any]) -> None:
        nonlocal writes
        writes += 1
        await original(self, data)

    with patch.object(HaSocStore, "_async_write_data", _count):
        await tracker._async_tick()
        assert writes == 0

        # A drop that is over by the next pass is not worth a write.
        hass.states.async_set(sensor, STATE_UNAVAILABLE)
        hass.states.async_set(sensor, "40")
        await tracker._async_tick()
        assert writes == 0

        hass.states.async_set(sensor, STATE_UNAVAILABLE)
        await tracker._async_tick()
        assert writes == 1

        hass.states.async_set(sensor, STATE_UNAVAILABLE, {"icon": "mdi:gas"})
        await tracker._async_tick()
        await tracker.async_stop()
        assert writes == 1


async def test_a_failed_write_is_tried_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    tracker: OutageTracker,
    hub: MockConfigEntry,
) -> None:
    _entity(hass, "sensor.tank", hub, STATE_UNAVAILABLE)
    with patch(
        "homeassistant.helpers.storage.Store._async_write_data", side_effect=WriteError("disk full")
    ):
        await tracker._async_tick()
    assert OUTAGES_STORAGE_KEY not in hass_storage

    await tracker._async_tick()
    assert len(hass_storage[OUTAGES_STORAGE_KEY]["data"]["outages"]) == 1


async def test_a_removed_or_disabled_entity_is_forgotten(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    tracker: OutageTracker,
    hub: MockConfigEntry,
) -> None:
    removed = _entity(hass, "sensor.removed", hub, STATE_UNAVAILABLE)
    disabled = _entity(hass, "sensor.disabled", hub, STATE_UNAVAILABLE)
    await tracker._async_tick()
    assert len(hass_storage[OUTAGES_STORAGE_KEY]["data"]["outages"]) == 2

    er.async_get(hass).async_remove(removed)
    er.async_get(hass).async_update_entity(disabled, disabled_by=er.RegistryEntryDisabler.USER)
    hass.states.async_remove(removed)
    hass.states.async_remove(disabled)
    await tracker._async_tick()

    assert hass_storage[OUTAGES_STORAGE_KEY]["data"]["outages"] == {}


@pytest.mark.parametrize(
    "data", [[], {"outages": []}, {"outages": {"a": 1, "b": {"since": "x", "exact": True}}}]
)
async def test_a_damaged_file_is_not_trusted(
    hass: HomeAssistant, hass_storage: dict[str, Any], data: Any
) -> None:
    hass_storage[OUTAGES_STORAGE_KEY] = {
        "version": 1, "minor_version": 1, "key": OUTAGES_STORAGE_KEY, "data": data,
    }
    tracker = await _start(hass)
    await tracker.async_stop()

    assert tracker._outages == {}


# Settling -------------------------------------------------------------------


async def test_a_short_outage_is_listed_as_settling(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    wired = _device(hass, hub, "Wired plug")
    _entity(hass, "switch.wired", hub, STATE_UNAVAILABLE, device_id=wired)
    battery = _device(hass, hub, "Door sensor")
    _entity(hass, "binary_sensor.door", hub, STATE_UNAVAILABLE, device_id=battery)
    # Disabled, but it still says what powers the device.
    _entity(
        hass, "sensor.door_battery", hub, None, device_id=battery,
        original_device_class="battery", disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    freezer.tick(timedelta(minutes=4))
    report = outage_report(hass, tracker)
    assert (report["outages"], report["settling"]) == ([], 2)

    freezer.tick(timedelta(minutes=2))
    assert _lines(hass, tracker) == [("device", "Wired plug", 1)]
    assert _row(hass, tracker, "binary_sensor.door")["settling"]

    freezer.tick(timedelta(minutes=60))
    assert outage_report(hass, tracker)["settling"] == 0
    assert len(_lines(hass, tracker)) == 2


# Grouping -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("out", "total", "kinds"),
    [
        (3, 6, ["network"]),
        (3, 7, ["device"] * 3),
        (2, 2, ["device"] * 2),
    ],
)
async def test_the_network_line_needs_three_devices_and_half_of_the_entry(
    hass: HomeAssistant,
    tracker: OutageTracker,
    hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    out: int,
    total: int,
    kinds: list[str],
) -> None:
    _dead_devices(hass, hub, out=out, total=total)
    freezer.tick(timedelta(hours=1))
    lines = outage_report(hass, tracker)["outages"]

    assert [line["kind"] for line in lines] == kinds
    if kinds == ["network"]:
        assert (lines[0]["title"], lines[0]["devices_out"], lines[0]["devices_total"]) == (
            "demo_hub", out, total,
        )


async def test_every_entity_of_a_failed_integration_shares_one_line(
    hass: HomeAssistant, tracker: OutageTracker, freezer: FrozenDateTimeFactory
) -> None:
    failed = _entry(hass, "zwave_demo", ConfigEntryState.SETUP_RETRY)
    helper = _entry(hass, "meter_demo")
    device_id = _device(hass, failed, "Valve")
    _entity(hass, "valve.main", failed, STATE_UNAVAILABLE, device_id=device_id)
    _entity(hass, "sensor.zwave_status", failed, STATE_UNAVAILABLE)
    # Another integration's entity on the same device fails with it.
    _entity(hass, "sensor.valve_daily", helper, STATE_UNAVAILABLE, device_id=device_id)
    freezer.tick(timedelta(hours=1))

    assert _lines(hass, tracker) == [("integration", "zwave_demo", 3)]


async def test_a_dead_device_takes_another_integrations_entity_with_it(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    helper = _entry(hass, "meter_demo")
    device_id = _device(hass, hub, "Tank")
    _entity(hass, "sensor.tank_fill", hub, STATE_UNAVAILABLE, device_id=device_id)
    _entity(hass, "sensor.tank_daily", helper, STATE_UNAVAILABLE, device_id=device_id)
    freezer.tick(timedelta(hours=1))

    assert _lines(hass, tracker) == [("device", "Tank", 2)]


async def test_a_dead_helper_does_not_call_a_working_device_offline(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    helper = _entry(hass, "meter_demo")
    device_id = _device(hass, hub, "Tank")
    _entity(hass, "sensor.tank_fill", hub, "40", device_id=device_id)
    _entity(
        hass, "sensor.tank_daily", helper, STATE_UNAVAILABLE,
        device_id=device_id, attributes={"friendly_name": "Tank daily"},
    )
    freezer.tick(timedelta(hours=1))

    assert _lines(hass, tracker) == [("entity", "Tank daily", 1)]


async def test_a_device_that_answers_is_its_own_kind(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    device_id = _device(hass, hub, "Receiver")
    _entity(hass, "media_player.zone", hub, "off", device_id=device_id)
    _entity(hass, "number.volume", hub, STATE_UNAVAILABLE, device_id=device_id)
    freezer.tick(timedelta(hours=1))

    assert _lines(hass, tracker) == [("partial_device", "Receiver", 1)]


async def test_leftovers_are_not_an_offline_network(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    for index in range(3):
        device_id = _device(hass, hub, f"beacon {index}")
        _entity(
            hass, f"device_tracker.beacon_{index}", hub, STATE_UNAVAILABLE,
            device_id=device_id, attributes={"restored": True},
        )
    freezer.tick(timedelta(hours=1))

    assert _lines(hass, tracker) == [("leftover", "demo_hub", 3)]


async def test_a_line_spans_the_first_and_the_last_entity_to_go(
    hass: HomeAssistant, tracker: OutageTracker, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    device_id = _device(hass, hub, "Tank")
    for name in ("fill", "level"):
        _entity(hass, f"sensor.{name}", hub, "40", device_id=device_id)
    hass.states.async_set("sensor.fill", STATE_UNAVAILABLE)
    first = dt_util.utcnow().isoformat()
    freezer.tick(timedelta(hours=2))
    hass.states.async_set("sensor.level", STATE_UNAVAILABLE)
    last = dt_util.utcnow().isoformat()
    freezer.tick(timedelta(hours=1))
    report = outage_report(hass, tracker)

    (line,) = report["outages"]
    assert (line["since"], line["latest"], line["since_exact"]) == (first, last, True)
    assert {row["outage"] for row in report["entities"]} == {line["key"]}


# Devices with no entity -----------------------------------------------------


async def test_only_loaded_physical_leaf_devices_without_an_entity_are_listed(
    hass: HomeAssistant, hub: MockConfigEntry
) -> None:
    registry = dr.async_get(hass)
    bridge = _device(hass, hub, "Bridge")
    _device(hass, hub, "Forgotten remote", via_device_id=bridge)
    _device(hass, hub, "Cloud service", entry_type=dr.DeviceEntryType.SERVICE)
    disabled = _device(hass, hub, "Disabled plug")
    registry.async_update_device(disabled, disabled_by=dr.DeviceEntryDisabler.USER)
    # Every entity turned off is somebody's choice, not a device without any.
    muted = _device(hass, hub, "Muted plug")
    _entity(
        hass, "switch.muted", hub, None, device_id=muted,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    parent = _device(hass, hub, "Power strip")
    registry.async_get_or_create_child(
        config_entry_id=hub.entry_id, parent_device_id=parent,
        identifiers={("demo_hub", "outlet 1")}, name="Outlet 1",
    )
    _device(hass, _entry(hass, "broken", ConfigEntryState.SETUP_ERROR), "Unreachable plug")

    assert [row["name"] for row in devices_without_entities(hass)] == [
        "Forgotten remote", "Outlet 1",
    ]


# A setup that keeps retrying ------------------------------------------------


async def test_a_setup_retry_counts_as_failing_after_an_hour(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    store = HaSocData(hass)
    await store.async_load()
    entry = _entry(hass, "cloud_demo")
    health = await _start_health(hass, store)
    risk = RiskEngine(hass, store, users=SimpleNamespace())

    async def _state(state: ConfigEntryState) -> int:
        entry.mock_state(hass, state)
        await hass.async_block_till_done()
        return risk._compute_p_integration()

    try:
        assert await _state(ConfigEntryState.SETUP_RETRY) == 0
        freezer.tick(timedelta(minutes=59))
        assert await _state(ConfigEntryState.SETUP_IN_PROGRESS) == 0
        assert await _state(ConfigEntryState.SETUP_RETRY) == 0
        freezer.tick(timedelta(minutes=2))
        assert risk._compute_p_integration() == 20
        # The next attempt is still the same failure.
        assert await _state(ConfigEntryState.SETUP_IN_PROGRESS) == 20

        # A restart reads the stored row; the entry has not been set up yet.
        await health.async_stop()
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        health = await _start_health(hass, store)
        assert risk._compute_p_integration() == 0
        assert await _state(ConfigEntryState.SETUP_RETRY) == 20

        assert await _state(ConfigEntryState.LOADED) == 0
        assert await _state(ConfigEntryState.SETUP_RETRY) == 0
    finally:
        await health.async_stop()


async def test_a_disabled_entry_forgets_that_it_was_retrying(hass: HomeAssistant) -> None:
    store = HaSocData(hass)
    await store.async_load()
    entry = MockConfigEntry(domain="cloud_demo", disabled_by=ConfigEntryDisabler.USER)
    entry.add_to_hass(hass)
    store.data["integration_health"] = {
        entry.entry_id: {"retrying_since": "2026-12-01T08:00:00+00:00"}
    }
    health = await _start_health(hass, store)
    await health.async_stop()

    assert store.data["integration_health"][entry.entry_id]["retrying_since"] is None


# WebSocket ------------------------------------------------------------------


async def test_the_panel_gets_the_lines_and_their_number(
    hass: HomeAssistant, hub: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    soc = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    soc.add_to_hass(hass)
    assert await hass.config_entries.async_setup(soc.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=True, id="owner1")

    async def _ask(handler: Any, command: str) -> dict:
        handler(hass, connection, {"id": 1, "type": command})
        await hass.async_block_till_done(wait_background_tasks=True)
        return connection.send_result.call_args.args[1]

    device_id = _device(hass, hub, "Tank")
    _entity(hass, "sensor.tank_fill", hub, STATE_UNAVAILABLE, device_id=device_id)
    _device(hass, hub, "Forgotten remote")
    freezer.tick(timedelta(minutes=10))
    hass.states.async_set("sensor.yaml_template", STATE_UNAVAILABLE)

    report = await _ask(ws_entity_reliability_list, "ha_soc/entity_reliability/list")
    # HA SOC's own threat sensor is unavailable while the UniFi monitor is off.
    assert [line["title"] for line in report["outages"]] == ["Tank", "HA SOC"]
    assert [row["name"] for row in report["devices_without_entities"]] == ["Forgotten remote"]
    assert report["startup_settled"] is True

    summary = await _ask(ws_dashboard_summary, "ha_soc/dashboard/summary")
    assert summary["outage_counts"] == {"outages": 2, "settling": 1, "startup_settled": True}

    soc.runtime_data.health._started_at = None
    summary = await _ask(ws_dashboard_summary, "ha_soc/dashboard/summary")
    assert summary["outage_counts"]["startup_settled"] is False

    assert await hass.config_entries.async_unload(soc.entry_id)
