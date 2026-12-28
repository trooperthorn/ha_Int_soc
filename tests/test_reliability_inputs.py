"""The inputs behind entity causes, integration health and the integration posture term.

Each test covers a way these inputs called a working integration a problem, or a
broken one healthy. Every fixture value is invented.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from types import SimpleNamespace

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import homeassistant.util.dt as dt_util

from custom_components.ha_soc.entity_reliability import list_unreliable_entities
from custom_components.ha_soc.health import (
    ISSUE_CATEGORY_COLLECTION,
    ISSUE_CATEGORY_NONE,
    UNAVAILABLE_SAMPLE_WINDOW,
    IntegrationHealth,
)
from custom_components.ha_soc.risk import RiskEngine
from custom_components.ha_soc.store import HaSocData

ISOLATED_CONFIG_DIR = True


@pytest.fixture
async def store(hass: HomeAssistant) -> HaSocData:
    data = HaSocData(hass)
    await data.async_load()
    return data


@pytest.fixture
def hub(hass: HomeAssistant) -> MockConfigEntry:
    return _entry(hass, "demo_hub")


@pytest.fixture
async def health(
    hass: HomeAssistant, store: HaSocData, hub: MockConfigEntry
) -> AsyncGenerator[IntegrationHealth]:
    """Health started on a running instance, so the first tick samples."""
    started = await _start_health(hass, store)
    yield started
    await started.async_stop()


async def _start_health(hass: HomeAssistant, store: HaSocData) -> IntegrationHealth:
    """Start health and let its first sweep finish.

    Stopping cancels the sweep. Cancelled while it looks up a made-up domain, it
    leaves core's loader with a future nobody resolves, and the teardown hangs on it.
    """
    health = IntegrationHealth(hass, store)
    await health.async_start()
    await hass.async_block_till_done(wait_background_tasks=True)
    return health


def _entry(hass: HomeAssistant, domain: str) -> MockConfigEntry:
    entry = MockConfigEntry(domain=domain, title=domain, state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    return entry


def _device(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    return (
        dr.async_get(hass)
        .async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(entry.domain, "d1")}, name="Front lock"
        )
        .id
    )


def _entity(
    hass: HomeAssistant,
    entity_id: str,
    entry: MockConfigEntry,
    state: str,
    *,
    device_id: str | None = None,
    attributes: dict | None = None,
) -> str:
    domain, object_id = entity_id.split(".")
    created = er.async_get(hass).async_get_or_create(
        domain,
        entry.domain,
        f"uid_{object_id}",
        suggested_object_id=object_id,
        config_entry=entry,
        device_id=device_id,
    )
    hass.states.async_set(created.entity_id, state, attributes)
    return created.entity_id


def _cause(hass: HomeAssistant, entity_id: str) -> str:
    rows = list_unreliable_entities(hass)["entities"]
    return next(row["cause"] for row in rows if row["entity_id"] == entity_id)


def _ratio(store: HaSocData, entry: MockConfigEntry) -> float:
    return store.data["integration_health"][entry.entry_id]["unavailable_ratio"]


async def _category(health: IntegrationHealth, entry: MockConfigEntry) -> str:
    overview = await health.async_integration_overview()
    return next(
        (
            row["issue_category"]
            for row in overview["integrations"]
            if row["entry_id"] == entry.entry_id
        ),
        ISSUE_CATEGORY_NONE,
    )


@pytest.mark.parametrize(
    ("witness", "state", "attributes"),
    [
        ("binary_sensor.front_online", "off", {"device_class": "connectivity"}),
        ("update.front_firmware", "off", None),
        ("button.front_identify", "2026-12-01T08:00:00+00:00", None),
        ("event.front_doorbell", "2026-12-01T08:00:00+00:00", None),
    ],
)
async def test_an_entity_that_does_not_read_the_device_does_not_vouch_for_it(
    hass: HomeAssistant,
    hub: MockConfigEntry,
    witness: str,
    state: str,
    attributes: dict | None,
) -> None:
    device_id = _device(hass, hub)
    _entity(hass, witness, hub, state, device_id=device_id, attributes=attributes)
    lock = _entity(hass, "lock.front", hub, STATE_UNAVAILABLE, device_id=device_id)

    assert _cause(hass, lock) == "source_offline"


async def test_another_integrations_entity_does_not_vouch_for_the_device(
    hass: HomeAssistant, hub: MockConfigEntry
) -> None:
    notes = _entry(hass, "battery_notes")
    device_id = _device(hass, hub)
    _entity(hass, "sensor.front_battery_type", notes, "CR2", device_id=device_id)
    lock = _entity(hass, "lock.front", hub, STATE_UNAVAILABLE, device_id=device_id)

    assert _cause(hass, lock) == "source_offline"


@pytest.mark.parametrize(
    ("witness", "state", "attributes"),
    [
        ("media_player.main_zone", "off", None),
        ("binary_sensor.front_online", "on", {"device_class": "connectivity"}),
        ("binary_sensor.front_door", "off", {"device_class": "door"}),
    ],
)
async def test_a_real_reading_from_the_same_integration_still_vouches(
    hass: HomeAssistant,
    hub: MockConfigEntry,
    witness: str,
    state: str,
    attributes: dict | None,
) -> None:
    device_id = _device(hass, hub)
    _entity(hass, witness, hub, state, device_id=device_id, attributes=attributes)
    volume = _entity(hass, "number.zone_volume", hub, STATE_UNAVAILABLE, device_id=device_id)

    assert _cause(hass, volume) == "device_reachable"


async def test_unpressed_buttons_are_not_a_collection_problem(
    hass: HomeAssistant, health: IntegrationHealth, store: HaSocData, hub: MockConfigEntry
) -> None:
    for index in range(3):
        _entity(hass, f"button.b{index}", hub, STATE_UNKNOWN)
    _entity(hass, "sensor.temperature", hub, "21")

    await health._async_tick()

    assert _ratio(store, hub) == 0.0
    assert await _category(health, hub) == ISSUE_CATEGORY_NONE


async def test_an_unavailable_button_and_a_sensor_without_a_value_still_count(
    hass: HomeAssistant, health: IntegrationHealth, store: HaSocData, hub: MockConfigEntry
) -> None:
    _entity(hass, "button.restart", hub, STATE_UNAVAILABLE)
    _entity(hass, "sensor.humidity", hub, STATE_UNKNOWN)
    _entity(hass, "sensor.temperature", hub, "21")
    _entity(hass, "sensor.pressure", hub, "1013")

    await health._async_tick()

    assert _ratio(store, hub) == 0.5
    assert await _category(health, hub) == ISSUE_CATEGORY_COLLECTION


async def test_an_entity_added_after_start_is_sampled(
    hass: HomeAssistant, health: IntegrationHealth, store: HaSocData, hub: MockConfigEntry
) -> None:
    _entity(hass, "sensor.late", hub, STATE_UNAVAILABLE)

    await health._async_tick()

    assert _ratio(store, hub) == 1.0


async def test_samples_expire_after_the_last_countable_entity_is_gone(
    hass: HomeAssistant,
    health: IntegrationHealth,
    store: HaSocData,
    hub: MockConfigEntry,
    freezer,
) -> None:
    dead = _entity(hass, "sensor.dead", hub, STATE_UNAVAILABLE)
    await health._async_tick()
    assert _ratio(store, hub) == 1.0

    er.async_get(hass).async_remove(dead)
    await hass.async_block_till_done()
    freezer.tick(UNAVAILABLE_SAMPLE_WINDOW + timedelta(minutes=1))
    await health._async_tick()

    assert _ratio(store, hub) == 0.0


async def test_the_ratio_survives_a_restart_until_the_first_sample(
    hass: HomeAssistant, store: HaSocData, hub: MockConfigEntry
) -> None:
    dead = _entity(hass, "sensor.dead", hub, STATE_UNAVAILABLE)
    store.data["integration_health"] = {hub.entry_id: {"unavailable_ratio": 0.75}}

    restarted = await _start_health(hass, store)
    try:
        assert _ratio(store, hub) == 0.75

        # Still inside the startup grace period: a tick must not discard it either.
        restarted._started_at = dt_util.utcnow()
        await restarted._async_tick()
        assert _ratio(store, hub) == 0.75

        restarted._started_at = dt_util.utcnow() - timedelta(hours=1)
        hass.states.async_set(dead, "21")
        await restarted._async_tick()
        assert _ratio(store, hub) == 0.0
    finally:
        await restarted.async_stop()


async def test_a_stored_ratio_does_not_outlive_the_first_pass_when_nothing_is_countable(
    hass: HomeAssistant, store: HaSocData, hub: MockConfigEntry
) -> None:
    """Only resting buttons: no sample is ever taken, so the old value must not stay forever."""
    _entity(hass, "button.restart", hub, STATE_UNKNOWN)
    store.data["integration_health"] = {hub.entry_id: {"unavailable_ratio": 1.0}}

    restarted = await _start_health(hass, store)
    try:
        await restarted._async_tick()
        assert _ratio(store, hub) == 0.0
    finally:
        await restarted.async_stop()


@pytest.mark.parametrize(
    ("state", "points"),
    [
        ("setup_error", 20),
        ("migration_error", 20),
        ("failed_unload", 20),
        ("setup_retry", 0),
        ("loaded", 0),
    ],
)
async def test_every_failing_state_costs_the_same_posture_points(
    hass: HomeAssistant, store: HaSocData, state: str, points: int
) -> None:
    store.data["integration_health"] = {
        "e1": {"state": state, "error_count_24h": 0, "unavailable_ratio": 0.0}
    }
    risk = RiskEngine(hass, store, users=SimpleNamespace())

    assert risk._compute_p_integration() == points
