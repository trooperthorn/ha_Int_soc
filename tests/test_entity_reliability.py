"""Entity reliability: the dashboard card's counts and the drill-down list behind them.

The card counted every ``unknown`` state, so buttons, events and notify
entities, whose resting state is ``unknown``, inflated it, and nothing in the
panel listed the entities it counted. Every fixture value is invented.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.websocket_api import (
    ws_dashboard_summary,
    ws_entity_reliability_list,
)

ISOLATED_CONFIG_DIR = True


def _ws_connection(*, is_owner: bool) -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(
        is_admin=True, is_owner=is_owner, id="owner1" if is_owner else "admin2"
    )
    return connection


def _registry_entity(
    hass: HomeAssistant,
    domain: str,
    object_id: str,
    config_entry: MockConfigEntry,
    *,
    device_id: str | None = None,
) -> str:
    return (
        er.async_get(hass)
        .async_get_or_create(
            domain,
            config_entry.domain,
            f"uid_{object_id}",
            suggested_object_id=object_id,
            config_entry=config_entry,
            device_id=device_id,
        )
        .entity_id
    )


async def _summary_counts(hass: HomeAssistant) -> dict:
    connection = _ws_connection(is_owner=True)
    ws_dashboard_summary(hass, connection, {"id": 1, "type": "ha_soc/dashboard/summary"})
    await hass.async_block_till_done(wait_background_tasks=True)
    return connection.send_result.call_args.args[1]["entity_state_counts"]


async def test_summary_unknown_count_leaves_out_normal_unknown_domains(
    hass: HomeAssistant,
) -> None:
    soc = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    soc.add_to_hass(hass)
    assert await hass.config_entries.async_setup(soc.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    before = await _summary_counts(hass)

    hass.states.async_set("sensor.porch_temperature", STATE_UNKNOWN)
    for entity_id in (
        "button.restart_router",
        "input_button.doorbell_test",
        "scene.movie_night",
        "event.front_doorbell",
        "notify.phone",
        "conversation.home_assistant",
        "stt.cloud",
        "tts.cloud",
        "wake_word.openwakeword",
        "ai_task.assistant",
        "image.porch_snapshot",
        "assist_satellite.kitchen",
    ):
        hass.states.async_set(entity_id, STATE_UNKNOWN)
    hass.states.async_set("light.garage", STATE_UNAVAILABLE)
    hass.states.async_set("switch.fan", "on")
    after = await _summary_counts(hass)

    assert after["unknown"] - before["unknown"] == 1
    assert after["normal_unknown"] - before["normal_unknown"] == 12
    assert after["unavailable"] - before["unavailable"] == 1
    assert after["total"] - before["total"] == 15


async def test_list_refuses_a_non_owner_admin(hass: HomeAssistant) -> None:
    connection = _ws_connection(is_owner=False)
    with pytest.raises(Unauthorized):
        ws_entity_reliability_list(
            hass, connection, {"id": 1, "type": "ha_soc/entity_reliability/list"}
        )
    connection.send_result.assert_not_called()


async def test_list_classifies_each_counted_entity(hass: HomeAssistant) -> None:
    loaded = MockConfigEntry(domain="porchcam", title="Porch camera", state=ConfigEntryState.LOADED)
    loaded.add_to_hass(hass)
    failed = MockConfigEntry(
        domain="poolpump", title="Pool pump", state=ConfigEntryState.SETUP_RETRY
    )
    failed.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=loaded.entry_id,
        identifiers={("porchcam", "cam-1")},
        name="Porch camera",
    )

    orphan = _registry_entity(hass, "sensor", "porch_old_motion", loaded, device_id=device.id)
    hass.states.async_set(
        orphan, STATE_UNAVAILABLE, {"restored": True, "friendly_name": "Old motion"}
    )
    offline = _registry_entity(hass, "binary_sensor", "porch_motion", loaded, device_id=device.id)
    hass.states.async_set(offline, STATE_UNAVAILABLE, {"friendly_name": "Porch motion"})
    # Restored too, but the entry that should provide it is not loaded: the entry is the cause.
    not_loaded = _registry_entity(hass, "switch", "pool_pump", failed)
    hass.states.async_set(not_loaded, STATE_UNAVAILABLE, {"restored": True})
    no_value = _registry_entity(hass, "sensor", "porch_lux", loaded, device_id=device.id)
    hass.states.async_set(no_value, STATE_UNKNOWN, {"friendly_name": "Porch lux"})
    normal = _registry_entity(hass, "button", "porch_reboot", loaded, device_id=device.id)
    hass.states.async_set(normal, STATE_UNKNOWN)
    hass.states.async_set("sensor.yaml_template", STATE_UNAVAILABLE)
    hass.states.async_set("switch.fine", "on")
    # A zone control that is unavailable while its zone is off; the receiver itself answers.
    receiver = dr.async_get(hass).async_get_or_create(
        config_entry_id=loaded.entry_id,
        identifiers={("porchcam", "receiver-1")},
        name="Receiver",
    )
    zone = _registry_entity(hass, "media_player", "receiver_main", loaded, device_id=receiver.id)
    hass.states.async_set(zone, "off")
    zone_volume = _registry_entity(hass, "number", "receiver_volume", loaded, device_id=receiver.id)
    hass.states.async_set(zone_volume, STATE_UNAVAILABLE)

    connection = _ws_connection(is_owner=True)
    ws_entity_reliability_list(
        hass, connection, {"id": 1, "type": "ha_soc/entity_reliability/list"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    result = connection.send_result.call_args.args[1]
    rows = {row["entity_id"]: row for row in result["entities"]}

    assert "switch.fine" not in rows
    assert zone not in rows
    assert {entity_id: row["cause"] for entity_id, row in rows.items()} == {
        orphan: "orphan",
        offline: "source_offline",
        not_loaded: "entry_not_loaded",
        no_value: "no_value",
        normal: "normal_unknown",
        "sensor.yaml_template": "source_offline",
        zone_volume: "device_reachable",
    }
    assert rows[offline] == {
        "entity_id": offline,
        "name": "Porch motion",
        "state": STATE_UNAVAILABLE,
        "platform": "porchcam",
        "config_entry_id": loaded.entry_id,
        "config_entry_title": "Porch camera",
        "config_entry_state": "loaded",
        "device_id": device.id,
        "device_name": "Porch camera",
        "cause": "source_offline",
    }
    assert rows[not_loaded]["config_entry_state"] == "setup_retry"
    assert rows[not_loaded]["device_name"] is None
    yaml_row = rows["sensor.yaml_template"]
    assert (yaml_row["platform"], yaml_row["config_entry_id"], yaml_row["config_entry_title"]) == (
        None,
        None,
        None,
    )
    assert result["counts"] == {
        "orphan": 1,
        "entry_not_loaded": 1,
        "device_reachable": 1,
        "source_offline": 2,
        "no_value": 1,
        "normal_unknown": 1,
    }
