"""Dashboard summary counts and vulnerability Repairs issues cover only open work."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
import homeassistant.util.dt as dt_util

from custom_components.ha_soc import VULN_SCAN_INTERVAL
from custom_components.ha_soc.const import (
    DOMAIN,
    STORAGE_KEY,
    STORAGE_VERSION_MAJOR,
    STORAGE_VERSION_MINOR,
)
from custom_components.ha_soc.repairs import async_sync_vuln_issues
from custom_components.ha_soc.websocket_api import (
    ws_dashboard_summary,
    ws_vulns_scan_now,
    ws_vulns_set_status,
)

ISOLATED_CONFIG_DIR = True


def _vuln_issue_ids(hass: HomeAssistant) -> set[str]:
    return {
        issue.issue_id
        for issue in ir.async_get(hass).issues.values()
        if issue.domain == DOMAIN and issue.issue_id.startswith("device_vulnerability_")
    }


def _owner_connection() -> MagicMock:
    connection = MagicMock()
    connection.user.id = "owner1"
    connection.user.is_owner = True
    connection.user.is_admin = True
    connection.user.is_active = True
    return connection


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


async def test_repairs_issue_stays_while_the_stored_finding_is_open(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A scan writes nothing for a device whose match string is cached or whose finding it
    reopened, so the periodic sync must read the stored findings."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = entry.runtime_data.store
    store.settings["nvd_lookups_enabled"] = True
    device_registry = dr.async_get(hass)
    cached = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "cached")},
        manufacturer="Acme", model="Widget",
    )
    # No manufacturer, so the NVD pass never writes a finding for it.
    returned = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "returned")}
    )
    store.data["vuln_findings"]["returned"] = {
        "id": "returned", "device_id": returned.id, "severity": "high", "cvss": 7.5,
        "status": "resolved", "status_by": None, "resolved_reason": "device_removed",
    }

    issue_ids_per_scan = []
    query = AsyncMock(
        return_value=[
            {
                "cve": {
                    "id": "CVE-2026-0001",
                    "metrics": {"cvssMetricV31": [{"cvssData": {"baseScore": 9.8}}]},
                }
            }
        ]
    )
    with (
        patch.object(entry.runtime_data.vulns, "_async_query_nvd", query),
        patch("custom_components.ha_soc.vulns.asyncio.sleep", new=AsyncMock()),
    ):
        for _ in range(2):
            scanned_before = store.data["vulns_meta"]["last_scan_completed_at"]
            freezer.tick(VULN_SCAN_INTERVAL)
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done(wait_background_tasks=True)
            assert store.data["vulns_meta"]["last_scan_completed_at"] > scanned_before
            issue_ids_per_scan.append(_vuln_issue_ids(hass))

    # The second scan took the match string from the cache.
    query.assert_awaited_once()
    expected = {f"device_vulnerability_{cached.id}", f"device_vulnerability_{returned.id}"}
    assert issue_ids_per_scan == [expected, expected]

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_restores_repairs_issues_from_stored_findings(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Core drops these issues at a restart and the next periodic scan can be a day away."""
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION_MAJOR,
        "minor_version": STORAGE_VERSION_MINOR,
        "key": STORAGE_KEY,
        "data": {
            "vulns_meta": {"last_scan_completed_at": dt_util.utcnow().isoformat()},
            "vuln_findings": {
                status: {
                    "id": status, "device_id": f"device_{status}", "severity": "high",
                    "cvss": 7.5, "status": status,
                }
                for status in ("new", "confirmed", "resolved", "dismissed")
            }
        },
    }
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ha_soc.vulns.DeviceVulnerabilityTracker.async_run_scan",
        new=AsyncMock(return_value=[]),
    ) as scan:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert _vuln_issue_ids(hass) == {
        "device_vulnerability_device_new",
        "device_vulnerability_device_confirmed",
    }
    scan.assert_not_awaited()

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_manual_scan_updates_the_repairs_issues(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    runtime = entry.runtime_data
    runtime.store.settings["nvd_lookups_enabled"] = True
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "scanned")},
        manufacturer="Acme", model="Widget",
    )
    cve = {
        "id": "CVE-2026-0001",
        "metrics": {"cvssMetricV31": [{"cvssData": {"baseScore": 9.8}}]},
    }
    with (
        patch.object(runtime.vulns, "_async_query_nvd", AsyncMock(return_value=[{"cve": cve}])),
        patch("custom_components.ha_soc.vulns.asyncio.sleep", new=AsyncMock()),
    ):
        connection = _owner_connection()
        ws_vulns_scan_now(hass, connection, {"id": 1, "type": "ha_soc/vulns/scan_now"})
        await hass.async_block_till_done(wait_background_tasks=True)

    connection.send_result.assert_called_once()
    assert _vuln_issue_ids(hass) == {f"device_vulnerability_{device.id}"}

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_finding_status_change_updates_the_repairs_issues(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    findings = entry.runtime_data.store.data["vuln_findings"]
    findings["f1"] = {
        "id": "f1", "device_id": "d1", "severity": "critical", "cvss": 9.8, "status": "new",
    }
    await async_sync_vuln_issues(hass, list(findings.values()))
    assert _vuln_issue_ids(hass) == {"device_vulnerability_d1"}

    issue_ids_per_status = {}
    for status in ("dismissed", "confirmed"):
        ws_vulns_set_status(
            hass,
            _owner_connection(),
            {"id": 1, "type": "ha_soc/vulns/set_status", "finding_id": "f1", "status": status},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        issue_ids_per_status[status] = _vuln_issue_ids(hass)

    assert issue_ids_per_status == {"dismissed": set(), "confirmed": {"device_vulnerability_d1"}}

    assert await hass.config_entries.async_unload(entry.entry_id)
