"""Entity ReMap: references kept in other integrations' own configuration.

Covers the three paths that broke on a live instance after a bulk rename and
a bulk disable (config-entry data, config-entry options, Alarmo's storage),
the disabled status, the health findings built from them, the disable
pre-check, and the opt-in per-location rewrite with its refusals. Every
fixture value is invented; the shapes follow keymaster's const.py,
ventilation_assistant's options and Alarmo's store.py at storage version 6.
"""
from __future__ import annotations

from datetime import timedelta
import json
import os
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.setup import async_setup_component
import homeassistant.util.dt as dt_util

from custom_components.ha_soc import entity_remap as remap
from custom_components.ha_soc.const import ACCESS_LEVEL_OWNER_AND_ADMINS, DOMAIN
from custom_components.ha_soc.health import IntegrationHealth
from custom_components.ha_soc.integration_refs import (
    entry_entity_references,
    format_location,
    is_credential_key,
)
from custom_components.ha_soc.store import HaSocData
from custom_components.ha_soc.websocket_api import (
    ws_entity_remap_disable_precheck,
    ws_entity_remap_rewrite_entry_reference,
)

# Private config directory per test; see tests/conftest.py.
ISOLATED_CONFIG_DIR = True

# A credential-valued field that happens to be entity_id-shaped. It must never
# appear in any result, log line or backup.
SECRET_SHAPED = "lock.hunter2_secret"

KEYMASTER_DATA = {
    "lockname": "frontdoor",
    "lock_entity_id": "lock.front_entry",
    "sensorname": "binary_sensor.front_door_contact",
    "alarm_level_or_user_code_entity_id": "sensor.front_entry_alarm_level",
    "slots": 4,
    "password": SECRET_SHAPED,
}

ALARMO_STORE = {
    "version": 6,
    "minor_version": 3,
    "key": "alarmo.storage",
    "data": {
        "config": {"code_arm_required": False, "mqtt": {"state_topic": "alarmo/state"}},
        "areas": [
            {"area_id": "a1", "name": "House", "modes": {}},
            {"area_id": "a2", "name": "Garage", "modes": {}},
        ],
        "sensors": [
            {"entity_id": "binary_sensor.front_door_contact", "area": "a1", "enabled": True},
            {"entity_id": "binary_sensor.hall_motion", "area": "a1", "enabled": True},
            {"entity_id": "binary_sensor.garage_door", "area": "a2", "enabled": True},
            {"entity_id": "binary_sensor.retired_window", "area": "a2", "enabled": False},
        ],
        "users": [{"user_id": "u1", "name": "Someone", "code": SECRET_SHAPED}],
        "automations": [
            {
                "automation_id": "n1",
                "name": "Siren",
                "enabled": True,
                "triggers": [{"event": "triggered", "area": "a1", "modes": []}],
                "actions": [{"service": "switch.turn_on", "entity_id": "switch.siren_gone"}],
            }
        ],
        "sensor_groups": [
            {"group_id": "g1", "name": "Doors", "entities": ["binary_sensor.front_door_contact"]}
        ],
    },
}


@pytest.fixture(autouse=True)
async def _flush_delayed_store_writes(hass: HomeAssistant):
    """Fire the config-entry store's delayed save before teardown (see test_entity_remap.py)."""
    yield
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()


def _write_alarmo_store(hass: HomeAssistant, payload: object) -> None:
    os.makedirs(hass.config.path(STORAGE_DIR), exist_ok=True)
    with open(hass.config.path(STORAGE_DIR, "alarmo.storage"), "w", encoding="utf-8") as file:
        if isinstance(payload, str):
            file.write(payload)
        else:
            json.dump(payload, file)


def _registry_entity(
    hass: HomeAssistant, domain: str, object_id: str, *, disabled: bool = False
) -> str:
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        domain,
        "test",
        f"uid_{object_id}",
        suggested_object_id=object_id,
        disabled_by=er.RegistryEntryDisabler.USER if disabled else None,
    )
    return entry.entity_id


# Pure walker ------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["password", "api_key", "apiKey", "access_token", "client_secret", "pin", "code",
     "user_code", "private_key", "refresh_token", "session"],
)
def test_credential_keys_are_never_read(key: str) -> None:
    assert is_credential_key(key) is True


@pytest.mark.parametrize(
    "key",
    ["lock_entity_id", "sensorname", "alarm_level_or_user_code_entity_id",
     "alarm_type_or_access_control_entity_id", "outdoor_temp_entities", "keypad_entity",
     "source", "entity_id"],
)
def test_entity_keys_are_read(key: str) -> None:
    assert is_credential_key(key) is False


def test_format_location() -> None:
    assert format_location(("options", "sensors", 2, "entity")) == "options.sensors[2].entity"
    assert format_location(["data", "lock_entity_id"]) == "data.lock_entity_id"


def test_walker_reads_entity_shaped_values_outside_credential_keys() -> None:
    entry = SimpleNamespace(
        data={
            **KEYMASTER_DATA,
            "host": "192.168.1.5",
            "nested": {"items": [{"entity": "sensor.nested_one"}], "token": SECRET_SHAPED},
            "by_entity": {"sensor.keyed": {"label": "x"}},
            "template": "{{ states('sensor.in_template') }}",
        },
        options={"outdoor_temp_entities": ["sensor.outdoor_a", "sensor.outdoor_b"]},
    )
    found = {(ref.entity_id, ref.location) for ref in entry_entity_references(entry)}
    assert found == {
        ("lock.front_entry", "data.lock_entity_id"),
        ("binary_sensor.front_door_contact", "data.sensorname"),
        ("sensor.front_entry_alarm_level", "data.alarm_level_or_user_code_entity_id"),
        ("sensor.nested_one", "data.nested.items[0].entity"),
        ("sensor.keyed", "data.by_entity.sensor.keyed (dictionary key)"),
        ("sensor.outdoor_a", "options.outdoor_temp_entities[0]"),
        ("sensor.outdoor_b", "options.outdoor_temp_entities[1]"),
    }
    assert all(ref.entity_id != SECRET_SHAPED for ref in entry_entity_references(entry))


# Find references --------------------------------------------------------------


async def test_find_reports_config_entry_data_reference_detect_only(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain="keymaster", title="Front door", data=KEYMASTER_DATA)
    entry.add_to_hass(hass)

    report = await remap.async_find_references(hass, "lock.front_entry")
    assert report["helper"] == []
    assert report["other"] == []
    [item] = report["integration"]
    assert item["id"] == entry.entry_id
    assert item["domain"] == "keymaster"
    assert item["editable"] is False
    assert item["rewritable"] is True
    assert item["locations"] == [
        {"path": ["data", "lock_entity_id"], "label": "data.lock_entity_id", "rewritable": True}
    ]
    assert report["editable_count"] == 0
    assert report["rewritable_count"] == 1

    # The bulk apply never touches another integration's configuration.
    result = await remap.async_apply_remap(
        hass, "lock.front_entry", "lock.front_door", backup_acknowledged=True
    )
    assert result["fixed"] == {"automation": 0, "script": 0, "scene": 0, "dashboard": 0, "helper": 0}
    assert result["backups"] == []
    assert entry.data["lock_entity_id"] == "lock.front_entry"


async def test_find_reports_config_entry_options_list_reference(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain="ventilation_assistant",
        title="Ventilation",
        options={"outdoor_temp_entities": ["sensor.old_outdoor", "sensor.other"]},
    )
    entry.add_to_hass(hass)

    report = await remap.async_find_references(hass, "sensor.old_outdoor")
    [item] = report["integration"]
    assert [loc["label"] for loc in item["locations"]] == ["options.outdoor_temp_entities[0]"]


async def test_credential_shaped_value_never_surfaces(hass: HomeAssistant) -> None:
    MockConfigEntry(domain="keymaster", title="Front door", data=KEYMASTER_DATA).add_to_hass(hass)

    report = await remap.async_find_references(hass, SECRET_SHAPED)
    assert report["total_count"] == 0

    scan = await remap.async_scan_entity_references(hass)
    assert SECRET_SHAPED not in json.dumps(scan)


async def test_modeled_helper_field_is_not_reported_twice(hass: HomeAssistant) -> None:
    MockConfigEntry(
        domain="derivative", title="Derivative", options={"source": "sensor.old_name"}
    ).add_to_hass(hass)

    report = await remap.async_find_references(hass, "sensor.old_name")
    assert len(report["helper"]) == 1
    assert report["integration"] == []


# Broken-reference scan --------------------------------------------------------


async def test_scan_reports_missing_and_disabled_config_entry_references(hass: HomeAssistant) -> None:
    disabled_sensor = _registry_entity(hass, "binary_sensor", "front_door_contact", disabled=True)
    assert disabled_sensor == "binary_sensor.front_door_contact"
    hass.states.async_set("sensor.front_entry_alarm_level", "0")
    entry = MockConfigEntry(domain="keymaster", title="Front door", data=KEYMASTER_DATA)
    entry.add_to_hass(hass)

    scan = await remap.async_scan_entity_references(hass)
    by_id = {item["entity_id"]: item for item in scan["broken"]}

    assert by_id["lock.front_entry"]["status"] == "missing"
    assert by_id["lock.front_entry"]["disabled_by"] is None
    assert by_id["lock.front_entry"]["referenced_by"] == [
        {
            "kind": "integration",
            "name": "Front door (keymaster)",
            "entry_id": entry.entry_id,
            "domain": "keymaster",
            "location": "data.lock_entity_id",
        }
    ]
    assert by_id["binary_sensor.front_door_contact"]["status"] == "disabled"
    assert by_id["binary_sensor.front_door_contact"]["disabled_by"] == "user"
    assert "sensor.front_entry_alarm_level" not in by_id
    assert await remap.async_scan_broken_references(hass) == scan["broken"]


async def test_scan_skips_services_unknown_domains_and_idle_entries(hass: HomeAssistant) -> None:
    hass.services.async_register("notify", "mobile_app_phone", lambda call: None)
    MockConfigEntry(
        domain="some_hub",
        title="Hub",
        data={"notify_target": "notify.mobile_app_phone", "hostname": "printer.local"},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain="keymaster",
        title="Disabled",
        data={"lock_entity_id": "lock.only_in_disabled_entry"},
        disabled_by=ConfigEntryDisabler.USER,
    ).add_to_hass(hass)
    MockConfigEntry(
        domain="keymaster",
        title="Ignored",
        source=SOURCE_IGNORE,
        data={"lock_entity_id": "lock.only_in_ignored_entry"},
    ).add_to_hass(hass)

    broken = await remap.async_scan_broken_references(hass)
    assert broken == []

    # A rename still has to find them, so find-references reads disabled entries too.
    report = await remap.async_find_references(hass, "lock.only_in_disabled_entry")
    assert report["integration"][0]["entry_disabled"] is True


async def test_scan_reports_disabled_entity_used_by_automation(hass: HomeAssistant) -> None:
    disabled = _registry_entity(hass, "sensor", "disabled_source", disabled=True)
    config = [
        {
            "id": "auto_disabled",
            "alias": "Uses a disabled sensor",
            "trigger": [{"platform": "state", "entity_id": disabled}],
            "action": [{"service": "persistent_notification.create", "data": {"message": "hi"}}],
        }
    ]
    assert await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done()

    [item] = await remap.async_scan_broken_references(hass)
    assert item["entity_id"] == disabled
    assert item["status"] == "disabled"
    assert item["referenced_by"][0]["kind"] == "automation"


def _powercalc_world(hass: HomeAssistant) -> tuple[MockConfigEntry, MockConfigEntry]:
    """A Powercalc virtual-power entry that stores its own output sensors, both
    disabled by the user, and a Powercalc group that uses one of them."""
    hass.states.async_set("light.kitchen", "on")
    kitchen = MockConfigEntry(
        domain="powercalc",
        title="Kitchen",
        data={
            "entity_id": "light.kitchen",
            "name": "Kitchen",
            "_power_entity": "sensor.kitchen_power",
            "_energy_entity": "sensor.kitchen_energy",
        },
    )
    kitchen.add_to_hass(hass)
    registry = er.async_get(hass)
    for object_id in ("kitchen_power", "kitchen_energy"):
        registry.async_get_or_create(
            "sensor",
            "powercalc",
            f"uid_{object_id}",
            suggested_object_id=object_id,
            config_entry=kitchen,
            disabled_by=er.RegistryEntryDisabler.USER,
        )
    group = MockConfigEntry(
        domain="powercalc",
        title="Downstairs",
        data={"name": "Downstairs", "group_power_entities": ["sensor.kitchen_power"]},
    )
    group.add_to_hass(hass)
    return kitchen, group


async def test_scan_skips_entry_own_disabled_outputs(hass: HomeAssistant) -> None:
    kitchen, group = _powercalc_world(hass)

    # The entry's own disabled outputs are not a broken dependency; the group's
    # use of one, owned by another entry, still is.
    [item] = await remap.async_scan_broken_references(hass)
    assert item["entity_id"] == "sensor.kitchen_power"
    assert item["status"] == "disabled"
    assert item["referenced_by"] == [
        {
            "kind": "integration",
            "name": "Downstairs (powercalc)",
            "entry_id": group.entry_id,
            "domain": "powercalc",
            "location": "data.group_power_entities[0]",
        }
    ]

    # Find-references and the rewrite still cover the entry's own outputs.
    report = await remap.async_find_references(hass, "sensor.kitchen_energy")
    [own] = report["integration"]
    assert own["id"] == kitchen.entry_id
    assert own["locations"] == [
        {"path": ["data", "_energy_entity"], "label": "data._energy_entity", "rewritable": True}
    ]
    hass.states.async_set("sensor.kitchen_energy_kwh", "0")
    with patch.object(hass.config_entries, "async_schedule_reload"):
        await remap.async_rewrite_entry_reference(
            hass,
            kitchen.entry_id,
            ["data", "_energy_entity"],
            "sensor.kitchen_energy",
            "sensor.kitchen_energy_kwh",
            backup_acknowledged=True,
        )
    assert kitchen.data["_energy_entity"] == "sensor.kitchen_energy_kwh"


# Alarmo storage ---------------------------------------------------------------


def _alarmo_world(hass: HomeAssistant) -> None:
    """Alarmo configured; front door missing, hall motion disabled, garage door live."""
    MockConfigEntry(domain="alarmo", title="Alarmo").add_to_hass(hass)
    _write_alarmo_store(hass, ALARMO_STORE)
    _registry_entity(hass, "binary_sensor", "hall_motion", disabled=True)
    hass.states.async_set("binary_sensor.garage_door", "off")


async def test_alarmo_sensors_missing_and_disabled_are_reported(hass: HomeAssistant) -> None:
    _alarmo_world(hass)

    scan = await remap.async_scan_entity_references(hass)
    by_id = {item["entity_id"]: item for item in scan["broken"]}

    front = by_id["binary_sensor.front_door_contact"]
    assert front["status"] == "missing"
    assert {ref["location"] for ref in front["referenced_by"]} == {
        "sensors (area House)",
        "sensor group Doors",
    }
    assert all(ref["kind"] == "storage" and ref["domain"] == "alarmo" for ref in front["referenced_by"])
    assert by_id["binary_sensor.hall_motion"]["status"] == "disabled"
    assert by_id["switch.siren_gone"]["referenced_by"][0]["location"] == "automation Siren action"
    retired = by_id["binary_sensor.retired_window"]["referenced_by"][0]
    assert retired["active"] is False
    assert "binary_sensor.garage_door" not in by_id

    [source] = scan["storage_sources"]
    assert source["readable"] is True
    assert source["version_verified"] is True
    assert source["security_relevant"] is True
    assert source["groups"] == [
        {"name": "Garage", "active": 1, "usable": 1},
        {"name": "House", "active": 2, "usable": 0},
    ]
    assert scan["sources_not_read"] == []
    # Alarmo's users and their codes are never read.
    assert SECRET_SHAPED not in json.dumps(scan)


async def test_alarmo_storage_ignored_without_its_config_entry(hass: HomeAssistant) -> None:
    _write_alarmo_store(hass, ALARMO_STORE)

    scan = await remap.async_scan_entity_references(hass)
    assert scan["broken"] == []
    assert scan["storage_sources"] == []
    assert scan["sources_not_read"] == []


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ("{not json", "storage file unreadable (JSONDecodeError)"),
        ({"key": "something.else", "data": {}}, "storage file has an unexpected key"),
        ({"key": "alarmo.storage", "data": []}, "storage file has no data section"),
        (None, "storage file not found"),
    ],
)
async def test_unreadable_alarmo_storage_is_reported_not_silent(
    hass: HomeAssistant, payload: object, error: str
) -> None:
    MockConfigEntry(domain="alarmo", title="Alarmo").add_to_hass(hass)
    if payload is not None:
        _write_alarmo_store(hass, payload)

    scan = await remap.async_scan_entity_references(hass)
    assert scan["sources_not_read"] == [{"domain": "alarmo", "name": "Alarmo", "error": error}]

    report = await remap.async_find_references(hass, "binary_sensor.front_door_contact")
    assert report["sources_not_read"] == scan["sources_not_read"]


async def test_find_reports_alarmo_reference_detect_only(hass: HomeAssistant) -> None:
    _alarmo_world(hass)

    report = await remap.async_find_references(hass, "binary_sensor.front_door_contact")
    [item] = report["storage"]
    assert item["id"] == "alarmo"
    assert item["editable"] is False
    assert item["rewritable"] is False
    assert "Alarmo's own panel" in item["reason"]
    assert [loc["label"] for loc in item["locations"]] == ["sensors (area House)", "sensor group Doors"]


async def test_unverified_alarmo_storage_version_is_labeled(hass: HomeAssistant) -> None:
    MockConfigEntry(domain="alarmo", title="Alarmo").add_to_hass(hass)
    _write_alarmo_store(hass, {**ALARMO_STORE, "version": 7})

    scan = await remap.async_scan_entity_references(hass)
    [source] = scan["storage_sources"]
    assert source["version_verified"] is False
    assert source["storage_version"] == 7


# Health findings ----------------------------------------------------------------


@pytest.fixture
async def health(hass: HomeAssistant) -> IntegrationHealth:
    store = HaSocData(hass)
    await store.async_load()
    return IntegrationHealth(hass, store)


async def test_health_alarm_area_that_cannot_trigger_is_high(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    _alarmo_world(hass)
    MockConfigEntry(domain="keymaster", title="Front door", data=KEYMASTER_DATA).add_to_hass(hass)

    findings = {f["check"]: f for f in await health._check_broken_entity_references()}
    assert set(findings) == {"integration_entity_references", "storage_entity_references"}

    storage = findings["storage_entity_references"]
    assert storage["id"] == "misconfig:storage_entity_references:alarmo"
    assert storage["severity"] == "high"
    assert "No enabled sensor still resolves in: House" in storage["summary"]
    assert "Garage" not in storage["summary"]
    assert storage["detail"]["groups"][1] == {"name": "House", "active": 2, "usable": 0}

    integration = findings["integration_entity_references"]
    assert integration["severity"] == "medium"
    assert {b["entity_id"] for b in integration["detail"]["broken"]} == {
        "lock.front_entry",
        "binary_sensor.front_door_contact",
        "sensor.front_entry_alarm_level",
    }
    # Each check keeps only its own kinds.
    for item in integration["detail"]["broken"]:
        assert {ref["kind"] for ref in item["referenced_by"]} == {"integration"}

    # Once the entities resolve again, both findings resolve on the next pass.
    hass.states.async_set("binary_sensor.front_door_contact", "off")
    hass.states.async_set("lock.front_entry", "locked")
    hass.states.async_set("sensor.front_entry_alarm_level", "0")
    hass.states.async_set("switch.siren_gone", "off")
    hass.states.async_set("binary_sensor.retired_window", "off")
    er.async_get(hass).async_update_entity("binary_sensor.hall_motion", disabled_by=None)
    hass.states.async_set("binary_sensor.hall_motion", "off")

    assert await health._check_broken_entity_references() == []
    stored = health._store.data["misconfig_findings"]
    assert stored["misconfig:storage_entity_references:alarmo"]["status"] == "resolved"
    assert stored["misconfig:integration_entity_references"]["status"] == "resolved"


async def test_health_counts_only_references_owned_by_another_entry(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    _powercalc_world(hass)

    [finding] = await health._check_broken_entity_references()
    assert finding["check"] == "integration_entity_references"
    assert finding["summary"].startswith("1 entity_id(s) (0 missing, 1 disabled)")
    assert [b["entity_id"] for b in finding["detail"]["broken"]] == ["sensor.kitchen_power"]


async def test_health_dead_alarmo_reference_only_in_disabled_items_is_medium(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    MockConfigEntry(domain="alarmo", title="Alarmo").add_to_hass(hass)
    store = json.loads(json.dumps(ALARMO_STORE))
    store["data"]["sensors"] = [
        {"entity_id": "binary_sensor.retired_window", "area": "a2", "enabled": False}
    ]
    store["data"]["automations"] = []
    store["data"]["sensor_groups"] = []
    _write_alarmo_store(hass, store)

    [finding] = await health._check_broken_entity_references()
    assert finding["severity"] == "medium"
    assert "No enabled sensor" not in finding["summary"]


async def test_health_unreadable_alarmo_is_info_could_not_evaluate(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    MockConfigEntry(domain="alarmo", title="Alarmo").add_to_hass(hass)
    _write_alarmo_store(hass, "{not json")

    [finding] = await health._check_broken_entity_references()
    assert finding["id"] == "misconfig:storage_entity_references:alarmo:could_not_evaluate"
    assert finding["severity"] == "info"
    assert finding["detail"]["could_not_evaluate"] is True


# Disable pre-check --------------------------------------------------------------


async def test_disable_precheck_warns_for_each_referenced_entity(hass: HomeAssistant) -> None:
    from homeassistant.components.lovelace import LOVELACE_DATA

    _alarmo_world(hass)
    MockConfigEntry(domain="keymaster", title="Front door", data=KEYMASTER_DATA).add_to_hass(hass)
    config = [
        {
            "id": "auto_pre",
            "alias": "Porch light",
            "trigger": [{"platform": "state", "entity_id": "sensor.porch_lux"}],
            "action": [{"service": "persistent_notification.create", "data": {"message": "hi"}}],
        }
    ]
    assert await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done()

    class _Dashboard:
        mode = "storage"

        async def async_load(self, force: bool) -> dict:
            return {"views": [{"cards": [{"type": "entities", "entities": ["sensor.on_a_card"]}]}]}

    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={None: _Dashboard()})
    unused = _registry_entity(hass, "sensor", "nobody_uses_this")

    result = await remap.async_disable_precheck(
        hass,
        [
            "binary_sensor.front_door_contact",
            "lock.front_entry",
            "sensor.porch_lux",
            "sensor.on_a_card",
            unused,
            "lock.front_entry",
        ],
    )
    by_id = {item["entity_id"]: item for item in result["entities"]}
    assert len(result["entities"]) == 5  # the duplicate is checked once
    assert result["referenced_count"] == 4

    front = by_id["binary_sensor.front_door_contact"]
    assert front["referenced"] is True
    assert {ref["kind"] for ref in front["references"]} == {"integration", "storage"}
    assert "Alarmo" in front["warning"]
    assert "cannot trigger it" in front["warning"]

    lock = by_id["lock.front_entry"]
    assert lock["references"] == [
        {
            "kind": "integration",
            "name": "Front door (keymaster)",
            "template_only": False,
            "locations": ["data.lock_entity_id"],
        }
    ]
    assert lock["registry_status"] == "not_in_registry"
    assert "cannot trigger it" not in lock["warning"]

    assert by_id["sensor.porch_lux"]["references"][0]["kind"] == "automation"
    assert by_id["sensor.on_a_card"]["references"][0]["kind"] == "dashboard"

    free = by_id[unused]
    assert free["referenced"] is False
    assert free["warning"] is None
    assert free["registry_status"] == "enabled"


# Per-location rewrite -----------------------------------------------------------


def _lock_world(hass: HomeAssistant) -> MockConfigEntry:
    hass.states.async_set("lock.front_door", "locked")
    entry = MockConfigEntry(
        domain="keymaster",
        title="Front door",
        data={**KEYMASTER_DATA, "spare_lock": "lock.front_entry"},
    )
    entry.add_to_hass(hass)
    return entry


async def test_rewrite_entry_reference_changes_one_location_with_backup(hass: HomeAssistant) -> None:
    entry = _lock_world(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await remap.async_rewrite_entry_reference(
            hass,
            entry.entry_id,
            ["data", "lock_entity_id"],
            "lock.front_entry",
            "lock.front_door",
            backup_acknowledged=True,
        )
    reload.assert_called_once_with(entry.entry_id)
    assert result["location"] == "data.lock_entity_id"
    assert result["reload_scheduled"] is True

    # Only the chosen location moved; the second reference waits for its own decision.
    assert entry.data["lock_entity_id"] == "lock.front_door"
    assert entry.data["spare_lock"] == "lock.front_entry"
    assert entry.data["password"] == SECRET_SHAPED

    backup = result["backup"]
    assert os.path.dirname(backup) == hass.config.path(remap.REMAP_BACKUP_DIR)
    assert stat.S_IMODE(os.stat(backup).st_mode) == 0o600
    with open(backup, encoding="utf-8") as file:
        record = json.load(file)
    # The backup records the one changed value, never the entry's other data.
    assert record == {
        "entry_id": entry.entry_id,
        "domain": "keymaster",
        "title": "Front door",
        "path": ["data", "lock_entity_id"],
        "location": "data.lock_entity_id",
        "previous_value": "lock.front_entry",
        "new_value": "lock.front_door",
    }


async def test_rewrite_entry_reference_in_options_list(hass: HomeAssistant) -> None:
    hass.states.async_set("sensor.new_outdoor", "1")
    entry = MockConfigEntry(
        domain="ventilation_assistant",
        title="Ventilation",
        options={"outdoor_temp_entities": ["sensor.other", "sensor.old_outdoor"]},
    )
    entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload"):
        await remap.async_rewrite_entry_reference(
            hass,
            entry.entry_id,
            ["options", "outdoor_temp_entities", 1],
            "sensor.old_outdoor",
            "sensor.new_outdoor",
            backup_acknowledged=True,
        )
    assert entry.options["outdoor_temp_entities"] == ["sensor.other", "sensor.new_outdoor"]


@pytest.mark.parametrize(
    ("path", "old_id", "new_id", "code"),
    [
        (["data", "lock_entity_id"], "lock.front_entry", "lock.front_entry", "same_entity"),
        (["data", "lock_entity_id"], "lock.front_entry", "sensor.front_door", "domain_mismatch"),
        (["data", "lock_entity_id"], "lock.front_entry", "lock.not_there", "replacement_missing"),
        (["data", "lock_entity_id"], "lock.front_entry", "lock.disabled_lock", "replacement_disabled"),
        # Stale preview: the value at that location is not the old id.
        (["data", "sensorname"], "lock.front_entry", "lock.front_door", "location_not_found"),
        # Credential-shaped keys are never a writable location, whatever they hold.
        (["data", "password"], SECRET_SHAPED, "lock.front_door", "location_not_found"),
        # A path the walker never reported.
        (["data", "lockname"], "lock.front_entry", "lock.front_door", "location_not_found"),
    ],
)
async def test_rewrite_entry_reference_refusals(
    hass: HomeAssistant, path: list, old_id: str, new_id: str, code: str
) -> None:
    entry = _lock_world(hass)
    _registry_entity(hass, "lock", "disabled_lock", disabled=True)
    before = dict(entry.data)

    with pytest.raises(remap.EntryRewriteError) as err:
        await remap.async_rewrite_entry_reference(
            hass, entry.entry_id, path, old_id, new_id, backup_acknowledged=True
        )
    assert err.value.code == code
    assert dict(entry.data) == before
    assert not os.path.isdir(hass.config.path(remap.REMAP_BACKUP_DIR))


async def test_rewrite_entry_reference_needs_backup_ack_and_a_live_entry(hass: HomeAssistant) -> None:
    entry = _lock_world(hass)

    with pytest.raises(remap.EntryRewriteError) as err:
        await remap.async_rewrite_entry_reference(
            hass, entry.entry_id, ["data", "lock_entity_id"], "lock.front_entry",
            "lock.front_door", backup_acknowledged=False,
        )
    assert err.value.code == "backup_not_acknowledged"

    with pytest.raises(remap.EntryRewriteError) as err:
        await remap.async_rewrite_entry_reference(
            hass, "no_such_entry", ["data", "lock_entity_id"], "lock.front_entry",
            "lock.front_door", backup_acknowledged=True,
        )
    assert err.value.code == "entry_not_found"


async def test_rewrite_refuses_modeled_helper_field_and_key_position(hass: HomeAssistant) -> None:
    hass.states.async_set("sensor.new_name", "1")
    helper = MockConfigEntry(domain="derivative", title="D", options={"source": "sensor.old_name"})
    helper.add_to_hass(hass)
    keyed = MockConfigEntry(
        domain="some_hub", title="Keyed", options={"labels": {"sensor.old_name": "Old"}}
    )
    keyed.add_to_hass(hass)

    # The bulk apply owns modeled helper fields; this path refuses them.
    with pytest.raises(remap.EntryRewriteError) as err:
        await remap.async_rewrite_entry_reference(
            hass, helper.entry_id, ["options", "source"], "sensor.old_name",
            "sensor.new_name", backup_acknowledged=True,
        )
    assert err.value.code == "location_not_found"

    # A dictionary-key position is reported but never rewritten.
    report = await remap.async_find_references(hass, "sensor.old_name")
    [item] = report["integration"]
    assert item["rewritable"] is False
    assert item["locations"][0]["rewritable"] is False
    with pytest.raises(remap.EntryRewriteError) as err:
        await remap.async_rewrite_entry_reference(
            hass, keyed.entry_id, ["options", "labels", "sensor.old_name"], "sensor.old_name",
            "sensor.new_name", backup_acknowledged=True,
        )
    assert err.value.code == "location_not_found"


# WebSocket gates ----------------------------------------------------------------


@pytest.fixture
async def soc_entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return config_entry


def _ws_connection(*, is_owner: bool) -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(
        is_admin=True, is_owner=is_owner, id="owner1" if is_owner else "admin2"
    )
    return connection


async def test_ws_rewrite_is_owner_only_and_audited(
    hass: HomeAssistant, soc_entry: MockConfigEntry
) -> None:
    runtime = soc_entry.runtime_data
    runtime.store.async_update_settings(access_level=ACCESS_LEVEL_OWNER_AND_ADMINS)
    entry = _lock_world(hass)
    msg = {
        "id": 1,
        "type": "ha_soc/entity_remap/rewrite_entry_reference",
        "entry_id": entry.entry_id,
        "path": ["data", "lock_entity_id"],
        "old_entity_id": "lock.front_entry",
        "new_entity_id": "lock.front_door",
        "backup_acknowledged": True,
    }

    # Owner-only even when HA SOC is open to admins.
    with pytest.raises(Unauthorized):
        ws_entity_remap_rewrite_entry_reference(hass, _ws_connection(is_owner=False), msg)

    connection = _ws_connection(is_owner=True)
    with (
        patch.object(hass.config_entries, "async_schedule_reload"),
        patch.object(runtime.audit, "async_log") as audit_log,
    ):
        ws_entity_remap_rewrite_entry_reference(hass, connection, msg)
        await hass.async_block_till_done(wait_background_tasks=True)
    connection.send_result.assert_called_once()
    assert entry.data["lock_entity_id"] == "lock.front_door"
    category = audit_log.call_args.args[0]
    detail = audit_log.call_args.kwargs["detail"]
    assert category == "soc_config_change"
    assert detail["action"] == "entity_remap_entry_reference_rewritten"
    assert detail["location"] == "data.lock_entity_id"
    assert SECRET_SHAPED not in json.dumps(detail)

    # A refusal comes back as a WebSocket error with its code, not an exception.
    refused = _ws_connection(is_owner=True)
    ws_entity_remap_rewrite_entry_reference(hass, refused, msg)
    await hass.async_block_till_done(wait_background_tasks=True)
    refused.send_error.assert_called_once()
    assert refused.send_error.call_args.args[1] == "location_not_found"


async def test_ws_precheck_is_open_to_admins_when_soc_is(
    hass: HomeAssistant, soc_entry: MockConfigEntry
) -> None:
    soc_entry.runtime_data.store.async_update_settings(access_level=ACCESS_LEVEL_OWNER_AND_ADMINS)
    _lock_world(hass)
    connection = _ws_connection(is_owner=False)

    ws_entity_remap_disable_precheck(
        hass,
        connection,
        {"id": 1, "type": "ha_soc/entity_remap/disable_precheck", "entity_ids": ["lock.front_entry"]},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    result = connection.send_result.call_args.args[1]
    assert result["entities"][0]["referenced"] is True
