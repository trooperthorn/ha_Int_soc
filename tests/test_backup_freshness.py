"""Backup age, schedule, off-host copy and app coverage (backup_checks.py, health.py).

The stored shapes follow core's StoredBackupConfig at 2026.12. Every value is invented.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.ha_soc.backup_checks import overdue_after
from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.health import IntegrationHealth
from custom_components.ha_soc.store import HaSocData

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
DAILY = {"recurrence": "daily", "days": [], "time": None}
FRIDAY = {"recurrence": "custom_days", "days": ["fri"], "time": None}
NEVER = {"recurrence": "never", "days": [], "time": None}
STALE = "misconfig:backup_stale"
NO_SCHEDULE = "misconfig:backup_no_schedule"
LOCAL_ONLY = "misconfig:backup_local_only"
UNCOVERED = "misconfig:backup_app_uncovered"


@pytest.fixture
async def health(hass: HomeAssistant, tmp_path) -> IntegrationHealth:
    hass.config.config_dir = str(tmp_path)
    (tmp_path / ".storage").mkdir()
    store = HaSocData(hass)
    await store.async_load()
    with patch("custom_components.ha_soc.health.dt.utcnow", return_value=NOW):
        yield IntegrationHealth(hass, store)


def _ago(**delta) -> str:
    return (NOW - timedelta(**delta)).isoformat()


def _write(hass: HomeAssistant, *, schedule=DAILY, completed=_ago(hours=7), attempted=None, **create) -> None:
    config = {
        "agents": {},
        "automatic_backups_configured": True,
        "create_backup": {
            "agent_ids": ["hassio.local", "hassio.nas"],
            "include_addons": None,
            "include_all_addons": True,
            "include_database": True,
            "include_folders": None,
            "name": None,
            "password": "do-not-leak",
            **create,
        },
        "last_attempted_automatic_backup": attempted or completed,
        "last_completed_automatic_backup": completed,
        "schedule": schedule,
    }
    with open(hass.config.path(".storage", "backup"), "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "key": "backup", "data": {"backups": [], "config": config}}, handle)


def _addons(**states):
    addons = {slug: {"name": slug.title(), "state": state} for slug, state in states.items()}
    return (
        patch("homeassistant.helpers.hassio.is_hassio", return_value=True),
        patch("homeassistant.components.hassio.get_addons_info", return_value=addons),
    )


async def _ids(health: IntegrationHealth) -> set[str]:
    return {finding["id"] for finding in await health._check_backup_freshness()}


@pytest.mark.parametrize(
    ("schedule", "days"),
    [
        (DAILY, 3),
        (FRIDAY, 9),
        ({"recurrence": "custom_days", "days": ["mon", "thu"]}, 6),
        ({"recurrence": "custom_days", "days": ["sun", "mon"]}, 8),
        ({"recurrence": "custom_days", "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]}, 3),
        # Core schedules nothing for custom days with no day selected.
        ({"recurrence": "custom_days", "days": []}, None),
        (NEVER, None),
    ],
)
def test_overdue_limit_is_the_longest_gap_plus_two_days(schedule: dict, days: int | None) -> None:
    assert overdue_after(schedule) == (timedelta(days=days) if days else None)


@pytest.mark.parametrize("schedule", [{}, None, {"recurrence": "hourly"}, {"recurrence": "custom_days", "days": ["x"]}])
def test_an_unknown_schedule_is_not_read_as_no_schedule(schedule) -> None:
    with pytest.raises(ValueError):
        overdue_after(schedule)


async def test_recent_backup_is_clean(hass: HomeAssistant, health: IntegrationHealth) -> None:
    _write(hass)
    assert await _ids(health) == set()
    assert health.backup_status["overdue"] is False


@pytest.mark.parametrize(("schedule", "age", "stale"), [
    (DAILY, 2.9, False), (DAILY, 3.1, True), (FRIDAY, 8.9, False), (FRIDAY, 9.1, True),
])
async def test_stale_follows_the_schedule(
    hass: HomeAssistant, health: IntegrationHealth, schedule: dict, age: float, stale: bool
) -> None:
    _write(hass, schedule=schedule, completed=_ago(days=age))
    assert (STALE in await _ids(health)) is stale


async def test_stale_finding_resolves_after_a_new_backup(hass: HomeAssistant, health: IntegrationHealth) -> None:
    _write(hass, completed=_ago(days=30))
    findings = await health._check_backup_freshness()
    assert [f["severity"] for f in findings] == ["medium"]
    assert "do-not-leak" not in json.dumps(findings)
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE) is not None

    _write(hass)
    assert await _ids(health) == set()
    assert health._store.data["misconfig_findings"][STALE]["status"] == "resolved"
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE) is None


async def test_no_second_repairs_issue_while_core_reports_the_failure(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    ir.async_create_issue(
        hass, "backup", "automatic_backup_failed", is_fixable=False,
        severity=ir.IssueSeverity.WARNING, translation_key="automatic_backup_failed_create",
    )
    _write(hass, completed=_ago(days=30))
    assert await _ids(health) == {STALE}
    assert ir.async_get(hass).async_get_issue(DOMAIN, STALE) is None


async def test_first_backup_that_never_completed(hass: HomeAssistant, health: IntegrationHealth) -> None:
    # Scheduled, but nothing has come due yet.
    _write(hass, completed=None)
    assert await _ids(health) == set()
    # The first backup may still be running.
    _write(hass, completed=None, attempted=_ago(minutes=30))
    assert await _ids(health) == set()
    _write(hass, completed=None, attempted=_ago(hours=7))
    assert await _ids(health) == {STALE}


@pytest.mark.parametrize("schedule", [NEVER, {"recurrence": "custom_days", "days": []}])
async def test_no_schedule_is_low_and_the_only_finding(
    hass: HomeAssistant, health: IntegrationHealth, schedule: dict
) -> None:
    _write(hass, schedule=schedule, completed=_ago(days=365), agent_ids=["hassio.local"],
           include_all_addons=False)
    findings = await health._check_backup_freshness()
    assert [(f["id"], f["severity"]) for f in findings] == [(NO_SCHEDULE, "low")]


async def test_absent_store_means_no_schedule(hass: HomeAssistant, health: IntegrationHealth) -> None:
    assert await _ids(health) == {NO_SCHEDULE}


@pytest.mark.parametrize("break_store", ["json", "schedule", "future"])
async def test_what_cannot_be_evaluated_leaves_findings_alone(
    hass: HomeAssistant, health: IntegrationHealth, break_store: str
) -> None:
    _write(hass, completed=_ago(days=30))
    assert await _ids(health) == {STALE}
    if break_store == "json":
        with open(hass.config.path(".storage", "backup"), "w", encoding="utf-8") as handle:
            handle.write("{not json")
    elif break_store == "schedule":
        _write(hass, schedule={"recurrence": "hourly"})
    else:
        _write(hass, completed=_ago(days=-30))
    assert await _ids(health) == set()
    assert health._store.data["misconfig_findings"][STALE]["status"] == "new"
    assert health.backup_status is None


@pytest.mark.parametrize(("agents", "flagged"), [
    (["hassio.local"], True), (["backup.local"], True),
    (["hassio.local", "cloud.cloud"], False), (["hassio.nas"], False), ([], False),
])
async def test_local_only(
    hass: HomeAssistant, health: IntegrationHealth, agents: list[str], flagged: bool
) -> None:
    _write(hass, agent_ids=agents)
    assert (LOCAL_ONLY in await _ids(health)) is flagged


async def test_running_apps_outside_the_automatic_backup(hass: HomeAssistant, health: IntegrationHealth) -> None:
    is_hassio, info = _addons(dns="started", mqtt="started", database="started", idle="stopped")
    with is_hassio, info:
        _write(hass, include_all_addons=False, include_addons=["database", "removed_app"])
        findings = await health._check_backup_freshness()
        assert [(f["id"], f["severity"]) for f in findings] == [(UNCOVERED, "low")]
        assert findings[0]["detail"]["apps"] == ["Dns", "Mqtt"]
        assert "Dns, Mqtt" in findings[0]["summary"]
        assert health.backup_status["uncovered_apps"] == 2

        # No selection at all backs up no app.
        _write(hass, include_all_addons=False, include_addons=None)
        findings = await health._check_backup_freshness()
        assert findings[0]["detail"]["total_count"] == 3

        _write(hass, include_all_addons=True)
        assert await _ids(health) == set()
        assert health._store.data["misconfig_findings"][UNCOVERED]["status"] == "resolved"


async def test_app_coverage_is_unknown_until_the_supervisor_answers(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    from homeassistant.components.hassio import HassioNotReadyError

    is_hassio, info = _addons(dns="started")
    _write(hass, include_all_addons=False)
    with is_hassio, info:
        assert await _ids(health) == {UNCOVERED}
    with is_hassio, patch("homeassistant.components.hassio.get_addons_info", side_effect=HassioNotReadyError):
        assert await _ids(health) == set()
    assert health._store.data["misconfig_findings"][UNCOVERED]["status"] == "new"
    assert health.backup_status["uncovered_apps"] is None
