"""Custom WebSocket API: the single surface the frontend panel talks to.

Every command is gated by @require_soc_access, with owner-only tiers on top;
the access model and audit rules are in docs/security.md.
"""
from __future__ import annotations

import ipaddress
import logging
import re
from functools import wraps
from typing import Any

import voluptuous as vol
import homeassistant.util.dt as dt_util
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import config_ledger, dashboard_files, grc_controls, ssh_devices, terminal
from .access_policy import (
    AUDIT_CATEGORY_APPLIED as ACCESS_AUDIT_APPLIED,
)
from .access_policy import (
    AUDIT_CATEGORY_WRITE as ACCESS_AUDIT_WRITE,
)
from .access_policy import (
    ERR_FAILED as ACCESS_ERR_FAILED,
)
from .access_policy import (
    AccessPolicyError,
)
from .const import (
    ACCESS_LEVEL_OWNER_AND_ADMINS,
    ACCESS_LEVEL_OWNER_ONLY,
    CONF_ACCESS_LEVEL,
    CONF_AUDIT_MAX_BYTES,
    CONF_AUDIT_RETENTION_DAYS,
    CONF_DASHBOARD_EDIT_ENABLED,
    CONF_EXTERNAL_CONNECTIONS_ENABLED,
    CONF_GEO_LOOKUP_ENABLED,
    CONF_GITHUB_TOKEN,
    CONF_HYGIENE_SCAN_YAML_DASHBOARDS,
    CONF_MFA_EXEMPT_DEACTIVATED,
    CONF_MFA_EXEMPT_LOCAL_ONLY,
    CONF_MFA_GRACE_PERIOD_DAYS,
    CONF_MFA_HARDENING,
    CONF_MFA_METHOD,
    CONF_MFA_POLICY,
    CONF_MFA_SCOPE,
    CONF_NETSCAN_ENABLED,
    CONF_NETSCAN_EXTRA_NETWORKS,
    CONF_NETSCAN_MAX_CONCURRENCY,
    CONF_NETSCAN_PORT_LIST,
    CONF_NETWORK_EVENTS_ENABLED,
    CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES,
    CONF_NVD_API_KEY,
    CONF_PIHOLE_API_KEY,
    CONF_PIHOLE_HOST,
    CONF_PIHOLE_IOT_CIDR,
    CONF_PIHOLE_VERIFY_SSL,
    CONF_SCANNER_ENABLED,
    CONF_SCANNER_NETWORK_CHECKS_ENABLED,
    CONF_SECURITY_SOURCES_ENABLED,
    CONF_SNMP_AUTH_PASSPHRASE,
    CONF_SNMP_ENABLED,
    CONF_SNMP_LISTEN_ADDRESS,
    CONF_SNMP_PORT,
    CONF_SNMP_PRIV_PASSPHRASE,
    CONF_SNMP_USERNAME,
    CONF_SSH_COLLECTION_ENABLED,
    CONF_SSH_USERNAME,
    CONF_SYSLOG_FACILITY,
    CONF_SYSLOG_FORMAT,
    CONF_SYSLOG_HOST,
    CONF_SYSLOG_PORT,
    CONF_SYSLOG_RECEIVER_ENABLED,
    CONF_SYSLOG_RECEIVER_PORT,
    CONF_SYSLOG_TLS_VERIFY,
    CONF_SYSLOG_TRANSPORT,
    CONF_TECHNITIUM_API_TOKEN,
    CONF_TECHNITIUM_HOST,
    CONF_TECHNITIUM_VERIFY_SSL,
    CONF_UNIFI_NETWORK_API_KEY,
    CONF_UNIFI_NETWORK_HOST,
    CONF_UNIFI_NETWORK_VERIFY_SSL,
    CONF_UNIFI_NETWORK_WRITE_API_KEY,
    CONF_UNIFI_NETWORK_WRITE_ENABLED,
    DEFAULT_UNIFI_NETWORK_WRITE_ENABLED,
    CONF_UNIFI_HISTORY_RETENTION_DAYS,
    CONF_UNIFI_MONITOR_ENABLED,
    CONF_UNIFI_MONITOR_INTERVAL,
    CONF_UNIFI_THREAT_IGNORE_RULES,
    OPEN_FINDING_STATUSES,
    UNIFI_MONITOR_INTERVAL_MAX,
    UNIFI_MONITOR_INTERVAL_MIN,
    UNIFI_THREAT_IGNORE_RULES_MAX,
    CONF_UNIFI_PROTECT_API_KEY,
    CONF_UNIFI_PROTECT_HOST,
    CONF_UNIFI_PROTECT_VERIFY_SSL,
    CONF_YUBICO_API_KEY,
    CONF_YUBICO_CLIENT_ID,
    DEFAULT_ACCESS_LEVEL,
    DEFAULT_DASHBOARD_EDIT_ENABLED,
    DEFAULT_SSH_COLLECTION_ENABLED,
    DOMAIN,
    MFA_HARDENING_LEVELS,
    MFA_HARDENING_OFF,
    MFA_METHOD_TOTP_ONLY,
    MFA_METHODS,
    MFA_OVERRIDES,
    MFA_POLICY_AUDIT_ONLY,
    MFA_POLICY_AUTO_DEACTIVATE,
    MFA_SCOPES,
    REDACTED_PLACEHOLDER,
    SECRET_SETTING_KEYS,
    SEVERITY_ORDER,
    SIGNAL_UPDATE,
    SUGGESTION_STATUS_IGNORED,
    SUGGESTION_STATUS_PLANNED,
    SYSLOG_FORMATS,
    SYSLOG_TRANSPORTS,
    WATCHDOG_ACTIONS,
)
from .dashboard_files import (
    AUDIT_CATEGORY_DENIED as DASHBOARD_AUDIT_DENIED,
)
from .dashboard_files import (
    AUDIT_CATEGORY_WRITE as DASHBOARD_AUDIT_WRITE,
)
from .dashboard_files import (
    DashboardFileError,
)
from .detections import THRESHOLD_SPECS, secure_default_thresholds, thresholds
from .mfa_guard import TOTP_MODULE_ID, parse_code
from .mfa_policy import (
    STATE_ENROLLED,
    STATE_EXEMPT,
    STATE_MISSING,
    STATE_NOT_ASSESSABLE,
    STATE_OUT_OF_SCOPE,
    mfa_state,
    override_allowed,
    restarts_grace,
)
from .netscan import validate_max_concurrency as validate_netscan_max_concurrency
from .netscan import validate_port_list as validate_netscan_port_list
from .repairs import async_sync_tls_verify_issue, async_sync_vuln_issues
from .resource_watchdog import ADDON_SLUG_PATTERN
from .snmp import (
    async_snmp_status_for_panel,
    async_validate_listener_on_host,
    snmp_ip_address,
    validate_enabled_config,
    validate_snmp_passphrase,
    validate_snmp_username,
)
from .unifi_containment import PRESETS as CONTAINMENT_PRESETS
from .yubico_otp import (
    Outcome,
    async_test_credentials,
    decode_api_key,
    describe_failure,
    public_id,
    valid_client_id,
)

_LOGGER = logging.getLogger(__name__)
_SYSLOG_DNS_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _syslog_host(value: Any) -> str | None:
    """Accept only an IP literal or DNS hostname, never a URL/path."""
    if value is None:
        return None
    host = cv.string(value).strip()
    if not host:
        return None
    if len(host) > 253:
        raise vol.Invalid("Syslog host is too long")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = host.rstrip(".").split(".")
    if not labels or any(not _SYSLOG_DNS_LABEL.fullmatch(label) for label in labels):
        raise vol.Invalid("Syslog host must be an IP address or DNS hostname")
    return host


def _unifi_ignore_rule(value: Any) -> dict[str, Any]:
    """One threat ignore rule: a network, which side it matches, and optionally
    which severities. Normalized so the stored form is always the same shape."""
    if not isinstance(value, dict):
        raise vol.Invalid("An ignore rule must be an object")
    try:
        network = ipaddress.ip_network(str(value.get("cidr", "")).strip(), strict=False)
    except ValueError as err:
        raise vol.Invalid(f"Not an address or network: {value.get('cidr')!r}") from err
    match = value.get("match", "either")
    if match not in ("src", "dst", "either"):
        raise vol.Invalid("match must be src, dst or either")
    severities = value.get("severities") or []
    if not isinstance(severities, list) or any(s not in ("high", "medium", "low", "unknown") for s in severities):
        raise vol.Invalid("severities must be a list of high, medium, low or unknown")
    return {"cidr": str(network), "match": match, "severities": sorted(set(severities))}


def _detection_thresholds_schema() -> vol.Schema:
    """The voluptuous schema for a detection_thresholds settings payload.

    Unknown rules or parameters are rejected; the schema is strict.
    """
    rules: dict[Any, Any] = {}
    for rule, params in THRESHOLD_SPECS.items():
        fields: dict[Any, Any] = {}
        for name, spec in params.items():
            default = spec["default"]
            if isinstance(default, bool):
                fields[vol.Optional(name)] = bool
            elif isinstance(default, float):
                fields[vol.Optional(name)] = vol.All(
                    vol.Coerce(float), vol.Range(min=spec["min"], max=spec["max"])
                )
            else:
                fields[vol.Optional(name)] = vol.All(
                    vol.Coerce(int), vol.Range(min=spec["min"], max=spec["max"])
                )
        rules[vol.Optional(rule)] = vol.Schema(fields)
    return vol.Schema(rules)


def _threshold_table_payload(store) -> dict[str, Any]:
    """THRESHOLD_SPECS plus effective values, shaped for the frontend."""
    out: dict[str, Any] = {}
    for rule, params in THRESHOLD_SPECS.items():
        effective = thresholds(store, rule)
        out[rule] = {
            name: {
                "value": effective[name],
                "default": spec["default"],
                "min": spec.get("min"),
                "max": spec.get("max"),
                "type": "bool"
                if isinstance(spec["default"], bool)
                else "float"
                if isinstance(spec["default"], float)
                else "int",
            }
            for name, spec in params.items()
        }
    return out


def _runtime(hass: HomeAssistant):
    # Local import: avoids a circular import with __init__.py.
    from . import get_runtime_data

    return get_runtime_data(hass)


ERR_NOT_LOADED = "not_loaded"


def _reject_if_not_loaded(hass: HomeAssistant, connection, msg: dict) -> bool:
    """Send the documented ``not_loaded`` error and return True when the entry has no runtime.

    The panel and any other client can still hold a connection after the entry
    is unloaded, failed its setup, or is being reloaded. With no HA SOC entry at
    all the command runs as before: handlers that need the runtime raise, and the
    rest do not need it.
    """
    if not hass.config_entries.async_entries(DOMAIN):
        return False
    try:
        _runtime(hass)
    except RuntimeError:
        connection.send_error(msg["id"], ERR_NOT_LOADED, "HA SOC is not set up")
        return True
    return False


def require_soc_access(func):
    """Admin-gate every ha_soc/* command, then apply HA SOC's own access_level.

    Fails closed to owner-only when the runtime is not reachable yet.
    """

    @wraps(func)
    def with_soc_access(hass: HomeAssistant, connection, msg: dict) -> None:
        user = connection.user
        if user is None or not user.is_admin:
            raise Unauthorized
        if not user.is_owner:
            try:
                access_level = _runtime(hass).store.settings.get(
                    "access_level", DEFAULT_ACCESS_LEVEL
                )
            except RuntimeError:
                access_level = DEFAULT_ACCESS_LEVEL
            if access_level != ACCESS_LEVEL_OWNER_AND_ADMINS:
                raise Unauthorized
        if _reject_if_not_loaded(hass, connection, msg):
            return
        func(hass, connection, msg)

    return with_soc_access


def require_owner(func):
    """Owner-only gate, stricter than require_soc_access; ignores access_level."""

    @wraps(func)
    def with_owner(hass: HomeAssistant, connection, msg: dict) -> None:
        user = connection.user
        if user is None or not user.is_owner:
            raise Unauthorized
        if _reject_if_not_loaded(hass, connection, msg):
            return
        func(hass, connection, msg)

    return with_owner


def _grants_admin_group(group_ids: list[str] | None) -> bool:
    """True when a create or update request would put the user in the admin group."""
    from homeassistant.auth.const import GROUP_ID_ADMIN

    return GROUP_ID_ADMIN in (group_ids or [])


async def _async_target_is_admin(hass: HomeAssistant, user_id: str) -> bool:
    """True when the TARGET of a user-management command is the owner or a
    member of the admin group, resolved server-side from hass.auth.

    Checks group membership, not User.is_admin, which is False for a
    deactivated admin. An unknown id returns False.
    """
    from homeassistant.auth.const import GROUP_ID_ADMIN

    target = await hass.auth.async_get_user(user_id)
    if target is None:
        return False
    return bool(
        target.is_owner or any(group.id == GROUP_ID_ADMIN for group in target.groups)
    )


def async_register_websocket_api(hass: HomeAssistant) -> None:
    """Register every ha_soc/* command. Safe to call once per HA process."""
    for handler in (
        ws_access_info,
        ws_version_get,
        ws_users_list,
        ws_users_detail,
        ws_users_create,
        ws_users_update,
        ws_users_deactivate,
        ws_users_delete,
        ws_users_revoke_token,
        ws_users_revoke_all_sessions,
        ws_users_set_password,
        ws_users_reset_mfa,
        ws_users_set_mfa_override,
        ws_access_policy_get,
        ws_access_policy_save,
        ws_access_policy_apply,
        ws_access_policy_issue_password,
        ws_access_policy_candidates,
        ws_access_policy_set_kiosk,
        ws_access_policy_remove_kiosk,
        ws_actions_list,
        ws_mfa_keys_list,
        ws_mfa_keys_add,
        ws_mfa_keys_remove,
        ws_mfa_test_yubicloud,
        ws_sessions_connect,
        ws_sessions_list,
        ws_audit_query,
        ws_audit_verify_chain,
        ws_audit_category_stats,
        ws_permissions_dashboards_list,
        ws_permissions_dashboard_config,
        ws_permissions_view_visibility_set,
        ws_permissions_sidebar_push,
        ws_permissions_drift_check,
        ws_risk_list,
        ws_risk_posture,
        ws_detections_list,
        ws_detections_set_status,
        ws_detections_bulk_set_status,
        ws_detections_thresholds_get,
        ws_detections_thresholds_reset,
        ws_vulns_list,
        ws_vulns_scan_now,
        ws_vulns_set_status,
        ws_scanner_list,
        ws_scanner_scan_now,
        ws_scanner_export,
        ws_scanner_set_status,
        ws_health_list,
        ws_logs_fault,
        ws_logs_targets,
        ws_logs_boots,
        ws_logs_container,
        ws_misconfig_set_status,
        ws_ssh_status,
        ws_ssh_generate_key,
        ws_ssh_clear_key,
        ws_ssh_forget_host_key,
        ws_ssh_run,
        ws_unifi_ledger_get,
        ws_unifi_ledger_accept,
        ws_grc_controls,
        ws_unifi_network_references,
        ws_unifi_history_summary,
        ws_unifi_history_threats,
        ws_unifi_history_client,
        ws_geo_status,
        ws_geo_update_database,
        ws_geo_summary,
        ws_unifi_containment_plan,
        ws_unifi_containment_apply,
        ws_unifi_containment_release,
        ws_unifi_containment_list,
        ws_dashboards_list,
        ws_dashboards_read,
        ws_dashboards_validate,
        ws_dashboards_write,
        ws_dashboard_summary,
        ws_dashboard_devices,
        ws_dashboard_integrations,
        ws_entity_reliability_list,
        ws_probe_status,
        ws_peripherals_list,
        ws_peripherals_set_ignored,
        ws_entity_remap_find_references,
        ws_entity_remap_apply,
        ws_entity_remap_broken_references,
        ws_entity_remap_disable_precheck,
        ws_entity_remap_rewrite_entry_reference,
        ws_security_health_list,
        ws_firewall_status,
        ws_netscan_status,
        ws_netscan_rescan,
        ws_netscan_network_try,
        ws_netscan_network_add,
        ws_netscan_network_remove,
        ws_inventory_list,
        ws_inventory_set_verdict,
        ws_inventory_set_label,
        ws_inventory_set_watch,
        ws_inventory_export,
        ws_syslog_receiver_entries,
        ws_unifi_network_test_connection,
        ws_probe_restart,
        ws_unifi_protect_test_connection,
        ws_pihole_test_connection,
        ws_technitium_test_connection,
        ws_containers_discover_candidates,
        ws_firewall_test,
        ws_firewall_confirm,
        ws_firewall_cancel,
        ws_firewall_discard_pending,
        ws_firewall_reset_pairing,
        ws_integration_security_list,
        ws_integration_security_refresh,
        ws_hacs_status,
        ws_hacs_refresh_all,
        ws_hacs_update_all,
        ws_hacs_set_owners,
        ws_hacs_enable_update_entities,
        ws_containers_resources,
        ws_watchdog_status,
        ws_watchdog_set,
        ws_crash_forensics_status,
        ws_crash_forensics_bundle,
        ws_crash_forensics_collect_now,
        ws_network_overview,
        ws_network_security_overview,
        ws_network_security_suggestion_set,
        ws_network_security_suggestion_apply,
        ws_layout_get,
        ws_layout_set,
        ws_settings_get,
        ws_settings_set,
        ws_subscribe,
        ws_terminal_status,
        ws_terminal_open,
        ws_terminal_input,
        ws_terminal_resize,
        ws_terminal_close,
        ws_terminal_run,
        ws_terminal_transcript,
        ws_terminal_app_control,
        ws_terminal_forget_pairing,
        ws_terminal_export_event,
    ):
        websocket_api.async_register_command(hass, handler)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/access/info"})
@websocket_api.async_response
async def ws_access_info(hass: HomeAssistant, connection, msg: dict) -> None:
    """Tell the frontend (and a blocked admin) exactly where it stands.

    Stays on plain require_admin so a blocked admin can learn why, but still
    answers ``not_loaded`` when the entry has no runtime.
    """
    if _reject_if_not_loaded(hass, connection, msg):
        return
    runtime = _runtime(hass)
    user = connection.user
    access_level = runtime.store.settings.get("access_level", DEFAULT_ACCESS_LEVEL)
    allowed = bool(user.is_owner or access_level == ACCESS_LEVEL_OWNER_AND_ADMINS)
    connection.send_result(
        msg["id"],
        {
            "is_owner": bool(user.is_owner),
            "access_level": access_level,
            "allowed": allowed,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/version/get"})
@websocket_api.async_response
async def ws_version_get(hass: HomeAssistant, connection, msg: dict) -> None:
    """The version shown in the panel's footer, read from manifest.json.

    Plain require_admin so a blocked admin still sees it.
    """
    from homeassistant.loader import async_get_integration

    integration = await async_get_integration(hass, DOMAIN)
    connection.send_result(
        msg["id"], {"version": str(integration.version) if integration.version else None}
    )


def _add_mfa_fields(runtime, user: dict[str, Any]) -> None:
    """Add HA SOC's own view of an account's MFA to a user record."""
    user["mfa_state"] = mfa_state(runtime.store, user)
    user["mfa_key_count"] = len(runtime.store.mfa_keys_for(user["id"]))
    user["mfa_override"] = runtime.store.data["mfa_overrides"].get(user["id"])
    user["mfa_locked_seconds"] = runtime.mfa_guard.locked_seconds(user["id"])


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/users/list"})
@websocket_api.async_response
async def ws_users_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    users = await runtime.users.async_list_users()
    for user in users:
        _add_mfa_fields(runtime, user)
    connection.send_result(msg["id"], {"users": users})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/users/detail", vol.Required("user_id"): str}
)
@websocket_api.async_response
async def ws_users_detail(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    # Audited before the fetch, so a probe for a missing id still leaves a record.
    runtime.audit.async_log(
        "privileged_read",
        user_id=connection.user.id,
        detail={"target": msg["user_id"], "read": "user_detail"},
    )
    detail = await runtime.users.async_get_user_detail(msg["user_id"])
    if detail is None:
        connection.send_error(msg["id"], "not_found", "User not found")
        return
    _add_mfa_fields(runtime, detail)
    connection.send_result(msg["id"], detail)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/users/create",
        vol.Required("name"): str,
        vol.Optional("group_ids"): [str],
        vol.Optional("local_only"): bool,
    }
)
@websocket_api.async_response
async def ws_users_create(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    # Only the owner creates administrators; an admin could otherwise mint a peer.
    if not connection.user.is_owner and _grants_admin_group(msg.get("group_ids")):
        raise Unauthorized
    record = await runtime.users.async_create_user(
        msg["name"], group_ids=msg.get("group_ids"), local_only=msg.get("local_only")
    )
    runtime.audit.async_log(
        "user_added", user_id=connection.user.id, detail={"created_name": msg["name"]}
    )
    connection.send_result(msg["id"], record)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/users/update",
        vol.Required("user_id"): str,
        vol.Optional("name"): str,
        vol.Optional("is_active"): bool,
        vol.Optional("group_ids"): [str],
        vol.Optional("local_only"): bool,
    }
)
@websocket_api.async_response
async def ws_users_update(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    changes = {
        k: v
        for k, v in msg.items()
        if k in ("name", "is_active", "group_ids", "local_only")
    }

    # Admin-group targets are owner-only, as for deactivate/delete/revoke, and so is
    # putting anyone into the admin group.
    if not connection.user.is_owner and (
        _grants_admin_group(msg.get("group_ids"))
        or await _async_target_is_admin(hass, msg["user_id"])
    ):
        raise Unauthorized

    # Core's async_update_user accepts is_active directly; keep the owner invariant.
    target = await hass.auth.async_get_user(msg["user_id"])
    if target is not None and target.is_owner and changes.get("is_active") is False:
        connection.send_error(
            msg["id"], "cannot_deactivate_owner", "The owner account cannot be deactivated"
        )
        return

    ok = await runtime.users.async_update_user(msg["user_id"], **changes)
    if not ok:
        connection.send_error(msg["id"], "update_failed", "Could not update this user")
        return
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"target_user_id": msg["user_id"], "changes": changes},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/users/deactivate", vol.Required("user_id"): str}
)
@websocket_api.async_response
async def ws_users_deactivate(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    # Admin-group targets are owner-only.
    if not connection.user.is_owner and await _async_target_is_admin(hass, msg["user_id"]):
        raise Unauthorized
    ok, reason = await runtime.users.async_deactivate_user(msg["user_id"])
    if not ok:
        connection.send_error(msg["id"], reason or "deactivate_failed", "Could not deactivate user")
        return
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"target_user_id": msg["user_id"], "action": "deactivated"},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/users/delete", vol.Required("user_id"): str}
)
@websocket_api.async_response
async def ws_users_delete(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    # Admin-group targets are owner-only.
    if not connection.user.is_owner and await _async_target_is_admin(hass, msg["user_id"]):
        raise Unauthorized
    ok, reason = await runtime.users.async_delete_user(
        msg["user_id"], requesting_user_id=connection.user.id
    )
    if not ok:
        connection.send_error(msg["id"], reason or "delete_failed", "Could not delete user")
        return
    runtime.store.async_purge_user(msg["user_id"])
    runtime.audit.async_log(
        "user_removed",
        user_id=connection.user.id,
        detail={"target_user_id": msg["user_id"]},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/users/revoke_token",
        vol.Required("user_id"): str,
        vol.Required("token_id"): str,
    }
)
@websocket_api.async_response
async def ws_users_revoke_token(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    # Admin-group targets are owner-only.
    if not connection.user.is_owner and await _async_target_is_admin(hass, msg["user_id"]):
        raise Unauthorized
    ok = await runtime.users.async_revoke_token(msg["user_id"], msg["token_id"])
    if not ok:
        connection.send_error(msg["id"], "not_found", "Token not found for this user")
        return
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"target_user_id": msg["user_id"], "action": "revoked_token", "token_id": msg["token_id"]},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/users/revoke_all_sessions", vol.Required("user_id"): str}
)
@websocket_api.async_response
async def ws_users_revoke_all_sessions(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    # Admin-group targets are owner-only.
    if not connection.user.is_owner and await _async_target_is_admin(hass, msg["user_id"]):
        raise Unauthorized
    revoked = await runtime.users.async_revoke_all_sessions(msg["user_id"])
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"target_user_id": msg["user_id"], "action": "revoked_all_sessions", "revoked": revoked},
    )
    connection.send_result(msg["id"], {"revoked": revoked})


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/users/set_password",
        vol.Required("user_id"): str,
        vol.Required("password"): str,
        # Default True: a reset must sign out whoever held the old password.
        vol.Optional("revoke_sessions", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_users_set_password(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    ok, reason = await runtime.users.async_set_password(
        msg["user_id"], msg["password"], requesting_user_is_owner=bool(connection.user.is_owner)
    )
    if not ok:
        connection.send_error(
            msg["id"],
            reason or "set_password_failed",
            "Only the account owner can reset another user's password"
            if reason == "owner_required"
            else "Could not set password",
        )
        return
    sessions_revoked = 0
    if msg["revoke_sessions"]:
        sessions_revoked = await runtime.users.async_revoke_interactive_sessions(
            msg["user_id"]
        )
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "target_user_id": msg["user_id"],
            "action": "password_reset",
            "revoke_sessions": msg["revoke_sessions"],
            "sessions_revoked": sessions_revoked,
        },
    )
    connection.send_result(msg["id"], {"ok": True, "sessions_revoked": sessions_revoked})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/users/reset_mfa",
        vol.Required("user_id"): str,
        # Default True: a lost phone or key may also hold a signed-in session.
        vol.Optional("revoke_sessions", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_users_reset_mfa(hass: HomeAssistant, connection, msg: dict) -> None:
    """Turn off a user's MFA, remove their keys and clear their lockout."""
    runtime = _runtime(hass)
    user_id = msg["user_id"]
    modules, reason = await runtime.users.async_reset_mfa(user_id)
    if modules is None:
        connection.send_error(msg["id"], reason or "reset_failed", "Could not reset MFA for this user")
        return
    keys_removed = runtime.store.async_remove_mfa_keys(user_id)
    runtime.mfa_guard.async_clear_user(user_id)
    sessions_revoked = 0
    if msg["revoke_sessions"]:
        sessions_revoked = await runtime.users.async_revoke_interactive_sessions(user_id)
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "target_user_id": user_id,
            "action": "mfa_reset",
            "modules": modules,
            "keys_removed": keys_removed,
            "sessions_revoked": sessions_revoked,
        },
    )
    connection.send_result(
        msg["id"],
        {"modules": modules, "keys_removed": keys_removed, "sessions_revoked": sessions_revoked},
    )


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/users/set_mfa_override",
        vol.Required("user_id"): str,
        vol.Required("override"): vol.Any(None, vol.In(MFA_OVERRIDES)),
    }
)
@websocket_api.async_response
async def ws_users_set_mfa_override(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    user = await runtime.users.async_get_user_detail(msg["user_id"])
    if user is None:
        connection.send_error(msg["id"], "user_not_found", "User not found")
        return
    # Clearing always works, so an override left from an earlier state can be removed.
    if msg["override"] is not None and not override_allowed(user):
        connection.send_error(
            msg["id"],
            "override_not_allowed",
            "Only local-only and deactivated accounts can have an MFA override, never the owner",
        )
        return
    runtime.store.async_set_mfa_override(msg["user_id"], msg["override"])
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "target_user_id": msg["user_id"],
            "action": "mfa_override_changed",
            "override": msg["override"],
        },
    )
    connection.send_result(msg["id"], {"ok": True})


# Owner-only, regardless of access_level: the policy names every managed
# account and decides which addresses sign in without a password.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/access/get"})
@websocket_api.async_response
async def ws_access_policy_get(hass: HomeAssistant, connection, msg: dict) -> None:
    """The access policy file and what applying it would change."""
    connection.send_result(msg["id"], await _runtime(hass).access_policy.async_state())


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/access/save",
        vol.Required("content"): str,
        vol.Required("expected_sha256"): vol.Any(
            None, vol.All(str, vol.Match(r"^[0-9a-f]{64}$"))
        ),
    }
)
@websocket_api.async_response
async def ws_access_policy_save(hass: HomeAssistant, connection, msg: dict) -> None:
    """Write the policy file. No account or sign-in setting changes."""
    runtime = _runtime(hass)
    try:
        await runtime.access_policy.async_save(msg["content"], msg["expected_sha256"])
    except AccessPolicyError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    state = await runtime.access_policy.async_state()
    runtime.audit.async_log(
        ACCESS_AUDIT_WRITE,
        user_id=connection.user.id,
        detail={
            "path": state["path"],
            "sha256_before": msg["expected_sha256"],
            "sha256_after": state["sha256"],
        },
    )
    connection.send_result(msg["id"], state)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/access/apply",
        vol.Required("review_id"): vol.All(str, vol.Match(r"^[0-9a-f]{64}$")),
    }
)
@websocket_api.async_response
async def ws_access_policy_apply(hass: HomeAssistant, connection, msg: dict) -> None:
    """Carry out the reviewed changes, and only those."""
    runtime = _runtime(hass)
    try:
        done, failure = await runtime.access_policy.async_apply(msg["review_id"])
    except AccessPolicyError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    runtime.audit.async_log(
        ACCESS_AUDIT_APPLIED,
        user_id=connection.user.id,
        detail={"review_id": msg["review_id"], "actions": done, "failure": failure},
    )
    if failure:
        connection.send_error(
            msg["id"], ACCESS_ERR_FAILED, f"Stopped after {len(done)} changes: {failure}"
        )
        return
    connection.send_result(msg["id"], await runtime.access_policy.async_state())


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/access/issue_password", vol.Required("kiosk"): str}
)
@websocket_api.async_response
async def ws_access_policy_issue_password(hass: HomeAssistant, connection, msg: dict) -> None:
    """Generate a password kiosk's password. The reply is the only copy."""
    runtime = _runtime(hass)
    try:
        issued = await runtime.access_policy.async_issue_password(msg["kiosk"])
    except AccessPolicyError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"target_user_id": issued["user_id"], "action": "kiosk_password_issued"},
    )
    connection.send_result(
        msg["id"], {"username": issued["username"], "password": issued["password"]}
    )


async def _async_edit_access_policy(runtime, connection, msg: dict, edit) -> None:
    """Run one click edit of the policy file, audit it, and reply with the new review."""
    try:
        await edit
    except AccessPolicyError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    state = await runtime.access_policy.async_state()
    runtime.audit.async_log(
        ACCESS_AUDIT_WRITE,
        user_id=connection.user.id,
        detail={
            "path": state["path"],
            "action": msg["type"].rsplit("/", 1)[-1],
            "kiosk": msg["name"],
            "sha256_before": msg["expected_sha256"],
            "sha256_after": state["sha256"],
        },
    )
    connection.send_result(msg["id"], state)


_ACCESS_SHA256 = vol.Any(None, vol.All(str, vol.Match(r"^[0-9a-f]{64}$")))


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/access/candidates"})
@websocket_api.async_response
async def ws_access_policy_candidates(hass: HomeAssistant, connection, msg: dict) -> None:
    """The network devices and accounts a kiosk can be picked from."""
    runtime = _runtime(hass)
    try:
        result = await runtime.access_policy.async_candidates(
            list(runtime.inventory.state["devices"].values())
        )
    except AccessPolicyError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/access/set_kiosk",
        vol.Required("name"): str,
        vol.Required("user"): str,
        vol.Required("sign_in"): str,
        vol.Optional("address"): vol.Any(None, str),
        vol.Required("expected_sha256"): _ACCESS_SHA256,
    }
)
@websocket_api.async_response
async def ws_access_policy_set_kiosk(hass: HomeAssistant, connection, msg: dict) -> None:
    """Add or replace one kiosk in the policy file. No account or sign-in setting changes."""
    runtime = _runtime(hass)
    await _async_edit_access_policy(
        runtime,
        connection,
        msg,
        runtime.access_policy.async_set_kiosk(
            msg["name"], msg["user"], msg["sign_in"], msg.get("address"), msg["expected_sha256"]
        ),
    )


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/access/remove_kiosk",
        vol.Required("name"): str,
        vol.Required("expected_sha256"): _ACCESS_SHA256,
    }
)
@websocket_api.async_response
async def ws_access_policy_remove_kiosk(hass: HomeAssistant, connection, msg: dict) -> None:
    """Take one kiosk out of the policy file. No account or sign-in setting changes."""
    runtime = _runtime(hass)
    await _async_edit_access_policy(
        runtime,
        connection,
        msg,
        runtime.access_policy.async_remove_kiosk(msg["name"], msg["expected_sha256"]),
    )


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/actions/list"})
@websocket_api.async_response
async def ws_actions_list(hass: HomeAssistant, connection, msg: dict) -> None:
    """The open work across the console as one ranked, grouped list."""
    from .action_queue import build_action_queue
    from .outages import outage_report

    runtime = _runtime(hass)
    data = runtime.store.data
    access_pending = None
    if connection.user.is_owner:
        access = await runtime.access_policy.async_state()
        if access["errors"]:
            access_pending = "The kiosk access file has errors"
        elif access["actions"]:
            access_pending = "Kiosk changes are waiting to be applied"
        elif access["provider"]["status"] == "restart_required":
            access_pending = "Restart Home Assistant to finish the kiosk sign-in change"
        elif access["provider"]["status"] == "not_included":
            access_pending = "configuration.yaml does not include the kiosk sign-in file yet"
    connection.send_result(
        msg["id"],
        {
            "items": build_action_queue(
                detections=list(data["detections"].values()),
                vuln_findings=list(data["vuln_findings"].values()),
                scanner_findings=list(data["scanner_findings"].values()),
                misconfig_findings=list(data["misconfig_findings"].values()),
                integration_health=list(data["integration_health"].values()),
                outages=outage_report(hass, runtime.outages)["outages"],
                unacknowledged_devices=runtime.inventory.counts()["unacknowledged"],
                access_pending=access_pending,
            )
        },
    )


def _mfa_key_target(connection, msg: dict) -> str:
    """Whose keys a command is about: your own, or anyone's for the owner."""
    target = msg.get("user_id") or connection.user.id
    if target != connection.user.id and not connection.user.is_owner:
        raise Unauthorized
    return target


async def _mfa_keys_payload(runtime, user_id: str) -> dict[str, Any]:
    settings = runtime.store.settings
    return {
        "user_id": user_id,
        "keys": [
            {
                "public_id": key_id,
                "label": key["label"],
                "added_at": key["added_at"],
                "last_used_at": key["last_used_at"],
            }
            for key_id, key in runtime.store.mfa_keys_for(user_id).items()
        ],
        "method": settings[CONF_MFA_METHOD],
        "guard_available": runtime.mfa_guard.available,
        "yubicloud_configured": bool(
            settings[CONF_YUBICO_CLIENT_ID]
            and await runtime.secrets.async_get(CONF_YUBICO_API_KEY)
        ),
    }


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/mfa/keys/list", vol.Optional("user_id"): str}
)
@websocket_api.async_response
async def ws_mfa_keys_list(hass: HomeAssistant, connection, msg: dict) -> None:
    target = _mfa_key_target(connection, msg)
    connection.send_result(msg["id"], await _mfa_keys_payload(_runtime(hass), target))


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/mfa/keys/add",
        vol.Required("otp"): vol.All(str, vol.Length(max=100)),
        vol.Required("label"): vol.All(str, vol.Strip, vol.Length(min=1, max=64)),
        vol.Optional("user_id"): str,
    }
)
@websocket_api.async_response
async def ws_mfa_keys_add(hass: HomeAssistant, connection, msg: dict) -> None:
    """Add a YubiKey after YubiCloud accepts a live touch from it."""
    runtime = _runtime(hass)
    target = _mfa_key_target(connection, msg)
    user = await runtime.users.async_get_user_detail(target)
    if user is None:
        connection.send_error(msg["id"], "user_not_found", "User not found")
        return
    if TOTP_MODULE_ID not in user["mfa_modules"]:
        connection.send_error(
            msg["id"],
            "authenticator_app_required",
            "Enroll the authenticator app for this account first",
        )
        return
    totp, touch = parse_code(msg["otp"])
    if touch is None or totp is not None:
        connection.send_error(
            msg["id"], "not_a_touch_code", "That is not a YubiKey touch code. Touch the key once."
        )
        return
    key_id = public_id(touch)
    holder = runtime.store.data["mfa_touch_keys"].get(key_id)
    if holder is not None and await hass.auth.async_get_user(holder["user_id"]) is not None:
        connection.send_error(msg["id"], "key_in_use", "That key is already added to an account")
        return
    reply = await runtime.mfa_guard.async_verify_touch(touch)
    if reply.outcome is not Outcome.VALID:
        connection.send_error(
            msg["id"],
            "touch_code_rejected",
            "YubiCloud rejected that touch code. Touch the key again."
            if reply.outcome is Outcome.INVALID
            else describe_failure(reply.status),
        )
        return
    runtime.store.async_add_mfa_key(key_id, target, msg["label"], dt_util.utcnow().isoformat())
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "target_user_id": target,
            "action": "mfa_key_added",
            "public_id": key_id,
            "label": msg["label"],
        },
    )
    connection.send_result(msg["id"], await _mfa_keys_payload(runtime, target))


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/mfa/keys/remove",
        vol.Required("public_id"): str,
        vol.Optional("user_id"): str,
    }
)
@websocket_api.async_response
async def ws_mfa_keys_remove(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    target = _mfa_key_target(connection, msg)
    if not runtime.store.async_remove_mfa_keys(target, msg["public_id"]):
        connection.send_error(msg["id"], "not_found", "Key not found for this user")
        return
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "target_user_id": target,
            "action": "mfa_key_removed",
            "public_id": msg["public_id"],
        },
    )
    connection.send_result(msg["id"], await _mfa_keys_payload(runtime, target))


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/mfa/test_yubicloud"})
@websocket_api.async_response
async def ws_mfa_test_yubicloud(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    reason = await async_test_credentials(
        hass,
        runtime.store.settings[CONF_YUBICO_CLIENT_ID],
        await runtime.secrets.async_get(CONF_YUBICO_API_KEY),
    )
    result = {
        "ok": True,
        "reachable": reason is None,
        "error": None if reason is None else describe_failure(reason),
    }
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "connection_test", "service": "yubicloud", "result": result},
    )
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/sessions/connect"})
@websocket_api.async_response
async def ws_sessions_connect(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    key = runtime.live_sessions.add(connection)

    @callback
    def _on_close() -> None:
        runtime.live_sessions.remove(key)

    connection.subscriptions[msg["id"]] = _on_close
    connection.send_result(msg["id"], {"session_key": key})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/sessions/list"})
@websocket_api.async_response
async def ws_sessions_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(msg["id"], {"sessions": runtime.live_sessions.list_sessions()})


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/audit/query",
        vol.Optional("since"): str,
        vol.Optional("until"): str,
        vol.Optional("user_id"): str,
        vol.Optional("category"): str,
        vol.Optional("ip"): str,
        vol.Optional("limit", default=200): int,
    }
)
@websocket_api.async_response
async def ws_audit_query(hass: HomeAssistant, connection, msg: dict) -> None:
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    since = dt_util.parse_datetime(msg["since"]) if msg.get("since") else None
    until = dt_util.parse_datetime(msg["until"]) if msg.get("until") else None
    records = await runtime.audit.async_query(
        since=since,
        until=until,
        user_id=msg.get("user_id"),
        category=msg.get("category"),
        ip=msg.get("ip"),
        limit=msg.get("limit", 200),
    )
    connection.send_result(msg["id"], {"events": records})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/grc/controls"})
@websocket_api.async_response
async def ws_grc_controls(hass: HomeAssistant, connection, msg: dict) -> None:
    """Run every automated control check. Read-only; results carry counts, not records."""
    runtime = _runtime(hass)
    inputs = await grc_controls.async_collect_inputs(hass, runtime)
    results = grc_controls.evaluate(inputs)
    connection.send_result(
        msg["id"],
        {
            "evaluated_at": inputs["now"].isoformat(),
            "summary": grc_controls.summarize(results),
            "controls": results,
        },
    )


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/audit/verify_chain"})
@websocket_api.async_response
async def ws_audit_verify_chain(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(msg["id"], await runtime.audit.async_verify_chain())


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/audit/category_stats"})
@websocket_api.async_response
async def ws_audit_category_stats(hass: HomeAssistant, connection, msg: dict) -> None:
    """Per-category record counts and byte shares for the newest audit day."""
    runtime = _runtime(hass)
    connection.send_result(msg["id"], await runtime.audit.async_category_stats())


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/permissions/dashboards/list"})
@websocket_api.async_response
async def ws_permissions_dashboards_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(
        msg["id"], {"dashboards": await runtime.permissions.async_list_dashboards()}
    )


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/permissions/dashboard_config", vol.Optional("url_path"): vol.Any(None, str)}
)
@websocket_api.async_response
async def ws_permissions_dashboard_config(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    config = await runtime.permissions.async_get_dashboard_config(msg.get("url_path"))
    if config is None:
        connection.send_error(msg["id"], "not_found", "Dashboard not found")
        return
    connection.send_result(msg["id"], {"config": config})


VIEW_VISIBILITY_MESSAGES: dict[str, str] = {
    "yaml_dashboard_read_only": (
        "This dashboard is in YAML mode, and Home Assistant refuses every save on a "
        "YAML dashboard. Set `visible:` on the view in its YAML file (docs/operations.md), "
        "or edit the dashboard through the Dashboard Editor integration and commit."
    ),
    "dashboard_not_found": "The dashboard no longer exists; reload the matrix.",
    "view_not_found": "The view no longer exists on that dashboard; reload the matrix.",
    "view_has_no_path": (
        "This view has no `path`, so HA SOC cannot address it reliably (a position "
        "shifts when views are reordered). Give the view a URL path in its view "
        "settings, then reload the matrix."
    ),
    "dashboard_load_failed": "Home Assistant could not load the dashboard; see the Core log.",
    "dashboard_save_failed": "Home Assistant could not save the dashboard; see the Core log.",
    "lovelace_internals_unavailable": (
        "The dashboard store has an unexpected shape on this Core version; see the Core log."
    ),
}


def view_visibility_error_message(reason: str | None) -> str:
    """Human-readable text for a refused view visibility write."""
    return VIEW_VISIBILITY_MESSAGES.get(reason or "", "Could not update view visibility")


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/permissions/view_visibility/set",
        vol.Optional("url_path"): vol.Any(None, str),
        vol.Required("view_path"): str,
        vol.Required("user_ids"): vol.All([str], vol.Length(max=500)),
        vol.Optional("everyone", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_permissions_view_visibility_set(hass: HomeAssistant, connection, msg: dict) -> None:
    """Write one view's `visible`: everyone, the listed users, or nobody (empty list)."""
    runtime = _runtime(hass)
    ok, reason = await runtime.permissions.async_set_view_visibility(
        msg.get("url_path"), msg["view_path"], msg["user_ids"], everyone=msg["everyone"]
    )
    if not ok:
        connection.send_error(
            msg["id"], reason or "set_failed", view_visibility_error_message(reason)
        )
        return
    runtime.audit.async_log(
        "lovelace_change",
        user_id=connection.user.id,
        detail={
            "url_path": msg.get("url_path"),
            "view_path": msg["view_path"],
            "user_ids": msg["user_ids"],
            "everyone": msg["everyone"],
        },
    )
    connection.send_result(msg["id"], {"ok": True})


# Owner-only: rewrites another user's stored sidebar policy.
@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/permissions/sidebar/push",
        vol.Required("user_id"): str,
        vol.Required("hidden_dashboard_paths"): [str],
    }
)
@websocket_api.async_response
async def ws_permissions_sidebar_push(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    ok, reason = await runtime.permissions.async_push_sidebar_policy(
        msg["user_id"], msg["hidden_dashboard_paths"]
    )
    if not ok:
        connection.send_error(msg["id"], reason or "push_failed", "Could not update sidebar for that user")
        return
    runtime.audit.async_log(
        "lovelace_change",
        user_id=connection.user.id,
        detail={
            "action": "sidebar_push",
            "target_user_id": msg["user_id"],
            "hidden_dashboard_paths": msg["hidden_dashboard_paths"],
        },
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/permissions/drift/check"})
@websocket_api.async_response
async def ws_permissions_drift_check(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(msg["id"], {"drift": await runtime.permissions.async_check_drift()})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/risk/list"})
@websocket_api.async_response
async def ws_risk_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    results = runtime.risk.last_risk_results or await runtime.risk.async_recompute_all()
    connection.send_result(msg["id"], {"risk": results})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/risk/posture"})
@websocket_api.async_response
async def ws_risk_posture(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    posture = runtime.risk.last_posture_result or await runtime.risk.async_compute_posture()
    connection.send_result(msg["id"], posture)


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/detections/list", vol.Optional("status"): str, vol.Optional("limit", default=200): int}
)
@websocket_api.async_response
async def ws_detections_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    detections = list(runtime.store.data["detections"].values())
    if msg.get("status"):
        detections = [d for d in detections if d.get("status") == msg["status"]]
    detections.sort(key=lambda d: d.get("last_seen", d.get("ts", "")), reverse=True)
    connection.send_result(msg["id"], {"detections": detections[: msg.get("limit", 200)]})


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/detections/set_status",
        vol.Required("detection_id"): str,
        vol.Required("status"): vol.In(["open", "ack", "resolved"]),
    }
)
@websocket_api.async_response
async def ws_detections_set_status(hass: HomeAssistant, connection, msg: dict) -> None:
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    # An unknown id is an error, not a silent success.
    detection = runtime.store.async_set_detection_status(
        msg["detection_id"],
        msg["status"],
        by_user_id=connection.user.id,
        at=dt_util.utcnow().isoformat(),
    )
    if detection is None:
        connection.send_error(msg["id"], "not_found", "Detection not found")
        return
    runtime.audit.async_log(
        "detection_status_changed",
        user_id=connection.user.id,
        detail={
            "detection_id": msg["detection_id"],
            "rule_id": detection.get("rule_id"),
            "old_status": detection.get("previous_status"),
            "new_status": msg["status"],
        },
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/detections/bulk_set_status",
        vol.Required("detection_ids"): [str],
        vol.Required("status"): vol.In(["open", "ack", "resolved"]),
    }
)
@websocket_api.async_response
async def ws_detections_bulk_set_status(hass: HomeAssistant, connection, msg: dict) -> None:
    """Set many detections to one status in one action.

    Audited once with the ids that changed; unknown ids are reported back.
    """
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    at = dt_util.utcnow().isoformat()
    updated: list[str] = []
    missing: list[str] = []
    for detection_id in msg["detection_ids"]:
        detection = runtime.store.async_set_detection_status(
            detection_id, msg["status"], by_user_id=connection.user.id, at=at
        )
        if detection is None:
            missing.append(detection_id)
        else:
            updated.append(detection_id)
    if updated:
        runtime.audit.async_log(
            "detection_status_changed",
            user_id=connection.user.id,
            detail={
                "action": "bulk_set_status",
                "detection_ids": updated,
                "new_status": msg["status"],
            },
        )
    connection.send_result(msg["id"], {"updated": len(updated), "missing": missing})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/detections/thresholds"})
@websocket_api.async_response
async def ws_detections_thresholds_get(hass: HomeAssistant, connection, msg: dict) -> None:
    """The full threshold table: per rule and parameter the effective value,
    secure default, inclusive range, and type. Read-only."""
    runtime = _runtime(hass)
    connection.send_result(msg["id"], {"rules": _threshold_table_payload(runtime.store)})


# Owner-only: rewrites the same stored setting ha_soc/settings/set guards.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/detections/thresholds_reset"})
@websocket_api.async_response
async def ws_detections_thresholds_reset(hass: HomeAssistant, connection, msg: dict) -> None:
    """One-action "Reset to secure defaults"; audits a per-field diff."""
    runtime = _runtime(hass)
    diff: dict[str, dict[str, Any]] = {}
    stored = runtime.store.settings.get("detection_thresholds") or {}
    for rule, params in stored.items():
        if rule not in THRESHOLD_SPECS or not params:
            continue
        defaults = secure_default_thresholds(rule)
        for name, value in params.items():
            if name in defaults and value != defaults[name]:
                diff[f"{rule}.{name}"] = {"old": value, "new": defaults[name]}
    runtime.store.async_update_settings(detection_thresholds={})
    if diff:
        runtime.audit.async_log(
            "soc_config_change",
            user_id=connection.user.id,
            detail={"action": "detection_thresholds_reset", "changes": diff},
        )
    connection.send_result(msg["id"], {"rules": _threshold_table_payload(runtime.store)})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/vulns/list"})
@websocket_api.async_response
async def ws_vulns_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(msg["id"], {"findings": list(runtime.store.data["vuln_findings"].values())})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/vulns/scan_now"})
@websocket_api.async_response
async def ws_vulns_scan_now(hass: HomeAssistant, connection, msg: dict) -> None:
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    findings = await runtime.vulns.async_run_scan()
    await async_sync_vuln_issues(hass, list(runtime.store.data["vuln_findings"].values()))
    # A completed scan proves p_vuln computed even when nothing was found.
    runtime.store.async_mark_posture_term_computed(
        "p_vuln", dt_util.utcnow().isoformat()
    )
    connection.send_result(msg["id"], {"findings": findings})


# Upper bound on an analyst note; it is stored with the finding and audited.
FINDING_NOTE_MAX = 2000


def _finish_finding_status(runtime, connection, msg: dict, table: str, changed: dict | None) -> None:
    """Answer a finding status change and audit it, like detection status.

    Dismissing a scanner finding hides it from the panel, so who did it and
    from what status is part of the record. An unknown id is an error, not
    a silent success.
    """
    if changed is None:
        connection.send_error(msg["id"], "not_found", "Finding not found")
        return
    detail: dict = {
        "table": table,
        "finding_id": msg["finding_id"],
        "old_status": changed.get("old_status"),
        "new_status": msg["status"],
    }
    if msg.get("note"):
        detail["note"] = msg["note"]
    runtime.audit.async_log("finding_status_changed", user_id=connection.user.id, detail=detail)
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/vulns/set_status",
        vol.Required("finding_id"): str,
        vol.Required("status"): vol.In(["new", "confirmed", "dismissed", "resolved"]),
        vol.Optional("note"): vol.All(str, vol.Length(max=FINDING_NOTE_MAX)),
    }
)
@websocket_api.async_response
async def ws_vulns_set_status(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    changed = await runtime.vulns.async_set_status(
        msg["finding_id"], msg["status"], user_id=connection.user.id, note=msg.get("note")
    )
    await async_sync_vuln_issues(hass, list(runtime.store.data["vuln_findings"].values()))
    _finish_finding_status(runtime, connection, msg, "vuln_findings", changed)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/scanner/list"})
@websocket_api.async_response
async def ws_scanner_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(msg["id"], {"findings": list(runtime.store.data["scanner_findings"].values())})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/scanner/scan_now", vol.Optional("domain"): str}
)
@websocket_api.async_response
async def ws_scanner_scan_now(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    if msg.get("domain"):
        findings = await runtime.scanner.async_scan_integration(msg["domain"])
        connection.send_result(msg["id"], {"findings": findings})
    else:
        results = await runtime.scanner.async_scan_all()
        connection.send_result(msg["id"], {"results": results})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/scanner/export", vol.Required("finding_id"): str}
)
@websocket_api.async_response
async def ws_scanner_export(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    finding = runtime.store.data["scanner_findings"].get(msg["finding_id"])
    if finding is None:
        connection.send_error(msg["id"], "not_found", "Finding not found")
        return
    connection.send_result(msg["id"], runtime.scanner.export_ghsa(finding))


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/scanner/set_status",
        vol.Required("finding_id"): str,
        vol.Required("status"): vol.In(["new", "confirmed", "dismissed", "resolved"]),
        vol.Optional("note"): vol.All(str, vol.Length(max=FINDING_NOTE_MAX)),
    }
)
@websocket_api.async_response
async def ws_scanner_set_status(hass: HomeAssistant, connection, msg: dict) -> None:
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    changed = runtime.store.async_set_finding_status(
        "scanner_findings",
        msg["finding_id"],
        msg["status"],
        by_user_id=connection.user.id,
        note=msg.get("note"),
        at=dt_util.utcnow().isoformat(),
    )
    _finish_finding_status(runtime, connection, msg, "scanner_findings", changed)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/health/list"})
@websocket_api.async_response
async def ws_health_list(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    findings = list(runtime.store.data["misconfig_findings"].values())
    # Most severe first; an unknown severity sorts last rather than raising.
    findings.sort(
        key=lambda f: SEVERITY_ORDER.index(f["severity"]) if f["severity"] in SEVERITY_ORDER else len(SEVERITY_ORDER)
    )
    connection.send_result(
        msg["id"],
        {
            "integrations": list(runtime.store.data["integration_health"].values()),
            "misconfig_findings": findings,
        },
    )


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/logs/fault"})
@websocket_api.async_response
async def ws_logs_fault(hass: HomeAssistant, connection, msg: dict) -> None:
    from .logs import async_fault_log_overview

    # Privileged read; audited before the fetch even if the file is absent.
    runtime = _runtime(hass)
    runtime.audit.async_log(
        "privileged_read",
        user_id=connection.user.id,
        detail={"target": "core", "read": "fault_log"},
    )
    connection.send_result(msg["id"], await async_fault_log_overview(hass))


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/logs/targets"})
@websocket_api.async_response
async def ws_logs_targets(hass: HomeAssistant, connection, msg: dict) -> None:
    """Log sources the Logs tab can offer besides the integration log:
    Core, Supervisor, host journal, and every installed add-on."""
    from .logs import async_container_log_targets

    connection.send_result(msg["id"], await async_container_log_targets(hass))


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/logs/boots"})
@websocket_api.async_response
async def ws_logs_boots(hass: HomeAssistant, connection, msg: dict) -> None:
    """Boot offsets the host journal still holds (0, -1, -2, ...), for the
    Logs tab's boot selector. Metadata only, so it is not audited."""
    from .logs import async_list_boots

    connection.send_result(msg["id"], await async_list_boots(hass))


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/logs/container",
        vol.Required("target"): str,
        vol.Optional("boot", default=0): vol.All(int, vol.Range(min=-20, max=0)),
    }
)
@websocket_api.async_response
async def ws_logs_container(hass: HomeAssistant, connection, msg: dict) -> None:
    """Log text of one container for the running boot or, with a negative
    boot offset, an earlier one. The target string is validated in logs.py
    against the Supervisor's own add-on list, never interpolated raw."""
    from .logs import async_fetch_container_log

    # The schema defaults boot to 0; .get keeps a direct call without it working too.
    boot = msg.get("boot", 0)
    # Privileged read; audited before the fetch, add-on targets as the bare slug.
    runtime = _runtime(hass)
    runtime.audit.async_log(
        "privileged_read",
        user_id=connection.user.id,
        detail={
            "target": msg["target"].removeprefix("addon:"),
            "read": "container_log",
            "boot": boot,
        },
    )
    connection.send_result(
        msg["id"], await async_fetch_container_log(hass, msg["target"], boot=boot)
    )


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/misconfig/set_status",
        vol.Required("finding_id"): str,
        vol.Required("status"): vol.In(["new", "confirmed", "dismissed", "resolved"]),
        vol.Optional("note"): vol.All(str, vol.Length(max=FINDING_NOTE_MAX)),
    }
)
@websocket_api.async_response
async def ws_misconfig_set_status(hass: HomeAssistant, connection, msg: dict) -> None:
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    changed = runtime.store.async_set_finding_status(
        "misconfig_findings",
        msg["finding_id"],
        msg["status"],
        by_user_id=connection.user.id,
        note=msg.get("note"),
        at=dt_util.utcnow().isoformat(),
    )
    _finish_finding_status(runtime, connection, msg, "misconfig_findings", changed)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/dashboard/summary"})
@websocket_api.async_response
async def ws_dashboard_summary(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    posture = runtime.risk.last_posture_result or await runtime.risk.async_compute_posture()
    risk_results = runtime.risk.last_risk_results or await runtime.risk.async_recompute_all()
    users = await runtime.users.async_list_users()
    detections = list(runtime.store.data["detections"].values())
    open_detections = [d for d in detections if d.get("status") == "open"]
    users_at_risk = [r for r in risk_results.values() if r.get("score", 0) >= 60]
    vulns = [
        f
        for f in runtime.store.data["vuln_findings"].values()
        if f.get("status") in OPEN_FINDING_STATUSES
    ]
    high_crit_vulns = [f for f in vulns if (f.get("cvss") or 0) >= 7.0]
    active_users = [u for u in users if u.get("is_active")]
    mfa_states = [mfa_state(runtime.store, user) for user in active_users]

    from .entity_reliability import entity_state_counts
    from .outages import outage_report

    outages = outage_report(hass, runtime.outages)
    connection.send_result(
        msg["id"],
        {
            "posture": posture,
            "posture_history": runtime.store.data["posture_history"][-30:],
            "open_detections_count": len(open_detections),
            "users_at_risk_count": len(users_at_risk),
            "total_users_count": len(risk_results),
            "critical_high_vuln_count": len(high_crit_vulns),
            "entity_state_counts": entity_state_counts(hass),
            "outage_counts": {
                "outages": len(outages["outages"]),
                "settling": outages["settling"],
                "startup_settled": runtime.health.startup_settled,
            },
            "risk_band_counts": {
                band: len([r for r in risk_results.values() if r.get("band") == band])
                for band in ("low", "moderate", "high", "critical")
            },
            "mfa_counts": {
                "enabled": mfa_states.count(STATE_ENROLLED),
                "disabled": mfa_states.count(STATE_MISSING) + mfa_states.count(STATE_OUT_OF_SCOPE),
                "exempt": mfa_states.count(STATE_EXEMPT) + mfa_states.count(STATE_NOT_ASSESSABLE),
            },
            "detection_severity_counts": {
                severity: len([d for d in open_detections if d.get("severity") == severity])
                for severity in ("critical", "high", "medium", "low", "info")
            },
        },
    )


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/dashboard/devices"})
@websocket_api.async_response
async def ws_dashboard_devices(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    overview = await runtime.vulns.async_device_overview()

    scored_devices = [d for d in overview["devices"] if d["total_findings"] > 0]
    combined_risk_score = (
        round(sum(d["risk_score"] for d in scored_devices) / len(scored_devices), 1)
        if scored_devices
        else 0.0
    )

    connection.send_result(
        msg["id"],
        {
            "devices": overview["devices"],
            "status_counts": overview["status_counts"],
            "by_vendor": overview["by_vendor"],
            "combined_risk_score": combined_risk_score,
        },
    )


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/dashboard/integrations"})
@websocket_api.async_response
async def ws_dashboard_integrations(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    overview = await runtime.health.async_integration_overview()
    connection.send_result(msg["id"], overview)


# Read-only, but it names every unavailable entity with its integration and device, so owner-only.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/entity_reliability/list"})
@websocket_api.async_response
async def ws_entity_reliability_list(hass: HomeAssistant, connection, msg: dict) -> None:
    from .outages import devices_without_entities, outage_report

    runtime = _runtime(hass)
    connection.send_result(
        msg["id"],
        {
            **outage_report(hass, runtime.outages),
            "devices_without_entities": devices_without_entities(hass),
            "startup_settled": runtime.health.startup_settled,
        },
    )


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/probe/status"})
@websocket_api.async_response
async def ws_probe_status(hass: HomeAssistant, connection, msg: dict) -> None:
    from .probe import async_probe_overview

    runtime = _runtime(hass)
    overview = await async_probe_overview(hass, runtime.store)
    connection.send_result(msg["id"], overview)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/peripherals/list"})
@websocket_api.async_response
async def ws_peripherals_list(hass: HomeAssistant, connection, msg: dict) -> None:
    from .peripherals import async_peripheral_overview

    runtime = _runtime(hass)
    overview = await async_peripheral_overview(hass, runtime.store)
    connection.send_result(msg["id"], overview)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/peripherals/set_ignored",
        vol.Required("key"): str,
        vol.Required("ignored"): bool,
        vol.Optional("raw_name", default=""): str,
    }
)
@websocket_api.async_response
async def ws_peripherals_set_ignored(hass: HomeAssistant, connection, msg: dict) -> None:
    from .peripherals import async_set_peripheral_ignored

    runtime = _runtime(hass)
    async_set_peripheral_ignored(
        runtime.store, msg["key"], msg["ignored"], by_user_id=connection.user.id, raw_name=msg["raw_name"]
    )
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/entity_remap/find_references", vol.Required("entity_id"): str}
)
@websocket_api.async_response
async def ws_entity_remap_find_references(hass: HomeAssistant, connection, msg: dict) -> None:
    from .entity_remap import async_find_references

    report = await async_find_references(hass, msg["entity_id"])
    connection.send_result(msg["id"], report)


# Owner-only: applying a remap rewrites configuration files.
@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/entity_remap/apply",
        # cv.entity_id enforces domain.object_id, so a typo cannot break automations on reload.
        vol.Required("old_entity_id"): cv.entity_id,
        vol.Required("new_entity_id"): cv.entity_id,
        vol.Required("backup_acknowledged"): bool,
    }
)
@websocket_api.async_response
async def ws_entity_remap_apply(hass: HomeAssistant, connection, msg: dict) -> None:
    from .entity_remap import async_apply_remap

    runtime = _runtime(hass)
    old_id, new_id = msg["old_entity_id"], msg["new_entity_id"]
    if old_id == new_id:
        connection.send_error(msg["id"], "same_entity", "Old and replacement entity are the same.")
        return

    result = await async_apply_remap(
        hass, old_id, new_id, backup_acknowledged=msg["backup_acknowledged"]
    )
    if result.get("error") == "backup_not_acknowledged":
        connection.send_error(
            msg["id"],
            "backup_not_acknowledged",
            "Acknowledge the backup before applying an entity remap.",
        )
        return
    runtime.audit.async_log(
        "soc_config_change",
        user_id=connection.user.id,
        detail={"action": "entity_remap_applied", **result},
    )
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/entity_remap/broken_references"})
@websocket_api.async_response
async def ws_entity_remap_broken_references(hass: HomeAssistant, connection, msg: dict) -> None:
    from .entity_remap import async_scan_entity_references

    connection.send_result(msg["id"], await async_scan_entity_references(hass))


# Read-only, so the admins tier: it tells whoever is about to disable entities what still uses them.
@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/entity_remap/disable_precheck",
        vol.Required("entity_ids"): vol.All(
            cv.ensure_list, [cv.entity_id], vol.Length(min=1, max=500)
        ),
    }
)
@websocket_api.async_response
async def ws_entity_remap_disable_precheck(hass: HomeAssistant, connection, msg: dict) -> None:
    from .entity_remap import async_disable_precheck

    connection.send_result(msg["id"], await async_disable_precheck(hass, msg["entity_ids"]))


# Owner-only, like apply: it rewrites another integration's configuration, one location per call.
@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/entity_remap/rewrite_entry_reference",
        vol.Required("entry_id"): str,
        # Validated again server-side: it must be a location the walker reports for old_entity_id.
        vol.Required("path"): vol.All([vol.Any(str, int)], vol.Length(min=2, max=33)),
        vol.Required("old_entity_id"): cv.entity_id,
        vol.Required("new_entity_id"): cv.entity_id,
        vol.Required("backup_acknowledged"): bool,
    }
)
@websocket_api.async_response
async def ws_entity_remap_rewrite_entry_reference(
    hass: HomeAssistant, connection, msg: dict
) -> None:
    from .entity_remap import EntryRewriteError, async_rewrite_entry_reference

    runtime = _runtime(hass)
    try:
        result = await async_rewrite_entry_reference(
            hass,
            msg["entry_id"],
            msg["path"],
            msg["old_entity_id"],
            msg["new_entity_id"],
            backup_acknowledged=msg["backup_acknowledged"],
        )
    except EntryRewriteError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    runtime.audit.async_log(
        "soc_config_change",
        user_id=connection.user.id,
        detail={"action": "entity_remap_entry_reference_rewritten", **result},
    )
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/security_health/list"})
@websocket_api.async_response
async def ws_security_health_list(hass: HomeAssistant, connection, msg: dict) -> None:
    from .security_health import async_security_overview

    runtime = _runtime(hass)
    overview = await async_security_overview(hass, runtime.store)
    connection.send_result(msg["id"], overview)


# Every firewall command is owner-only, status included; see docs/THREAT-MODEL.md.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/firewall/status"})
@websocket_api.async_response
async def ws_firewall_status(hass: HomeAssistant, connection, msg: dict) -> None:
    from .firewall import async_get_status

    runtime = _runtime(hass)
    connection.send_result(msg["id"], await async_get_status(hass, runtime.store))


# Owner-only, same reasoning as the firewall status gate: the discovered LAN
# host/port/service map is itself a reconnaissance asset (docs/THREAT-MODEL.md's
# netscan row), so no account but the owner may even read the last result.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/netscan/status"})
@websocket_api.async_response
async def ws_netscan_status(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    connection.send_result(
        msg["id"],
        {
            "enabled": runtime.store.settings.get(CONF_NETSCAN_ENABLED, False),
            "port_list": runtime.store.settings.get(CONF_NETSCAN_PORT_LIST),
            "max_concurrency": runtime.store.settings.get(CONF_NETSCAN_MAX_CONCURRENCY),
            "result": runtime.store.data.get("netscan_result"),
            "extra_networks": _extra_networks_status(runtime),
            "trial": runtime.inventory.trial,
        },
    )


def _extra_networks_status(runtime) -> list[dict[str, Any]]:
    """Each owner-added network with whether the last cycle swept it and what it found.

    ``swept`` is None when the Probe does not say which networks it swept, which is
    "not known", and False when it listed others but not this one.
    """
    result = runtime.store.data.get("netscan_result") or {}
    swept = result.get("networks_swept")
    hosts = result.get("hosts") or []
    return [
        {
            "network": network,
            "swept": None if swept is None else network in swept,
            "hosts": sum(1 for host in hosts if host.get("network") == network),
        }
        for network in runtime.store.settings.get(CONF_NETSCAN_EXTRA_NETWORKS) or []
    ]


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/netscan/network_try", vol.Required("network"): str}
)
@websocket_api.async_response
async def ws_netscan_network_try(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: have the Probe sweep one candidate network once, saving nothing.

    The result is held in memory and shown to the owner; it reaches neither the
    stored scan result nor the inventory. Adding the network is a separate command
    that requires this trial to have completed.
    """
    from .netscan import validate_extra_network

    runtime = _runtime(hass)
    try:
        network = validate_extra_network(msg["network"])
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid_network", str(err))
        return
    trial = runtime.inventory.async_request_trial(network)
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "netscan_network_trial", "network": network},
    )
    connection.send_result(msg["id"], {"ok": True, "trial": trial})


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/netscan/network_add", vol.Required("network"): str}
)
@websocket_api.async_response
async def ws_netscan_network_add(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: add a network to the regular sweep, after its trial."""
    from .const import NETSCAN_MAX_EXTRA_NETWORKS
    from .netscan import validate_extra_network

    runtime = _runtime(hass)
    try:
        network = validate_extra_network(msg["network"])
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid_network", str(err))
        return
    current = list(runtime.store.settings.get(CONF_NETSCAN_EXTRA_NETWORKS) or [])
    if network in current:
        connection.send_result(msg["id"], {"ok": True, "extra_networks": current})
        return
    if not runtime.inventory.trial_passed(network):
        connection.send_error(
            msg["id"], "trial_required", "Try the network first; it is added only after a completed trial"
        )
        return
    if len(current) >= NETSCAN_MAX_EXTRA_NETWORKS:
        connection.send_error(
            msg["id"], "too_many", f"At most {NETSCAN_MAX_EXTRA_NETWORKS} extra networks can be scanned"
        )
        return
    current.append(network)
    runtime.store.async_update_settings(**{CONF_NETSCAN_EXTRA_NETWORKS: current})
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "netscan_network_added", "network": network},
    )
    connection.send_result(msg["id"], {"ok": True, "extra_networks": current})


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/netscan/network_remove", vol.Required("network"): str}
)
@websocket_api.async_response
async def ws_netscan_network_remove(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: stop sweeping a network. Devices already recorded there are kept."""
    runtime = _runtime(hass)
    current = list(runtime.store.settings.get(CONF_NETSCAN_EXTRA_NETWORKS) or [])
    if msg["network"] not in current:
        connection.send_error(msg["id"], "not_found", "That network is not being scanned")
        return
    current.remove(msg["network"])
    runtime.store.async_update_settings(**{CONF_NETSCAN_EXTRA_NETWORKS: current})
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "netscan_network_removed", "network": msg["network"]},
    )
    connection.send_result(msg["id"], {"ok": True, "extra_networks": current})


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/netscan/rescan"})
@websocket_api.async_response
async def ws_netscan_rescan(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: ask the Probe to run an out-of-cycle scan on its next poll.

    Same reasoning as ws_netscan_status's gate: triggering a LAN sweep on
    demand is as sensitive as reading its result.
    """
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    at = dt_util.utcnow().isoformat()
    runtime.store.async_request_netscan_rescan(at)
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "netscan_rescan_requested", "requested_at": at},
    )
    connection.send_result(msg["id"], {"ok": True, "requested_at": at})


# The inventory is built from the netscan result and is owner-only for the same reason
# (docs/NETWORK-INVENTORY-DESIGN.md, "Access control and audit").
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/inventory/list"})
@websocket_api.async_response
async def ws_inventory_list(hass: HomeAssistant, connection, msg: dict) -> None:
    from .detections import RULE_NETWORK_DEVICE_NEW, thresholds

    runtime = _runtime(hass)
    overview = runtime.inventory.overview()
    overview["netscan_enabled"] = bool(runtime.store.settings.get(CONF_NETSCAN_ENABLED, False))
    overview["learning_hours"] = thresholds(runtime.store, RULE_NETWORK_DEVICE_NEW)["learning_hours"]
    overview["events"] = {
        "enabled": bool(runtime.store.settings.get(CONF_NETWORK_EVENTS_ENABLED, False)),
        "include_addresses": bool(
            runtime.store.settings.get(CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES, False)
        ),
    }
    connection.send_result(msg["id"], overview)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/inventory/set_verdict",
        vol.Required("device_id"): str,
        vol.Required("verdict"): vol.In(["unacknowledged", "acknowledged", "ignored"]),
    }
)
@websocket_api.async_response
async def ws_inventory_set_verdict(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: record that a device is recognized, or is to be left out of counts.

    Acknowledging or ignoring a device resolves its open new-device detection, because
    the verdict is the owner's answer to it.
    """
    from homeassistant.util import dt as dt_util

    from .const import DETECTION_RESOLVED
    from .detections import network_device_detection_id

    runtime = _runtime(hass)
    at = dt_util.utcnow().isoformat()
    existing = runtime.inventory.state["devices"].get(msg["device_id"])
    previous = existing.get("verdict") if existing else None
    device = runtime.inventory.async_set_verdict(
        msg["device_id"], msg["verdict"], by_user_id=connection.user.id, at=at
    )
    if device is None:
        connection.send_error(msg["id"], "not_found", "Device not found")
        return
    resolved_detection = None
    if msg["verdict"] != "unacknowledged":
        detection_id = network_device_detection_id(msg["device_id"])
        detection = runtime.store.data["detections"].get(detection_id)
        if detection is not None and detection.get("status") != DETECTION_RESOLVED:
            runtime.store.async_set_detection_status(
                detection_id, DETECTION_RESOLVED, by_user_id=connection.user.id, at=at
            )
            resolved_detection = detection_id
    runtime.audit.async_log(
        "inventory_verdict_changed",
        user_id=connection.user.id,
        detail={
            "device_id": msg["device_id"],
            "old_verdict": previous,
            "new_verdict": msg["verdict"],
            "resolved_detection_id": resolved_detection,
        },
    )
    connection.send_result(msg["id"], {"ok": True, "resolved_detection_id": resolved_detection})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/inventory/export",
        vol.Required("format"): vol.In(["csv", "json"]),
    }
)
@websocket_api.async_response
async def ws_inventory_export(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: the whole device list as one file. Audited as a privileged read.

    The list command is not audited because the panel calls it on every refresh;
    an export is the inventory leaving the panel, so it is.
    """
    from homeassistant.util import dt as dt_util

    from .inventory import export_csv, export_json

    runtime = _runtime(hass)
    devices = runtime.inventory.overview()["devices"]
    runtime.audit.async_log(
        "privileged_read",
        user_id=connection.user.id,
        detail={
            "target": "network_inventory",
            "read": "export",
            "format": msg["format"],
            "devices": len(devices),
        },
    )
    exported_at = dt_util.utcnow().isoformat()
    content = (
        export_csv(devices)
        if msg["format"] == "csv"
        else export_json(devices, exported_at=exported_at)
    )
    connection.send_result(
        msg["id"], {"format": msg["format"], "devices": len(devices), "content": content}
    )


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/inventory/set_watch",
        vol.Required("device_id"): str,
        vol.Required("watched"): bool,
    }
)
@websocket_api.async_response
async def ws_inventory_set_watch(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: turn gone-and-back alerts for one device on or off.

    A device with a randomized MAC cannot be watched: a phone leaving the house is
    not an outage, and its record does not follow it to its next address.
    """
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    existing = runtime.inventory.state["devices"].get(msg["device_id"])
    if existing is None:
        connection.send_error(msg["id"], "not_found", "Device not found")
        return
    if msg["watched"] and existing.get("mac_kind") == "local":
        connection.send_error(
            msg["id"], "not_supported", "A device with a randomized MAC address cannot be watched"
        )
        return
    at = dt_util.utcnow().isoformat()
    runtime.inventory.async_set_watch(msg["device_id"], msg["watched"], at=at)
    runtime.audit.async_log(
        "inventory_watch_changed",
        user_id=connection.user.id,
        detail={"device_id": msg["device_id"], "watched": msg["watched"]},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/inventory/set_label",
        vol.Required("device_id"): str,
        vol.Required("label"): vol.Any(None, vol.All(str, vol.Length(max=64))),
    }
)
@websocket_api.async_response
async def ws_inventory_set_label(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: set or clear the owner's own name for a device."""
    from homeassistant.util import dt as dt_util

    runtime = _runtime(hass)
    device = runtime.inventory.async_set_label(
        msg["device_id"], msg["label"], at=dt_util.utcnow().isoformat()
    )
    if device is None:
        connection.send_error(msg["id"], "not_found", "Device not found")
        return
    # The label text stays out of the audit chain: it is the owner's free text.
    runtime.audit.async_log(
        "inventory_label_changed",
        user_id=connection.user.id,
        detail={"device_id": msg["device_id"], "label_set": device.get("label") is not None},
    )
    connection.send_result(msg["id"], {"ok": True, "label": device.get("label")})


# Owner-only, same reasoning as netscan/firewall status: forwarded container
# logs from every add-on on the host are a broad information-disclosure
# surface (secrets/paths/internal hostnames can land in stdout), so only the
# owner may read them. A dedicated fetch command (rather than embedding in
# HaSocSettings like snmp_status) because this is a growing, paginated list,
# not a point-in-time snapshot.
@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/syslog_receiver/entries",
        vol.Optional("limit", default=200): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    }
)
@websocket_api.async_response
async def ws_syslog_receiver_entries(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    entries: list[dict[str, Any]] = runtime.store.data.get("syslog_receiver_entries") or []
    limit = msg["limit"]
    # Most recent first, bounded to the requested page size.
    page = list(reversed(entries[-limit:]))
    connection.send_result(
        msg["id"],
        {
            "entries": page,
            "total": len(entries),
            "status": runtime.store.data.get("syslog_receiver_status"),
        },
    )


async def _connection_test_result(overview: dict[str, Any]) -> dict[str, Any]:
    """Adapt a never-raises *_overview()/*_status() dict to the compact
    {ok, reachable, error} shape the Test Connection buttons expect."""
    if not overview.get("configured"):
        return {"ok": True, "reachable": False, "error": "not configured"}
    return {
        "ok": True,
        "reachable": bool(overview.get("reachable")),
        "error": overview.get("error"),
    }


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/unifi_network/test_connection"})
@websocket_api.async_response
async def ws_unifi_network_test_connection(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi import async_network_overview

    runtime = _runtime(hass)
    try:
        overview = await async_network_overview(hass, runtime.store, runtime.secrets)
        result = await _connection_test_result(overview)
    except Exception as err:  # noqa: BLE001 - never let a websocket command raise
        _LOGGER.exception("Unexpected error testing UniFi Network connection")
        result = {"ok": True, "reachable": False, "error": str(err)}
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "connection_test", "service": "unifi_network", "result": result},
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/probe/restart"})
@websocket_api.async_response
async def ws_probe_restart(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: restart the HA SOC Probe add-on via Supervisor.

    Restarting interrupts whatever the Probe is mid-doing (SNMP, netscan,
    firewall reporting) while it comes back up, so this is a real,
    disruptive action. The confirmation bar is the button click itself: it
    only lives on the owner-gated Settings page and there is no destructive
    data loss involved (the add-on simply restarts its services), so a
    second propose/confirm round trip like the firewall-rule flow would add
    friction without meaningfully protecting anything. Never raises: every
    failure mode comes back as {"ok": false, "reason": ...}.
    """
    runtime = _runtime(hass)
    result: dict[str, Any]

    if "hassio" not in hass.config.components:
        result = {"ok": False, "reason": "not_supervisor"}
    else:
        try:
            from homeassistant.components.hassio import get_supervisor_client
        except Exception:  # noqa: BLE001 - hassio internals not guaranteed stable
            result = {"ok": False, "reason": "hassio_unavailable"}
        else:
            try:
                client = get_supervisor_client(hass)
            except Exception:  # noqa: BLE001
                client = None
            from .probe import probe_addon_slug

            # A repository install prefixes the slug; restart the one the Supervisor knows.
            slug = probe_addon_slug(hass)
            if client is None:
                result = {"ok": False, "reason": "no_supervisor_client"}
            elif slug is None:
                result = {"ok": False, "reason": "probe_not_found"}
            else:
                try:
                    await client.addons.restart_addon(slug)
                except Exception as err:  # noqa: BLE001 - never let a websocket command raise
                    _LOGGER.exception("Failed to restart the %s add-on", slug)
                    result = {"ok": False, "reason": "restart_failed", "error": str(err)}
                else:
                    result = {"ok": True}

    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "probe_restart_requested", "result": result},
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/unifi_protect/test_connection"})
@websocket_api.async_response
async def ws_unifi_protect_test_connection(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi import async_protect_status

    runtime = _runtime(hass)
    try:
        overview = await async_protect_status(hass, runtime.store, runtime.secrets)
        result = await _connection_test_result(overview)
    except Exception as err:  # noqa: BLE001 - never let a websocket command raise
        _LOGGER.exception("Unexpected error testing UniFi Protect connection")
        result = {"ok": True, "reachable": False, "error": str(err)}
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "connection_test", "service": "unifi_protect", "result": result},
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/pihole/test_connection"})
@websocket_api.async_response
async def ws_pihole_test_connection(hass: HomeAssistant, connection, msg: dict) -> None:
    from .pihole import async_pihole_overview

    runtime = _runtime(hass)
    try:
        overview = await async_pihole_overview(hass, runtime.store, runtime.secrets)
        result = await _connection_test_result(overview)
    except Exception as err:  # noqa: BLE001 - never let a websocket command raise
        _LOGGER.exception("Unexpected error testing Pi-hole connection")
        result = {"ok": True, "reachable": False, "error": str(err)}
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "connection_test", "service": "pihole", "result": result},
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/technitium/test_connection"})
@websocket_api.async_response
async def ws_technitium_test_connection(hass: HomeAssistant, connection, msg: dict) -> None:
    from .technitium import async_technitium_overview

    runtime = _runtime(hass)
    try:
        overview = await async_technitium_overview(hass, runtime.store, runtime.secrets)
        result = await _connection_test_result(overview)
    except Exception as err:  # noqa: BLE001 - never let a websocket command raise
        _LOGGER.exception("Unexpected error testing Technitium connection")
        result = {"ok": True, "reachable": False, "error": str(err)}
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "connection_test", "service": "technitium", "result": result},
    )
    connection.send_result(msg["id"], result)


# Read-only, owner-gated for the same reason ws_netscan_status is: the
# discovered candidate IPs are a reconnaissance asset. No audit log needed
# since nothing is changed, matching ws_netscan_status's own precedent.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/containers/discover_candidates"})
@websocket_api.async_response
async def ws_containers_discover_candidates(hass: HomeAssistant, connection, msg: dict) -> None:
    from .netscan import candidate_hosts_for_service

    runtime = _runtime(hass)
    netscan_result = runtime.store.data.get("netscan_result")
    result = {
        "pihole": candidate_hosts_for_service(netscan_result, "pihole"),
        "technitium": candidate_hosts_for_service(netscan_result, "technitium"),
    }
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/firewall/test",
        vol.Required("rules"): [dict],
        vol.Required("backup_acknowledged"): bool,
    }
)
@websocket_api.async_response
async def ws_firewall_test(hass: HomeAssistant, connection, msg: dict) -> None:
    from .firewall import async_propose_test

    runtime = _runtime(hass)
    ok, reason, pending = await async_propose_test(
        hass,
        runtime.store,
        rules=msg["rules"],
        backup_acknowledged=msg["backup_acknowledged"],
        user_id=connection.user.id,
    )
    if not ok:
        connection.send_error(msg["id"], "firewall_test_rejected", reason)
        return

    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "action": "firewall_test_proposed",
            "test_id": pending["test_id"],
            "rules": pending["proposed_rules"],
        },
    )
    connection.send_result(msg["id"], pending)


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/firewall/confirm", vol.Required("test_id"): str}
)
@websocket_api.async_response
async def ws_firewall_confirm(hass: HomeAssistant, connection, msg: dict) -> None:
    from .firewall import async_confirm_test

    runtime = _runtime(hass)
    ok, reason = await async_confirm_test(
        hass, runtime.store, test_id=msg["test_id"], user_id=connection.user.id
    )
    if not ok:
        connection.send_error(msg["id"], "firewall_confirm_rejected", reason)
        return

    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "firewall_test_confirmed", "test_id": msg["test_id"]},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/firewall/reset_pairing"})
@websocket_api.async_response
async def ws_firewall_reset_pairing(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only recovery: clear the pinned add-on secret so the next
    non-empty one re-pins (trust-on-first-use)."""
    from .firewall import async_reset_addon_secret

    runtime = _runtime(hass)
    await async_reset_addon_secret(runtime.secrets)
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "firewall_pairing_reset"},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/firewall/cancel", vol.Required("test_id"): str}
)
@websocket_api.async_response
async def ws_firewall_cancel(hass: HomeAssistant, connection, msg: dict) -> None:
    from .firewall import async_cancel_test

    runtime = _runtime(hass)
    ok, reason = await async_cancel_test(
        hass, runtime.store, test_id=msg["test_id"], user_id=connection.user.id
    )
    if not ok:
        connection.send_error(msg["id"], "firewall_cancel_rejected", reason)
        return

    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "firewall_test_cancelled", "test_id": msg["test_id"]},
    )
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/firewall/discard_pending"})
@websocket_api.async_response
async def ws_firewall_discard_pending(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only escape hatch: archive a pending test whose report will
    never arrive because the add-on went silent mid-test."""
    from .firewall import async_discard_pending

    runtime = _runtime(hass)
    ok, reason = await async_discard_pending(
        hass, runtime.store, user_id=connection.user.id
    )
    if not ok:
        connection.send_error(msg["id"], "firewall_discard_rejected", reason)
        return
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/integration_security/list"})
@websocket_api.async_response
async def ws_integration_security_list(hass: HomeAssistant, connection, msg: dict) -> None:
    from .integration_security import async_integration_security_overview

    runtime = _runtime(hass)
    overview = await async_integration_security_overview(hass, runtime.store, runtime.secrets)
    overview["refreshed_at"] = runtime.store.data.get("integration_security", {}).get("refreshed_at")
    connection.send_result(msg["id"], overview)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/integration_security/refresh"})
@websocket_api.async_response
async def ws_integration_security_refresh(hass: HomeAssistant, connection, msg: dict) -> None:
    """Refresh the GitHub-derived signals. Needs the owner-set github_token;
    returns a clear no-op reason when it's absent rather than erroring."""
    from .github_provenance import async_refresh_github_signals
    from .integration_security import async_integration_security_overview

    runtime = _runtime(hass)
    overview = await async_integration_security_overview(hass, runtime.store, runtime.secrets)
    repo_urls = [r["repo_url"] for r in overview["integrations"] if r.get("repo_url")]
    result = await async_refresh_github_signals(hass, runtime.store, repo_urls, runtime.secrets)
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/containers/resources"})
@websocket_api.async_response
async def ws_containers_resources(hass: HomeAssistant, connection, msg: dict) -> None:
    """Live per-container CPU/memory (add-ons + Core + Supervisor). Returns
    available=False on a non-Supervisor install rather than erroring."""
    from .containers import async_container_resources

    connection.send_result(msg["id"], await async_container_resources(hass))


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/watchdog/status"})
@websocket_api.async_response
async def ws_watchdog_status(hass: HomeAssistant, connection, msg: dict) -> None:
    """Watchdog config + per-container runtime state (breach counters, last
    outcome, in-memory usage history) + hard-cap applied state."""
    runtime = _runtime(hass)
    connection.send_result(msg["id"], runtime.watchdog.status())


# Owner-only: thresholds and hard caps restart add-ons and change host containers.
@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/watchdog/set",
        vol.Optional("enabled"): bool,
        vol.Optional("default_cpu_percent"): vol.All(vol.Coerce(int), vol.Range(min=10, max=100)),
        vol.Optional("default_memory_percent"): vol.All(vol.Coerce(int), vol.Range(min=10, max=100)),
        vol.Optional("default_action"): vol.In(WATCHDOG_ACTIONS),
        vol.Optional("sustained_samples"): vol.All(vol.Coerce(int), vol.Range(min=1, max=30)),
        vol.Optional("interval_seconds"): vol.All(vol.Coerce(int), vol.Range(min=30, max=3600)),
        # clear=True removes the override; slugs are also checked against installed add-ons below.
        vol.Optional("override"): vol.Schema(
            {
                vol.Required("slug"): vol.All(str, vol.Match(ADDON_SLUG_PATTERN)),
                vol.Optional("cpu_percent"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=10, max=100))),
                vol.Optional("memory_percent"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=10, max=100))),
                vol.Optional("action"): vol.In(WATCHDOG_ACTIONS),
                vol.Optional("enabled"): bool,
                vol.Optional("clear"): bool,
            }
        ),
        # memory_mb and cpus both None clears the cap; applied by the Probe, not Core.
        vol.Optional("hard_limit"): vol.Schema(
            {
                vol.Required("slug"): vol.All(str, vol.Match(ADDON_SLUG_PATTERN)),
                vol.Optional("memory_mb"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=64, max=1_048_576))),
                vol.Optional("cpus"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0.1, max=64.0))),
            }
        ),
    }
)
@websocket_api.async_response
async def ws_watchdog_set(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)

    # Clears skip the installed check so a stale entry for a removed add-on stays removable.
    from .resource_watchdog import async_installed_addon_slugs

    stored_slugs: list[str] = []
    if "override" in msg and not msg["override"].get("clear"):
        stored_slugs.append(msg["override"]["slug"])
    if "hard_limit" in msg and (
        msg["hard_limit"].get("memory_mb") or msg["hard_limit"].get("cpus")
    ):
        stored_slugs.append(msg["hard_limit"]["slug"])
    if stored_slugs:
        installed = async_installed_addon_slugs(hass)
        if installed is None:
            connection.send_error(
                msg["id"],
                "not_supervisor",
                "Per-add-on overrides and hard caps need a Supervisor-based install.",
            )
            return
        for slug in stored_slugs:
            if slug not in installed:
                connection.send_error(
                    msg["id"],
                    "addon_not_installed",
                    f"No installed add-on has the slug '{slug}'.",
                )
                return

    cfg = runtime.store.data["resource_watchdog"]
    changes: dict[str, Any] = {}

    for key in (
        "enabled",
        "default_cpu_percent",
        "default_memory_percent",
        "default_action",
        "sustained_samples",
        "interval_seconds",
    ):
        if key in msg:
            cfg[key] = msg[key]
            changes[key] = msg[key]

    if "override" in msg:
        ov = dict(msg["override"])
        slug = ov.pop("slug")
        if ov.pop("clear", False):
            cfg.setdefault("overrides", {}).pop(slug, None)
            changes["override_cleared"] = slug
        else:
            entry = cfg.setdefault("overrides", {}).setdefault(slug, {})
            entry.update(ov)
            changes["override"] = {"slug": slug, **ov}

    if "hard_limit" in msg:
        hl = dict(msg["hard_limit"])
        slug = hl.pop("slug")
        if not hl.get("memory_mb") and not hl.get("cpus"):
            cfg.setdefault("hard_limits", {}).pop(slug, None)
            # Stale applied-state would read as "still capped"; drop it too.
            cfg.setdefault("hard_limit_state", {}).pop(slug, None)
            changes["hard_limit_cleared"] = slug
        else:
            cfg.setdefault("hard_limits", {})[slug] = {
                "memory_mb": hl.get("memory_mb"),
                "cpus": hl.get("cpus"),
            }
            changes["hard_limit"] = {"slug": slug, **hl}

    if changes:
        runtime.store.async_schedule_save()
        # Re-arm the timer so enabled/interval changes apply immediately.
        runtime.watchdog.async_start()
        runtime.audit.async_log(
            "soc_config_change",
            user_id=connection.user.id,
            detail={"action": "watchdog_config_changed", "changes": changes},
        )
    connection.send_result(msg["id"], runtime.watchdog.status())


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/crash_forensics/status"})
@websocket_api.async_response
async def ws_crash_forensics_status(hass: HomeAssistant, connection, msg: dict) -> None:
    """Heartbeat state plus the bundle list (id, classification, gap,
    top-3 suspects, size, path)."""
    connection.send_result(msg["id"], await _runtime(hass).crash_forensics.async_status())


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/crash_forensics/bundle",
        # Not "id": the WebSocket protocol reserves that key for the integer
        # message id (core's BASE_COMMAND_MESSAGE_SCHEMA) and the frontend
        # client overwrites it, so a string under that name can never arrive.
        vol.Required("bundle_id"): str,
        vol.Required("file"): str,
    }
)
@websocket_api.async_response
async def ws_crash_forensics_bundle(hass: HomeAssistant, connection, msg: dict) -> None:
    """One file's text out of one bundle. Both the bundle id and the file
    name are validated against a fixed whitelist before any path is built
    (see crash_forensics.py: BUNDLE_ID_RE, BUNDLE_FILES)."""
    content = await _runtime(hass).crash_forensics.async_read_bundle_file(
        msg["bundle_id"], msg["file"]
    )
    if content is None:
        connection.send_error(msg["id"], "not_found", "No such bundle file.")
        return
    connection.send_result(msg["id"], {"content": content})


# Owner-only: runs a real (dry-run) collection pass against the CURRENT
# boot, for testing that the pipeline works before a real event needs it.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/crash_forensics/collect_now"})
@websocket_api.async_response
async def ws_crash_forensics_collect_now(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    result = await runtime.crash_forensics.async_check_and_collect(force_dry_run=True)
    runtime.audit.async_log(
        "crash_forensics",
        user_id=connection.user.id,
        detail={"action": "collect_now"},
    )
    connection.send_result(msg["id"], result)


# Owner-only, regardless of access_level: every client's hostname, address
# and MAC is the same map of the house that netscan/status and inventory/*
# keep from non-owners (docs/security.md, "Inventory read by a non-owner").
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/network/overview"})
@websocket_api.async_response
async def ws_network_overview(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi import async_network_overview

    runtime = _runtime(hass)
    overview = await async_network_overview(hass, runtime.store, runtime.secrets)
    connection.send_result(msg["id"], overview)


# Owner-only for the same reason as network/overview: it carries the firewall
# policies, the ACL rules and every client's name, address and MAC.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/network_security/overview"})
@websocket_api.async_response
async def ws_network_security_overview(hass: HomeAssistant, connection, msg: dict) -> None:
    from .network_security import async_network_security_overview

    runtime = _runtime(hass)
    overview = await async_network_security_overview(hass, runtime.store, runtime.secrets)
    connection.send_result(msg["id"], overview)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/network_security/suggestion_set",
        vol.Required("finding_id"): str,
        # planned, ignored, or None to clear; "applied" is only ever written by the apply path.
        vol.Required("status"): vol.Any(None, vol.In([SUGGESTION_STATUS_PLANNED, SUGGESTION_STATUS_IGNORED])),
    }
)
@websocket_api.async_response
async def ws_network_security_suggestion_set(hass: HomeAssistant, connection, msg: dict) -> None:
    from .network_security import async_set_suggestion_decision

    runtime = _runtime(hass)
    async_set_suggestion_decision(
        runtime.store, msg["finding_id"], msg["status"], by_user_id=connection.user.id
    )
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={"action": "network_suggestion_decision", "finding_id": msg["finding_id"], "status": msg["status"]},
    )
    connection.send_result(msg["id"], {"ok": True})


# Owner-only: this is the one command that changes controller configuration.
@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/network_security/suggestion_apply", vol.Required("finding_id"): str}
)
@websocket_api.async_response
async def ws_network_security_suggestion_apply(hass: HomeAssistant, connection, msg: dict) -> None:
    from .network_security import async_apply_suggestion

    runtime = _runtime(hass)
    ok, reason, result = await async_apply_suggestion(
        hass, runtime.store, runtime.secrets, msg["finding_id"], by_user_id=connection.user.id
    )
    runtime.audit.async_log(
        "user_updated",
        user_id=connection.user.id,
        detail={
            "action": "network_suggestion_applied" if ok else "network_suggestion_apply_failed",
            "finding_id": msg["finding_id"],
            "reason": reason,
            "result": result,
        },
    )
    if not ok:
        connection.send_error(msg["id"], "suggestion_apply_rejected", reason)
        return
    connection.send_result(msg["id"], {"ok": True, "result": result})


# Layout commands touch only the calling user's own layout and are not audited.
@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/layout/get", vol.Required("view_id"): str}
)
@websocket_api.async_response
async def ws_layout_get(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    layout = runtime.store.get_user_panel_layout(connection.user.id, msg["view_id"])
    connection.send_result(
        msg["id"], {"order": layout.get("order", []), "hidden": layout.get("hidden", [])}
    )


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/layout/set",
        vol.Required("view_id"): str,
        vol.Required("order"): [str],
        vol.Required("hidden"): [str],
    }
)
@websocket_api.async_response
async def ws_layout_set(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    runtime.store.async_set_user_panel_layout(
        connection.user.id, msg["view_id"], msg["order"], msg["hidden"]
    )
    connection.send_result(msg["id"], {"order": msg["order"], "hidden": msg["hidden"]})


def _snmp_passphrase_change(value: Any) -> str | None:
    """An SNMP passphrase as settings/set accepts it.

    REDACTED_PLACEHOLDER means "unchanged", as for every other secret key, and
    is stripped before the stores are touched. One validator rather than
    vol.Any, which would replace the passphrase policy message with a generic
    "not a valid value".
    """
    if value is None or value == REDACTED_PLACEHOLDER:
        return value
    return validate_snmp_passphrase(value)


def _yubico_client_id(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if not valid_client_id(text):
        raise vol.Invalid("The YubiCloud client ID is a number")
    return text


def _yubico_api_key(value: Any) -> str:
    """The key as settings/set accepts it; "" clears and the placeholder means unchanged."""
    text = str(value or "").strip()
    if text and text != REDACTED_PLACEHOLDER and decode_api_key(text) is None:
        raise vol.Invalid("The YubiCloud API key is base64 text; copy it exactly as Yubico shows it")
    return text


async def _mfa_settings_error(
    hass: HomeAssistant, runtime, changes: dict, secret_changes: dict
) -> str | None:
    """Why these sign-in settings cannot be saved, or None.

    Credentials are tested when touch codes are turned on, and when the credentials
    change while touch codes are in use. Other saves must work during an outage.
    """
    current = runtime.store.settings
    method = changes.get(CONF_MFA_METHOD, current[CONF_MFA_METHOD])
    hardening = changes.get(CONF_MFA_HARDENING, current[CONF_MFA_HARDENING])
    if (CONF_MFA_METHOD in changes or CONF_MFA_HARDENING in changes) and (
        (method, hardening) != (MFA_METHOD_TOTP_ONLY, MFA_HARDENING_OFF)
        and not runtime.mfa_guard.available
    ):
        return "Home Assistant has no authenticator app (TOTP) module loaded, so this has no effect"
    if method == MFA_METHOD_TOTP_ONLY:
        return None
    client_id = changes.get(CONF_YUBICO_CLIENT_ID, current[CONF_YUBICO_CLIENT_ID])
    api_key = secret_changes.get(
        CONF_YUBICO_API_KEY, await runtime.secrets.async_get(CONF_YUBICO_API_KEY)
    )
    if (
        current[CONF_MFA_METHOD] != MFA_METHOD_TOTP_ONLY
        and client_id == current[CONF_YUBICO_CLIENT_ID]
        and CONF_YUBICO_API_KEY not in secret_changes
    ):
        return None
    reason = await async_test_credentials(hass, client_id, api_key)
    return None if reason is None else describe_failure(reason)


async def _masked_settings(settings: dict, secrets) -> dict:
    """A copy of settings safe to send to the frontend: every secret key is
    present as a redaction placeholder (when set) or "" (when unset), plus a
    companion "<key>_set" boolean."""
    out = dict(settings)
    for key in SECRET_SETTING_KEYS:
        # Defensive pop: a stray secret value must not reach the wire.
        out.pop(key, None)
        is_set = bool(await secrets.async_get(key))
        out[key] = REDACTED_PLACEHOLDER if is_set else ""
        out[f"{key}_set"] = is_set
    return out


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/settings/get"})
@websocket_api.async_response
async def ws_settings_get(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    payload = await _masked_settings(runtime.store.settings, runtime.secrets)
    payload["syslog_status"] = runtime.syslog.status
    payload["snmp_status"], payload["snmp_config_error"] = await async_snmp_status_for_panel(
        runtime.store.settings, runtime.store.data.get("snmp_status"), runtime.secrets
    )
    payload["syslog_receiver_status"] = runtime.store.data.get("syslog_receiver_status")
    connection.send_result(msg["id"], payload)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/settings/set",
        vol.Optional(CONF_ACCESS_LEVEL): vol.In(
            [ACCESS_LEVEL_OWNER_ONLY, ACCESS_LEVEL_OWNER_AND_ADMINS]
        ),
        vol.Optional(CONF_AUDIT_RETENTION_DAYS): vol.All(vol.Coerce(int), vol.Range(min=7, max=3650)),
        vol.Optional(CONF_AUDIT_MAX_BYTES): vol.All(vol.Coerce(int), vol.Range(min=1_000_000)),
        vol.Optional(CONF_SYSLOG_TRANSPORT): vol.In(SYSLOG_TRANSPORTS),
        vol.Optional(CONF_SYSLOG_FORMAT): vol.In(SYSLOG_FORMATS),
        vol.Optional(CONF_SYSLOG_HOST): _syslog_host,
        vol.Optional(CONF_SYSLOG_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Optional(CONF_SYSLOG_TLS_VERIFY): bool,
        # local0 through local7 only.
        vol.Optional(CONF_SYSLOG_FACILITY): vol.All(vol.Coerce(int), vol.Range(min=16, max=23)),
        # Syslog RECEIVER (opposite direction; e.g. logspout forwarding
        # container logs to HA SOC). Carries no credentials.
        vol.Optional(CONF_SYSLOG_RECEIVER_ENABLED): bool,
        vol.Optional(CONF_SYSLOG_RECEIVER_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        # The floor of 30 stops an accidental "1" from erasing an evidence trail.
        vol.Optional("evidence_retention_days"): vol.All(vol.Coerce(int), vol.Range(min=30, max=3650)),
        vol.Optional(CONF_SCANNER_ENABLED): bool,
        vol.Optional(CONF_SCANNER_NETWORK_CHECKS_ENABLED): bool,
        vol.Optional(CONF_HYGIENE_SCAN_YAML_DASHBOARDS): bool,
        # Owner opt-in for the Dashboard Files editor; see docs/security.md.
        vol.Optional(CONF_DASHBOARD_EDIT_ENABLED): bool,
        # Owner opt-in for device SSH collection, and the site-wide account
        # the UniFi controller pushes. The private key is generated, never sent.
        vol.Optional(CONF_SSH_COLLECTION_ENABLED): bool,
        vol.Optional(CONF_SSH_USERNAME): vol.Any(None, vol.All(cv.string, vol.Length(max=64))),
        # Off switch for NVD lookups (consumed by vulns.py).
        vol.Optional("nvd_lookups_enabled"): bool,
        # Opt-in for the DB-IP country file and lookups (consumed by geoip.py).
        vol.Optional(CONF_GEO_LOOKUP_ENABLED): bool,
        # Phase 1 informational master switch; external_connections_changed_at is
        # always server-stamped below, never accepted from the client.
        vol.Optional(CONF_EXTERNAL_CONNECTIONS_ENABLED): bool,
        vol.Optional(CONF_NVD_API_KEY): str,
        vol.Optional(CONF_GITHUB_TOKEN): str,
        # Partial per-rule overrides; ranges come from detections.THRESHOLD_SPECS.
        vol.Optional("detection_thresholds"): _detection_thresholds_schema(),
        vol.Optional(CONF_MFA_POLICY): vol.In([MFA_POLICY_AUDIT_ONLY, MFA_POLICY_AUTO_DEACTIVATE]),
        vol.Optional(CONF_MFA_GRACE_PERIOD_DAYS): vol.All(vol.Coerce(int), vol.Range(min=1, max=365)),
        vol.Optional(CONF_MFA_SCOPE): vol.In(MFA_SCOPES),
        vol.Optional(CONF_MFA_EXEMPT_LOCAL_ONLY): bool,
        vol.Optional(CONF_MFA_EXEMPT_DEACTIVATED): bool,
        # Sign-in guard (mfa_guard.py). A method that uses touch codes is refused until
        # YubiCloud accepts the saved credentials.
        vol.Optional(CONF_MFA_METHOD): vol.In(MFA_METHODS),
        vol.Optional(CONF_MFA_HARDENING): vol.In(MFA_HARDENING_LEVELS),
        vol.Optional(CONF_YUBICO_CLIENT_ID): _yubico_client_id,
        vol.Optional(CONF_YUBICO_API_KEY): _yubico_api_key,
        vol.Optional(CONF_SECURITY_SOURCES_ENABLED): {str: bool},
        # None or "" clears a host; API keys use the placeholder-means-unchanged logic below.
        vol.Optional(CONF_UNIFI_NETWORK_HOST): vol.Any(str, None),
        vol.Optional(CONF_UNIFI_NETWORK_API_KEY): str,
        vol.Optional(CONF_UNIFI_NETWORK_VERIFY_SSL): bool,
        vol.Optional(CONF_UNIFI_NETWORK_WRITE_ENABLED): bool,
        vol.Optional(CONF_UNIFI_NETWORK_WRITE_API_KEY): str,
        # Background monitor; see unifi_monitor.py. No credentials.
        vol.Optional(CONF_UNIFI_MONITOR_ENABLED): bool,
        vol.Optional(CONF_UNIFI_MONITOR_INTERVAL): vol.All(
            vol.Coerce(int), vol.Range(min=UNIFI_MONITOR_INTERVAL_MIN, max=UNIFI_MONITOR_INTERVAL_MAX)
        ),
        vol.Optional(CONF_UNIFI_HISTORY_RETENTION_DAYS): vol.All(vol.Coerce(int), vol.Range(min=7, max=90)),
        vol.Optional(CONF_UNIFI_THREAT_IGNORE_RULES): vol.All(
            [_unifi_ignore_rule], vol.Length(max=UNIFI_THREAT_IGNORE_RULES_MAX)
        ),
        vol.Optional(CONF_UNIFI_PROTECT_HOST): vol.Any(str, None),
        vol.Optional(CONF_UNIFI_PROTECT_API_KEY): str,
        vol.Optional(CONF_UNIFI_PROTECT_VERIFY_SSL): bool,
        # Same host and secret handling as UniFi; iot_cidr is not a secret.
        vol.Optional(CONF_PIHOLE_HOST): vol.Any(str, None),
        vol.Optional(CONF_PIHOLE_API_KEY): str,
        vol.Optional(CONF_PIHOLE_VERIFY_SSL): bool,
        vol.Optional(CONF_PIHOLE_IOT_CIDR): vol.Any(str, None),
        # Technitium DNS Server: a parallel, independently-configurable DNS
        # source; stateless API token instead of Pi-hole's session cookie.
        vol.Optional(CONF_TECHNITIUM_HOST): vol.Any(str, None),
        vol.Optional(CONF_TECHNITIUM_API_TOKEN): str,
        vol.Optional(CONF_TECHNITIUM_VERIFY_SSL): bool,
        # Only an explicit unicast listener and SNMPv3 AuthPriv are representable.
        vol.Optional(CONF_SNMP_ENABLED): bool,
        vol.Optional(CONF_SNMP_LISTEN_ADDRESS): snmp_ip_address,
        vol.Optional(CONF_SNMP_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Optional(CONF_SNMP_USERNAME): vol.Any(None, validate_snmp_username),
        vol.Optional(CONF_SNMP_AUTH_PASSPHRASE): _snmp_passphrase_change,
        vol.Optional(CONF_SNMP_PRIV_PASSPHRASE): _snmp_passphrase_change,
        # Netscan carries no credentials, so all three fields are plain settings.
        vol.Optional(CONF_NETSCAN_ENABLED): bool,
        # Bus events about network devices; both default off.
        vol.Optional(CONF_NETWORK_EVENTS_ENABLED): bool,
        vol.Optional(CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES): bool,
        vol.Optional(CONF_NETSCAN_PORT_LIST): validate_netscan_port_list,
        vol.Optional(CONF_NETSCAN_MAX_CONCURRENCY): validate_netscan_max_concurrency,
    }
)
@websocket_api.async_response
async def ws_settings_set(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    changes = {k: v for k, v in msg.items() if k not in ("type", "id")}
    # The placeholder means "unchanged"; the frontend never round-trips the real value.
    for key in SECRET_SETTING_KEYS:
        if changes.get(key) == REDACTED_PLACEHOLDER:
            del changes[key]

    # Secrets go to the secret store, never the settings dict; "" clears one.
    secret_changes = {
        key: changes.pop(key) for key in list(changes) if key in SECRET_SETTING_KEYS
    }

    snmp_keys = {
        CONF_SNMP_ENABLED,
        CONF_SNMP_LISTEN_ADDRESS,
        CONF_SNMP_PORT,
        CONF_SNMP_USERNAME,
        CONF_SNMP_AUTH_PASSPHRASE,
        CONF_SNMP_PRIV_PASSPHRASE,
    }
    if snmp_keys.intersection(changes) or snmp_keys.intersection(secret_changes):
        prospective_settings = dict(runtime.store.settings)
        prospective_settings.update(changes)
        prospective_secrets = {
            key: (
                secret_changes[key]
                if key in secret_changes
                else await runtime.secrets.async_get(key)
            )
            for key in (CONF_SNMP_AUTH_PASSPHRASE, CONF_SNMP_PRIV_PASSPHRASE)
        }
        # Validate the full prospective config before writing either store.
        validate_enabled_config(prospective_settings, prospective_secrets)
        listener = prospective_settings.get(CONF_SNMP_LISTEN_ADDRESS)
        if (
            prospective_settings.get(CONF_SNMP_ENABLED)
            and listener
            and (CONF_SNMP_ENABLED in changes or CONF_SNMP_LISTEN_ADDRESS in changes)
        ):
            await async_validate_listener_on_host(hass, listener)

    # Same shape for UniFi write-back: enabling it needs the host and a separate write key.
    write_keys = {CONF_UNIFI_NETWORK_WRITE_ENABLED, CONF_UNIFI_NETWORK_HOST, CONF_UNIFI_NETWORK_WRITE_API_KEY}
    if write_keys.intersection(changes) or write_keys.intersection(secret_changes):
        from .unifi import validate_write_config

        prospective_settings = dict(runtime.store.settings)
        prospective_settings.update(changes)
        prospective_write_secrets = {
            CONF_UNIFI_NETWORK_WRITE_API_KEY: (
                secret_changes[CONF_UNIFI_NETWORK_WRITE_API_KEY]
                if CONF_UNIFI_NETWORK_WRITE_API_KEY in secret_changes
                else await runtime.secrets.async_get(CONF_UNIFI_NETWORK_WRITE_API_KEY)
            )
        }
        validate_write_config(prospective_settings, prospective_write_secrets)

    if error := await _mfa_settings_error(hass, runtime, changes, secret_changes):
        connection.send_error(msg["id"], "mfa_settings_rejected", error)
        return

    for key, value in secret_changes.items():
        await runtime.secrets.async_set(key, value)

    # Partial override merged per field; the audit diff is against the effective value.
    threshold_diff: dict[str, Any] = {}
    threshold_payload = changes.pop("detection_thresholds", None)
    if threshold_payload:
        stored_thresholds = {
            rule: dict(params)
            for rule, params in (
                runtime.store.settings.get("detection_thresholds") or {}
            ).items()
        }
        for rule, params in threshold_payload.items():
            effective = thresholds(runtime.store, rule)
            for name, value in params.items():
                if effective.get(name) != value:
                    threshold_diff[f"{rule}.{name}"] = {
                        "old": effective.get(name),
                        "new": value,
                    }
                stored_thresholds.setdefault(rule, {})[name] = value
        runtime.store.async_update_settings(detection_thresholds=stored_thresholds)

    # Server-computed stamping only: never trust a client-supplied timestamp.
    if CONF_EXTERNAL_CONNECTIONS_ENABLED in changes:
        current = runtime.store.settings.get(CONF_EXTERNAL_CONNECTIONS_ENABLED)
        if changes[CONF_EXTERNAL_CONNECTIONS_ENABLED] != current:
            changes["external_connections_changed_at"] = dt_util.utcnow().isoformat()

    if changes:
        before = dict(runtime.store.settings)
        runtime.store.async_update_settings(**changes)
        if restarts_grace(before, runtime.store.settings):
            runtime.store.async_reset_mfa_grace()
        async_sync_tls_verify_issue(hass, runtime.store.settings)

    if any(
        key in changes
        for key in (
            CONF_SYSLOG_TRANSPORT,
            CONF_SYSLOG_FORMAT,
            CONF_SYSLOG_HOST,
            CONF_SYSLOG_PORT,
            CONF_SYSLOG_TLS_VERIFY,
            CONF_SYSLOG_FACILITY,
        )
    ):
        await runtime.syslog.async_reconfigure()

    if changes or secret_changes or threshold_diff:
        # Secrets are masked here, before entering the audit path.
        audited_changes: dict[str, Any] = {
            **changes,
            **{key: REDACTED_PLACEHOLDER for key in secret_changes},
        }
        if threshold_diff:
            audited_changes["detection_thresholds"] = threshold_diff
        runtime.audit.async_log(
            "soc_config_change",
            user_id=connection.user.id,
            detail={"action": "settings_changed", "changes": audited_changes},
        )
    payload = await _masked_settings(runtime.store.settings, runtime.secrets)
    payload["syslog_status"] = runtime.syslog.status
    payload["snmp_status"], payload["snmp_config_error"] = await async_snmp_status_for_panel(
        runtime.store.settings, runtime.store.data.get("snmp_status"), runtime.secrets
    )
    payload["syslog_receiver_status"] = runtime.store.data.get("syslog_receiver_status")
    connection.send_result(msg["id"], payload)


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/subscribe", vol.Optional("topic", default="dashboard"): str}
)
@callback
def ws_subscribe(hass: HomeAssistant, connection, msg: dict) -> None:
    """Push a lightweight 'refresh' ping whenever the named topic updates.

    Signals only that something changed, not what.
    """

    @callback
    def _forward(*_args: Any) -> None:
        connection.send_message(websocket_api.messages.event_message(msg["id"], {"topic": msg["topic"]}))

    unsub = async_dispatcher_connect(hass, f"{SIGNAL_UPDATE}_{msg['topic']}", _forward)
    connection.subscriptions[msg["id"]] = unsub
    connection.send_result(msg["id"])


def _dashboard_edit_enabled(hass: HomeAssistant) -> bool:
    """The owner's opt-in switch. Fails closed when the runtime is not up."""
    try:
        return bool(
            _runtime(hass).store.settings.get(
                CONF_DASHBOARD_EDIT_ENABLED, DEFAULT_DASHBOARD_EDIT_ENABLED
            )
        )
    except RuntimeError:
        return False


def _send_dashboard_error(
    hass: HomeAssistant, connection, msg: dict, err: DashboardFileError
) -> None:
    """Send the coded refusal and record the attempt.

    Every refusal is audited, not just the write ones: a rejected path is the
    signal worth keeping, and it is cheap.
    """
    try:
        _runtime(hass).audit.async_log(
            DASHBOARD_AUDIT_DENIED,
            user_id=connection.user.id,
            detail={
                "command": msg.get("type"),
                "path": msg.get("path"),
                # Not "code": the audit redactor masks that key (alarm codes).
                "refusal": err.code,
                "reason": err.message,
            },
        )
    except RuntimeError:
        pass
    connection.send_error(msg["id"], err.code, err.message)


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/dashboards/list"})
@websocket_api.async_response
async def ws_dashboards_list(hass: HomeAssistant, connection, msg: dict) -> None:
    """Editable YAML files under <config>/dashboards, and whether editing is on."""
    if not _dashboard_edit_enabled(hass):
        connection.send_result(
            msg["id"],
            {
                "enabled": False,
                "root": dashboard_files.DASHBOARDS_DIRNAME,
                "root_exists": False,
                "truncated": False,
                "max_bytes": dashboard_files.MAX_FILE_BYTES,
                "files": [],
            },
        )
        return
    payload = await dashboard_files.async_list_files(hass)
    payload["enabled"] = True
    connection.send_result(msg["id"], payload)


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/dashboards/read", vol.Required("path"): cv.string}
)
@websocket_api.async_response
async def ws_dashboards_read(hass: HomeAssistant, connection, msg: dict) -> None:
    """One file's text plus the digest its write must present back."""
    if not _dashboard_edit_enabled(hass):
        connection.send_error(
            msg["id"], dashboard_files.ERR_DISABLED, "Dashboard file editing is turned off"
        )
        return
    try:
        result = await dashboard_files.async_read_file(hass, msg["path"])
    except DashboardFileError as err:
        _send_dashboard_error(hass, connection, msg, err)
        return
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/dashboards/validate",
        vol.Required("content"): cv.string,
        vol.Optional("path"): cv.string,
    }
)
@websocket_api.async_response
async def ws_dashboards_validate(hass: HomeAssistant, connection, msg: dict) -> None:
    """The authoritative verdict on a draft; the panel's own parse is advisory."""
    if not _dashboard_edit_enabled(hass):
        connection.send_error(
            msg["id"], dashboard_files.ERR_DISABLED, "Dashboard file editing is turned off"
        )
        return
    try:
        result = await dashboard_files.async_validate(hass, msg["content"], msg.get("path"))
    except DashboardFileError as err:
        _send_dashboard_error(hass, connection, msg, err)
        return
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/dashboards/write",
        vol.Required("path"): cv.string,
        vol.Required("content"): cv.string,
        vol.Required("expected_sha256"): vol.All(cv.string, vol.Match(r"^[0-9a-f]{64}$")),
        vol.Required("reason"): vol.All(cv.string, vol.Length(min=1, max=500)),
    }
)
@websocket_api.async_response
async def ws_dashboards_write(hass: HomeAssistant, connection, msg: dict) -> None:
    """Overwrite one dashboard file. Refuses a stale digest or invalid YAML."""
    if not _dashboard_edit_enabled(hass):
        connection.send_error(
            msg["id"], dashboard_files.ERR_DISABLED, "Dashboard file editing is turned off"
        )
        return
    try:
        result = await dashboard_files.async_write_file(
            hass, msg["path"], msg["content"], msg["expected_sha256"]
        )
    except DashboardFileError as err:
        if err.code == dashboard_files.ERR_CONFLICT:
            # A conflict is not a denial: the panel reloads and the draft is kept.
            connection.send_error(msg["id"], err.code, err.message)
            return
        _send_dashboard_error(hass, connection, msg, err)
        return
    _runtime(hass).audit.async_log(
        DASHBOARD_AUDIT_WRITE,
        user_id=connection.user.id,
        detail={
            "path": result["path"],
            "reason": msg["reason"],
            "bytes": result["bytes"],
            "sha256_before": result["previous_sha256"],
            "sha256_after": result["sha256"],
            "backup": result["backup"],
        },
        flush=True,
    )
    connection.send_result(msg["id"], result)


# Owner-only, regardless of access_level: the baseline and snapshot carry
# the gateway's firewall policies, zones and ACL rules, the same attack
# surface map firewall status withholds from non-owners.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/unifi_ledger/get"})
@websocket_api.async_response
async def ws_unifi_ledger_get(hass: HomeAssistant, connection, msg: dict) -> None:
    """The UniFi configuration baseline, current snapshot, drift, and history.

    Read-only. Drift transitions are recorded by the periodic pass, not here,
    so looking at the panel never writes history.
    """
    runtime = _runtime(hass)
    connection.send_result(
        msg["id"],
        await config_ledger.async_ledger_state(hass, runtime.store, runtime.secrets),
    )


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/unifi_ledger/accept",
        vol.Required("digest"): vol.All(cv.string, vol.Match(r"^[0-9a-f]{64}$")),
    }
)
@websocket_api.async_response
async def ws_unifi_ledger_accept(hass: HomeAssistant, connection, msg: dict) -> None:
    """Accept the current configuration as the baseline.

    The digest the panel displayed must still describe the controller, so a
    change made between the render and the click is refused rather than
    silently blessed.
    """
    runtime = _runtime(hass)
    state = await config_ledger.async_ledger_state(hass, runtime.store, runtime.secrets)
    if not state["available"]:
        connection.send_error(msg["id"], "not_available", state["error"] or "Configuration could not be read")
        return
    current = state["current"] or {}
    if current.get("digest") != msg["digest"]:
        connection.send_error(
            msg["id"],
            "stale_snapshot",
            "The configuration changed since it was displayed; reload before accepting it",
        )
        return
    baseline = config_ledger.accept_baseline(
        runtime.store, runtime.audit, current, user_id=connection.user.id
    )
    connection.send_result(msg["id"], {"baseline": baseline})


# Owner-only: which policies, ACL rules and SSIDs use a network is part of the
# firewall map unifi_ledger/get keeps from non-owners.
@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/unifi/network_references",
        vol.Required("network_id"): cv.string,
    }
)
@websocket_api.async_response
async def ws_unifi_network_references(hass: HomeAssistant, connection, msg: dict) -> None:
    """What else on the site refers to one network."""
    runtime = _runtime(hass)
    from .unifi import UniFiError, async_network_references

    try:
        result = await async_network_references(
            hass, runtime.store, runtime.secrets, msg["network_id"]
        )
    except UniFiError as err:
        connection.send_error(msg["id"], "invalid_network_id", str(err))
        return
    connection.send_result(msg["id"], result)


# --- UniFi history (background monitor) -------------------------------------
# Owner-only, like network/overview: threat rows and the presence timeline name
# clients by address and MAC and say where each device was and when.


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/unifi_history/summary"})
@callback
def ws_unifi_history_summary(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    now_ms = int(dt_util.utcnow().timestamp() * 1000)
    summary = runtime.unifi_history.summary(now_ms)
    summary["enabled"] = runtime.unifi_monitor.enabled
    connection.send_result(msg["id"], summary)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/unifi_history/threats",
        vol.Optional("since_ms"): vol.Coerce(int),
        vol.Optional("severity"): vol.In(["high", "medium", "low", "unknown"]),
        vol.Optional("action"): vol.In(["alert", "block", "unknown"]),
        vol.Optional("address"): vol.All(cv.string, vol.Length(max=64)),
        vol.Optional("include_ignored", default=True): bool,
        vol.Optional("limit", default=200): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    }
)
@callback
def ws_unifi_history_threats(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    address = (msg.get("address") or "").strip().lower() or None
    rows = runtime.unifi_history.query_threats(
        since_ms=msg.get("since_ms"),
        severity=msg.get("severity"),
        action=msg.get("action"),
        address=address,
        include_ignored=msg["include_ignored"],
        limit=msg["limit"],
    )
    connection.send_result(msg["id"], {"threats": rows})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/unifi_history/client",
        vol.Required("mac"): vol.All(cv.string, vol.Length(max=17)),
        vol.Optional("limit", default=200): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    }
)
@callback
def ws_unifi_history_client(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    mac = msg["mac"].strip().lower()
    client = runtime.unifi_history.clients.get(mac)
    connection.send_result(
        msg["id"],
        {
            "mac": mac,
            "client": client,
            "events": runtime.unifi_history.client_timeline(mac, limit=msg["limit"]),
        },
    )


# Login and threat origins (geoip.py). Owner-only: the summary describes where
# household members sign in from, even though it carries no address.
@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/geo/status"})
@websocket_api.async_response
async def ws_geo_status(hass: HomeAssistant, connection, msg: dict) -> None:
    connection.send_result(msg["id"], await _runtime(hass).geoip.async_status())


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/geo/update_database"})
@websocket_api.async_response
async def ws_geo_update_database(hass: HomeAssistant, connection, msg: dict) -> None:
    from .geoip import GeoDatabaseError

    runtime = _runtime(hass)
    try:
        status = await runtime.geoip.async_update()
    except GeoDatabaseError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    runtime.audit.async_log(
        "soc_config_change",
        user_id=connection.user.id,
        detail={"action": "geo_database_updated", "month": status["month"], "ranges": status["ranges"]},
    )
    connection.send_result(msg["id"], status)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/geo/summary",
        vol.Optional("days", default=30): vol.All(vol.Coerce(int), vol.In([30, 90])),
    }
)
@websocket_api.async_response
async def ws_geo_summary(hass: HomeAssistant, connection, msg: dict) -> None:
    from .geoip import async_build_summary

    connection.send_result(msg["id"], await async_build_summary(_runtime(hass), days=msg["days"]))


# Client containment (unifi_containment.py). All four are owner-only: the plan
# and the list name clients by MAC, address and network, and apply and release
# create and delete gateway policies. Apply and release also need write-back
# enabled with its own key, and both are audited whether they succeed or fail.
_CONTAINMENT_MAC = vol.All(cv.string, vol.Length(min=12, max=17))


def _containment_error(connection, msg_id: int, err: Exception) -> None:
    from .unifi import UniFiError
    from .unifi_containment import ContainmentError

    if isinstance(err, ContainmentError):
        connection.send_error(msg_id, err.reason, str(err))
    elif isinstance(err, UniFiError):
        connection.send_error(msg_id, "unifi_error", str(err))
    else:
        connection.send_error(msg_id, "unknown_error", f"Unexpected error: {err}")


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/unifi_containment/plan",
        vol.Required("mac"): _CONTAINMENT_MAC,
        vol.Required("preset"): vol.In(CONTAINMENT_PRESETS),
    }
)
@websocket_api.async_response
async def ws_unifi_containment_plan(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi_containment import async_plan

    runtime = _runtime(hass)
    try:
        plan = await async_plan(hass, runtime.store, runtime.secrets, msg["mac"], msg["preset"])
    except Exception as err:  # noqa: BLE001 - the panel gets a reason, never a trace
        if not _is_expected_containment_error(err):
            _LOGGER.exception("Unexpected UniFi containment plan error")
        _containment_error(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], plan)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/unifi_containment/apply",
        vol.Required("mac"): _CONTAINMENT_MAC,
        vol.Required("preset"): vol.In(CONTAINMENT_PRESETS),
    }
)
@websocket_api.async_response
async def ws_unifi_containment_apply(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi_containment import async_apply

    runtime = _runtime(hass)
    detail: dict[str, Any] = {"mac": msg["mac"].strip().lower(), "preset": msg["preset"]}
    try:
        result = await async_apply(hass, runtime.store, runtime.secrets, msg["mac"], msg["preset"])
    except Exception as err:  # noqa: BLE001
        if not _is_expected_containment_error(err):
            _LOGGER.exception("Unexpected UniFi containment apply error")
        runtime.audit.async_log(
            "unifi_containment",
            user_id=connection.user.id,
            detail={
                **detail,
                "action": "contain_failed",
                "reason": getattr(err, "reason", "unifi_error"),
                "error": str(err),
                **getattr(err, "detail", {}),
            },
        )
        _containment_error(connection, msg["id"], err)
        return
    runtime.audit.async_log(
        "unifi_containment",
        user_id=connection.user.id,
        detail={
            **detail,
            "action": "contained",
            "policy_ids": [p["id"] for p in result["policies"]],
            "acl_rule_ids": [r["id"] for r in result["acl_rules"]],
            "reordered": result["reordered"],
        },
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/unifi_containment/release", vol.Required("mac"): _CONTAINMENT_MAC}
)
@websocket_api.async_response
async def ws_unifi_containment_release(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi_containment import async_release

    runtime = _runtime(hass)
    detail: dict[str, Any] = {"mac": msg["mac"].strip().lower()}
    try:
        result = await async_release(hass, runtime.store, runtime.secrets, msg["mac"])
    except Exception as err:  # noqa: BLE001
        if not _is_expected_containment_error(err):
            _LOGGER.exception("Unexpected UniFi containment release error")
        runtime.audit.async_log(
            "unifi_containment",
            user_id=connection.user.id,
            detail={
                **detail,
                "action": "release_failed",
                "reason": getattr(err, "reason", "unifi_error"),
                "error": str(err),
                **getattr(err, "detail", {}),
            },
        )
        _containment_error(connection, msg["id"], err)
        return
    runtime.audit.async_log(
        "unifi_containment",
        user_id=connection.user.id,
        detail={**detail, "action": "released", "deleted": result["deleted"]},
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/unifi_containment/list"})
@websocket_api.async_response
async def ws_unifi_containment_list(hass: HomeAssistant, connection, msg: dict) -> None:
    from .unifi_containment import async_list

    runtime = _runtime(hass)
    result = await async_list(hass, runtime.store, runtime.secrets)
    result["write_enabled"] = bool(
        runtime.store.settings.get(CONF_UNIFI_NETWORK_WRITE_ENABLED, DEFAULT_UNIFI_NETWORK_WRITE_ENABLED)
    )
    connection.send_result(msg["id"], result)


def _is_expected_containment_error(err: Exception) -> bool:
    from .unifi import UniFiError
    from .unifi_containment import ContainmentError

    return isinstance(err, (ContainmentError, UniFiError))


def _ssh_enabled(hass: HomeAssistant) -> bool:
    """The owner's opt-in switch. Fails closed when the runtime is not up."""
    try:
        return bool(
            _runtime(hass).store.settings.get(
                CONF_SSH_COLLECTION_ENABLED, DEFAULT_SSH_COLLECTION_ENABLED
            )
        )
    except RuntimeError:
        return False


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/ssh/status"})
@websocket_api.async_response
async def ws_ssh_status(hass: HomeAssistant, connection, msg: dict) -> None:
    """Whether collection is on, whether a keypair exists, and the allowlist.

    Returns the public key so the owner can paste it into the controller's
    SSH Keys panel; the private half never leaves the secret store.
    """
    runtime = _runtime(hass)
    public_key = await ssh_devices.async_public_key(hass, runtime.secrets)
    connection.send_result(
        msg["id"],
        {
            "enabled": _ssh_enabled(hass),
            "username": runtime.store.settings.get(CONF_SSH_USERNAME),
            "public_key": public_key,
            "has_keypair": public_key is not None,
            "commands": ssh_devices.command_catalog(),
            "host_keys": ssh_devices.pinned_host_keys(runtime.store),
        },
    )


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/ssh/generate_key"})
@websocket_api.async_response
async def ws_ssh_generate_key(hass: HomeAssistant, connection, msg: dict) -> None:
    """Create a new keypair, replacing any existing one.

    Replacing the pair locks HA SOC out of every device until the new public
    key is pasted into the controller and the devices re-provision, so the
    change is audited with that consequence in mind.
    """
    runtime = _runtime(hass)
    had_key = await ssh_devices.async_public_key(hass, runtime.secrets) is not None
    public_key = await ssh_devices.async_generate_keypair(hass, runtime.secrets)
    runtime.audit.async_log(
        ssh_devices.AUDIT_CATEGORY_KEY,
        user_id=connection.user.id,
        detail={"action": "generated", "replaced_existing": had_key},
        flush=True,
    )
    connection.send_result(msg["id"], {"public_key": public_key})


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/ssh/clear_key"})
@websocket_api.async_response
async def ws_ssh_clear_key(hass: HomeAssistant, connection, msg: dict) -> None:
    """Delete the stored private key. Pinned host keys are left alone."""
    runtime = _runtime(hass)
    await ssh_devices.async_clear_keypair(runtime.secrets)
    runtime.audit.async_log(
        ssh_devices.AUDIT_CATEGORY_KEY,
        user_id=connection.user.id,
        detail={"action": "cleared"},
        flush=True,
    )
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/ssh/forget_host_key",
        vol.Required("host"): cv.string,
    }
)
@websocket_api.async_response
async def ws_ssh_forget_host_key(hass: HomeAssistant, connection, msg: dict) -> None:
    """Unpin one device's host key so the next connection pins afresh."""
    runtime = _runtime(hass)
    forgotten = ssh_devices.forget_host_key(runtime.store, msg["host"])
    if forgotten:
        runtime.audit.async_log(
            ssh_devices.AUDIT_CATEGORY_HOST_KEY,
            user_id=connection.user.id,
            detail={"action": "forgotten", "host": msg["host"]},
            flush=True,
        )
    connection.send_result(msg["id"], {"forgotten": forgotten})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/ssh/run",
        vol.Required("host"): cv.string,
        vol.Required("command_ids"): vol.All(
            cv.ensure_list, vol.Length(min=1, max=len(ssh_devices.COMMANDS)), [cv.string]
        ),
    }
)
@websocket_api.async_response
async def ws_ssh_run(hass: HomeAssistant, connection, msg: dict) -> None:
    """Run allowlisted read-only commands on one device.

    Output is returned to the caller and nowhere else: it is not persisted and
    the audit record carries the command ids and their outcomes, never the
    text, because a configuration dump is exactly the thing an audit log
    should not accumulate.
    """
    runtime = _runtime(hass)
    if not _ssh_enabled(hass):
        connection.send_error(
            msg["id"], ssh_devices.ERR_DISABLED, "Device SSH collection is turned off"
        )
        return
    username = runtime.store.settings.get(CONF_SSH_USERNAME)
    try:
        result = await ssh_devices.async_run_commands(
            hass,
            runtime.store,
            runtime.secrets,
            msg["host"],
            msg["command_ids"],
            username=username or "",
        )
    except ssh_devices.SshDeviceError as err:
        runtime.audit.async_log(
            ssh_devices.AUDIT_CATEGORY_HOST_KEY
            if err.code == ssh_devices.ERR_HOST_KEY_CHANGED
            else ssh_devices.AUDIT_CATEGORY_RUN,
            user_id=connection.user.id,
            detail={
                "host": msg.get("host"),
                "command_ids": msg.get("command_ids"),
                "refusal": err.code,
                "reason": err.message,
            },
            flush=True,
        )
        connection.send_error(msg["id"], err.code, err.message)
        return

    runtime.audit.async_log(
        ssh_devices.AUDIT_CATEGORY_RUN,
        user_id=connection.user.id,
        detail={
            "host": result["host"],
            "username": result["username"],
            "host_key_fingerprint": result["host_key_fingerprint"],
            "host_key_pinned_now": result["host_key_pinned_now"],
            # Outcomes, never output.
            "outcomes": {r["command_id"]: r["state"] for r in result["results"]},
        },
        flush=True,
    )
    connection.send_result(msg["id"], result)


# --- Terminal app -----------------------------------------------------------
#
# Opening a session, sending input, resizing and running a command are
# owner-only whatever access_level says, because they are a root shell on the
# host (the same bar as ha_soc/ssh/run). Status, close, transcript and export
# events follow the owner-or-admins tier of the rest of the panel. A session is a subscription: output arrives as events on the open
# command's id until either side closes it, and the browser going away closes
# it too. Bytes ride as base64 in both directions because a terminal stream is
# not text. Shapes: docs/protocol.md; design: docs/TERMINAL-DESIGN.md.


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/terminal/status"})
@websocket_api.async_response
async def ws_terminal_status(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    status = await terminal.async_terminal_status(hass, runtime.secrets, runtime.terminal)
    status["sessions"] = runtime.terminal.async_session_summaries()
    connection.send_result(msg["id"], status)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/open",
        vol.Optional("target", default=terminal.TARGET_SELF): cv.string,
        vol.Optional("cols", default=80): vol.All(int, vol.Range(min=10, max=500)),
        vol.Optional("rows", default=24): vol.All(int, vol.Range(min=4, max=200)),
    }
)
@websocket_api.async_response
async def ws_terminal_open(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    msg_id = msg["id"]

    @callback
    def _send(event: dict) -> None:
        connection.send_message(websocket_api.event_message(msg_id, event))

    try:
        session = await runtime.terminal.async_open(
            user_id=connection.user.id,
            target=msg.get("target", terminal.TARGET_SELF),
            cols=msg.get("cols", 80),
            rows=msg.get("rows", 24),
            send=_send,
        )
    except terminal.TerminalError as err:
        connection.send_error(msg_id, err.code, err.message)
        return

    session_id = session.session_id

    @callback
    def _on_unsubscribe() -> None:
        # The browser went away or unsubscribed: the session ends with it.
        hass.async_create_task(
            runtime.terminal.async_close(session_id, None, "connection_lost")
        )

    connection.subscriptions[msg_id] = _on_unsubscribe
    opened = {
        "session_id": session_id,
        "target": session.target,
        "host": session.host,
        "started": session.started.isoformat(),
        "recorded": session.recorded,
        "max_session_seconds": terminal.MAX_SESSION_SECONDS,
    }
    connection.send_result(msg_id, opened)
    # The subscribe helper in the frontend discards the result message, so the
    # same facts follow as the first event on the subscription.
    _send({"kind": "opened", **opened})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/input",
        vol.Required("session_id"): cv.string,
        vol.Required("data"): vol.All(cv.string, vol.Length(max=terminal.MAX_INPUT_BYTES * 2)),
    }
)
@websocket_api.async_response
async def ws_terminal_input(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    try:
        await runtime.terminal.async_input(msg["session_id"], connection.user.id, msg["data"])
    except terminal.TerminalError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/resize",
        vol.Required("session_id"): cv.string,
        vol.Required("cols"): vol.All(int, vol.Range(min=10, max=500)),
        vol.Required("rows"): vol.All(int, vol.Range(min=4, max=200)),
    }
)
@websocket_api.async_response
async def ws_terminal_resize(hass: HomeAssistant, connection, msg: dict) -> None:
    runtime = _runtime(hass)
    try:
        await runtime.terminal.async_resize(
            msg["session_id"], connection.user.id, msg["cols"], msg["rows"]
        )
    except terminal.TerminalError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], {"ok": True})


@require_soc_access
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_soc/terminal/close", vol.Required("session_id"): cv.string}
)
@websocket_api.async_response
async def ws_terminal_close(hass: HomeAssistant, connection, msg: dict) -> None:
    """Close a session. The owner may close any user's session (the session
    list shows everyone's sessions); anyone else may only close their own."""
    runtime = _runtime(hass)
    allow_any = bool(connection.user.is_owner)
    session = runtime.terminal.sessions.get(msg["session_id"])
    closing_someone_elses = bool(session and session.user_id != connection.user.id)
    try:
        await runtime.terminal.async_close(
            msg["session_id"],
            connection.user.id,
            "owner_closed" if closing_someone_elses else "user_closed",
            allow_any=allow_any,
        )
    except terminal.TerminalError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], {"closed": True})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/run",
        vol.Required("command"): vol.All(cv.string, vol.Length(min=1, max=4096)),
        vol.Optional("timeout_seconds", default=terminal.RUN_DEFAULT_TIMEOUT_SECONDS): vol.All(
            int, vol.Range(min=1, max=terminal.RUN_MAX_TIMEOUT_SECONDS)
        ),
    }
)
@websocket_api.async_response
async def ws_terminal_run(hass: HomeAssistant, connection, msg: dict) -> None:
    """Run one command through the app's one-shot listener; no interactive session.

    One run in flight per user (the app enforces nothing of the kind on its
    own, so this is the only limiter); a second attempt is refused with
    terminal_busy rather than queued.
    """
    runtime = _runtime(hass)
    try:
        result = await runtime.terminal.async_run(
            user_id=connection.user.id,
            command=msg["command"],
            timeout_seconds=msg["timeout_seconds"],
        )
    except terminal.TerminalError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/transcript",
        vol.Required("session_id"): vol.Match(r"^[A-Za-z0-9_-]+$"),
    }
)
@websocket_api.async_response
async def ws_terminal_transcript(hass: HomeAssistant, connection, msg: dict) -> None:
    """Download a recorded transcript, hash-verified against what the app wrote."""
    runtime = _runtime(hass)
    try:
        result = await runtime.terminal.async_transcript(
            user_id=connection.user.id,
            session_id=msg["session_id"],
            allow_any=bool(connection.user.is_owner),
        )
    except terminal.TerminalError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], result)


@require_soc_access
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/export_event",
        vol.Required("kind"): vol.In(list(terminal.EXPORT_KINDS)),
        vol.Optional("session_id"): cv.string,
        vol.Required("lines"): vol.All(int, vol.Range(min=0)),
        vol.Required("bytes"): vol.All(int, vol.Range(min=0)),
        vol.Required("sha256"): vol.All(cv.string, vol.Length(min=64, max=64)),
    }
)
@websocket_api.async_response
async def ws_terminal_export_event(hass: HomeAssistant, connection, msg: dict) -> None:
    """Record that screen text left the panel by copy or download.

    The panel computes the hash client-side (crypto.subtle.digest) over
    what it copied or downloaded, before this call. Core cannot see those
    bytes, so the audit record stores the hash marked ``client_asserted``:
    it identifies what the browser claims it exported, not something Core
    verified. Copying still succeeds even when this call fails; the panel
    shows a warning in that case rather than blocking the clipboard.
    """
    runtime = _runtime(hass)
    runtime.audit.async_log(
        terminal.AUDIT_CATEGORY_EXPORT,
        user_id=connection.user.id,
        detail={
            "kind": msg["kind"],
            "session_id": msg.get("session_id"),
            "lines": msg["lines"],
            "bytes": msg["bytes"],
            "sha256": msg["sha256"],
            "hash_source": terminal.HASH_SOURCE_CLIENT,
        },
        flush=True,
    )
    connection.send_result(msg["id"], {"ok": True})


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/terminal/app_control",
        vol.Required("action"): vol.In(["start", "restart"]),
    }
)
@websocket_api.async_response
async def ws_terminal_app_control(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: start or restart the Terminal app via the Supervisor.

    Fixes the boot: manual dead end where a stopped app left the owner with
    nothing but a pointer to Settings, Apps (docs/TERMINAL-DESIGN.md).
    """
    runtime = _runtime(hass)
    result = await terminal.async_app_control(hass, msg["action"])
    runtime.audit.async_log(
        terminal.AUDIT_CATEGORY_APP_CONTROL,
        user_id=connection.user.id,
        detail={"action": msg["action"], "result": result},
        flush=True,
    )
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/terminal/forget_pairing"})
@websocket_api.async_response
async def ws_terminal_forget_pairing(hass: HomeAssistant, connection, msg: dict) -> None:
    """Owner-only: clear the pinned ttyd credential so the app can re-pair.

    The confirmation bar is the panel's own confirm dialog on this
    destructive-but-recoverable action (the app re-pairs on its own within a
    minute of the next ``ha_soc.pair_terminal`` call); no server-side
    propose/confirm round trip is warranted for a single stored secret.
    """
    runtime = _runtime(hass)
    await terminal.async_forget_pairing(runtime.secrets)
    runtime.audit.async_log(
        terminal.AUDIT_CATEGORY_FORGET_PAIRING,
        user_id=connection.user.id,
        detail={},
        flush=True,
    )
    connection.send_result(msg["id"], {"ok": True})


# --- HACS force refresh and update -------------------------------------------
#
# Reading what HACS has downloaded is a panel read; forcing a refresh spends
# GitHub API calls and installing updates changes the code that runs in this
# process, so both writes are owner-only regardless of the access setting.


@require_soc_access
@websocket_api.websocket_command({vol.Required("type"): "ha_soc/hacs/status"})
@websocket_api.async_response
async def ws_hacs_status(hass: HomeAssistant, connection, msg: dict) -> None:
    from .hacs_updates import async_hacs_status

    runtime = _runtime(hass)
    connection.send_result(msg["id"], await async_hacs_status(hass, runtime.store))


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/hacs/refresh_all",
        vol.Optional("owners"): vol.All(cv.ensure_list, [cv.string], vol.Length(max=50)),
        vol.Optional("repository_ids"): vol.All(cv.ensure_list, [cv.string], vol.Length(max=200)),
    }
)
@websocket_api.async_response
async def ws_hacs_refresh_all(hass: HomeAssistant, connection, msg: dict) -> None:
    from .hacs_updates import HacsBusy, HacsUnavailable, async_hacs_refresh_all

    runtime = _runtime(hass)
    try:
        result = await async_hacs_refresh_all(
            hass,
            runtime.store,
            runtime.audit,
            user_id=connection.user.id,
            owners=msg.get("owners"),
            repository_ids=msg.get("repository_ids"),
        )
    except HacsBusy as err:
        connection.send_error(msg["id"], "hacs_busy", str(err))
        return
    except HacsUnavailable as err:
        connection.send_error(msg["id"], "hacs_unavailable", str(err))
        return
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/hacs/update_all",
        vol.Optional("owners"): vol.All(cv.ensure_list, [cv.string], vol.Length(max=50)),
        vol.Optional("repository_ids"): vol.All(cv.ensure_list, [cv.string], vol.Length(max=200)),
    }
)
@websocket_api.async_response
async def ws_hacs_update_all(hass: HomeAssistant, connection, msg: dict) -> None:
    from .hacs_updates import HacsBusy, HacsUnavailable, async_hacs_update_all

    runtime = _runtime(hass)
    try:
        result = await async_hacs_update_all(
            hass,
            runtime.store,
            runtime.audit,
            user_id=connection.user.id,
            owners=msg.get("owners"),
            repository_ids=msg.get("repository_ids"),
        )
    except HacsBusy as err:
        connection.send_error(msg["id"], "hacs_busy", str(err))
        return
    except HacsUnavailable as err:
        connection.send_error(msg["id"], "hacs_unavailable", str(err))
        return
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/hacs/enable_update_entities",
        vol.Optional("repository_ids"): vol.All(cv.ensure_list, [cv.string], vol.Length(max=200)),
    }
)
@websocket_api.async_response
async def ws_hacs_enable_update_entities(hass: HomeAssistant, connection, msg: dict) -> None:
    """Clear disabled_by on the update entities of installed repositories.

    Owner-only like the installs it unblocks: an enabled update entity is
    what lets an install run at all.
    """
    from .hacs_updates import HacsUnavailable, async_enable_update_entities

    runtime = _runtime(hass)
    try:
        result = await async_enable_update_entities(
            hass,
            runtime.audit,
            user_id=connection.user.id,
            repository_ids=msg.get("repository_ids"),
        )
    except HacsUnavailable as err:
        connection.send_error(msg["id"], "hacs_unavailable", str(err))
        return
    connection.send_result(msg["id"], result)


@require_owner
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_soc/hacs/set_owners",
        vol.Required("owners"): vol.All(cv.ensure_list, [cv.string], vol.Length(max=50)),
    }
)
@websocket_api.async_response
async def ws_hacs_set_owners(hass: HomeAssistant, connection, msg: dict) -> None:
    from .hacs_updates import async_hacs_set_owners, async_hacs_status

    runtime = _runtime(hass)
    await async_hacs_set_owners(
        runtime.store, msg["owners"], runtime.audit, user_id=connection.user.id
    )
    connection.send_result(msg["id"], await async_hacs_status(hass, runtime.store))
