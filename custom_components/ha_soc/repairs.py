"""Repairs (issue registry) sync helpers not already owned by another module.

Covers the cross-cutting issue types no single module owns.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import homeassistant.helpers.issue_registry as ir
from homeassistant.core import HomeAssistant, callback
import homeassistant.util.dt as dt_util

# The constant's home differs across core layouts; the literal fallback keeps the comparison honest.
try:
    from homeassistant.auth.const import TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
except ImportError:  # pragma: no cover - older/newer core layout fallback
    try:
        from homeassistant.auth.models import TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    except ImportError:
        TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN = "long_lived_access_token"

from .const import DOMAIN, OPEN_FINDING_STATUSES
from .mfa_policy import STATE_MISSING, mfa_state
from .store import HaSocData

_ADMIN_MFA_PREFIX = "admin_without_mfa_"
_VULN_PREFIX = "device_vulnerability_"
_STALE_TOKEN_PREFIX = "stale_access_token_"

# Matches Spook's long-lived-access-token staleness threshold.
STALE_TOKEN_UNUSED_DAYS = 180

# One fixed issue id for every connection that has certificate checking turned off.
TLS_VERIFY_DISABLED_ISSUE_ID = "tls_verification_disabled"

# (host key, verify key, label) of the direct connections whose certificate is checked.
_TLS_CONNECTIONS = (
    ("unifi_network_host", "unifi_network_verify_ssl", "UniFi Network"),
    ("unifi_protect_host", "unifi_protect_verify_ssl", "UniFi Protect"),
    ("pihole_host", "pihole_verify_ssl", "Pi-hole"),
    ("technitium_host", "technitium_verify_ssl", "Technitium"),
)

# One fixed issue id; a second reset refreshes it with the newer numbers.
AUDIT_CHAIN_RESET_ISSUE_ID = "audit_chain_reset"


def async_create_audit_chain_reset_issue(
    hass: HomeAssistant, *, store_seq: int, disk_seq: int | None
) -> None:
    """Raise the Repairs issue for a wiped/rolled-back audit chain.

    Called by audit.py when a startup finds the on-disk chain head absent
    or behind the store's mirror of the last flushed head.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        AUDIT_CHAIN_RESET_ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="audit_chain_reset",
        translation_placeholders={
            "store_seq": str(store_seq),
            # "none" reads better than 0 for a missing head file.
            "disk_seq": str(disk_seq) if disk_seq is not None else "none",
        },
    )


@callback
def async_sync_tls_verify_issue(hass: HomeAssistant, settings: Mapping[str, Any]) -> None:
    """Keep one Repairs issue while a configured connection skips certificate checks.

    A connection counts when it has a host and its verify flag is off: an
    install from before verification became the default keeps its old
    setting, and an owner can still switch it off on purpose. The issue
    names the connections, is deleted once none is left, and can be
    ignored from the Repairs page.
    """
    names = [
        label
        for host_key, verify_key, label in _TLS_CONNECTIONS
        if settings.get(host_key) and not settings.get(verify_key, True)
    ]
    if not names:
        ir.async_delete_issue(hass, DOMAIN, TLS_VERIFY_DISABLED_ISSUE_ID)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        TLS_VERIFY_DISABLED_ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="tls_verification_disabled",
        translation_placeholders={"connections": ", ".join(names)},
    )


async def async_sync_mfa_issues(
    hass: HomeAssistant, store: HaSocData, users: list[dict]
) -> None:
    """Raise a Repairs issue for each account the MFA policy covers that lacks MFA."""
    registry = ir.async_get(hass)
    current_ids = {
        issue.issue_id
        for issue in registry.issues.values()
        if issue.domain == DOMAIN and issue.issue_id.startswith(_ADMIN_MFA_PREFIX)
    }
    still_open: set[str] = set()

    for user in users:
        if mfa_state(store, user) != STATE_MISSING:
            continue
        issue_id = f"{_ADMIN_MFA_PREFIX}{user['id']}"
        still_open.add(issue_id)
        if user.get("mfa_enabled"):
            translation_key = "user_without_touch_key"
        elif user.get("is_admin"):
            translation_key = "admin_without_mfa"
        else:
            translation_key = "user_without_mfa"
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders={"user_name": user.get("name") or user["id"]},
        )

    for issue_id in current_ids - still_open:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_sync_stale_token_issues(hass: HomeAssistant) -> None:
    """Raise a Repairs issue for each long-lived access token unused for
    STALE_TOKEN_UNUSED_DAYS. Never auto-revokes.

    Reads hass.auth directly: async_list_users() omits refresh tokens.
    """
    registry = ir.async_get(hass)
    current_ids = {
        issue.issue_id
        for issue in registry.issues.values()
        if issue.domain == DOMAIN and issue.issue_id.startswith(_STALE_TOKEN_PREFIX)
    }
    still_open: set[str] = set()
    cutoff = dt_util.utcnow() - timedelta(days=STALE_TOKEN_UNUSED_DAYS)

    users = await hass.auth.async_get_users()
    for user in users:
        if user.system_generated:
            continue
        for token in user.refresh_tokens.values():
            if token.token_type != TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN:
                continue
            last_used = token.last_used_at or token.created_at
            if last_used is None or last_used >= cutoff:
                continue
            issue_id = f"{_STALE_TOKEN_PREFIX}{token.id}"
            still_open.add(issue_id)
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="stale_access_token",
                translation_placeholders={
                    "user_name": user.name or user.id,
                    "token_name": token.client_name or "(unnamed token)",
                    "last_used": last_used.isoformat(),
                },
            )

    for issue_id in current_ids - still_open:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_sync_vuln_issues(hass: HomeAssistant, findings: list[dict]) -> None:
    registry = ir.async_get(hass)
    current_ids = {
        issue.issue_id
        for issue in registry.issues.values()
        if issue.domain == DOMAIN and issue.issue_id.startswith(_VULN_PREFIX)
    }
    still_open: set[str] = set()

    by_device: dict[str, list[dict]] = {}
    for finding in findings:
        if finding.get("status") not in OPEN_FINDING_STATUSES:
            continue
        severity = finding.get("severity")
        if severity not in ("critical", "high"):
            continue
        by_device.setdefault(finding["device_id"], []).append(finding)

    for device_id, device_findings in by_device.items():
        issue_id = f"{_VULN_PREFIX}{device_id}"
        still_open.add(issue_id)
        device_name = device_findings[0].get("device_name") or device_id
        worst = max(device_findings, key=lambda f: f.get("cvss") or 0)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.CRITICAL if worst.get("severity") == "critical" else ir.IssueSeverity.ERROR,
            translation_key="device_vulnerability",
            translation_placeholders={
                "device_name": device_name,
                "count": str(len(device_findings)),
            },
        )

    for issue_id in current_ids - still_open:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


# One fixed issue id; it is deleted as soon as a push is accepted or the push is turned off.
OBSERVE_KEY_ISSUE_ID = "observe_key_rejected"


def async_create_observe_key_issue(hass: HomeAssistant) -> None:
    """Raise the Repairs issue for an ingest key (or host name) Observe refuses."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        OBSERVE_KEY_ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=OBSERVE_KEY_ISSUE_ID,
    )


def async_delete_observe_key_issue(hass: HomeAssistant) -> None:
    ir.async_delete_issue(hass, DOMAIN, OBSERVE_KEY_ISSUE_ID)


# Raised when Observe keeps answering the same payload errors (400, 404, 409, 413, 415, 422 and
# other 4xx answers). It names the last status and clears on the next accepted push.
OBSERVE_REJECTED_ISSUE_ID = "observe_rejected"


def async_create_observe_rejected_issue(hass: HomeAssistant, status: int) -> None:
    """Raise the Repairs issue for a persistent client error answer from Observe."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        OBSERVE_REJECTED_ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=OBSERVE_REJECTED_ISSUE_ID,
        translation_placeholders={"status": str(status)},
    )


def async_delete_observe_rejected_issue(hass: HomeAssistant) -> None:
    ir.async_delete_issue(hass, DOMAIN, OBSERVE_REJECTED_ISSUE_ID)
