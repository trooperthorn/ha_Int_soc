"""The action queue groups open work so each line is one decision."""
from __future__ import annotations

from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.ha_soc.action_queue import build_action_queue
from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.websocket_api import ws_actions_list

ISOLATED_CONFIG_DIR = True

EMPTY = {
    "detections": [],
    "vuln_findings": [],
    "scanner_findings": [],
    "misconfig_findings": [],
    "integration_health": [],
    "outages": [],
    "unacknowledged_devices": 0,
    "access_pending": None,
}


def _detection(index: int, rule: str, severity: str, status: str = "open") -> dict:
    return {
        "id": f"{rule}-{index}",
        "rule_id": rule,
        "severity": severity,
        "status": status,
        "title": f"{rule} {index}",
        "last_seen": f"2026-12-{index + 1:02d}T00:00:00+00:00",
    }


def test_nothing_open_is_an_empty_queue() -> None:
    assert build_action_queue(**EMPTY) == []


def test_detections_group_by_rule_and_carry_every_open_id() -> None:
    detections = [_detection(i, "brute_force_ip", "high") for i in range(23)]
    detections.append(_detection(1, "brute_force_ip", "high", status="ack"))
    detections.append(_detection(0, "made_up_rule", "medium"))

    items = build_action_queue(**{**EMPTY, "detections": detections})

    assert [item["id"] for item in items] == ["detection:brute_force_ip", "detection:made_up_rule"]
    group = items[0]
    assert group["count"] == 23
    assert len(group["detection_ids"]) == 23
    assert group["title"] == "brute_force_ip 22"
    assert "firewall" in group["action"]
    # A rule without written guidance still says what to do.
    assert items[1]["why"] and items[1]["action"]


def test_most_severe_first_then_largest() -> None:
    items = build_action_queue(
        **{
            **EMPTY,
            "detections": [_detection(0, "new_ip_login", "medium")],
            "scanner_findings": [
                {"status": "new", "severity": "medium"},
                {"status": "confirmed", "severity": "medium"},
                {"status": "resolved", "severity": "critical"},
                {"status": "new", "severity": "high", "summary": "eval of a template"},
            ],
            "integration_health": [
                {"entry_id": "a", "domain": "mass", "title": "Music", "state": "setup_error"},
                {"entry_id": "b", "domain": "roku", "title": "Roku", "state": "setup_retry"},
                {"entry_id": "c", "domain": "x", "title": "X", "state": "setup_error", "disabled_by": "user"},
                {"entry_id": "d", "domain": "y", "title": "Y", "state": "loaded"},
            ],
            "outages": [
                {"key": "k", "kind": "leftover", "title": "Browser Mod", "entity_count": 13},
                {"key": "m", "kind": "leftover", "title": "iBeacon", "entity_count": 6},
                {"key": "n", "kind": "network", "title": "Music", "entity_count": 34},
            ],
            "unacknowledged_devices": 34,
            "access_pending": "Kiosk changes are waiting to be applied",
        }
    )

    assert [(item["id"], item["severity"], item["count"]) for item in items] == [
        ("integration:a", "high", 1),
        ("scanner:high", "high", 1),
        ("outage:network:n", "medium", 34),
        ("scanner:medium", "medium", 2),
        ("access:pending", "medium", 1),
        ("detection:new_ip_login", "medium", 1),
        ("integration:b", "medium", 1),
        ("inventory:unacknowledged", "low", 34),
        ("outage:leftover", "low", 19),
    ]
    by_id = {item["id"]: item for item in items}
    assert by_id["scanner:high"]["title"] == "eval of a template"
    assert by_id["scanner:medium"]["title"] == "2 medium integration code findings"
    assert by_id["integration:a"]["ha_path"] == "/config/integrations/integration/mass"
    assert by_id["outage:leftover"]["title"] == "Browser Mod, iBeacon: 19 unavailable entities"
    assert by_id["outage:leftover"]["tab"] == "entity_reliability"


async def test_command_reads_the_store(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entry.runtime_data.store.data["detections"] = {
        "a": _detection(0, "new_ip_login", "medium"),
        "b": _detection(1, "new_ip_login", "medium"),
    }
    connection = MagicMock()
    connection.user.id = "owner1"
    connection.user.is_owner = True
    connection.user.is_admin = True
    connection.user.is_active = True

    ws_actions_list(hass, connection, {"id": 1, "type": "ha_soc/actions/list"})
    await hass.async_block_till_done(wait_background_tasks=True)

    items = connection.send_result.call_args[0][1]["items"]
    # A fresh install also has findings of its own; only the detections are set here.
    assert [
        (item["id"], item["count"]) for item in items if item["source"] == "detections"
    ] == [("detection:new_ip_login", 2)]
