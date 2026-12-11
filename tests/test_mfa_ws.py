"""Tests for the MFA websocket commands, MFA settings and MFA detections."""
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from homeassistant.auth import auth_manager_from_config
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized

from custom_components.ha_soc import websocket_api as ws
from custom_components.ha_soc.const import DOMAIN, REDACTED_PLACEHOLDER
from custom_components.ha_soc.yubico_otp import Outcome, YubicoReply

KEY_ID = "cccccccccccc"
TOUCH = KEY_ID + "cbdefghijklnrtuv" * 2
API_KEY = "MDEyMzQ1Njc4OWFiY2RlZmdoaWo="
CREDENTIAL_TEST = "custom_components.ha_soc.websocket_api.async_test_credentials"


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    hass.auth = await auth_manager_from_config(hass, [], [{"type": "totp"}])
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.fixture
async def owner(hass: HomeAssistant, entry: MockConfigEntry) -> MockUser:
    return MockUser(name="Owner", is_owner=True).add_to_auth_manager(hass.auth)


async def _user(hass: HomeAssistant, name: str, *, enroll: bool = True, admin: bool = False, **fields):
    user = await hass.auth.async_create_user(
        name, group_ids=["system-admin" if admin else "system-users"], **fields
    )
    if enroll:
        await hass.auth.async_enable_user_mfa(user, "totp", {"secret": "FPPTH34D4E3MI2HG"})
    return user


async def call(hass: HomeAssistant, user, handler, **fields: Any) -> tuple[Any, str | None]:
    """Run one command through its schema. Returns (result, error code)."""
    connection = MagicMock()
    connection.user = user
    message = {"id": 1, "type": handler._ws_command, **fields}
    # Core stores False as the schema of a command that takes no fields.
    handler(hass, connection, handler._ws_schema(message) if handler._ws_schema else message)
    await hass.async_block_till_done()
    if connection.async_handle_exception.called:
        raise connection.async_handle_exception.call_args[0][1]
    if connection.send_error.called:
        return None, connection.send_error.call_args[0][1]
    return connection.send_result.call_args[0][1], None


def actions(entry: MockConfigEntry) -> list[dict[str, Any]]:
    """The details of the records the commands wrote, oldest first."""
    logged = entry.runtime_data.audit.async_log.call_args_list
    return [item.kwargs["detail"] for item in logged if "action" in item.kwargs["detail"]]


@pytest.fixture
def audited(entry: MockConfigEntry):
    with patch.object(entry.runtime_data.audit, "async_log", wraps=entry.runtime_data.audit.async_log):
        yield


OWNER_ONLY = [
    (ws.ws_users_reset_mfa, {"user_id": "x"}),
    (ws.ws_users_set_mfa_override, {"user_id": "x", "override": None}),
    (ws.ws_mfa_test_yubicloud, {}),
]


@pytest.mark.parametrize(("handler", "fields"), OWNER_ONLY)
async def test_owner_only_commands(hass: HomeAssistant, entry, owner, handler, fields) -> None:
    entry.runtime_data.store.async_update_settings(access_level="owner_and_admins")
    admin = await _user(hass, "Admin", admin=True)
    with pytest.raises(Unauthorized):
        await call(hass, admin, handler, **fields)


@pytest.mark.parametrize(
    ("handler", "fields"),
    [
        (ws.ws_mfa_keys_list, {}),
        (ws.ws_mfa_keys_add, {"otp": TOUCH, "label": "Key"}),
        (ws.ws_mfa_keys_remove, {"public_id": KEY_ID}),
    ],
)
async def test_admins_manage_only_their_own_keys(
    hass: HomeAssistant, entry, owner, handler, fields
) -> None:
    admin = await _user(hass, "Admin", admin=True)
    with pytest.raises(Unauthorized):
        await call(hass, admin, handler, **fields)

    entry.runtime_data.store.async_update_settings(access_level="owner_and_admins")
    with pytest.raises(Unauthorized):
        await call(hass, admin, handler, **fields, user_id=owner.id)
    entry.runtime_data.mfa_guard.async_verify_touch = AsyncMock(
        return_value=YubicoReply(Outcome.VALID, "OK")
    )
    if handler is ws.ws_mfa_keys_remove:
        entry.runtime_data.store.async_add_mfa_key(KEY_ID, admin.id, "Key", "now")
    _result, error = await call(hass, admin, handler, **fields)
    assert error is None


async def test_add_list_and_remove_a_key(hass: HomeAssistant, entry, owner, audited) -> None:
    runtime = entry.runtime_data
    user = await _user(hass, "Family")
    runtime.mfa_guard.async_verify_touch = AsyncMock(return_value=YubicoReply(Outcome.VALID, "OK"))

    result, _ = await call(
        hass, owner, ws.ws_mfa_keys_add, otp=TOUCH, label=" Desk key ", user_id=user.id
    )
    assert [(key["public_id"], key["label"]) for key in result["keys"]] == [(KEY_ID, "Desk key")]
    result, _ = await call(hass, owner, ws.ws_mfa_keys_list, user_id=user.id)
    assert len(result["keys"]) == 1
    result, _ = await call(hass, owner, ws.ws_users_list)
    record = next(item for item in result["users"] if item["id"] == user.id)
    assert (record["mfa_key_count"], record["mfa_modules"]) == (1, ["totp"])

    _, error = await call(hass, owner, ws.ws_mfa_keys_remove, public_id=KEY_ID)
    assert error == "not_found"
    result, _ = await call(hass, owner, ws.ws_mfa_keys_remove, public_id=KEY_ID, user_id=user.id)
    assert result["keys"] == []

    logged = actions(entry)
    assert [item["action"] for item in logged] == ["mfa_key_added", "mfa_key_removed"]
    assert TOUCH not in repr(logged)


@pytest.mark.parametrize(
    ("otp", "reply", "expected"),
    [
        ("123456", None, "not_a_touch_code"),
        ("123456" + TOUCH, None, "not_a_touch_code"),
        (TOUCH, YubicoReply(Outcome.INVALID, "REPLAYED_OTP"), "touch_code_rejected"),
        (TOUCH, YubicoReply(Outcome.UNAVAILABLE, "timeout"), "touch_code_rejected"),
    ],
)
async def test_a_key_needs_an_accepted_touch(
    hass: HomeAssistant, entry, owner, otp: str, reply: YubicoReply | None, expected: str
) -> None:
    user = await _user(hass, "Family")
    entry.runtime_data.mfa_guard.async_verify_touch = AsyncMock(return_value=reply)
    _, error = await call(hass, owner, ws.ws_mfa_keys_add, otp=otp, label="Key", user_id=user.id)
    assert error == expected
    assert entry.runtime_data.store.data["mfa_touch_keys"] == {}


async def test_a_key_needs_the_authenticator_app(hass: HomeAssistant, entry, owner) -> None:
    user = await _user(hass, "Family", enroll=False)
    _, error = await call(hass, owner, ws.ws_mfa_keys_add, otp=TOUCH, label="Key", user_id=user.id)
    assert error == "authenticator_app_required"


async def test_a_key_belongs_to_one_user(hass: HomeAssistant, entry, owner) -> None:
    store = entry.runtime_data.store
    first, second = await _user(hass, "First"), await _user(hass, "Second")
    entry.runtime_data.mfa_guard.async_verify_touch = AsyncMock(
        return_value=YubicoReply(Outcome.VALID, "OK")
    )
    store.async_add_mfa_key(KEY_ID, first.id, "Key", "now")
    fields = {"otp": TOUCH, "label": "Key", "user_id": second.id}
    _, error = await call(hass, owner, ws.ws_mfa_keys_add, **fields)
    assert error == "key_in_use"

    # An account deleted in Home Assistant's own settings does not hold its key forever.
    await hass.auth.async_remove_user(first)
    _, error = await call(hass, owner, ws.ws_mfa_keys_add, **fields)
    assert error is None
    assert store.data["mfa_touch_keys"][KEY_ID]["user_id"] == second.id


@pytest.mark.parametrize("revoke", [None, True, False])
async def test_reset_mfa(hass: HomeAssistant, entry, owner, audited, revoke: bool | None) -> None:
    runtime = entry.runtime_data
    user = await _user(hass, "Family")
    await hass.auth.async_create_refresh_token(user, "https://example.com/")
    runtime.store.async_add_mfa_key(KEY_ID, user.id, "Key", "now")
    with patch.object(runtime.mfa_guard, "async_clear_user") as clear:
        fields = {} if revoke is None else {"revoke_sessions": revoke}
        result, _ = await call(hass, owner, ws.ws_users_reset_mfa, user_id=user.id, **fields)
    revoked = 0 if revoke is False else 1
    assert result == {"modules": ["totp"], "keys_removed": 1, "sessions_revoked": revoked}
    assert len(user.refresh_tokens) == 1 - revoked
    assert await hass.auth.async_get_enabled_mfa(user) == {}
    assert runtime.store.mfa_keys_for(user.id) == {}
    clear.assert_called_once_with(user.id)
    assert actions(entry) == [{"target_user_id": user.id, "action": "mfa_reset", **result}]


async def test_reset_mfa_unknown_user(hass: HomeAssistant, entry, owner) -> None:
    _, error = await call(hass, owner, ws.ws_users_reset_mfa, user_id="nobody")
    assert error == "user_not_found"


async def test_override_only_for_local_only_or_deactivated(
    hass: HomeAssistant, entry, owner, audited
) -> None:
    overrides = entry.runtime_data.store.data["mfa_overrides"]
    remote = await _user(hass, "Remote")
    tablet = await _user(hass, "Tablet", local_only=True)
    disabled = await _user(hass, "Disabled")
    await hass.auth.async_deactivate_user(disabled)

    for refused in (remote.id, owner.id):
        _, error = await call(
            hass, owner, ws.ws_users_set_mfa_override, user_id=refused, override="exempt"
        )
        assert error == "override_not_allowed"
    assert overrides == {}
    for allowed in (tablet.id, disabled.id):
        _, error = await call(
            hass, owner, ws.ws_users_set_mfa_override, user_id=allowed, override="required"
        )
        assert error is None
    assert overrides == {tablet.id: "required", disabled.id: "required"}
    await call(hass, owner, ws.ws_users_set_mfa_override, user_id=tablet.id, override=None)
    assert overrides == {disabled.id: "required"}
    assert [item["override"] for item in actions(entry)] == ["required", "required", None]


# Settings


async def test_touch_methods_need_working_credentials(
    hass: HomeAssistant, entry, owner, audited
) -> None:
    store = entry.runtime_data.store
    _, error = await call(hass, owner, ws.ws_settings_set, mfa_method="both")
    assert error == "mfa_settings_rejected"

    fields = {"mfa_method": "both", "yubico_client_id": "42", "yubico_api_key": API_KEY}
    with patch(CREDENTIAL_TEST, return_value="NO_SUCH_CLIENT"):
        _, error = await call(hass, owner, ws.ws_settings_set, **fields)
    assert error == "mfa_settings_rejected"
    assert store.settings["mfa_method"] == "totp_only"
    assert await entry.runtime_data.secrets.async_get("yubico_api_key") is None

    with patch(CREDENTIAL_TEST, return_value=None) as check:
        result, error = await call(hass, owner, ws.ws_settings_set, **fields)
    assert error is None
    assert check.call_args.args[1:] == ("42", API_KEY)
    assert store.settings["mfa_method"] == "both"
    assert "yubico_api_key" not in store.settings
    assert (result["yubico_api_key"], result["yubico_api_key_set"]) == (REDACTED_PLACEHOLDER, True)
    assert API_KEY not in repr(actions(entry))


async def test_credentials_in_use_cannot_be_cleared_but_other_saves_work_offline(
    hass: HomeAssistant, entry, owner
) -> None:
    with patch(CREDENTIAL_TEST, return_value=None):
        await call(
            hass, owner, ws.ws_settings_set,
            mfa_method="both", yubico_client_id="42", yubico_api_key=API_KEY,
        )  # fmt: skip
    _, error = await call(hass, owner, ws.ws_settings_set, yubico_api_key="")
    assert error == "mfa_settings_rejected"
    with patch(CREDENTIAL_TEST, return_value="timeout"):
        for change in ({"mfa_method": "either"}, {"mfa_hardening": "enforced"}, {"mfa_method": "totp_only"}):
            _, error = await call(hass, owner, ws.ws_settings_set, **change)
            assert error is None
    _, error = await call(hass, owner, ws.ws_settings_set, yubico_api_key="", yubico_client_id="")
    assert error is None
    assert entry.runtime_data.store.settings["yubico_client_id"] is None


async def test_hardening_needs_the_authenticator_module(hass: HomeAssistant, entry, owner) -> None:
    entry.runtime_data.mfa_guard.async_remove()
    _, error = await call(hass, owner, ws.ws_settings_set, mfa_hardening="enforced")
    assert error == "mfa_settings_rejected"


@pytest.mark.parametrize(
    "fields",
    [
        {"mfa_method": "none"},
        {"mfa_hardening": "on"},
        {"mfa_policy_scope": "everyone"},
        {"yubico_client_id": "abc"},
        {"yubico_api_key": "not base64!"},
    ],
)
def test_settings_schema_rejects_bad_values(fields: dict) -> None:
    import voluptuous as vol

    with pytest.raises(vol.Invalid):
        ws.ws_settings_set._ws_schema({"id": 1, "type": "ha_soc/settings/set", **fields})


async def test_a_stricter_policy_restarts_grace_periods(hass: HomeAssistant, entry, owner) -> None:
    store = entry.runtime_data.store
    store.data["mfa_grace_started"]["x"] = "2020-01-01T00:00:00+00:00"
    await call(hass, owner, ws.ws_settings_set, mfa_grace_period_days=5)
    assert "x" in store.data["mfa_grace_started"]
    await call(hass, owner, ws.ws_settings_set, mfa_policy="auto_deactivate")
    assert store.data["mfa_grace_started"] == {}


async def test_yubicloud_test_command(hass: HomeAssistant, entry, owner) -> None:
    result, _ = await call(hass, owner, ws.ws_mfa_test_yubicloud)
    assert result["reachable"] is False
    with patch(CREDENTIAL_TEST, return_value=None):
        result, _ = await call(hass, owner, ws.ws_mfa_test_yubicloud)
    assert result == {"ok": True, "reachable": True, "error": None}


async def test_dashboard_counts_follow_the_policy_state(hass: HomeAssistant, entry, owner) -> None:
    await _user(hass, "Enrolled")
    await _user(hass, "Plain", enroll=False)
    tablet = await _user(hass, "Tablet", enroll=False, local_only=True)
    entry.runtime_data.store.async_set_mfa_override(tablet.id, "exempt")
    result, _ = await call(hass, owner, ws.ws_dashboard_summary)
    # The owner has no MFA either.
    assert result["mfa_counts"] == {"enabled": 1, "disabled": 2, "exempt": 1}


# Detections


def _found(entry: MockConfigEntry, rule: str) -> list[dict[str, Any]]:
    table = entry.runtime_data.store.data["detections"]
    return [item for item in table.values() if item["rule_id"] == rule]


@pytest.mark.parametrize(("admin", "severity"), [(True, "high"), (False, "medium")])
async def test_mfa_removed(hass: HomeAssistant, entry, owner, admin: bool, severity: str) -> None:
    engine, store = entry.runtime_data.detections, entry.runtime_data.store
    user = await _user(hass, "Alex", admin=admin)
    store.async_add_mfa_key(KEY_ID, user.id, "Key", "now")
    await engine.async_run_pass()
    await engine.async_run_pass()
    assert _found(entry, "mfa_removed") == []

    await hass.auth.async_disable_user_mfa(user, "totp")
    await engine.async_run_pass()
    await engine.async_run_pass()
    (found,) = _found(entry, "mfa_removed")
    assert (found["severity"], found["user_id"]) == (severity, user.id)
    assert found["detail"] == {"removed": ["totp"], "remaining": ["touch_key"]}


async def test_removing_the_last_key_is_reported(hass: HomeAssistant, entry, owner) -> None:
    engine, store = entry.runtime_data.detections, entry.runtime_data.store
    user = await _user(hass, "Alex")
    store.async_add_mfa_key(KEY_ID, user.id, "Key", "now")
    await engine.async_run_pass()
    store.async_remove_mfa_keys(user.id)
    await engine.async_run_pass()
    (found,) = _found(entry, "mfa_removed")
    assert found["detail"]["removed"] == ["touch_key"]


async def test_a_module_that_is_not_loaded_is_not_a_removal(
    hass: HomeAssistant, entry, owner
) -> None:
    engine = entry.runtime_data.detections
    user = await _user(hass, "Alex")
    await engine.async_run_pass()
    with (
        patch.object(type(hass.auth), "auth_mfa_modules", []),
        patch.object(hass.auth, "async_get_enabled_mfa", return_value={}),
    ):
        await engine.async_run_pass()
    assert _found(entry, "mfa_removed") == []
    await hass.auth.async_disable_user_mfa(user, "totp")
    await engine.async_run_pass()
    assert len(_found(entry, "mfa_removed")) == 1


@pytest.mark.parametrize(
    ("rule", "severity"),
    [("mfa_lockout", "high"), ("mfa_code_reused", "medium"), ("mfa_touch_unavailable", "high")],
)
async def test_sign_in_events_become_detections(
    hass: HomeAssistant, entry, owner, rule: str, severity: str
) -> None:
    runtime = entry.runtime_data
    for _ in range(3):
        runtime.audit.async_log(rule, user_id=owner.id, ip="192.0.2.7", detail={"blocked": True})
    runtime.audit.async_log(rule, user_id=owner.id, detail={"result": "not_checked"})
    await runtime.detections.async_run_pass()
    (found,) = _found(entry, rule)
    assert (found["severity"], found["user_id"], found["ip"]) == (severity, owner.id, "192.0.2.7")
    assert "Owner" in found["title"]
