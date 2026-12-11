"""MFA non-compliance enforcement: the one place HA SOC acts on MFA state
rather than just reporting it. Policy rationale in docs/security.md.
"""
from __future__ import annotations

import logging
from typing import Any

import homeassistant.util.dt as dt_util

from .audit import AuditLog
from .const import (
    CONF_MFA_EXEMPT_DEACTIVATED,
    CONF_MFA_EXEMPT_LOCAL_ONLY,
    CONF_MFA_METHOD,
    CONF_MFA_POLICY,
    CONF_MFA_SCOPE,
    DEFAULT_MFA_EXEMPT_DEACTIVATED,
    DEFAULT_MFA_EXEMPT_LOCAL_ONLY,
    DEFAULT_MFA_METHOD,
    DEFAULT_MFA_SCOPE,
    MFA_METHODS_NEEDING_KEY,
    MFA_OVERRIDE_EXEMPT,
    MFA_OVERRIDE_REQUIRED,
    MFA_POLICY_AUTO_DEACTIVATE,
    MFA_SCOPE_ADMINS,
    MFA_SCOPE_ALL_USERS,
)
from .store import HaSocData
from .users import UsersManager

_LOGGER = logging.getLogger(__name__)


STATE_ENROLLED = "enrolled"
STATE_MISSING = "missing"
STATE_EXEMPT = "exempt"
STATE_NOT_ASSESSABLE = "not_assessable"
STATE_OUT_OF_SCOPE = "out_of_scope"


def override_allowed(user: dict[str, Any]) -> bool:
    """Per-account overrides exist only for local-only and deactivated accounts."""
    return not user.get("is_owner") and bool(
        user.get("local_only") or not user.get("is_active")
    )


def mfa_state(store: HaSocData, user: dict[str, Any]) -> str:
    """Where one account stands against the MFA policy.

    The single source for Repairs, risk scoring, the dashboard, the Users table
    and enforcement. Rules in docs/security.md, "MFA policy".
    """
    settings = store.settings
    needs_key = settings.get(CONF_MFA_METHOD, DEFAULT_MFA_METHOD) in MFA_METHODS_NEEDING_KEY
    if user.get("mfa_enabled") and (not needs_key or store.mfa_keys_for(user["id"])):
        return STATE_ENROLLED
    # Defaults True: a record predating mfa_assessable must not be exempted.
    if not user.get("mfa_assessable", True):
        return STATE_NOT_ASSESSABLE
    if user.get("is_owner"):
        return STATE_MISSING

    if override_allowed(user):
        override = store.data["mfa_overrides"].get(user["id"])
        if override == MFA_OVERRIDE_EXEMPT:
            return STATE_EXEMPT
        if override == MFA_OVERRIDE_REQUIRED:
            return STATE_MISSING
    if not user.get("is_active") and settings.get(
        CONF_MFA_EXEMPT_DEACTIVATED, DEFAULT_MFA_EXEMPT_DEACTIVATED
    ):
        return STATE_EXEMPT
    if not user.get("is_admin"):
        if user.get("local_only") and settings.get(
            CONF_MFA_EXEMPT_LOCAL_ONLY, DEFAULT_MFA_EXEMPT_LOCAL_ONLY
        ):
            return STATE_EXEMPT
        if settings.get(CONF_MFA_SCOPE, DEFAULT_MFA_SCOPE) == MFA_SCOPE_ADMINS:
            return STATE_OUT_OF_SCOPE
    return STATE_MISSING


def restarts_grace(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """True when a settings change makes the policy stricter, so clocks start again."""

    def became(key: str, matches) -> bool:
        return matches(after.get(key)) and not matches(before.get(key))

    return (
        became(CONF_MFA_POLICY, lambda value: value == MFA_POLICY_AUTO_DEACTIVATE)
        or became(CONF_MFA_SCOPE, lambda value: value == MFA_SCOPE_ALL_USERS)
        or became(CONF_MFA_METHOD, lambda value: value in MFA_METHODS_NEEDING_KEY)
    )


def _is_noncompliant(store: HaSocData, user: dict[str, Any]) -> bool:
    """Whether the grace period runs: never for the owner or a deactivated account."""
    return bool(
        not user.get("is_owner")
        and user.get("is_active")
        and mfa_state(store, user) == STATE_MISSING
    )


async def async_enforce_mfa_policy(
    store: HaSocData,
    users_manager: UsersManager,
    audit: AuditLog,
    users: list[dict[str, Any]],
) -> list[str]:
    """Track non-compliance duration and, under auto_deactivate, act on it.

    The grace-period bookkeeping runs under every policy. Returns the
    user_ids deactivated on this pass.
    """
    settings = store.settings
    grace_started = store.data["mfa_grace_started"]
    now = dt_util.utcnow()

    noncompliant_ids = {user["id"] for user in users if _is_noncompliant(store, user)}

    changed = False
    for user_id in noncompliant_ids:
        if user_id not in grace_started:
            grace_started[user_id] = now.isoformat()
            changed = True

    for user_id in set(grace_started) - noncompliant_ids:
        del grace_started[user_id]
        changed = True

    if changed:
        store.async_schedule_save()

    if settings.get("mfa_policy") != MFA_POLICY_AUTO_DEACTIVATE:
        return []

    grace_days = settings.get("mfa_grace_period_days", 14)
    users_by_id = {user["id"]: user for user in users}
    deactivated: list[str] = []

    for user_id in noncompliant_ids:
        started = dt_util.parse_datetime(grace_started[user_id])
        if started is None or (now - started).days < grace_days:
            continue

        ok, reason = await users_manager.async_deactivate_user(user_id)
        if not ok:
            if reason != "cannot_deactivate_owner":
                _LOGGER.warning(
                    "MFA policy could not deactivate user %s: %s", user_id, reason
                )
            continue

        del grace_started[user_id]
        deactivated.append(user_id)
        audit.async_log(
            "user_updated",
            user_id=None,
            detail={
                "target_user_id": user_id,
                "target_user_name": users_by_id[user_id].get("name"),
                "action": "mfa_policy_auto_deactivated",
                "grace_period_days": grace_days,
            },
        )

    if deactivated:
        store.async_schedule_save()

    return deactivated
