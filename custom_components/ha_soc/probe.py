"""Optional HA SOC Probe add-on integration, Supervisor-only host visibility.

The boundary between what this integration can see on its own and what
needs the companion add-on. Protocol and authentication rules are in
docs/protocol.md and docs/security.md.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

import homeassistant.util.dt as dt_util
import voluptuous as vol
from homeassistant.const import HASSIO_USER_NAME
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers.hassio import is_hassio

from .const import (
    CONF_NETSCAN_PORT_LIST,
    NETSCAN_ACCEPTS,
    NETSCAN_CAPABILITY_PRESENCE,
    DOMAIN,
    FIREWALL_CAPABILITIES,
    FIREWALL_REPORT_REASON_MAX,
    FIREWALL_RULE_ACTIONS,
    FIREWALL_RULE_FAMILIES,
    FIREWALL_RULE_PROTOS,
    NETSCAN_CAPABILITIES,
    PROBE_ADDON_NAME,
    SERVICE_INGEST_PROBE_RESULT,
    SERVICE_POLL_FIREWALL_COMMAND,
    SERVICE_POLL_NETSCAN_CONFIG,
    SERVICE_POLL_SNMP_CONFIG,
    SERVICE_POLL_SYSLOG_RECEIVER_CONFIG,
    SYSLOG_RECEIVER_FIELD_MAX,
    SYSLOG_RECEIVER_MAX_BATCH,
    SYSLOG_RECEIVER_MESSAGE_MAX,
    SYSLOG_RECEIVER_STATUS_ERROR_MAX,
)
from .containers import cached_addons_info
from .firewall import (
    async_next_addon_command,
    async_report_from_addon,
    async_verify_or_pin_secret,
)
from .netscan import (
    NETSCAN_HOST_SCHEMA,
    NETSCAN_MAX_HOSTS_PER_RESULT,
    NETSCAN_TRIAL_SCHEMA,
    strip_der,
    validate_port_list,
)
from .netscan import async_config_for_probe as async_netscan_config_for_probe
from .secrets_store import HaSocSecretStore
from .snmp import async_config_for_probe
from .store import HaSocData
from .syslog_receiver import async_config_for_probe as async_syslog_receiver_config_for_probe

if TYPE_CHECKING:
    # Type-only import: this module must stay importable without audit.py at runtime.
    from .audit import AuditLog
    from .inventory import NetworkInventory

_LOGGER = logging.getLogger(__name__)

# The audit record is written for every rejection; only the WARNING log line is rate-limited.
_REJECT_WARN_INTERVAL_SECONDS = 600
_SNMP_STATUS_ERROR_MAX = 200

_PORT_SCHEMA = vol.Schema(
    {
        vol.Required("port"): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Required("proto"): vol.In(["tcp", "udp"]),
        vol.Optional("process"): vol.Any(None, str),
        vol.Optional("address"): vol.Any(None, str),
        vol.Optional("interface"): vol.Any(None, str),
    }
)

# What the add-on reads back from iptables: RULE_SCHEMA's vocabulary plus the numeric icmp_code
# it cannot name; firewall.normalize_known_rule settles the shape before storage.
KNOWN_RULE_SCHEMA = vol.Schema(
    {
        vol.Required("action"): vol.In(FIREWALL_RULE_ACTIONS),
        vol.Required("proto"): vol.In(FIREWALL_RULE_PROTOS),
        vol.Optional("port"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))),
        vol.Optional("ports"): vol.Any(None, str),
        vol.Optional("icmp_code"): vol.Any(None, str, int),
        vol.Optional("source"): vol.Any(None, str),
        vol.Optional("destination"): vol.Any(None, str),
        vol.Optional("interface"): vol.Any(None, str),
        vol.Optional("log"): bool,
        vol.Optional("comment"): vol.Any(None, str),
        vol.Optional("family"): vol.In(FIREWALL_RULE_FAMILIES),
    }
)


def _known_capabilities(reported: dict[str, bool] | None) -> dict[str, bool] | None:
    if reported is None:
        return None
    return {key: bool(reported[key]) for key in FIREWALL_CAPABILITIES if key in reported}


def _known_netscan_capabilities(reported: dict[str, bool] | None) -> dict[str, bool] | None:
    """Same allowlist shape as _known_capabilities, for the Probe's netscan negotiation."""
    if reported is None:
        return None
    return {key: bool(reported[key]) for key in NETSCAN_CAPABILITIES if key in reported}


INGEST_SERVICE_SCHEMA = vol.Schema(
    {
        # Optional: the firewall poller calls this service too and never sends a port list.
        vol.Optional("open_ports"): [_PORT_SCHEMA],
        vol.Optional("scanner_version"): vol.Any(None, str),
        vol.Optional("firewall_known_rules"): vol.Any(None, [KNOWN_RULE_SCHEMA]),
        vol.Optional("firewall_resolved_test_id"): vol.Any(None, str),
        vol.Optional("firewall_resolved_status"): vol.Any(None, str),
        # Add-on-supplied text that is stored and rendered, so length-bounded.
        vol.Optional("firewall_resolved_reason"): vol.Any(
            None, vol.All(str, vol.Length(max=FIREWALL_REPORT_REASON_MAX))
        ),
        vol.Optional("firewall_ipv6_supported"): vol.Any(None, bool),
        # Which optional netfilter extensions the add-on found; keys outside the known set are dropped.
        vol.Optional("firewall_capabilities"): vol.Any(None, {str: bool}),
        # Host interface names from the scanner, so the rule builder can offer them all.
        vol.Optional("interfaces"): vol.Any(None, [vol.All(str, vol.Length(min=1, max=15))]),
        vol.Optional("resource_limit_state"): vol.Any(None, {str: dict}),
        # Netscan capability negotiation, same shape as firewall_capabilities: a Probe
        # build too old to send this reports nothing and the panel treats it as absent.
        vol.Optional("netscan_capabilities"): vol.Any(None, {str: bool}),
        # The Probe host's default IPv4 next hop; checked as an address by the inventory.
        vol.Optional("netscan_gateway"): vol.Any(None, vol.All(str, vol.Length(max=45))),
        # The owner-added networks the Probe swept this cycle, and a trial sweep's answer.
        vol.Optional("netscan_networks"): vol.Any(
            None, vol.All([vol.All(str, vol.Length(max=18))], vol.Length(max=8))
        ),
        vol.Optional("netscan_trial"): vol.Any(None, NETSCAN_TRIAL_SCHEMA),
        # One cycle's worth of discovered hosts; bounded so an ingest call cannot write
        # an unbounded amount of scan data.
        vol.Optional("netscan_result"): vol.Any(
            None, vol.All([NETSCAN_HOST_SCHEMA], vol.Length(max=NETSCAN_MAX_HOSTS_PER_RESULT))
        ),
        vol.Optional("snmp_status"): vol.Any(
            None,
            {
                vol.Required("enabled"): bool,
                vol.Required("running"): bool,
                vol.Optional("generation"): vol.Any(
                    None, vol.All(str, vol.Length(max=64))
                ),
                vol.Optional("listen_address"): vol.Any(
                    None, vol.All(str, vol.Length(max=45))
                ),
                vol.Optional("port"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))),
                vol.Optional("error"): vol.Any(
                    None, vol.All(str, vol.Length(max=_SNMP_STATUS_ERROR_MAX))
                ),
            },
        ),
        # One batch of received syslog entries; bounded batch size and bounded
        # per-field lengths, same flood-protection shape as netscan_result.
        vol.Optional("syslog_entries"): vol.Any(
            None,
            vol.All(
                [
                    vol.Schema(
                        {
                            vol.Required("format"): vol.In(("rfc3164", "rfc5424", "raw")),
                            vol.Optional("facility"): vol.Any(
                                None, vol.All(vol.Coerce(int), vol.Range(min=0, max=23))
                            ),
                            vol.Optional("severity"): vol.Any(
                                None, vol.All(vol.Coerce(int), vol.Range(min=0, max=7))
                            ),
                            vol.Optional("severity_name"): vol.Any(
                                None, vol.All(str, vol.Length(max=16))
                            ),
                            vol.Required("timestamp"): vol.All(str, vol.Length(max=64)),
                            vol.Optional("hostname"): vol.Any(
                                None, vol.All(str, vol.Length(max=SYSLOG_RECEIVER_FIELD_MAX))
                            ),
                            vol.Optional("app_name"): vol.Any(
                                None, vol.All(str, vol.Length(max=SYSLOG_RECEIVER_FIELD_MAX))
                            ),
                            vol.Required("message"): vol.All(
                                str, vol.Length(max=SYSLOG_RECEIVER_MESSAGE_MAX)
                            ),
                            vol.Optional("raw"): bool,
                            # The address the datagram came from; the
                            # hostname above is only what the sender claims.
                            vol.Optional("source_ip"): vol.Any(None, vol.All(str, vol.Length(max=45))),
                        }
                    )
                ],
                vol.Length(max=SYSLOG_RECEIVER_MAX_BATCH),
            ),
        ),
        vol.Optional("syslog_receiver_status"): vol.Any(
            None,
            {
                vol.Required("enabled"): bool,
                vol.Required("running"): bool,
                vol.Optional("generation"): vol.Any(
                    None, vol.All(str, vol.Length(max=64))
                ),
                vol.Optional("port"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))),
                vol.Optional("entry_count"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=0))),
                vol.Optional("last_received_at"): vol.Any(None, vol.All(str, vol.Length(max=64))),
                vol.Optional("dropped"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=0))),
                vol.Optional("error"): vol.Any(
                    None, vol.All(str, vol.Length(max=SYSLOG_RECEIVER_STATUS_ERROR_MAX))
                ),
            },
        ),
        # Optional in the schema so a missing secret reaches the handler and is audited as no_secret.
        vol.Optional("probe_secret"): vol.Any(None, str),
    }
)

POLL_FIREWALL_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("current_test_id"): vol.Any(None, str),
        vol.Optional("probe_secret"): vol.Any(None, str),
    }
)

POLL_SNMP_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("generation"): vol.Any(
            None, vol.All(str, vol.Length(max=64))
        ),
        vol.Optional("probe_secret"): vol.Any(None, str),
    }
)

# Same shape as poll_snmp_config's schema; netscan carries no secret material.
POLL_NETSCAN_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("generation"): vol.Any(
            None, vol.All(str, vol.Length(max=64))
        ),
        vol.Optional("probe_secret"): vol.Any(None, str),
    }
)

# Same shape as poll_netscan_config's schema; the syslog receiver carries no secret material.
POLL_SYSLOG_RECEIVER_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("generation"): vol.Any(
            None, vol.All(str, vol.Length(max=64))
        ),
        vol.Optional("probe_secret"): vol.Any(None, str),
    }
)


async def _async_supervisor_user_id(hass: HomeAssistant) -> str | None:
    """Resolve the Supervisor system user's id, or None when there is none."""
    try:
        # Core 2026.10 moved the key from hassio.const (DATA_HASSIO_SUPERVISOR_USER)
        # to http.const. The hacs.json floor is 2026.11, where only the new location
        # exists; the fallback covers a manual install on an older core.
        try:
            from homeassistant.components.http.const import DATA_SUPERVISOR_USER
        except ImportError:
            from homeassistant.components.hassio.const import (
                DATA_HASSIO_SUPERVISOR_USER as DATA_SUPERVISOR_USER,
            )

        supervisor_user = hass.data.get(DATA_SUPERVISOR_USER)
        if supervisor_user is not None and supervisor_user.id:
            return supervisor_user.id
    except ImportError:
        pass

    for user in await hass.auth.async_get_users():
        if user.system_generated and user.name == HASSIO_USER_NAME:
            return user.id
    return None


def _addon_info(hass: HomeAssistant) -> dict[str, Any] | None:
    """This project's own add-on's cached info dict, or None if absent."""
    slug = probe_addon_slug(hass)
    if slug is None:
        return None
    return (cached_addons_info(hass) or {}).get(slug)


def probe_addon_slug(hass: HomeAssistant) -> str | None:
    """The Supervisor slug the Probe is installed under, or None.

    Matched by the add-on's name (docs/decisions.md, 2026-09-03): the slug
    carries a prefix the Supervisor derives from the repository URL, so
    PROBE_ADDON_SLUG alone names no add-on on a repository install.
    """
    addons = cached_addons_info(hass)
    if not addons:
        return None
    for slug, info in addons.items():
        if info is not None and info.get("name") == PROBE_ADDON_NAME:
            return slug
    return None


async def async_probe_overview(hass: HomeAssistant, store: HaSocData) -> dict[str, Any]:
    """Everything the panel needs to render the Host Probe section honestly."""
    if not is_hassio(hass):
        return {
            "supervisor": False,
            "installed": False,
            "running": False,
            "version": None,
            "update_available": False,
            "result": None,
        }

    info = _addon_info(hass)
    return {
        "supervisor": True,
        # False while the Supervisor data is not loaded: "installed" is then unknown, not absent.
        "supervisor_ready": cached_addons_info(hass) is not None,
        "installed": info is not None,
        "running": bool(info is not None and info.get("state") == "started"),
        "version": info.get("version") if info is not None else None,
        "update_available": bool(info is not None and info.get("update_available")),
        "result": store.data.get("host_probe"),
    }


async def async_supervisor_call_rejection(
    hass: HomeAssistant, store: HaSocData, call: ServiceCall
) -> str | None:
    """None when the call carries the Supervisor user's context, else the reason.

    The Supervisor user id is cached on the store after the first resolution.
    A None Supervisor id means the user does not exist; nothing may pass.
    """
    supervisor_id = store.supervisor_user_id
    if supervisor_id is None:
        supervisor_id = await _async_supervisor_user_id(hass)
        store.supervisor_user_id = supervisor_id
    caller = call.context.user_id
    if caller is None or supervisor_id is None or caller != supervisor_id:
        return "not_supervisor"
    return None


def async_register_probe_service(
    hass: HomeAssistant,
    store: HaSocData,
    audit: "AuditLog",
    secrets: HaSocSecretStore,
    inventory: "NetworkInventory | None" = None,
) -> None:
    """Register the add-on's authenticated service endpoints.

    Not registered at all on a non-Supervisor install; see docs/protocol.md.
    """
    if not is_hassio(hass):
        _LOGGER.debug(
            "HA SOC: not a Supervisor install; the Probe callback services "
            "are not registered."
        )
        return

    # The Supervisor user id is cached on the store runtime attribute after the first resolution.
    last_warned_at: dict[str | None, float] = {}

    async def _async_call_rejected(call: ServiceCall, service: str) -> str | None:
        """Authenticate one inbound call: None when trusted, else the rejection
        reason after recording the rejection."""
        caller_user_id = call.context.user_id
        reason: str | None = None

        supervisor_id = store.supervisor_user_id
        if supervisor_id is None:
            supervisor_id = await _async_supervisor_user_id(hass)
            store.supervisor_user_id = supervisor_id

        if caller_user_id is None or caller_user_id != supervisor_id:
            # A None supervisor_id here means the Supervisor user does not exist; nothing may pass.
            reason = "not_supervisor"
        else:
            presented = call.data.get("probe_secret") or None
            if presented is None:
                reason = "no_secret"
            elif not await async_verify_or_pin_secret(secrets, presented):
                reason = "bad_secret"

        if reason is None:
            return None

        audit.async_log(
            "probe_auth_rejected",
            user_id=caller_user_id,
            detail={
                "service": service,
                "caller_user_id": caller_user_id,
                "reason": reason,
            },
        )
        now = time.monotonic()
        if now - last_warned_at.get(caller_user_id, -_REJECT_WARN_INTERVAL_SECONDS) >= (
            _REJECT_WARN_INTERVAL_SECONDS
        ):
            last_warned_at[caller_user_id] = now
            _LOGGER.warning(
                "HA SOC: rejected a %s call (reason=%s, caller_user_id=%s). "
                "Further rejections from this caller are audited but not "
                "logged again for 10 minutes.",
                service,
                reason,
                caller_user_id,
            )
        return reason

    async def _handle_ingest(call: ServiceCall) -> None:
        # Authenticate first; a rejected caller must never be the one that pins the probe secret.
        if await _async_call_rejected(call, SERVICE_INGEST_PROBE_RESULT) is not None:
            return
        if call.data.get("open_ports") is not None:
            store.async_set_host_probe_result(
                {
                    "open_ports": call.data["open_ports"],
                    "interfaces": call.data.get("interfaces"),
                    "scanner_version": call.data.get("scanner_version"),
                    "reported_at": dt_util.utcnow().isoformat(),
                }
            )
        await async_report_from_addon(
            hass,
            store,
            known_rules=call.data.get("firewall_known_rules"),
            resolved_test_id=call.data.get("firewall_resolved_test_id"),
            resolved_status=call.data.get("firewall_resolved_status"),
            resolved_reason=call.data.get("firewall_resolved_reason"),
            ipv6_supported=call.data.get("firewall_ipv6_supported"),
            capabilities=_known_capabilities(call.data.get("firewall_capabilities")),
        )
        if call.data.get("resource_limit_state") is not None:
            from .resource_watchdog import async_store_limit_report

            async_store_limit_report(store, call.data["resource_limit_state"])
        if call.data.get("snmp_status") is not None:
            status = dict(call.data["snmp_status"])
            status["reported_at"] = dt_util.utcnow().isoformat()
            store.async_set_snmp_status(status)
        if call.data.get("netscan_trial") is not None and inventory is not None:
            # Kept in memory for the owner to look at; never stored and never merged.
            inventory.async_trial_result(
                {**call.data["netscan_trial"], "hosts": strip_der(call.data["netscan_trial"].get("hosts") or [])}
            )
        if call.data.get("netscan_result") is not None:
            # Certificate DER is parsed and dropped before anything is stored.
            hosts = strip_der(call.data["netscan_result"])
            if inventory is not None:
                try:
                    hosts = await inventory.async_absorb_certificates(call.data["netscan_result"])
                except Exception:  # noqa: BLE001 - the inventory must never reject a Probe report
                    _LOGGER.exception("HA SOC could not read the netscan cycle's certificates")
            store.async_set_netscan_result(
                {
                    "hosts": hosts,
                    "capabilities": _known_netscan_capabilities(
                        call.data.get("netscan_capabilities")
                    ),
                    "scanner_version": call.data.get("scanner_version"),
                    "reported_at": dt_util.utcnow().isoformat(),
                    # None from a Probe that does not sweep further networks.
                    "networks_swept": call.data.get("netscan_networks"),
                }
            )
            if inventory is not None:
                from .detections import (
                    RULE_NETWORK_DUPLICATE_ADDRESS,
                    RULE_NETWORK_DEVICE_DOWN,
                    RULE_NETWORK_DEVICE_NEW,
                    thresholds,
                )

                capabilities = _known_netscan_capabilities(
                    call.data.get("netscan_capabilities")
                )

                try:
                    inventory.async_merge_cycle(
                        hosts,
                        learning_hours=thresholds(store, RULE_NETWORK_DEVICE_NEW)["learning_hours"],
                        port_list=validate_port_list(store.settings.get(CONF_NETSCAN_PORT_LIST)),
                        presence=bool((capabilities or {}).get(NETSCAN_CAPABILITY_PRESENCE)),
                        down_cycles=thresholds(store, RULE_NETWORK_DEVICE_DOWN)["down_cycles"],
                        duplicate_flips=thresholds(store, RULE_NETWORK_DUPLICATE_ADDRESS)["flips"],
                        gateway_ip=call.data.get("netscan_gateway"),
                    )
                except Exception:  # noqa: BLE001 - the inventory must never reject a Probe report
                    _LOGGER.exception("HA SOC could not merge the netscan cycle into the inventory")
        if call.data.get("syslog_entries"):
            store.async_append_syslog_entries(call.data["syslog_entries"])
        if call.data.get("syslog_receiver_status") is not None:
            status = dict(call.data["syslog_receiver_status"])
            status["reported_at"] = dt_util.utcnow().isoformat()
            store.async_set_syslog_receiver_status(status)

    async def _handle_poll_firewall(call: ServiceCall) -> dict:
        # A rejected caller gets an empty answer, not an error.
        if await _async_call_rejected(call, SERVICE_POLL_FIREWALL_COMMAND) is not None:
            return {"action": "none"}
        command = await async_next_addon_command(
            hass, store, current_test_id=call.data.get("current_test_id")
        )
        # Only attached when caps are configured; an older Probe build ignores the extra key.
        from .resource_watchdog import async_resource_limits_for_probe

        limits = async_resource_limits_for_probe(store)
        if limits is not None:
            command["resource_limits"] = limits
        return command

    async def _handle_poll_snmp(call: ServiceCall) -> dict:
        if await _async_call_rejected(call, SERVICE_POLL_SNMP_CONFIG) is not None:
            return {"enabled": False}
        config = await async_config_for_probe(store.settings, secrets)
        if call.data.get("generation") == config["generation"]:
            # Steady-state polling never retransmits passphrases.
            return {"enabled": config["enabled"], "generation": config["generation"]}
        return config

    async def _handle_poll_netscan(call: ServiceCall) -> dict:
        if await _async_call_rejected(call, SERVICE_POLL_NETSCAN_CONFIG) is not None:
            return {"enabled": False}
        config = await async_netscan_config_for_probe(store.settings)
        # Not part of the hashed "generation" material (that is settings-only):
        # an on-demand rescan request the run script diffs against every poll,
        # independent of whether the port list or concurrency cap changed.
        config["rescan_requested_at"] = store.data.get("netscan_rescan_requested_at")
        # Also outside the generation. Its presence tells the Probe this build accepts
        # certificate fingerprints and DER; its content tells it which DER to leave out.
        config["known_cert_sha256"] = (
            inventory.known_cert_fingerprints() if inventory is not None else []
        )
        config["accepts"] = list(NETSCAN_ACCEPTS)
        trial = inventory.pending_trial() if inventory is not None else None
        if trial is not None:
            config["trial"] = trial
        return config

    async def _handle_poll_syslog_receiver(call: ServiceCall) -> dict:
        if await _async_call_rejected(call, SERVICE_POLL_SYSLOG_RECEIVER_CONFIG) is not None:
            return {"enabled": False}
        config = await async_syslog_receiver_config_for_probe(store.settings)
        if call.data.get("generation") == config["generation"]:
            return {"enabled": config["enabled"], "generation": config["generation"]}
        return config

    hass.services.async_register(
        DOMAIN, SERVICE_INGEST_PROBE_RESULT, _handle_ingest, schema=INGEST_SERVICE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_POLL_FIREWALL_COMMAND,
        _handle_poll_firewall,
        schema=POLL_FIREWALL_SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_POLL_SNMP_CONFIG,
        _handle_poll_snmp,
        schema=POLL_SNMP_SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_POLL_NETSCAN_CONFIG,
        _handle_poll_netscan,
        schema=POLL_NETSCAN_SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_POLL_SYSLOG_RECEIVER_CONFIG,
        _handle_poll_syslog_receiver,
        schema=POLL_SYSLOG_RECEIVER_SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


def async_unregister_probe_service(hass: HomeAssistant) -> None:
    # Services are not registered off Supervisor; a bare async_remove would warn on every unload.
    for service in (
        SERVICE_INGEST_PROBE_RESULT,
        SERVICE_POLL_FIREWALL_COMMAND,
        SERVICE_POLL_SNMP_CONFIG,
        SERVICE_POLL_NETSCAN_CONFIG,
        SERVICE_POLL_SYSLOG_RECEIVER_CONFIG,
    ):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
