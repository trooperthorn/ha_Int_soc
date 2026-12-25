"""Dashboard summary counts and vulnerability Repairs issues cover only open work."""
from __future__ import annotations

from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.repairs import async_sync_vuln_issues
from custom_components.ha_soc.websocket_api import ws_dashboard_summary

ISOLATED_CONFIG_DIR = True


async def test_summary_counts_only_open_findings_and_detections(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    data = entry.runtime_data.store.data
    data["vuln_findings"] = {
        status: {"id": status, "device_id": "d", "status": status, "cvss": 9.8}
        for status in ("new", "confirmed", "resolved", "dismissed")
    }
    # More than the 200 rows ha_soc/detections/list returns by default.
    data["detections"] = {
        f"{status}-{severity}-{index}": {"status": status, "severity": severity}
        for status, severity, count in (
            ("open", "critical", 1),
            ("open", "medium", 210),
            ("ack", "high", 3),
            ("resolved", "critical", 4),
        )
        for index in range(count)
    }

    connection = MagicMock()
    connection.user.is_owner = True
    connection.user.is_admin = True
    connection.user.is_active = True
    ws_dashboard_summary(hass, connection, {"id": 1, "type": "ha_soc/dashboard/summary"})
    await hass.async_block_till_done(wait_background_tasks=True)
    summary = connection.send_result.call_args.args[1]

    assert summary["critical_high_vuln_count"] == 2
    assert summary["open_detections_count"] == 211
    assert summary["detection_severity_counts"] == {
        "critical": 1, "high": 0, "medium": 210, "low": 0, "info": 0,
    }

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_repairs_issue_only_for_open_vulnerability_findings(hass: HomeAssistant) -> None:
    def _finding(device_id: str, status: str) -> dict:
        return {"device_id": device_id, "device_name": device_id, "severity": "critical", "cvss": 9.8, "status": status}

    await async_sync_vuln_issues(
        hass,
        [
            _finding("open", "new"),
            _finding("open", "resolved"),
            _finding("closed", "resolved"),
            _finding("quiet", "dismissed"),
        ],
    )

    issues = {
        issue.issue_id: issue.translation_placeholders["count"]
        for issue in ir.async_get(hass).issues.values()
        if issue.domain == DOMAIN
    }
    assert issues == {"device_vulnerability_open": "1"}
