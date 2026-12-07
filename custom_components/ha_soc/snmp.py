"""Secure configuration contract for the Probe's optional Net-SNMP agent.

Only SNMPv3 USM AuthPriv is representable.  The Probe generates a read-only
VACM view and never receives a community string or a write credential.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import homeassistant.util.dt as dt_util
import voluptuous as vol

from .const import (
    CONF_SNMP_AUTH_PASSPHRASE,
    CONF_SNMP_ENABLED,
    CONF_SNMP_LISTEN_ADDRESS,
    CONF_SNMP_PORT,
    CONF_SNMP_PRIV_PASSPHRASE,
    CONF_SNMP_USERNAME,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Safe-token charset keeps snmpd.conf values unambiguous; 20 chars exceeds Net-SNMP's 8-char minimum.
SNMP_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
SNMP_PASSPHRASE_PATTERN = re.compile(
    r"^[A-Za-z0-9._~!@$%^&*+=:,-]{20,128}$"
)

# The Probe re-sends its status every five minutes even when nothing changed
# (STATUS_HEARTBEAT_SECONDS in ha_soc_probe_snmp/run). Two missed heartbeats
# plus a poll interval of slack mean the supervisor is stopped or stuck.
SNMP_STATUS_STALE_AFTER = timedelta(minutes=11)


def snmp_ip_address(value: Any) -> str | None:
    """Return a canonical explicit listener IP, rejecting wildcard binds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError as err:
        raise vol.Invalid("SNMP listener must be an IP address, not a hostname or URL") from err
    if address.is_unspecified:
        raise vol.Invalid("SNMP listener may not be a wildcard address")
    if address.is_multicast:
        raise vol.Invalid("SNMP listener may not be a multicast address")
    # The Probe's address check and snmpd's udp6:[addr]:port endpoint carry no
    # zone index, and an IPv6 link-local address cannot be bound without one.
    if isinstance(address, ipaddress.IPv6Address) and (
        address.scope_id is not None or address.is_link_local
    ):
        raise vol.Invalid(
            "SNMP listener may not be an IPv6 link-local or zone-scoped address; "
            "use a global or unique-local address assigned to the host"
        )
    return str(address)


def validate_snmp_username(value: Any) -> str:
    value = str(value).strip()
    if not SNMP_USERNAME_PATTERN.fullmatch(value):
        raise vol.Invalid("SNMP username must be 1-32 letters, numbers, dots, dashes, or underscores")
    return value


def validate_snmp_passphrase(value: Any) -> str:
    value = str(value)
    if value == "":
        return value
    if not SNMP_PASSPHRASE_PATTERN.fullmatch(value):
        raise vol.Invalid(
            "SNMP passphrases must be 20-128 characters from the documented safe character set"
        )
    return value


def validate_enabled_config(settings: dict[str, Any], secrets: dict[str, str | None]) -> None:
    """Reject an enabled configuration that cannot enforce AuthPriv."""
    if not settings.get(CONF_SNMP_ENABLED, False):
        return
    missing = [
        key
        for key in (CONF_SNMP_LISTEN_ADDRESS, CONF_SNMP_USERNAME)
        if not settings.get(key)
    ]
    missing.extend(
        key
        for key in (CONF_SNMP_AUTH_PASSPHRASE, CONF_SNMP_PRIV_PASSPHRASE)
        if not secrets.get(key)
    )
    if missing:
        raise vol.Invalid("SNMPv3 cannot be enabled until all listener and AuthPriv fields are configured")
    if secrets[CONF_SNMP_AUTH_PASSPHRASE] == secrets[CONF_SNMP_PRIV_PASSPHRASE]:
        raise vol.Invalid("SNMP authentication and privacy passphrases must be different")


async def _async_secrets(secret_store) -> dict[str, str | None]:
    return {
        CONF_SNMP_AUTH_PASSPHRASE: await secret_store.async_get(CONF_SNMP_AUTH_PASSPHRASE),
        CONF_SNMP_PRIV_PASSPHRASE: await secret_store.async_get(CONF_SNMP_PRIV_PASSPHRASE),
    }


def _probe_config(
    settings: dict[str, Any], secrets: dict[str, str | None]
) -> tuple[dict[str, Any], str | None]:
    """The Probe's configuration and, when the stored one is unusable, why.

    An enabled configuration that fails validation (a passphrase lost from a
    restored secret store, say) is served as disabled rather than raised: a
    raise would answer every poll with HTTP 400, and the Probe would keep
    serving the last credentials it applied indefinitely.
    """
    enabled = bool(settings.get(CONF_SNMP_ENABLED, False))
    config_error: str | None = None
    if enabled:
        try:
            validate_enabled_config(settings, secrets)
        except vol.Invalid as err:
            config_error = str(err)
            enabled = False
    material = {
        "enabled": enabled,
        "listen_address": settings.get(CONF_SNMP_LISTEN_ADDRESS),
        "port": settings.get(CONF_SNMP_PORT, 161),
        "username": settings.get(CONF_SNMP_USERNAME),
        # Dormant credentials are never transmitted; delivered only with an enabled config.
        "auth_passphrase": secrets[CONF_SNMP_AUTH_PASSPHRASE] if enabled else None,
        "priv_passphrase": secrets[CONF_SNMP_PRIV_PASSPHRASE] if enabled else None,
        "auth_protocol": "SHA-256",
        "privacy_protocol": "AES-128",
    }
    generation = hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {**material, "generation": generation}, config_error


async def async_config_for_probe(settings: dict[str, Any], secret_store) -> dict[str, Any]:
    """Build the authenticated Probe response, including a change token."""
    config, _config_error = _probe_config(settings, await _async_secrets(secret_store))
    return config


async def async_snmp_status_for_panel(
    settings: dict[str, Any],
    status: dict[str, Any] | None,
    secret_store,
    now: datetime | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """The Probe's last SNMP status as the panel should read it, plus config_error.

    `pending` means the Probe has not yet reported on the configuration Core
    now holds, so its running/error fields describe an earlier one. `stale`
    means no report has arrived for longer than the Probe's heartbeat allows,
    so the fields may no longer be true at all.
    """
    config, config_error = _probe_config(settings, await _async_secrets(secret_store))
    if status is None:
        return None, config_error
    view = dict(status)
    view["pending"] = view.get("generation") != config["generation"]
    reported_at = dt_util.parse_datetime(str(view.get("reported_at") or ""))
    current = now or dt_util.utcnow()
    expect_reports = bool(settings.get(CONF_SNMP_ENABLED)) or bool(view.get("running"))
    view["stale"] = bool(
        expect_reports
        and (reported_at is None or current - reported_at > SNMP_STATUS_STALE_AFTER)
    )
    return view, config_error


def _adapter_addresses(adapters: list[dict[str, Any]]) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for adapter in adapters:
        for entry in [*adapter.get("ipv4", []), *adapter.get("ipv6", [])]:
            try:
                addresses.add(ipaddress.ip_address(str(entry.get("address", "")).split("%", 1)[0]))
            except ValueError:
                continue
    return addresses


async def async_validate_listener_on_host(hass: HomeAssistant, address: str) -> None:
    """Reject a listener address that no host interface carries.

    Core and the Probe share the host network namespace on a Supervisor
    install, so Home Assistant's own adapter list is the Probe's address list.
    The Probe still checks for itself before binding; this gives the owner the
    answer when saving instead of a rejection report afterwards. When the
    adapter list cannot be read, the check is skipped and the Probe's stands.
    """
    try:
        from homeassistant.components import network
    except ImportError:
        return
    wanted = ipaddress.ip_address(address)
    # The adapter list is read once at startup, so an address added since needs
    # a reload. async_reload_adapters arrived in core 2026.12; on an older core
    # (hacs.json allows 2026.9) the check runs against the startup list, and
    # the owner can restart Home Assistant after an address change.
    reload_adapters = getattr(network, "async_reload_adapters", None)
    try:
        addresses = _adapter_addresses(await network.async_get_adapters(hass))
        if addresses and wanted not in addresses and reload_adapters is not None:
            await reload_adapters(hass)
            addresses = _adapter_addresses(await network.async_get_adapters(hass))
    except Exception:  # noqa: BLE001 - the Probe's own check stays authoritative
        _LOGGER.debug("Could not read the host's network adapters", exc_info=True)
        return
    if addresses and wanted not in addresses:
        raise vol.Invalid(
            f"SNMP listener {address} is not assigned to any network interface on this host"
        )
