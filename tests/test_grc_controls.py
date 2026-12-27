"""GRC control catalog: each automated check, the websocket command, and the doc.

Every fixture value is invented.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized

from custom_components.ha_soc import grc_controls as grc
from custom_components.ha_soc import websocket_api
from custom_components.ha_soc.websocket_api import ws_grc_controls

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
MATRIX = Path(__file__).resolve().parent.parent / "docs" / "NIST-SOC2-CONTROL-MATRIX.md"


def _ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def _user(**fields) -> dict:
    base = {
        "id": "u1",
        "is_owner": False,
        "is_admin": False,
        "is_active": True,
        "mfa_state": "enrolled",
        "last_login_at": _ago(1),
        "llat_count": 0,
        "llat_oldest_days": None,
    }
    base.update(fields)
    return base


def _backup(**fields) -> dict:
    base = {
        "scheduled": True,
        "last_completed": _ago(1),
        "limit_days": 3,
        "overdue": False,
        "protected": True,
        "local_only": False,
        "uncovered_apps": 0,
    }
    base.update(fields)
    return base


def _inputs(**overrides) -> dict:
    inputs = {
        "now": NOW,
        "users": [_user(id="owner", is_owner=True, is_admin=True)],
        "audit_chain": {"ok": True, "records_checked": 10, "verified_from_seq": 1, "reason": None},
        "settings": {"syslog_transport": "tls", "syslog_tls_verify": True},
        "ledger": {"available": True, "baseline": True, "drift_total": 0},
        "backup": _backup(),
        "vuln_findings": {},
        "misconfig_findings": {},
        "scanner_findings": {},
    }
    inputs.update(overrides)
    return inputs


def _by_id(results: list[dict]) -> dict[str, dict]:
    return {item["id"]: item for item in results}


def test_clean_install_passes_every_check() -> None:
    results = grc.evaluate(_inputs())
    assert {item["result"] for item in results} == {grc.RESULT_PASS}
    assert grc.summarize(results)[grc.RESULT_PASS] == len(grc.CONTROLS)


def test_admin_without_mfa_fails_and_unassessable_is_partial() -> None:
    missing = grc.check_admin_mfa(_inputs(users=[_user(is_admin=True, mfa_state="missing")]))
    assert missing["result"] == grc.RESULT_FAIL
    assert missing["evidence"]["missing_mfa"] == 1

    other = grc.check_admin_mfa(_inputs(users=[_user(is_admin=True, mfa_state="not_assessable")]))
    assert other["result"] == grc.RESULT_PARTIAL

    # A non-admin and a deactivated admin are outside this control.
    ignored = grc.check_admin_mfa(
        _inputs(users=[_user(mfa_state="missing"), _user(is_admin=True, is_active=False, mfa_state="missing")])
    )
    assert ignored["result"] == grc.RESULT_PASS


def test_stale_account_fails_but_owner_and_inactive_do_not() -> None:
    stale = grc.check_stale_accounts(_inputs(users=[_user(last_login_at=_ago(91))]))
    assert stale["result"] == grc.RESULT_FAIL

    ok = grc.check_stale_accounts(
        _inputs(
            users=[
                _user(is_owner=True, last_login_at=_ago(400)),
                _user(is_active=False, last_login_at=_ago(400)),
                _user(last_login_at=_ago(89)),
                _user(last_login_at=None),
            ]
        )
    )
    assert ok["result"] == grc.RESULT_PASS


def test_old_long_lived_token_fails() -> None:
    result = grc.check_token_age(_inputs(users=[_user(llat_count=2, llat_oldest_days=365)]))
    assert result["result"] == grc.RESULT_FAIL
    assert result["evidence"]["tokens"] == 2
    assert grc.check_token_age(_inputs(users=[_user(llat_count=1, llat_oldest_days=364)]))["result"] == grc.RESULT_PASS


def test_audit_chain_break_fails_and_missing_result_is_not_assessed() -> None:
    broken = grc.check_audit_integrity(
        _inputs(audit_chain={"ok": False, "reason": "hash_mismatch", "records_checked": 3})
    )
    assert broken["result"] == grc.RESULT_FAIL
    assert grc.check_audit_integrity(_inputs(audit_chain=None))["result"] == grc.RESULT_NOT_ASSESSED


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, grc.RESULT_FAIL),  # default transport is disabled
        ({"syslog_transport": "disabled"}, grc.RESULT_FAIL),
        ({"syslog_transport": "udp"}, grc.RESULT_PARTIAL),
        ({"syslog_transport": "tcp"}, grc.RESULT_PARTIAL),
        ({"syslog_transport": "tls", "syslog_tls_verify": False}, grc.RESULT_PARTIAL),
        ({"syslog_transport": "tls"}, grc.RESULT_PASS),  # verify defaults on
    ],
)
def test_audit_offload_by_transport(settings: dict, expected: str) -> None:
    assert grc.check_audit_offload(_inputs(settings=settings))["result"] == expected


@pytest.mark.parametrize(
    ("ledger", "expected"),
    [
        (None, grc.RESULT_NOT_ASSESSED),
        ({"available": False, "baseline": True, "drift_total": 0}, grc.RESULT_NOT_ASSESSED),
        ({"available": True, "baseline": False, "drift_total": 0}, grc.RESULT_FAIL),
        ({"available": True, "baseline": True, "drift_total": 4}, grc.RESULT_FAIL),
        ({"available": True, "baseline": True, "drift_total": 0}, grc.RESULT_PASS),
    ],
)
def test_config_baseline(ledger: dict | None, expected: str) -> None:
    assert grc.check_config_baseline(_inputs(ledger=ledger))["result"] == expected


def test_remediation_sla_counts_only_open_overdue_critical_and_high() -> None:
    findings = {
        "a": {"severity": "critical", "status": "new", "first_seen": _ago(16)},  # overdue
        "b": {"severity": "high", "status": "confirmed", "first_seen": _ago(29)},  # within SLA
        "c": {"severity": "high", "status": "resolved", "first_seen": _ago(300)},  # closed
        "d": {"severity": "medium", "status": "new", "first_seen": _ago(300)},  # no SLA here
    }
    result = grc.check_remediation_sla(_inputs(vuln_findings=findings))
    assert result["result"] == grc.RESULT_FAIL
    assert result["evidence"]["overdue"] == {"critical": 1}
    assert result["evidence"]["open_critical_high"] == 2

    scanner = {"s": {"severity": "high", "status": "new", "first_seen": _ago(31)}}
    assert grc.check_remediation_sla(_inputs(scanner_findings=scanner))["result"] == grc.RESULT_FAIL


def test_open_findings_are_linked_by_table() -> None:
    results = _by_id(
        grc.evaluate(
            _inputs(
                vuln_findings={"a": {"severity": "low", "status": "new"}},
                scanner_findings={"b": {"severity": "low", "status": "dismissed"}},
                misconfig_findings={"c": {"severity": "low", "status": "confirmed"}},
            )
        )
    )
    assert results["RA-5"]["open_findings"] == 1
    assert results["CM-6"]["open_findings"] == 1
    assert results["AU-9"]["open_findings"] == 0


def test_a_check_that_raises_is_reported_not_propagated() -> None:
    def broken(_inputs: dict) -> dict:
        raise KeyError("boom")

    catalog = ({"id": "X-1", "title": "t", "soc2": [], "rule": "r", "check": broken, "finding_tables": []},)
    (result,) = grc.evaluate(_inputs(), catalog)
    assert result["result"] == grc.RESULT_NOT_ASSESSED
    assert "KeyError" in result["summary"]


def test_catalog_ids_are_unique() -> None:
    ids = [control["id"] for control in grc.CONTROLS]
    assert len(ids) == len(set(ids))


def test_matrix_doc_embeds_the_current_catalog() -> None:
    text = MATRIX.read_text(encoding="utf-8")
    start = text.index(grc.MARKDOWN_START)
    end = text.index(grc.MARKDOWN_END) + len(grc.MARKDOWN_END)
    assert text[start:end] == grc.render_markdown(), (
        "docs/NIST-SOC2-CONTROL-MATRIX.md is out of step with grc_controls.CONTROLS; "
        "replace the block between the grc-catalog markers with grc_controls.render_markdown()"
    )


@pytest.mark.parametrize(
    ("backup", "result"),
    [
        (_backup(), grc.RESULT_PASS),
        (_backup(uncovered_apps=None), grc.RESULT_PASS),
        (_backup(scheduled=False, last_completed=None, limit_days=None), grc.RESULT_FAIL),
        (_backup(overdue=True, uncovered_apps=2), grc.RESULT_FAIL),
        (_backup(last_completed=None), grc.RESULT_PARTIAL),
        (_backup(protected=False), grc.RESULT_PARTIAL),
        (_backup(local_only=True), grc.RESULT_PARTIAL),
        (_backup(uncovered_apps=2), grc.RESULT_PARTIAL),
        (None, grc.RESULT_NOT_ASSESSED),
    ],
)
def test_system_backup(backup: dict | None, result: str) -> None:
    assert grc.check_system_backup(_inputs(backup=backup))["result"] == result


def _runtime(access_level: str = "owner_only") -> MagicMock:
    runtime = MagicMock()
    runtime.store.settings = {"access_level": access_level, "syslog_transport": "tls"}
    runtime.store.data = {
        "mfa_overrides": {},
        "vuln_findings": {"f": {"severity": "critical", "status": "new", "first_seen": _ago(40)}},
    }
    runtime.store.mfa_keys_for = MagicMock(return_value=[])
    runtime.users.async_list_users = AsyncMock(
        return_value=[
            {"id": "owner", "is_owner": True, "is_admin": True, "is_active": True,
             "mfa_enabled": True, "last_login_at": None, "llat_count": 0}
        ]
    )
    runtime.audit.async_verify_chain = AsyncMock(side_effect=OSError("disk"))
    return runtime


def _connection(*, is_owner: bool) -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=is_owner, id="owner" if is_owner else "admin2")
    return connection


async def test_ws_runs_checks_and_returns_counts_only(hass: HomeAssistant) -> None:
    runtime = _runtime()
    ledger_state = {
        "available": True,
        "baseline": {"snapshot": {"policies": ["secret firewall map"]}},
        "current": {"policies": ["secret firewall map"]},
        "drift": {"total": 2},
    }
    connection = _connection(is_owner=True)
    with patch.object(websocket_api, "_runtime", return_value=runtime), patch(
        "custom_components.ha_soc.config_ledger.async_ledger_state",
        AsyncMock(return_value=ledger_state),
    ), patch.object(grc.dt_util, "utcnow", return_value=NOW):
        ws_grc_controls(hass, connection, {"id": 1, "type": "ha_soc/grc/controls"})
        await hass.async_block_till_done()

    connection.send_result.assert_called_once()
    payload = connection.send_result.call_args.args[1]
    results = _by_id(payload["controls"])
    assert results["CM-6"]["result"] == grc.RESULT_FAIL
    assert results["CM-6"]["evidence"] == {"baseline": True, "drift_changes": 2}
    assert results["AU-9"]["result"] == grc.RESULT_NOT_ASSESSED
    assert results["RA-5"]["result"] == grc.RESULT_FAIL
    assert sum(payload["summary"].values()) == len(grc.CONTROLS)
    # The ledger snapshot (the firewall map) never reaches the response.
    assert "secret firewall map" not in repr(payload)


async def test_ws_refuses_admin_when_access_is_owner_only(hass: HomeAssistant) -> None:
    connection = _connection(is_owner=False)
    with patch.object(websocket_api, "_runtime", return_value=_runtime("owner_only")):
        with pytest.raises(Unauthorized):
            ws_grc_controls(hass, connection, {"id": 1, "type": "ha_soc/grc/controls"})
    connection.send_result.assert_not_called()
