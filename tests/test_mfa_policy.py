"""Tests for mfa_policy.py's grace-period tracking and auto-deactivation.

Uses real hass.auth-backed users (via the pytest-homeassistant-custom-
component hass_admin_user/hass_owner_user fixtures) and the real
UsersManager.async_deactivate_user path rather than mocks — the whole
point of this module is that it's allowed to take a real, irreversible
action on a real account, so the test should prove that action actually
happens (and doesn't) against the real auth store, not against a stub.
"""
from datetime import timedelta

import pytest
from pytest_homeassistant.common import MockUser

from homeassistant.core import HomeAssistant
import homeassistant.helpers.issue_registry as ir
import homeassistant.util.dt as dt_util

from custom_components.ha_soc.audit import AuditLog
from custom_components.ha_soc.const import MFA_POLICY_AUDIT_ONLY, MFA_POLICY_AUTO_DEACTIVATE
from custom_components.ha_soc.mfa_policy import (
    async_enforce_mfa_policy,
    mfa_state,
    restarts_grace,
)
from custom_components.ha_soc.repairs import async_sync_mfa_issues
from custom_components.ha_soc.risk import RiskEngine
from custom_components.ha_soc.store import HaSocData
from custom_components.ha_soc.users import UsersManager


@pytest.fixture
async def store(hass: HomeAssistant) -> HaSocData:
    data = HaSocData(hass)
    await data.async_load()
    return data


@pytest.fixture
def users_manager(hass: HomeAssistant) -> UsersManager:
    return UsersManager(hass)


@pytest.fixture
def audit(hass: HomeAssistant, store: HaSocData) -> AuditLog:
    return AuditLog(hass, store)


async def _user_record(users_manager: UsersManager, user_id: str) -> dict:
    return await users_manager.async_get_user_detail(user_id)


async def test_audit_only_tracks_but_never_deactivates(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog, hass_admin_user: MockUser
) -> None:
    assert store.settings["mfa_policy"] == MFA_POLICY_AUDIT_ONLY
    users = [await _user_record(users_manager, hass_admin_user.id)]

    deactivated = await async_enforce_mfa_policy(store, users_manager, audit, users)

    assert deactivated == []
    assert hass_admin_user.id in store.data["mfa_grace_started"]
    refreshed = await hass.auth.async_get_user(hass_admin_user.id)
    assert refreshed.is_active is True


async def test_owner_is_never_tracked_or_deactivated(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog, hass_owner_user: MockUser
) -> None:
    store.async_update_settings(mfa_policy=MFA_POLICY_AUTO_DEACTIVATE, mfa_grace_period_days=0)
    users = [await _user_record(users_manager, hass_owner_user.id)]

    deactivated = await async_enforce_mfa_policy(store, users_manager, audit, users)

    assert deactivated == []
    assert hass_owner_user.id not in store.data["mfa_grace_started"]
    refreshed = await hass.auth.async_get_user(hass_owner_user.id)
    assert refreshed.is_active is True


async def test_auto_deactivate_waits_out_the_grace_period(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog, hass_admin_user: MockUser
) -> None:
    store.async_update_settings(mfa_policy=MFA_POLICY_AUTO_DEACTIVATE, mfa_grace_period_days=14)
    users = [await _user_record(users_manager, hass_admin_user.id)]

    # First pass: just started being noncompliant, grace period untouched.
    deactivated = await async_enforce_mfa_policy(store, users_manager, audit, users)
    assert deactivated == []
    refreshed = await hass.auth.async_get_user(hass_admin_user.id)
    assert refreshed.is_active is True


async def test_auto_deactivate_fires_once_grace_period_expires(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog, hass_admin_user: MockUser
) -> None:
    store.async_update_settings(mfa_policy=MFA_POLICY_AUTO_DEACTIVATE, mfa_grace_period_days=14)
    long_ago = (dt_util.utcnow() - timedelta(days=15)).isoformat()
    store.data["mfa_grace_started"][hass_admin_user.id] = long_ago
    users = [await _user_record(users_manager, hass_admin_user.id)]

    deactivated = await async_enforce_mfa_policy(store, users_manager, audit, users)

    assert deactivated == [hass_admin_user.id]
    assert hass_admin_user.id not in store.data["mfa_grace_started"]
    refreshed = await hass.auth.async_get_user(hass_admin_user.id)
    assert refreshed.is_active is False

    logged = [r for r in audit._buffer if r["category"] == "user_updated"]
    assert any(
        r["detail"].get("action") == "mfa_policy_auto_deactivated"
        and r["detail"].get("target_user_id") == hass_admin_user.id
        for r in logged
    )


async def test_external_auth_admin_is_not_assessable(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog, hass_admin_user: MockUser
) -> None:
    """Work item 3.11 (D-18 option (a)): an admin whose only credentials
    come from a non-homeassistant provider is reported as not assessable
    and exempt from auto_deactivate - their second factor may live
    upstream where HA cannot see it."""
    from homeassistant.auth.models import Credentials

    hass_admin_user.credentials.append(
        Credentials(
            auth_provider_type="trusted_networks", auth_provider_id=None, data={}
        )
    )
    record = await _user_record(users_manager, hass_admin_user.id)
    assert record["mfa_assessable"] is False
    assert record["auth_provider_types"] == ["trusted_networks"]

    store.async_update_settings(mfa_policy=MFA_POLICY_AUTO_DEACTIVATE, mfa_grace_period_days=14)
    long_ago = (dt_util.utcnow() - timedelta(days=15)).isoformat()
    store.data["mfa_grace_started"][hass_admin_user.id] = long_ago

    deactivated = await async_enforce_mfa_policy(store, users_manager, audit, [record])

    assert deactivated == []
    # An exempt user is not compliant-with-MFA but also not noncompliant:
    # the stale grace clock clears rather than counting down to a lockout.
    assert hass_admin_user.id not in store.data["mfa_grace_started"]
    refreshed = await hass.auth.async_get_user(hass_admin_user.id)
    assert refreshed.is_active is True


async def test_ha_credential_admin_stays_assessable(
    users_manager: UsersManager, hass_admin_user: MockUser
) -> None:
    """A user with a homeassistant credential (even alongside external
    ones) stays assessable, as does one with no credentials at all."""
    from homeassistant.auth.models import Credentials

    record = await _user_record(users_manager, hass_admin_user.id)
    assert record["mfa_assessable"] is True  # no credentials: nothing external to defer to

    hass_admin_user.credentials.append(
        Credentials(auth_provider_type="homeassistant", auth_provider_id=None, data={"username": "a"})
    )
    hass_admin_user.credentials.append(
        Credentials(auth_provider_type="trusted_networks", auth_provider_id=None, data={})
    )
    record = await _user_record(users_manager, hass_admin_user.id)
    assert record["mfa_assessable"] is True


async def test_restored_compliance_clears_the_grace_clock(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog, hass_admin_user: MockUser
) -> None:
    store.data["mfa_grace_started"][hass_admin_user.id] = dt_util.utcnow().isoformat()

    # This pass reports the same user as compliant (e.g. MFA now enabled) , 
    # simulated here by simply omitting them from the noncompliant set,
    # since _is_noncompliant only looks at the fields on the passed dict.
    compliant_record = await _user_record(users_manager, hass_admin_user.id)
    compliant_record["mfa_enabled"] = True

    deactivated = await async_enforce_mfa_policy(store, users_manager, audit, [compliant_record])

    assert deactivated == []
    assert hass_admin_user.id not in store.data["mfa_grace_started"]


# States, scope, exemptions and overrides


def _account(**fields) -> dict:
    return {
        "id": "u1",
        "name": "Alex",
        "is_owner": False,
        "is_admin": False,
        "is_active": True,
        "local_only": False,
        "mfa_enabled": False,
        "mfa_assessable": True,
        **fields,
    }


ADMIN = {"is_admin": True}
LOCAL = {"local_only": True}
INACTIVE = {"is_active": False}
OWNER = {"is_owner": True, "is_admin": True}


@pytest.mark.parametrize(
    ("fields", "settings", "override", "expected"),
    [
        # Defaults match the behavior before scopes existed.
        (ADMIN, {}, None, "missing"),
        ({}, {}, None, "out_of_scope"),
        (ADMIN | INACTIVE, {}, None, "exempt"),
        (ADMIN | {"mfa_enabled": True}, {}, None, "enrolled"),
        (ADMIN | {"mfa_assessable": False}, {}, None, "not_assessable"),
        # Scope
        ({}, {"mfa_policy_scope": "all_users"}, None, "missing"),
        (LOCAL, {"mfa_policy_scope": "all_users"}, None, "missing"),
        # Switches
        (LOCAL, {"mfa_policy_scope": "all_users", "mfa_exempt_local_only": True}, None, "exempt"),
        (ADMIN | LOCAL, {"mfa_exempt_local_only": True}, None, "missing"),
        (ADMIN | INACTIVE, {"mfa_exempt_deactivated": False}, None, "missing"),
        # Overrides beat the switches and the scope
        (ADMIN | LOCAL, {}, "exempt", "exempt"),
        (LOCAL, {"mfa_exempt_local_only": True}, "required", "missing"),
        (ADMIN | INACTIVE, {}, "required", "missing"),
        (ADMIN | INACTIVE, {"mfa_exempt_deactivated": False}, "exempt", "exempt"),
        # and lapse once the account is neither local-only nor deactivated
        (ADMIN, {}, "exempt", "missing"),
        # The owner is never exempt
        (OWNER, {}, None, "missing"),
        (OWNER | LOCAL, {"mfa_exempt_local_only": True}, "exempt", "missing"),
    ],
)
async def test_mfa_state(
    store: HaSocData, fields: dict, settings: dict, override: str | None, expected: str
) -> None:
    store.async_update_settings(**settings)
    store.async_set_mfa_override("u1", override)
    assert mfa_state(store, _account(**fields)) == expected


@pytest.mark.parametrize(
    ("method", "with_key", "expected"),
    [
        ("totp_only", False, "enrolled"),
        ("either", False, "enrolled"),
        ("touch_only", False, "missing"),
        ("both", False, "missing"),
        ("touch_only", True, "enrolled"),
        ("both", True, "enrolled"),
    ],
)
async def test_a_method_that_needs_a_key_needs_one_enrolled(
    store: HaSocData, method: str, with_key: bool, expected: str
) -> None:
    store.async_update_settings(mfa_method=method)
    if with_key:
        store.async_add_mfa_key("cccccccccccc", "u1", "Key", "2026-12-11")
    assert mfa_state(store, _account(is_admin=True, mfa_enabled=True)) == expected
    assert mfa_state(store, _account(is_admin=True, mfa_enabled=False)) == "missing"


async def test_all_users_scope_deactivates_a_non_admin(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog
) -> None:
    user = MockUser(name="Family").add_to_hass(hass)
    long_ago = (dt_util.utcnow() - timedelta(days=15)).isoformat()
    store.async_update_settings(mfa_policy=MFA_POLICY_AUTO_DEACTIVATE)
    store.data["mfa_grace_started"][user.id] = long_ago
    record = await _user_record(users_manager, user.id)
    assert await async_enforce_mfa_policy(store, users_manager, audit, [record]) == []
    assert user.id not in store.data["mfa_grace_started"]

    store.async_update_settings(mfa_policy_scope="all_users")
    store.data["mfa_grace_started"][user.id] = long_ago
    assert await async_enforce_mfa_policy(store, users_manager, audit, [record]) == [user.id]
    assert user.is_active is False


async def test_no_grace_period_runs_for_a_deactivated_account(
    store: HaSocData, users_manager: UsersManager, audit: AuditLog
) -> None:
    store.async_update_settings(mfa_exempt_deactivated=False)
    await async_enforce_mfa_policy(
        store, users_manager, audit, [_account(is_admin=True, is_active=False)]
    )
    assert store.data["mfa_grace_started"] == {}


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ({"mfa_policy": "audit_only"}, {"mfa_policy": "auto_deactivate"}, True),
        ({"mfa_policy": "auto_deactivate"}, {"mfa_policy": "auto_deactivate"}, False),
        ({"mfa_policy": "auto_deactivate"}, {"mfa_policy": "audit_only"}, False),
        ({"mfa_policy_scope": "admins"}, {"mfa_policy_scope": "all_users"}, True),
        ({"mfa_policy_scope": "all_users"}, {"mfa_policy_scope": "admins"}, False),
        ({"mfa_method": "either"}, {"mfa_method": "both"}, True),
        ({"mfa_method": "touch_only"}, {"mfa_method": "both"}, False),
    ],
)
def test_restarts_grace(before: dict, after: dict, expected: bool) -> None:
    assert restarts_grace(before, after) is expected


async def test_repairs_risk_and_grace_agree(
    hass: HomeAssistant, store: HaSocData, users_manager: UsersManager, audit: AuditLog
) -> None:
    """Every consumer reads the same state, for admins and for non-admins in scope."""
    store.async_update_settings(mfa_policy_scope="all_users")
    users = [
        _account(id="admin", is_admin=True),
        _account(id="family"),
        _account(id="tablet", local_only=True),
        _account(id="enrolled", mfa_enabled=True),
    ]
    store.async_set_mfa_override("tablet", "exempt")
    missing = {"admin", "family"}

    await async_sync_mfa_issues(hass, store, users)
    issues = {
        issue.issue_id.removeprefix("admin_without_mfa_"): issue.translation_key
        for issue in ir.async_get(hass).issues.values()
        if issue.issue_id.startswith("admin_without_mfa_")
    }
    assert issues == {"admin": "admin_without_mfa", "family": "user_without_mfa"}

    risk = RiskEngine(hass, store, users=users_manager)
    flagged = {
        user["id"]
        for user in users
        if any(
            "without_mfa" in factor["name"]
            for factor in risk._compute_user_risk(user, [], dt_util.utcnow())["factors"]
        )
    }
    assert flagged == missing

    await async_enforce_mfa_policy(store, users_manager, audit, users)
    assert set(store.data["mfa_grace_started"]) == missing

    store.async_set_mfa_override("tablet", None)
    store.async_update_settings(mfa_policy_scope="admins")
    await async_sync_mfa_issues(hass, store, users)
    assert [issue.issue_id for issue in ir.async_get(hass).issues.values()] == [
        "admin_without_mfa_admin"
    ]


async def test_purging_a_user_removes_keys_and_override(store: HaSocData) -> None:
    store.async_add_mfa_key("cccccccccccc", "u1", "Key", "2026-12-11")
    store.async_add_mfa_key("cccccccccccb", "u2", "Key", "2026-12-11")
    store.async_set_mfa_override("u1", "exempt")
    store.async_purge_user("u1")
    assert set(store.data["mfa_touch_keys"]) == {"cccccccccccb"}
    assert store.data["mfa_overrides"] == {}
