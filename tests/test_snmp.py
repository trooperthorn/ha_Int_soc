"""SNMPv3 control-plane and Probe policy tests."""
from datetime import timedelta
from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.const import HASSIO_USER_NAME
from homeassistant.core import Context, HomeAssistant
import homeassistant.util.dt as dt_util

from custom_components.ha_soc.const import (
    CONF_SNMP_AUTH_PASSPHRASE,
    CONF_SNMP_ENABLED,
    CONF_SNMP_LISTEN_ADDRESS,
    CONF_SNMP_PORT,
    CONF_SNMP_PRIV_PASSPHRASE,
    CONF_SNMP_USERNAME,
    DOMAIN,
)
from custom_components.ha_soc.snmp import (
    async_config_for_probe,
    async_snmp_status_for_panel,
    async_validate_listener_on_host,
    snmp_ip_address,
    validate_enabled_config,
    validate_snmp_passphrase,
    validate_snmp_username,
)
from custom_components.ha_soc.websocket_api import ws_settings_set

PROBE_SECRET = "unit-test-snmp-probe-secret"
AUTH_PASS = "AuthPassphrase-2026!"
PRIV_PASS = "PrivPassphrase-2026!"
# The test harness's mocked network adapter (pytest-homeassistant's mock_network).
HOST_ADDRESS = "10.10.10.10"
RUN_SCRIPT = Path("ha_soc_probe/rootfs/etc/services.d/ha_soc_probe_snmp/run")
APPARMOR_PROFILE = Path("ha_soc_probe/apparmor.txt")
ENABLED_SETTINGS = {
    CONF_SNMP_ENABLED: True,
    CONF_SNMP_LISTEN_ADDRESS: HOST_ADDRESS,
    CONF_SNMP_PORT: 161,
    CONF_SNMP_USERNAME: "solarwinds_sem",
}


def _function_body(script: str, name: str) -> str:
    """The body of a top-level shell function in the run script."""
    start = script.index(f"\n{name}() {{\n")
    return script[start : script.index("\n}\n", start)]


def _owner_connection() -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=True, id="owner1")
    return connection


@pytest.fixture
async def supervisor_user(hass: HomeAssistant):
    return await hass.auth.async_create_system_user(
        HASSIO_USER_NAME, group_ids=[GROUP_ID_ADMIN]
    )


@pytest.fixture
async def supervisor_entry(hass: HomeAssistant, supervisor_user) -> MockConfigEntry:
    with patch("custom_components.ha_soc.probe.is_hassio", return_value=True):
        entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def test_snmp_validators_reject_weak_or_wildcard_values() -> None:
    assert snmp_ip_address("192.168.30.3") == "192.168.30.3"
    assert validate_snmp_username("solarwinds_sem") == "solarwinds_sem"
    assert validate_snmp_passphrase(AUTH_PASS) == AUTH_PASS
    assert snmp_ip_address("2001:db8::10") == "2001:db8::10"
    for value in ("0.0.0.0", "::", "host.example.lan", "udp:127.0.0.1:161"):
        with pytest.raises(vol.Invalid):
            snmp_ip_address(value)
    # snmpd's udp6:[addr]:port endpoint and the Probe's check carry no zone index,
    # and a link-local address cannot be bound without one.
    for value in ("fe80::1", "fe80::b94c:5bef:ad2b:31e5%enp89s0", "fd00::1%eth0"):
        with pytest.raises(vol.Invalid, match="link-local or zone-scoped"):
            snmp_ip_address(value)
    with pytest.raises(vol.Invalid):
        validate_snmp_username("bad user")
    with pytest.raises(vol.Invalid):
        validate_snmp_passphrase("too-short")


def test_enabled_config_requires_distinct_complete_authpriv() -> None:
    settings = {
        CONF_SNMP_ENABLED: True,
        CONF_SNMP_LISTEN_ADDRESS: "192.168.30.3",
        CONF_SNMP_PORT: 161,
        CONF_SNMP_USERNAME: "solarwinds_sem",
    }
    with pytest.raises(vol.Invalid):
        validate_enabled_config(settings, {})
    with pytest.raises(vol.Invalid):
        validate_enabled_config(
            settings,
            {
                CONF_SNMP_AUTH_PASSPHRASE: AUTH_PASS,
                CONF_SNMP_PRIV_PASSPHRASE: AUTH_PASS,
            },
        )
    validate_enabled_config(
        settings,
        {
            CONF_SNMP_AUTH_PASSPHRASE: AUTH_PASS,
            CONF_SNMP_PRIV_PASSPHRASE: PRIV_PASS,
        },
    )


async def test_disabled_config_never_transmits_dormant_secrets(
    supervisor_entry: MockConfigEntry,
) -> None:
    runtime = supervisor_entry.runtime_data
    await runtime.secrets.async_set(CONF_SNMP_AUTH_PASSPHRASE, AUTH_PASS)
    await runtime.secrets.async_set(CONF_SNMP_PRIV_PASSPHRASE, PRIV_PASS)
    config = await async_config_for_probe(runtime.store.settings, runtime.secrets)
    assert config["enabled"] is False
    assert config["auth_passphrase"] is None
    assert config["priv_passphrase"] is None


async def test_probe_receives_credentials_only_on_generation_change(
    hass: HomeAssistant, supervisor_entry: MockConfigEntry, supervisor_user
) -> None:
    runtime = supervisor_entry.runtime_data
    runtime.store.async_update_settings(
        **{
            CONF_SNMP_ENABLED: True,
            CONF_SNMP_LISTEN_ADDRESS: "192.168.30.3",
            CONF_SNMP_PORT: 161,
            CONF_SNMP_USERNAME: "solarwinds_sem",
        }
    )
    await runtime.secrets.async_set(CONF_SNMP_AUTH_PASSPHRASE, AUTH_PASS)
    await runtime.secrets.async_set(CONF_SNMP_PRIV_PASSPHRASE, PRIV_PASS)
    context = Context(user_id=supervisor_user.id)

    first = await hass.services.async_call(
        DOMAIN,
        "poll_snmp_config",
        {"generation": "", "probe_secret": PROBE_SECRET},
        blocking=True,
        return_response=True,
        context=context,
    )
    assert first["enabled"] is True
    assert first["auth_protocol"] == "SHA-256"
    assert first["privacy_protocol"] == "AES-128"
    assert first["auth_passphrase"] == AUTH_PASS
    assert first["priv_passphrase"] == PRIV_PASS

    unchanged = await hass.services.async_call(
        DOMAIN,
        "poll_snmp_config",
        {"generation": first["generation"], "probe_secret": PROBE_SECRET},
        blocking=True,
        return_response=True,
        context=context,
    )
    assert unchanged == {"enabled": True, "generation": first["generation"]}


async def test_invalid_stored_config_is_served_as_disabled(
    hass: HomeAssistant, supervisor_entry: MockConfigEntry, supervisor_user
) -> None:
    """Regression: an enabled configuration that no longer validates made the
    poll handler raise, HA answered HTTP 400, and the Probe kept serving the
    last credentials it had applied with nothing in the panel."""
    runtime = supervisor_entry.runtime_data
    runtime.store.async_update_settings(**ENABLED_SETTINGS)
    # The privacy passphrase is missing, as after a restored or reset secret store.
    await runtime.secrets.async_set(CONF_SNMP_AUTH_PASSPHRASE, AUTH_PASS)

    response = await hass.services.async_call(
        DOMAIN,
        "poll_snmp_config",
        {"generation": "", "probe_secret": PROBE_SECRET},
        blocking=True,
        return_response=True,
        context=Context(user_id=supervisor_user.id),
    )
    assert response["enabled"] is False
    assert response["auth_passphrase"] is None
    assert response["priv_passphrase"] is None
    assert len(response["generation"]) == 64

    view, config_error = await async_snmp_status_for_panel(
        runtime.store.settings, None, runtime.secrets
    )
    assert view is None
    assert "cannot be enabled" in config_error


async def test_status_view_marks_pending_and_stale(supervisor_entry: MockConfigEntry) -> None:
    """The panel showed a report from days earlier as the current state."""
    runtime = supervisor_entry.runtime_data
    runtime.store.async_update_settings(**ENABLED_SETTINGS)
    await runtime.secrets.async_set(CONF_SNMP_AUTH_PASSPHRASE, AUTH_PASS)
    await runtime.secrets.async_set(CONF_SNMP_PRIV_PASSPHRASE, PRIV_PASS)
    config = await async_config_for_probe(runtime.store.settings, runtime.secrets)
    now = dt_util.utcnow()

    fresh = {
        "enabled": True,
        "running": True,
        "generation": config["generation"],
        "reported_at": now.isoformat(),
    }
    view, config_error = await async_snmp_status_for_panel(
        runtime.store.settings, fresh, runtime.secrets, now=now
    )
    assert config_error is None
    assert view["pending"] is False
    assert view["stale"] is False

    old = {
        **fresh,
        "generation": "a" * 64,
        "reported_at": (now - timedelta(minutes=30)).isoformat(),
    }
    view, _ = await async_snmp_status_for_panel(
        runtime.store.settings, old, runtime.secrets, now=now
    )
    assert view["pending"] is True
    assert view["stale"] is True

    # SNMP off and nothing running: an old report is not expected to change.
    runtime.store.async_update_settings(**{CONF_SNMP_ENABLED: False})
    view, _ = await async_snmp_status_for_panel(
        runtime.store.settings,
        {**old, "enabled": False, "running": False},
        runtime.secrets,
        now=now,
    )
    assert view["stale"] is False


async def test_listener_must_be_assigned_to_a_host_adapter(hass: HomeAssistant) -> None:
    await async_validate_listener_on_host(hass, HOST_ADDRESS)
    with pytest.raises(vol.Invalid, match="not assigned to any network interface"):
        await async_validate_listener_on_host(hass, "192.0.2.10")


def _adapter(address: str) -> dict:
    return {"name": "eth0", "ipv4": [{"address": address, "network_prefix": 24}], "ipv6": []}


async def test_listener_check_reloads_adapters_once_on_a_miss(hass: HomeAssistant) -> None:
    """Core reads the adapter list once at startup, so an address added since
    (a new DHCP lease, a second interface) is only seen after a reload."""
    get_adapters = AsyncMock(side_effect=[[_adapter(HOST_ADDRESS)], [_adapter("192.0.2.10")]])
    reload_adapters = AsyncMock()
    with (
        patch("homeassistant.components.network.async_get_adapters", get_adapters),
        patch(
            "homeassistant.components.network.async_reload_adapters", reload_adapters, create=True
        ),
    ):
        await async_validate_listener_on_host(hass, "192.0.2.10")
    reload_adapters.assert_awaited_once_with(hass)

    # An unreadable adapter list leaves the decision to the Probe's own check.
    with patch(
        "homeassistant.components.network.async_get_adapters",
        AsyncMock(side_effect=OSError("netlink unavailable")),
    ):
        await async_validate_listener_on_host(hass, "192.0.2.10")


async def test_settings_set_rejects_a_listener_the_host_does_not_carry(
    hass: HomeAssistant, supervisor_entry: MockConfigEntry
) -> None:
    runtime = supervisor_entry.runtime_data
    await runtime.secrets.async_set(CONF_SNMP_AUTH_PASSPHRASE, AUTH_PASS)
    await runtime.secrets.async_set(CONF_SNMP_PRIV_PASSPHRASE, PRIV_PASS)
    connection = _owner_connection()
    ws_settings_set(
        hass,
        connection,
        {
            "id": 1,
            "type": "ha_soc/settings/set",
            **ENABLED_SETTINGS,
            CONF_SNMP_LISTEN_ADDRESS: "192.0.2.10",
        },
    )
    await hass.async_block_till_done()

    assert connection.async_handle_exception.called
    assert "not assigned" in str(connection.async_handle_exception.call_args[0][1])
    assert runtime.store.settings.get(CONF_SNMP_ENABLED) is not True

    connection = _owner_connection()
    ws_settings_set(hass, connection, {"id": 2, "type": "ha_soc/settings/set", **ENABLED_SETTINGS})
    await hass.async_block_till_done()
    assert not connection.async_handle_exception.called
    assert runtime.store.settings[CONF_SNMP_ENABLED] is True
    result = connection.send_result.call_args[0][1]
    assert result["snmp_config_error"] is None


async def test_masked_snmp_passphrases_round_trip_unchanged(
    hass: HomeAssistant, supervisor_entry: MockConfigEntry
) -> None:
    """settings/get masks a set secret as the placeholder, and the API says sending
    it back means "unchanged"; the SNMP keys used to fail the passphrase schema."""
    runtime = supervisor_entry.runtime_data
    await runtime.secrets.async_set(CONF_SNMP_AUTH_PASSPHRASE, AUTH_PASS)
    await runtime.secrets.async_set(CONF_SNMP_PRIV_PASSPHRASE, PRIV_PASS)
    schema = ws_settings_set._ws_schema

    msg = schema(
        {
            "id": 1,
            "type": "ha_soc/settings/set",
            CONF_SNMP_AUTH_PASSPHRASE: "[redacted]",
            CONF_SNMP_PRIV_PASSPHRASE: "[redacted]",
            "scanner_enabled": False,
        }
    )
    connection = _owner_connection()
    ws_settings_set(hass, connection, msg)
    await hass.async_block_till_done()

    assert not connection.async_handle_exception.called
    assert await runtime.secrets.async_get(CONF_SNMP_AUTH_PASSPHRASE) == AUTH_PASS
    assert await runtime.secrets.async_get(CONF_SNMP_PRIV_PASSPHRASE) == PRIV_PASS
    assert runtime.store.settings["scanner_enabled"] is False

    # The policy message survives instead of a generic "not a valid value".
    with pytest.raises(vol.Invalid, match="20-128 characters"):
        schema({"id": 2, "type": "ha_soc/settings/set", CONF_SNMP_PRIV_PASSPHRASE: "too-short"})


async def test_snmp_status_ingest_is_bounded_and_non_secret(
    hass: HomeAssistant, supervisor_entry: MockConfigEntry, supervisor_user
) -> None:
    await hass.services.async_call(
        DOMAIN,
        "ingest_probe_result",
        {
            "snmp_status": {
                "enabled": True,
                "running": True,
                "generation": "a" * 64,
                "listen_address": "192.168.30.3",
                "port": 161,
            },
            "probe_secret": PROBE_SECRET,
        },
        blocking=True,
        context=Context(user_id=supervisor_user.id),
    )
    status = supervisor_entry.runtime_data.store.data["snmp_status"]
    assert status["running"] is True
    assert status["reported_at"]
    assert "passphrase" not in repr(status)


def test_probe_policy_has_no_community_or_write_access() -> None:
    script = Path("ha_soc_probe/rootfs/etc/services.d/ha_soc_probe_snmp/run").read_text()
    assert "rouser ${username} priv -V haSocReadOnly" in script
    assert "SHA-256" in script
    assert 'createUser %s SHA-256 "%s" AES "%s"' in script
    assert "rwuser" not in script
    assert "rocommunity" not in script
    assert "rwcommunity" not in script
    assert "view haSocReadOnly included .1.3.6.1.2.1.25.2" in script
    assert "view haSocReadOnly included .1.3.6.1.2.1.25 " not in script


def test_persistent_directory_stays_root_owned_with_daemon_group() -> None:
    """Regression: a daemon-owned directory or store made every credential
    generation after the first fail with Permission denied when the supervisor
    script tried to replace persistent/snmpd.conf. snmpd itself chowns the
    directory at every start, so the reclaim cannot happen only once."""
    script = Path("ha_soc_probe/rootfs/etc/services.d/ha_soc_probe_snmp/run").read_text()
    assert 'chown root:ha_soc_snmp "${PERSIST_DIR}"' in script
    assert 'chown root:ha_soc_snmp "${PERSIST_DIR}/snmpd.conf"' in script
    assert 'chmod 770 "${PERSIST_DIR}"' in script
    assert 'chmod 660 "${PERSIST_DIR}/snmpd.conf"' in script
    assert "chown ha_soc_snmp:ha_soc_snmp" not in script


def test_snmpd_starts_with_a_minimal_environment() -> None:
    """The base image ships no MIB texts and every view is a numeric OID, and the
    privilege-dropped daemon has no use for the add-on's Supervisor token."""
    body = _function_body(RUN_SCRIPT.read_text(), "start_agent")
    assert 'env -i PATH="${PATH' in body
    assert 'MIBS=""' in body
    assert "SUPERVISOR_TOKEN" not in body


def test_supervisor_never_signals_to_test_liveness() -> None:
    """Regression: once snmpd dropped to ha_soc_snmp, root's `kill -0` failed
    with EPERM (no CAP_KILL in the profile), the supervisor read that as an
    exit and waited on the live daemon forever: one poll per container life."""
    script = RUN_SCRIPT.read_text()
    assert "kill -0" not in script
    assert 'cat "/proc/${pid}/comm"' in _function_body(script, "agent_alive")
    assert re.search(r"^\s*capability kill,\s*$", APPARMOR_PROFILE.read_text(), re.MULTILINE)
    # No `wait` on an snmpd that may still be running.
    stop = _function_body(script, "stop_agent")
    assert stop.index("did not stop") < stop.index('wait "${SNMPD_PID}"')


def test_persistent_store_is_reclaimed_before_every_start_and_delete() -> None:
    """Regression: snmpd rewrites its store as a daemon-owned 0600 file, root
    could not read it at the next start, and the agent came up with no USM user."""
    script = RUN_SCRIPT.read_text()
    for name in ("start_agent", "restart_from_disk", "clear_agent_files"):
        assert "reclaim_persistent_store" in _function_body(script, name), name
    # A store snmpd rewrote without its user is not started from; the
    # credentials are fetched again instead.
    assert "grep -qE '^(usmUser|createUser) '" in _function_body(script, "restart_from_disk")
    entry = _function_body(script, "reclaim_entry")
    # Never chown through a link the daemon account could have planted.
    assert entry.index('[ -L "${path}" ]') < entry.index("chown")
    assert 'stat -c %h "${path}"' in entry


def test_listener_check_has_no_early_exit_pipe() -> None:
    """`ip | ... | grep -Fxq` under pipefail could fail when grep matched early."""
    script = RUN_SCRIPT.read_text()
    assert "grep -Fxq" not in script
    assert "assigned=$(ip -o addr show" in _function_body(script, "address_assigned")


def test_rejected_generation_is_retried_on_a_backoff() -> None:
    """A rejection used to resend both passphrases on every 30-second poll."""
    script = RUN_SCRIPT.read_text()
    poll = _function_body(script, "poll_generation")
    assert "SEEN_GENERATION" in poll
    assert "CURRENT_GENERATION" in poll
    assert "RETRY_MAX_SECONDS=300" in script
    assert "STATUS_HEARTBEAT_SECONDS=300" in script
