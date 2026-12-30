"""Control catalog and automated control checks (GRC, read-only).

Each catalog entry names a NIST SP 800-53 control, the SOC 2 criteria it
supports, and one check. A check is a pure function over a snapshot of state
HA SOC already keeps, and returns pass, fail, partial or not_assessed with the
evidence it used. Nothing here writes to the store or the audit log.

A result is engineering evidence, not an assessment: see
docs/NIST-SOC2-CONTROL-MATRIX.md, whose "Automated control checks" table is
rendered from CONTROLS and kept in step by tests/test_grc_controls.py.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import homeassistant.util.dt as dt_util

from .const import (
    CONF_SYSLOG_TLS_VERIFY,
    CONF_SYSLOG_TRANSPORT,
    DEFAULT_SYSLOG_TLS_VERIFY,
    DEFAULT_SYSLOG_TRANSPORT,
    SEVERITY_CRITICAL,
    SEVERITY_HIGH,
    STATUS_CONFIRMED,
    STATUS_NEW,
    SYSLOG_TRANSPORT_DISABLED,
    SYSLOG_TRANSPORT_TLS,
)
from .mfa_policy import STATE_MISSING, STATE_NOT_ASSESSABLE, mfa_state

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

RESULT_PASS = "pass"
RESULT_FAIL = "fail"
RESULT_PARTIAL = "partial"
RESULT_NOT_ASSESSED = "not_assessed"

STALE_ACCOUNT_DAYS = 90
OLD_TOKEN_DAYS = 365
# Days an open finding may stay open before it breaks the remediation SLA.
REMEDIATION_SLA_DAYS = {SEVERITY_CRITICAL: 15, SEVERITY_HIGH: 30}
FINDING_TABLES = ("vuln_findings", "misconfig_findings", "scanner_findings")
_OPEN_STATUSES = {STATUS_NEW, STATUS_CONFIRMED}

MARKDOWN_START = "<!-- grc-catalog:start -->"
MARKDOWN_END = "<!-- grc-catalog:end -->"


def _result(result: str, summary: str, **evidence: Any) -> dict[str, Any]:
    return {"result": result, "summary": summary, "evidence": evidence}


def _parse(value: Any) -> datetime | None:
    return dt_util.parse_datetime(value) if isinstance(value, str) else None


def check_admin_mfa(inputs: dict[str, Any]) -> dict[str, Any]:
    admins = [u for u in inputs["users"] if u.get("is_active") and (u.get("is_admin") or u.get("is_owner"))]
    missing = [u for u in admins if u.get("mfa_state") == STATE_MISSING]
    unassessable = [u for u in admins if u.get("mfa_state") == STATE_NOT_ASSESSABLE]
    evidence = {"admins": len(admins), "missing_mfa": len(missing), "not_assessable": len(unassessable)}
    if missing:
        return _result(RESULT_FAIL, f"{len(missing)} of {len(admins)} active administrators have no MFA", **evidence)
    if unassessable:
        return _result(
            RESULT_PARTIAL,
            f"{len(unassessable)} administrators sign in through a provider HA SOC cannot assess",
            **evidence,
        )
    return _result(RESULT_PASS, f"All {len(admins)} active administrators use MFA", **evidence)


def check_stale_accounts(inputs: dict[str, Any]) -> dict[str, Any]:
    cutoff = inputs["now"] - timedelta(days=STALE_ACCOUNT_DAYS)
    active = [u for u in inputs["users"] if u.get("is_active") and not u.get("is_owner")]
    stale = [
        u for u in active
        if (last := _parse(u.get("last_login_at"))) is not None and last < cutoff
    ]
    evidence = {"active_accounts": len(active), "stale": len(stale), "threshold_days": STALE_ACCOUNT_DAYS}
    if stale:
        return _result(
            RESULT_FAIL,
            f"{len(stale)} active accounts have not signed in for {STALE_ACCOUNT_DAYS} days",
            **evidence,
        )
    return _result(RESULT_PASS, f"No active account is idle past {STALE_ACCOUNT_DAYS} days", **evidence)


def check_token_age(inputs: dict[str, Any]) -> dict[str, Any]:
    holders = [u for u in inputs["users"] if u.get("llat_count")]
    old = [u for u in holders if (u.get("llat_oldest_days") or 0) >= OLD_TOKEN_DAYS]
    evidence = {
        "accounts_with_tokens": len(holders),
        "tokens": sum(u.get("llat_count") or 0 for u in holders),
        "accounts_with_old_tokens": len(old),
        "threshold_days": OLD_TOKEN_DAYS,
    }
    if old:
        return _result(
            RESULT_FAIL,
            f"{len(old)} accounts hold a long-lived token older than {OLD_TOKEN_DAYS} days",
            **evidence,
        )
    return _result(RESULT_PASS, f"No long-lived token is older than {OLD_TOKEN_DAYS} days", **evidence)


def check_audit_integrity(inputs: dict[str, Any]) -> dict[str, Any]:
    chain = inputs.get("audit_chain")
    if not isinstance(chain, dict):
        return _result(RESULT_NOT_ASSESSED, "The audit chain could not be verified")
    evidence = {
        "records_checked": chain.get("records_checked"),
        "verified_from_seq": chain.get("verified_from_seq"),
        "reason": chain.get("reason"),
    }
    if chain.get("ok"):
        return _result(RESULT_PASS, "The audit hash chain verifies end to end", **evidence)
    return _result(RESULT_FAIL, f"The audit hash chain does not verify ({chain.get('reason')})", **evidence)


def check_audit_offload(inputs: dict[str, Any]) -> dict[str, Any]:
    settings = inputs["settings"]
    transport = settings.get(CONF_SYSLOG_TRANSPORT, DEFAULT_SYSLOG_TRANSPORT)
    verify = bool(settings.get(CONF_SYSLOG_TLS_VERIFY, DEFAULT_SYSLOG_TLS_VERIFY))
    evidence = {"transport": transport, "tls_verify": verify if transport == SYSLOG_TRANSPORT_TLS else None}
    if transport == SYSLOG_TRANSPORT_DISABLED:
        return _result(RESULT_FAIL, "Audit records are kept only on this host; Syslog export is off", **evidence)
    if transport != SYSLOG_TRANSPORT_TLS:
        return _result(RESULT_PARTIAL, f"Audit records leave the host over plaintext {transport.upper()}", **evidence)
    if not verify:
        return _result(RESULT_PARTIAL, "Audit records leave the host over TLS without certificate verification", **evidence)
    return _result(RESULT_PASS, "Audit records are copied off the host over verified TLS", **evidence)


def check_config_baseline(inputs: dict[str, Any]) -> dict[str, Any]:
    ledger = inputs.get("ledger")
    if not isinstance(ledger, dict) or not ledger.get("available"):
        return _result(RESULT_NOT_ASSESSED, "The UniFi configuration could not be read")
    drift = ledger.get("drift_total") or 0
    evidence = {"baseline": ledger.get("baseline", False), "drift_changes": drift}
    if not ledger.get("baseline"):
        return _result(RESULT_FAIL, "No UniFi configuration baseline has been accepted", **evidence)
    if drift:
        return _result(RESULT_FAIL, f"The UniFi configuration has {drift} changes since the baseline", **evidence)
    return _result(RESULT_PASS, "The UniFi configuration matches the accepted baseline", **evidence)


def check_system_backup(inputs: dict[str, Any]) -> dict[str, Any]:
    backup = inputs.get("backup")
    if not isinstance(backup, dict):
        return _result(RESULT_NOT_ASSESSED, "The backup settings have not been evaluated")
    evidence = dict(backup)
    if not backup["scheduled"]:
        return _result(RESULT_FAIL, "No automatic backup is scheduled", **evidence)
    if backup["overdue"]:
        return _result(RESULT_FAIL, "The automatic backup is overdue for its schedule", **evidence)
    gaps = []
    if backup["last_completed"] is None:
        gaps.append("none has completed yet")
    if not backup["protected"]:
        gaps.append("a location is not encrypted")
    if backup["local_only"]:
        gaps.append("copies stay on this host")
    if backup["uncovered_apps"]:
        gaps.append(f"{backup['uncovered_apps']} running apps are left out")
    if gaps:
        return _result(RESULT_PARTIAL, f"Backups are scheduled, but {', '.join(gaps)}", **evidence)
    return _result(RESULT_PASS, "Automatic backups are current, encrypted and copied off this host", **evidence)


def check_remediation_sla(inputs: dict[str, Any]) -> dict[str, Any]:
    now = inputs["now"]
    open_count = 0
    overdue: dict[str, int] = {}
    for table in FINDING_TABLES:
        for finding in (inputs.get(table) or {}).values():
            severity = finding.get("severity")
            if finding.get("status") not in _OPEN_STATUSES or severity not in REMEDIATION_SLA_DAYS:
                continue
            open_count += 1
            first_seen = _parse(finding.get("first_seen"))
            if first_seen is not None and now - first_seen > timedelta(days=REMEDIATION_SLA_DAYS[severity]):
                overdue[severity] = overdue.get(severity, 0) + 1
    evidence = {"open_critical_high": open_count, "overdue": overdue, "sla_days": dict(REMEDIATION_SLA_DAYS)}
    if overdue:
        return _result(
            RESULT_FAIL,
            f"{sum(overdue.values())} critical or high findings are open past their remediation SLA",
            **evidence,
        )
    return _result(RESULT_PASS, "No critical or high finding is past its remediation SLA", **evidence)


# The catalog. `finding_tables` names the stored finding tables whose open
# findings are shown against the control; it is a mapping by table, so
# findings stored before this module existed are linked without a migration.
CONTROLS: tuple[dict[str, Any], ...] = (
    {
        "id": "IA-2(1)",
        "title": "Multi-factor authentication for privileged accounts",
        "soc2": ["CC6.1"],
        "check": check_admin_mfa,
        "rule": "Fails if any active owner or administrator has no MFA; partial if one cannot be assessed",
        "finding_tables": [],
    },
    {
        "id": "AC-2(3)",
        "title": "Disable inactive accounts",
        "soc2": ["CC6.2"],
        "check": check_stale_accounts,
        "rule": "Fails if an active non-owner account has not signed in for 90 days",
        "finding_tables": [],
    },
    {
        "id": "IA-5",
        "title": "Authenticator management (long-lived token age)",
        "soc2": ["CC6.1"],
        "check": check_token_age,
        "rule": "Fails if any account holds a long-lived access token 365 days old or older",
        "finding_tables": [],
    },
    {
        "id": "AU-9",
        "title": "Protection of audit information",
        "soc2": ["CC7.2"],
        "check": check_audit_integrity,
        "rule": "Fails unless the local audit hash chain verifies end to end",
        "finding_tables": [],
    },
    {
        "id": "AU-9(2)",
        "title": "Store audit records on a separate system",
        "soc2": ["CC7.2", "CC6.6"],
        "check": check_audit_offload,
        "rule": "Fails with Syslog export off; partial over UDP, TCP or unverified TLS",
        "finding_tables": [],
    },
    {
        "id": "CM-6",
        "title": "Configuration settings baseline (UniFi)",
        "soc2": ["CC7.1", "CC8.1"],
        "check": check_config_baseline,
        "rule": "Fails with no accepted UniFi baseline or any drift; not assessed if the controller cannot be read",
        "finding_tables": ["misconfig_findings"],
    },
    {
        "id": "CP-9",
        "title": "System backup",
        "soc2": ["A1.2"],
        "check": check_system_backup,
        "rule": (
            "Fails with no automatic backup scheduled or one overdue; partial if unencrypted, "
            "kept only on this host, or missing a running app"
        ),
        "finding_tables": [],
    },
    {
        "id": "RA-5",
        "title": "Vulnerability remediation within SLA",
        "soc2": ["CC7.1"],
        "check": check_remediation_sla,
        "rule": "Fails if a critical finding is open over 15 days or a high one over 30",
        "finding_tables": ["vuln_findings", "scanner_findings"],
    },
)


def _open_findings(inputs: dict[str, Any], tables: list[str]) -> int:
    return sum(
        1
        for table in tables
        for finding in (inputs.get(table) or {}).values()
        if finding.get("status") in _OPEN_STATUSES
    )


def evaluate(inputs: dict[str, Any], controls: tuple[dict[str, Any], ...] = CONTROLS) -> list[dict[str, Any]]:
    """Run every check. A check that raises is reported, not propagated."""
    results = []
    for control in controls:
        check: Callable[[dict[str, Any]], dict[str, Any]] = control["check"]
        try:
            outcome = check(inputs)
        except Exception as err:  # noqa: BLE001 - one broken check must not hide the rest
            outcome = _result(RESULT_NOT_ASSESSED, f"The check failed: {type(err).__name__}")
        results.append(
            {
                "id": control["id"],
                "title": control["title"],
                "soc2": list(control["soc2"]),
                "rule": control["rule"],
                "open_findings": _open_findings(inputs, control["finding_tables"]),
                **outcome,
            }
        )
    return results


def summarize(results: list[dict[str, Any]]) -> dict[str, int]:
    counts = {RESULT_PASS: 0, RESULT_FAIL: 0, RESULT_PARTIAL: 0, RESULT_NOT_ASSESSED: 0}
    for item in results:
        counts[item["result"]] += 1
    return counts


async def async_collect_inputs(hass: HomeAssistant, runtime: Any) -> dict[str, Any]:
    """Snapshot the state the checks read.

    The UniFi ledger is reduced here to "baseline accepted" and a change
    count; the snapshot itself (the firewall map) never leaves this function,
    so the result is safe for every user the access level admits.
    """
    from .config_ledger import async_ledger_state

    store = runtime.store
    users = await runtime.users.async_list_users()
    for user in users:
        user["mfa_state"] = mfa_state(store, user)

    try:
        chain = await runtime.audit.async_verify_chain()
    except Exception:  # noqa: BLE001 - reported as not_assessed
        chain = None

    ledger_state = await async_ledger_state(hass, store, runtime.secrets)
    drift = ledger_state.get("drift") or {}
    ledger = {
        "available": bool(ledger_state.get("available")),
        "baseline": ledger_state.get("baseline") is not None,
        "drift_total": drift.get("total", 0),
    }

    inputs: dict[str, Any] = {
        "now": dt_util.utcnow(),
        "users": users,
        "audit_chain": chain,
        "settings": store.settings,
        "ledger": ledger,
        "backup": runtime.health.backup_status,
    }
    for table in FINDING_TABLES:
        inputs[table] = store.data.get(table) or {}
    return inputs


def render_markdown(controls: tuple[dict[str, Any], ...] = CONTROLS) -> str:
    """The catalog table that docs/NIST-SOC2-CONTROL-MATRIX.md embeds."""
    lines = [
        MARKDOWN_START,
        "| Control | Title | SOC 2 | Automated check |",
        "|---|---|---|---|",
    ]
    for control in controls:
        lines.append(
            f"| {control['id']} | {control['title']} | {', '.join(control['soc2'])} | {control['rule']} |"
        )
    lines.append(MARKDOWN_END)
    return "\n".join(lines)
