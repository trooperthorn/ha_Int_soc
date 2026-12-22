"""Tests for access_policy.py and the ha_soc/access/* commands.

What matters most: nothing changes before the owner applies the exact plan
that was reviewed, the file can never touch the owner or grant
administrator, and the generated provider list always keeps password sign-in.
"""
from __future__ import annotations

import asyncio
import os
from ipaddress import ip_address, ip_network
from unittest.mock import MagicMock

import pytest
import yaml
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.auth.providers import homeassistant as auth_ha
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.util.yaml import load_yaml
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ha_soc import access_policy as ap
from custom_components.ha_soc import websocket_api as wa
from custom_components.ha_soc.const import ACCESS_LEVEL_OWNER_AND_ADMINS, DOMAIN

ISOLATED_CONFIG_DIR = True

USER_ID = "0123456789ab4def8123456789abcdef"

ADDRESS_KIOSK = """\
version: 1
kiosks:
  - name: Hall panel
    user: Hall Kiosk
    sign_in: trusted_address
    address: 192.168.50.20
"""
ISSUED_KIOSK = """\
version: 1
kiosks:
  - name: Kitchen tablet
    user: Kitchen Kiosk
    sign_in: password
"""


@pytest.fixture
async def entry(hass: HomeAssistant):
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    audit = config_entry.runtime_data.audit
    audit.async_log = MagicMock(wraps=audit.async_log)
    return config_entry


@pytest.fixture
async def owner(hass: HomeAssistant):
    user = await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    user.is_owner = True
    return user


@pytest.fixture
async def password_provider(hass: HomeAssistant):
    """A manager with core's real password provider, as on every install."""
    hass.auth = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    return auth_ha.async_get_provider(hass)


async def _call(hass, handler, user, msg_type, **payload) -> MagicMock:
    connection = MagicMock()
    connection.user = user
    handler(hass, connection, {"id": 1, "type": msg_type, **payload})
    for _ in range(300):
        await hass.async_block_till_done()
        if connection.send_result.called or connection.send_error.called:
            await hass.async_block_till_done()
            return connection
        await asyncio.sleep(0.01)
    raise AssertionError(f"no reply to {msg_type}")


def _result(connection: MagicMock) -> dict:
    assert connection.send_result.called, connection.send_error.call_args
    return connection.send_result.call_args[0][1]


def _error(connection: MagicMock) -> str:
    assert connection.send_error.called
    return connection.send_error.call_args[0][1]


def _write(hass: HomeAssistant, text: str, relative: str = ap.POLICY_FILE) -> str:
    path = hass.config.path(*relative.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(text)
    return path


async def _get(hass, owner) -> dict:
    return _result(await _call(hass, wa.ws_access_policy_get, owner, "ha_soc/access/get"))


async def _apply(hass, owner, review_id) -> MagicMock:
    return await _call(
        hass, wa.ws_access_policy_apply, owner, "ha_soc/access/apply", review_id=review_id
    )


async def _user(hass, name):
    return next((u for u in await hass.auth.async_get_users() if u.name == name), None)


def _audited(entry, category) -> list[dict]:
    calls = entry.runtime_data.audit.async_log.call_args_list
    return [call.kwargs["detail"] for call in calls if call.args[0] == category]


# --- access ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("handler", "payload"),
    [
        (wa.ws_access_policy_get, {}),
        (wa.ws_access_policy_save, {"content": ADDRESS_KIOSK, "expected_sha256": None}),
        (wa.ws_access_policy_apply, {"review_id": "0" * 64}),
        (wa.ws_access_policy_issue_password, {"kiosk": "Kitchen tablet"}),
    ],
)
async def test_every_command_is_owner_only(hass, entry, owner, handler, payload) -> None:
    entry.runtime_data.store.settings["access_level"] = ACCESS_LEVEL_OWNER_AND_ADMINS
    admin = await hass.auth.async_create_user("Admin2", group_ids=[GROUP_ID_ADMIN])
    connection = MagicMock()
    connection.user = admin
    with pytest.raises(Unauthorized):
        handler(hass, connection, {"id": 1, "type": "x", **payload})


# --- review, then apply ----------------------------------------------------


async def test_no_file_means_no_actions(hass, entry, owner) -> None:
    state = await _get(hass, owner)
    assert state["exists"] is False
    assert state["actions"] == [] and state["errors"] == []
    assert state["provider"]["status"] == "not_needed"
    assert ap.parse_policy(state["template"]).errors == []


async def test_review_changes_nothing_and_apply_does(hass, entry, owner) -> None:
    _write(hass, ADDRESS_KIOSK)
    state = await _get(hass, owner)

    assert [a["action"] for a in state["actions"]] == ["create_user", "write_auth_providers"]
    assert await _user(hass, "Hall Kiosk") is None
    assert not os.path.exists(hass.config.path(*ap.PROVIDERS_FILE.split("/")))

    result = _result(await _apply(hass, owner, state["review_id"]))

    kiosk = await _user(hass, "Hall Kiosk")
    assert kiosk.local_only is True
    assert [g.id for g in kiosk.groups] == [GROUP_ID_USER]
    assert result["actions"] == []
    assert result["provider"]["status"] == "not_included"
    assert len(_audited(entry, ap.AUDIT_CATEGORY_APPLIED)) == 1


async def test_apply_refuses_a_plan_that_was_not_reviewed(hass, entry, owner) -> None:
    _write(hass, ADDRESS_KIOSK)
    state = await _get(hass, owner)
    _write(hass, ADDRESS_KIOSK.replace(".20", ".21"))

    assert _error(await _apply(hass, owner, state["review_id"])) == ap.ERR_CONFLICT
    assert await _user(hass, "Hall Kiosk") is None


async def test_apply_refuses_when_an_account_changed_since_review(hass, entry, owner) -> None:
    guest = await hass.auth.async_create_user("Guest", group_ids=[GROUP_ID_USER])
    _write(hass, "version: 1\naccounts:\n  - user: Guest\n    group: read_only\n")
    state = await _get(hass, owner)
    await hass.auth.async_update_user(guest, group_ids=[GROUP_ID_ADMIN])

    assert _error(await _apply(hass, owner, state["review_id"])) == ap.ERR_CONFLICT
    assert [g.id for g in guest.groups] == [GROUP_ID_ADMIN]


async def test_account_settings_are_applied(hass, entry, owner) -> None:
    guest = await hass.auth.async_create_user("Guest", group_ids=[GROUP_ID_USER])
    token = await hass.auth.async_create_refresh_token(guest, "https://client.example/")
    _write(
        hass,
        "version: 1\naccounts:\n  - user: Guest\n    active: false\n"
        "    local_only: true\n    group: read_only\n",
    )
    state = await _get(hass, owner)
    assert state["actions"][0]["changes"] == {
        "active": [True, False],
        "group": ["users", "read_only"],
        "local_only": [False, True],
    }
    _result(await _apply(hass, owner, state["review_id"]))

    assert guest.is_active is False and guest.local_only is True
    assert [g.id for g in guest.groups] == [GROUP_ID_READ_ONLY]
    assert token.id not in guest.refresh_tokens


async def test_an_account_can_be_named_by_id(hass, entry, owner) -> None:
    guest = await hass.auth.async_create_user("Guest", group_ids=[GROUP_ID_USER])
    _write(hass, f"version: 1\naccounts:\n  - user: {guest.id}\n    local_only: true\n")
    state = await _get(hass, owner)
    assert state["actions"][0]["user_id"] == guest.id


# --- refusals --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("version: 1\naccounts:\n  - user: Owner\n    active: false\n", "owner"),
        ("version: 1\naccounts:\n  - user: Guest\n    group: administrators\n", "administrator"),
        ("version: 1\naccounts:\n  - user: Nobody\n    active: false\n", "No account"),
        ("version: 1\naccounts:\n  - user: Twin\n    active: false\n", "More than one"),
        (ADDRESS_KIOSK.replace("Hall Kiosk", "Admin2"), "administrator"),
        (ADDRESS_KIOSK.replace("Hall Kiosk", f"'{'0' * 32}'"), "No account"),
        (ADDRESS_KIOSK + "accounts:\n  - user: Hall Kiosk\n    local_only: false\n", "local-only"),
        (ADDRESS_KIOSK.replace("192.168.50.20", "192.168.50.0/24"), "one address"),
        (ADDRESS_KIOSK.replace("192.168.50.20", "8.8.8.8"), "private"),
        (ADDRESS_KIOSK.replace("192.168.50.20", "172.30.32.2"), "Supervisor"),
        (ADDRESS_KIOSK.replace("192.168.50.20", "127.0.0.1"), "private"),
        (ADDRESS_KIOSK.replace("    address: 192.168.50.20\n", ""), "address"),
        (ISSUED_KIOSK + "    address: 192.168.50.20\n", "address"),
        (ISSUED_KIOSK + "    password: hunter2\n", "password"),
        (ADDRESS_KIOSK + ADDRESS_KIOSK.split("kiosks:\n")[1], "more than once"),
        (ADDRESS_KIOSK.replace("version: 1", "version: 2"), "version"),
        (ADDRESS_KIOSK + "kiosks: []\n", "Duplicate key"),
        ("kiosks: [", ""),
        ("- a\n- b\n", "mapping"),
        ("version: 1\nkiosks: !include other.yaml\n", ""),
    ],
)
async def test_bad_policy_is_refused(hass, entry, owner, text, expected) -> None:
    await hass.auth.async_create_user("Guest", group_ids=[GROUP_ID_USER])
    await hass.auth.async_create_user("Admin2", group_ids=[GROUP_ID_ADMIN])
    for _ in range(2):
        await hass.auth.async_create_user("Twin", group_ids=[GROUP_ID_USER])
    before = len(await hass.auth.async_get_users())
    _write(hass, text)

    state = await _get(hass, owner)

    assert state["errors"], state
    assert expected.lower() in " ".join(state["errors"]).lower()
    assert state["actions"] == [] and state["review_id"] is None
    assert _error(await _apply(hass, owner, "0" * 64)) == ap.ERR_INVALID
    assert len(await hass.auth.async_get_users()) == before


async def test_an_error_never_echoes_a_password(hass, entry, owner) -> None:
    _write(hass, ISSUED_KIOSK + "    password: hunter2\n")
    state = await _get(hass, owner)
    assert "hunter2" not in " ".join(state["errors"])


async def test_an_address_that_is_a_trusted_proxy_is_refused(hass, entry, owner) -> None:
    hass.http = MagicMock(trusted_proxies=[ip_network("192.168.50.20/32")])
    _write(hass, ADDRESS_KIOSK)
    assert "proxy" in " ".join((await _get(hass, owner))["errors"])


async def test_a_symlinked_policy_is_refused(hass, entry, owner, tmp_path) -> None:
    target = tmp_path / "elsewhere.yaml"
    target.write_text(ADDRESS_KIOSK)
    path = hass.config.path(*ap.POLICY_FILE.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.symlink(target, path)
    state = await _get(hass, owner)
    assert state["errors"] and state["review_id"] is None


# --- generated auth providers ----------------------------------------------


async def _applied(hass, owner) -> list[dict]:
    state = await _get(hass, owner)
    _result(await _apply(hass, owner, state["review_id"]))
    with open(hass.config.path(*ap.PROVIDERS_FILE.split("/")), encoding="utf-8") as file:
        return yaml.safe_load(file)


async def test_core_accepts_the_generated_file_and_signs_only_the_kiosk_in(
    hass, entry, owner
) -> None:
    _write(hass, ADDRESS_KIOSK)
    providers = await _applied(hass, owner)
    kiosk = await _user(hass, "Hall Kiosk")

    assert [p["type"] for p in providers] == ["trusted_networks", "homeassistant"]
    manager = await auth_manager_from_config(hass, providers, [])
    trusted = manager.get_auth_providers("trusted_networks")[0]
    trusted.store = hass.auth._store

    assert trusted.async_can_start_login({"ip_address": ip_address("192.168.50.20")})
    assert not trusted.async_can_start_login({"ip_address": ip_address("192.168.50.21")})
    flow = await trusted.async_login_flow({"ip_address": ip_address("192.168.50.20")})
    outcome = await flow.async_step_init()
    assert outcome["data"] == {"user": kiosk.id}


@pytest.mark.parametrize("address", ["fd00::50", "fd00::", "192.168.50.20"])
async def test_core_yaml_loader_reads_the_address_keys(hass, address) -> None:
    path = _write(hass, ap.render_auth_providers({address: USER_ID}), ap.PROVIDERS_FILE)
    providers = await hass.async_add_executor_job(load_yaml, path)
    manager = await auth_manager_from_config(hass, providers, [])
    trusted = manager.get_auth_providers("trusted_networks")[0]
    assert trusted.trusted_users == {ip_network(address): [USER_ID]}


async def test_removing_the_last_kiosk_keeps_a_loadable_file(hass, entry, owner) -> None:
    _write(hass, ADDRESS_KIOSK)
    await _applied(hass, owner)
    _write(hass, "version: 1\n")
    assert await _applied(hass, owner) == [{"type": "homeassistant"}]


async def test_provider_status_follows_include_then_restart(hass, entry, owner) -> None:
    _write(hass, ADDRESS_KIOSK)
    providers = await _applied(hass, owner)
    assert (await _get(hass, owner))["provider"]["status"] == "not_included"

    _write(
        hass,
        f"homeassistant:\n  name: Home\n  auth_providers: !include {ap.PROVIDERS_FILE}\n"
        "automation: !include automations.yaml\n",
        "configuration.yaml",
    )
    assert (await _get(hass, owner))["provider"]["status"] == "restart_required"

    manager = await auth_manager_from_config(hass, providers, [])
    hass.auth._providers = manager._providers
    assert (await _get(hass, owner))["provider"]["status"] == "active"


async def test_providers_that_would_be_dropped_are_named(hass, entry, owner) -> None:
    manager = await auth_manager_from_config(
        hass,
        [
            {"type": "homeassistant"},
            {"type": "trusted_networks", "trusted_networks": ["10.9.0.0/24"]},
        ],
        [],
    )
    hass.auth._providers = manager._providers
    _write(hass, ADDRESS_KIOSK)
    warnings = " ".join((await _get(hass, owner))["warnings"])
    assert "10.9.0.0/24" in warnings


async def test_app_network_address_warns(hass, entry, owner) -> None:
    _write(hass, ADDRESS_KIOSK.replace("192.168.50.20", "172.30.33.7"))
    state = await _get(hass, owner)
    assert state["errors"] == []
    assert "app" in " ".join(state["warnings"])


async def test_mfa_auto_deactivation_is_warned_about(hass, entry, owner) -> None:
    entry.runtime_data.store.settings.update(
        mfa_policy="auto_deactivate", mfa_exempt_local_only=False, mfa_policy_scope="all_users"
    )
    _write(hass, ISSUED_KIOSK)
    assert "MFA" in " ".join((await _get(hass, owner))["warnings"])


# --- saving ----------------------------------------------------------------


async def _save(hass, owner, content, expected) -> MagicMock:
    return await _call(
        hass,
        wa.ws_access_policy_save,
        owner,
        "ha_soc/access/save",
        content=content,
        expected_sha256=expected,
    )


async def test_save_creates_then_guards_the_file(hass, entry, owner) -> None:
    state = _result(await _save(hass, owner, ADDRESS_KIOSK, None))
    assert state["content"] == ADDRESS_KIOSK
    path = hass.config.path(*ap.POLICY_FILE.split("/"))
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert await _user(hass, "Hall Kiosk") is None

    assert _error(await _save(hass, owner, ISSUED_KIOSK, None)) == ap.ERR_CONFLICT
    assert _error(await _save(hass, owner, "version: 1\nx: 1\n", state["sha256"])) == ap.ERR_INVALID
    assert (await _get(hass, owner))["content"] == ADDRESS_KIOSK
    assert len(_audited(entry, ap.AUDIT_CATEGORY_WRITE)) == 1


# --- kiosk passwords -------------------------------------------------------


async def _issue(hass, owner, kiosk="Kitchen tablet") -> MagicMock:
    return await _call(
        hass, wa.ws_access_policy_issue_password, owner, "ha_soc/access/issue_password", kiosk=kiosk
    )


async def test_issued_password_signs_in_and_rotation_replaces_it(
    hass, password_provider, entry
) -> None:
    owner = await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    owner.is_owner = True
    _write(hass, ISSUED_KIOSK)
    assert _error(await _issue(hass, owner)) == ap.ERR_NOT_APPLIED

    state = await _get(hass, owner)
    _result(await _apply(hass, owner, state["review_id"]))
    first = _result(await _issue(hass, owner))
    await password_provider.async_validate_login(first["username"], first["password"])
    kiosk = await _user(hass, "Kitchen Kiosk")
    assert [c.auth_provider_type for c in kiosk.credentials] == ["homeassistant"]

    token = await hass.auth.async_create_refresh_token(kiosk, "https://client.example/")
    second = _result(await _issue(hass, owner))
    assert second["username"] == first["username"]
    assert token.id not in kiosk.refresh_tokens
    with pytest.raises(auth_ha.InvalidAuth):
        await password_provider.async_validate_login(first["username"], first["password"])

    audit = str(entry.runtime_data.audit.async_log.call_args_list)
    assert first["password"] not in audit and second["password"] not in audit


async def test_password_refused_when_the_username_is_taken(hass, password_provider, entry) -> None:
    owner = await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    owner.is_owner = True
    await password_provider.async_add_auth("kitchen_kiosk", "someone-else")
    _write(hass, ISSUED_KIOSK)
    state = await _get(hass, owner)
    _result(await _apply(hass, owner, state["review_id"]))

    assert _error(await _issue(hass, owner)) == "username_taken"
    await password_provider.async_validate_login("kitchen_kiosk", "someone-else")


async def test_password_refused_for_unknown_and_trusted_kiosks(hass, entry, owner) -> None:
    _write(hass, ADDRESS_KIOSK)
    assert _error(await _issue(hass, owner, "Nope")) == ap.ERR_NOT_FOUND
    assert _error(await _issue(hass, owner, "Hall panel")) == ap.ERR_NOT_FOUND
