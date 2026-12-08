"""Client containment on the UniFi gateway, built only from documented routes.

Containment cuts one client off from the internet, from the rest of its zone,
or both, by creating firewall policies (and for full quarantine a switch ACL
rule) that match the client's MAC address. Every object it creates carries a
marker in its description, so release deletes exactly what containment made
and nothing the owner made by hand. The controller is the record of what is
contained: HA SOC keeps an audit entry for each apply and release, not a
second copy of the state that could drift from it.

Routes, all from the Network 10.4.57 Integration API spec
(docs/UNIFI-LOCAL-API-CONTRACT.md):

- POST and DELETE ``/sites/{site}/firewall/policies[/{id}]``
- GET and PUT ``/sites/{site}/firewall/policies/ordering`` with the
  ``sourceFirewallZoneId`` and ``destinationFirewallZoneId`` query
- POST and DELETE ``/sites/{site}/acl-rules[/{id}]``
- GET ``/clients``, ``/devices``, ``/networks[/{id}]``, ``/firewall/zones``,
  ``/firewall/policies`` and ``/acl-rules`` for the plan

There is no documented block-client action (``/clients/{id}/actions`` offers
guest authorization only), which is why containment is policy based.

The plan is a dry run: it reads, decides and returns the exact request bodies
without writing anything. Apply plans again from a fresh read with the write
key, creates allows, then blocks, then ACL rules, moves the new policies to
the front of their zone pair's user-defined order so no earlier ALLOW can
shadow them, and on any failure deletes what it created, ACL rules first.
Request bodies and the ordering call follow the spec; that the console accepts
them as written is unverified until tried on a live console (see the
"Unverified" list in docs/UNIFI-LOCAL-API-CONTRACT.md).
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from . import unifi
from .unifi import UniFiError

if TYPE_CHECKING:
    from .store import HaSocData, HaSocSecretStore

_LOGGER = logging.getLogger(__name__)

MARKER = "[HA SOC containment]"
_MARKER_RE = re.compile(
    r"\[HA SOC containment\] preset=(?P<preset>[a-z_]+) mac=(?P<mac>[0-9a-f]{2}(?::[0-9a-f]{2}){5})"
)
_MAC_RE = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")

PRESET_QUARANTINE = "quarantine"
PRESET_NO_INTERNET = "no_internet"
PRESET_LAN_ONLY = "lan_only"
PRESET_INTERNET_ONLY = "internet_only"
PRESETS = (PRESET_QUARANTINE, PRESET_NO_INTERNET, PRESET_LAN_ONLY, PRESET_INTERNET_ONLY)

ROLE_ALLOW_DNS = "allow_dns"
ROLE_BLOCK_INTERNET = "block_internet"
ROLE_BLOCK_ZONE = "block_zone"
ROLE_BLOCK_L2 = "block_l2"

# Network details read for the plan; one request each, so bounded.
_MAX_NETWORK_DETAILS = 32
_DNS_PORT = 53

REASON_NOT_CONFIGURED = "not_configured"
REASON_WRITE_DISABLED = "write_disabled"
REASON_INVALID_MAC = "invalid_mac"
REASON_INVALID_PRESET = "invalid_preset"
REASON_INCOMPLETE_READ = "incomplete_read"
REASON_CLIENT_NOT_FOUND = "client_not_found"
REASON_CLIENT_IS_UNIFI_DEVICE = "client_is_unifi_device"
REASON_CLIENT_IS_GATEWAY = "client_is_gateway"
REASON_CLIENT_IS_HOME_ASSISTANT = "client_is_home_assistant"
REASON_ALREADY_CONTAINED = "already_contained"
REASON_NETWORK_NOT_FOUND = "network_not_found"
REASON_ZONE_NOT_FOUND = "zone_not_found"
REASON_NOT_CONTAINED = "not_contained"
REASON_APPLY_FAILED = "apply_failed"
REASON_RELEASE_INCOMPLETE = "release_incomplete"


class ContainmentError(Exception):
    """A refusal or failure with a stable reason code for the panel and the audit."""

    def __init__(self, reason: str, message: str, **detail: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = detail


def normalize_mac(value: Any) -> str | None:
    mac = str(value or "").strip().lower().replace("-", ":")
    return mac if _MAC_RE.match(mac) else None


def marker_for(preset: str, mac: str) -> str:
    return f"{MARKER} preset={preset} mac={mac}"


def parse_marker(description: Any) -> tuple[str, str] | None:
    """(preset, mac) from an object's description, or None if HA SOC did not make it."""
    match = _MARKER_RE.search(str(description or ""))
    return (match["preset"], match["mac"]) if match else None


# --- the read -----------------------------------------------------------------


async def _async_snapshot(hass: HomeAssistant, conn: unifi._Conn, *, full: bool = True) -> dict[str, Any]:
    """Everything a plan or a release decides from, read fresh.

    Raises ContainmentError when a collection containment must see whole was
    truncated or partly failed: a plan that cannot see every marked policy
    cannot tell whether the client is already contained, and a release that
    cannot see them all would leave some behind."""
    site = await unifi._resolve_site(hass, conn)
    base = f"/sites/{site.id}"
    snapshot: dict[str, Any] = {"site_id": site.id}
    whole = ("policies", "acl_rules")
    paths = {"policies": f"{base}/firewall/policies", "acl_rules": f"{base}/acl-rules"}
    if full:
        paths.update(
            {
                "clients": f"{base}/clients",
                "devices": f"{base}/devices",
                "networks": f"{base}/networks",
                "zones": f"{base}/firewall/zones",
            }
        )
    for key, path in paths.items():
        rows = await unifi._get_paginated(hass, conn, path)
        if key in whole and (getattr(rows, "truncated", False) or getattr(rows, "partial_error", None)):
            raise ContainmentError(
                REASON_INCOMPLETE_READ,
                f"The console's {key.replace('_', ' ')} could not be read in full, so containment "
                "cannot tell what it already made.",
            )
        snapshot[key] = list(rows)
    if full:
        details: list[dict[str, Any]] = []
        for network in snapshot["networks"][:_MAX_NETWORK_DETAILS]:
            network_id = str(network.get("id") or "")
            try:
                unifi._validate_id(network_id)
                detail = await unifi._get(hass, conn, f"{base}/networks/{network_id}")
            except UniFiError:
                detail = None
            details.append(detail if isinstance(detail, dict) else network)
        snapshot["networks"] = details
    return snapshot


async def _async_home_assistant_addresses(hass: HomeAssistant) -> set[str]:
    """This server's own addresses, so containment never cuts Home Assistant off."""
    from homeassistant.components import network

    out: set[str] = set()
    try:
        adapters = await network.async_get_adapters(hass)
    except Exception:  # noqa: BLE001 - the refusal is a guard, not a dependency
        _LOGGER.debug("Could not read the network adapters for the containment guard", exc_info=True)
        return out
    for adapter in adapters:
        for entry in [*adapter.get("ipv4", []), *adapter.get("ipv6", [])]:
            address = str(entry.get("address", "")).split("%", 1)[0]
            try:
                out.add(str(ipaddress.ip_address(address)))
            except ValueError:
                continue
    return out


# --- the plan ------------------------------------------------------------------


def _network_subnet(network: dict[str, Any]) -> ipaddress.IPv4Network | None:
    config = network.get("ipv4Configuration")
    if not isinstance(config, dict):
        return None
    try:
        return ipaddress.ip_network(f"{config.get('hostIpAddress')}/{int(config.get('prefixLength'))}", strict=False)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def _dns_overrides(network: dict[str, Any]) -> list[str]:
    config = network.get("ipv4Configuration")
    dhcp = config.get("dhcpConfiguration") if isinstance(config, dict) else None
    servers = dhcp.get("dnsServerIpAddressesOverride") if isinstance(dhcp, dict) else None
    out: list[str] = []
    for value in servers if isinstance(servers, list) else []:
        try:
            out.append(str(ipaddress.ip_address(str(value))))
        except ValueError:
            continue
    return out


def _marked(rows: list[dict[str, Any]], mac: str | None = None) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        parsed = parse_marker(row.get("description"))
        if parsed and (mac is None or parsed[1] == mac):
            out.append(row)
    return out


def _source(zone_id: str, mac: str) -> dict[str, Any]:
    return {
        "zoneId": zone_id,
        "trafficFilter": {"type": "MAC_ADDRESS", "macAddressFilter": {"macAddresses": [mac]}},
    }


def _policy_body(
    *,
    label: str,
    part: str,
    preset: str,
    mac: str,
    action: str,
    source_zone: str,
    destination: dict[str, Any],
    states: list[str] | None = None,
    scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A body for the spec's "Create or update firewall policy" schema."""
    body: dict[str, Any] = {
        "name": f"HA SOC: {label} {part}"[:128],
        "description": marker_for(preset, mac),
        "enabled": True,
        "loggingEnabled": True,
        "action": {"type": action},
        "source": _source(source_zone, mac),
        "destination": destination,
        "ipProtocolScope": scope or {"ipVersion": "IPV4_AND_IPV6"},
    }
    if states:
        body["connectionStateFilter"] = states
    return body


def build_plan(
    snapshot: dict[str, Any], mac: str, preset: str, home_assistant_addresses: set[str]
) -> dict[str, Any]:
    """Decide what containing ``mac`` with ``preset`` would create. Pure: no I/O.

    Raises ContainmentError for every refusal."""
    if preset not in PRESETS:
        raise ContainmentError(REASON_INVALID_PRESET, f"Unknown containment preset {preset!r}.")
    normalized = normalize_mac(mac)
    if normalized is None:
        raise ContainmentError(REASON_INVALID_MAC, "That is not a MAC address.")
    mac = normalized

    if _marked(snapshot["policies"], mac) or _marked(snapshot["acl_rules"], mac):
        raise ContainmentError(
            REASON_ALREADY_CONTAINED, "HA SOC already contains this client; release it first to change the preset."
        )
    if any(normalize_mac(d.get("macAddress")) == mac for d in snapshot["devices"]):
        raise ContainmentError(
            REASON_CLIENT_IS_UNIFI_DEVICE, "This MAC belongs to a UniFi device; containment applies to clients only."
        )
    client = next((c for c in snapshot["clients"] if normalize_mac(c.get("macAddress")) == mac), None)
    if client is None:
        raise ContainmentError(
            REASON_CLIENT_NOT_FOUND,
            "The console does not list this client as connected, so its network and zone cannot be found.",
        )
    ip = str(client.get("ipAddress") or "")
    try:
        client_ip = ipaddress.ip_address(ip)
    except ValueError as err:
        raise ContainmentError(
            REASON_NETWORK_NOT_FOUND, "The console reports no IP address for this client, so its network is unknown."
        ) from err
    if str(client_ip) in home_assistant_addresses:
        raise ContainmentError(
            REASON_CLIENT_IS_HOME_ASSISTANT, "This client is the Home Assistant server; containment would cut it off."
        )

    network = None
    for candidate in snapshot["networks"]:
        subnet = _network_subnet(candidate)
        if subnet is not None and client_ip in subnet:
            network = candidate
            break
    if network is None:
        raise ContainmentError(
            REASON_NETWORK_NOT_FOUND, f"No gateway-managed network on the console contains {client_ip}."
        )
    config = network.get("ipv4Configuration") or {}
    if str(config.get("hostIpAddress")) == str(client_ip):
        raise ContainmentError(REASON_CLIENT_IS_GATEWAY, "This address is the gateway's own address on the network.")

    zones = {str(z.get("id")): z for z in snapshot["zones"] if z.get("id")}
    zone_id = str(network.get("zoneId") or "") or next(
        (zid for zid, z in zones.items() if str(network.get("id")) in (z.get("networkIds") or [])), ""
    )
    zone = zones.get(zone_id)
    external = next((z for z in zones.values() if str(z.get("name") or "").strip().lower() == "external"), None)
    if zone is None:
        raise ContainmentError(REASON_ZONE_NOT_FOUND, "The client's network is in no firewall zone the console lists.")
    needs_external = preset in (PRESET_QUARANTINE, PRESET_NO_INTERNET, PRESET_LAN_ONLY)
    if needs_external and external is None:
        raise ContainmentError(REASON_ZONE_NOT_FOUND, "The console lists no External firewall zone.")
    for zid in filter(None, (zone_id, external and str(external.get("id")))):
        try:
            unifi._validate_id(zid)
        except UniFiError as err:
            raise ContainmentError(REASON_ZONE_NOT_FOUND, "A firewall zone id is not a plain token.") from err

    label = str(client.get("name") or mac)[:64]
    policies: list[dict[str, Any]] = []
    acl_rules: list[dict[str, Any]] = []
    limits: list[str] = []

    def add_policy(role: str, part: str, action: str, destination_zone: str, **kw: Any) -> None:
        destination = {"zoneId": destination_zone}
        if "destination_filter" in kw:
            destination["trafficFilter"] = kw.pop("destination_filter")
        policies.append(
            {
                "role": role,
                "zone_pair": [zone_id, destination_zone],
                "body": _policy_body(
                    label=label,
                    part=part,
                    preset=preset,
                    mac=mac,
                    action=action,
                    source_zone=zone_id,
                    destination=destination,
                    **kw,
                ),
            }
        )

    if preset == PRESET_INTERNET_ONLY:
        own_subnet = _network_subnet(network)
        zone_subnets = [
            s
            for s in (_network_subnet(n) for n in snapshot["networks"] if str(n.get("zoneId") or "") == zone_id)
            if s is not None
        ]
        resolvers = [
            r
            for r in _dns_overrides(network)
            if any(ipaddress.ip_address(r) in s for s in zone_subnets)
            and not (own_subnet and ipaddress.ip_address(r) in own_subnet)
        ]
        if resolvers:
            add_policy(
                ROLE_ALLOW_DNS,
                "allow DNS",
                "ALLOW",
                zone_id,
                destination_filter={
                    "type": "IP_ADDRESS",
                    "ipAddressFilter": {
                        "type": "IP_ADDRESSES",
                        "matchOpposite": False,
                        "items": [{"type": "IP_ADDRESS", "value": r} for r in resolvers],
                    },
                    "portFilter": {
                        "type": "PORTS",
                        "matchOpposite": False,
                        "items": [{"type": "PORT_NUMBER", "value": _DNS_PORT}],
                    },
                },
                scope={"ipVersion": "IPV4", "protocolFilter": {"type": "PRESET", "preset": {"name": "TCP_UDP"}}},
            )
        add_policy(ROLE_BLOCK_ZONE, "block local", "BLOCK", zone_id)
        limits.append(
            "Neighbours on the same network (VLAN) stay reachable: their traffic is switched, "
            "not routed, so no gateway policy sees it."
        )
    else:
        assert external is not None
        external_id = str(external.get("id"))
        if preset == PRESET_QUARANTINE:
            add_policy(ROLE_BLOCK_INTERNET, "block internet", "BLOCK", external_id)
            add_policy(ROLE_BLOCK_ZONE, "block local", "BLOCK", zone_id)
            network_id = str(network.get("id") or "")
            acl: dict[str, Any] = {
                "type": "MAC",
                "action": "BLOCK",
                "enabled": True,
                "name": f"HA SOC: {label} block neighbours"[:128],
                "description": marker_for(preset, mac),
                "sourceFilter": {"type": "MAC_ADDRESSES", "macAddresses": [mac]},
            }
            if network_id:
                acl["networkIdFilter"] = network_id
            acl_rules.append({"role": ROLE_BLOCK_L2, "body": acl})
            limits.append(
                "The gateway itself stays reachable (DHCP, DNS and the gateway's own services), "
                "because traffic to it is the Gateway zone, which containment does not block."
            )
        else:
            # Only new and invalid connections, so replies to connections that
            # others open to the client (a camera's stream, say) still pass.
            add_policy(
                ROLE_BLOCK_INTERNET, "block internet", "BLOCK", external_id, states=["NEW", "INVALID"]
            )
    # Allows are created first so they exist before the block they punch through.
    policies.sort(key=lambda p: 0 if p["body"]["action"]["type"] == "ALLOW" else 1)
    return {
        "mac": mac,
        "preset": preset,
        "site_id": snapshot["site_id"],
        "client": {
            "name": client.get("name"),
            "ip": str(client_ip),
            "network": network.get("name"),
            "network_id": network.get("id"),
        },
        "zones": {
            "client": {"id": zone_id, "name": zone.get("name")},
            "external": {"id": str(external.get("id")), "name": external.get("name")} if external else None,
        },
        "policies": policies,
        "acl_rules": acl_rules,
        "limits": limits,
        "marker": marker_for(preset, mac),
        "undo": (
            "Release deletes every firewall policy and ACL rule whose description carries "
            f"{marker_for(preset, mac)!r}, ACL rules first. Nothing else is touched."
        ),
    }


async def async_plan(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore, mac: str, preset: str
) -> dict[str, Any]:
    """The dry run. Reads with the read key and writes nothing."""
    if normalize_mac(mac) is None:
        raise ContainmentError(REASON_INVALID_MAC, "That is not a MAC address.")
    conn = await unifi._network_conn(store, secrets)
    if conn is None:
        raise ContainmentError(REASON_NOT_CONFIGURED, "The UniFi Network host and read key are not configured.")
    snapshot = await _async_snapshot(hass, conn)
    plan = build_plan(snapshot, mac, preset, await _async_home_assistant_addresses(hass))
    plan["write_enabled"] = await unifi._network_write_conn(store, secrets) is not None
    return plan


# --- writes --------------------------------------------------------------------


def _created_id(response: Any) -> str:
    rid = str(response.get("id") or "") if isinstance(response, dict) else ""
    unifi._validate_id(rid)
    return rid


async def _async_delete_all(
    hass: HomeAssistant,
    conn: unifi._Conn,
    site_id: str,
    acl_rules: list[dict[str, Any]],
    policies: list[dict[str, Any]],
) -> dict[str, Any]:
    """Delete ACL rules first, then blocks, then allows.

    Stops at the first ACL rule that will not delete, leaving every policy in
    place, so a client is never left with its gateway blocks gone while a
    switch block it cannot see stays behind; the result names what remains.
    A policy that fails is recorded and the rest are still tried, since a
    remaining block only keeps the client contained."""
    deleted: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, rule in enumerate(acl_rules):
        try:
            await unifi._request(hass, conn, "DELETE", f"/sites/{site_id}/acl-rules/{rule['id']}")
            deleted.append({"kind": "acl_rule", **rule})
        except UniFiError as err:
            errors.append(f"ACL rule {rule['id']}: {err}")
            remaining.extend({"kind": "acl_rule", **r} for r in acl_rules[index:])
            remaining.extend({"kind": "policy", **p} for p in policies)
            return {"deleted": deleted, "remaining": remaining, "errors": errors}
    ordered = sorted(policies, key=lambda p: 0 if p.get("action") != "ALLOW" else 1)
    for policy in ordered:
        try:
            await unifi._request(hass, conn, "DELETE", f"/sites/{site_id}/firewall/policies/{policy['id']}")
            deleted.append({"kind": "policy", **policy})
        except UniFiError as err:
            errors.append(f"Policy {policy['id']}: {err}")
            remaining.append({"kind": "policy", **policy})
    return {"deleted": deleted, "remaining": remaining, "errors": errors}


async def _async_put_first(
    hass: HomeAssistant, conn: unifi._Conn, site_id: str, zone_pair: tuple[str, str], ours: list[str]
) -> bool:
    """Put ``ours`` at the head of the zone pair's user-defined order. Returns
    whether a change was needed. Raises UniFiError or ContainmentError."""
    source, destination = zone_pair
    path = (
        f"/sites/{site_id}/firewall/policies/ordering"
        f"?sourceFirewallZoneId={source}&destinationFirewallZoneId={destination}"
    )

    def lists(payload: Any) -> tuple[list[str], list[str]]:
        ordered = payload.get("orderedFirewallPolicyIds") if isinstance(payload, dict) else None
        if not isinstance(ordered, dict):
            raise ContainmentError(REASON_APPLY_FAILED, "The console returned an unexpected policy ordering.")
        return unifi._id_list(ordered.get("beforeSystemDefined")), unifi._id_list(ordered.get("afterSystemDefined"))

    before, after = lists(await unifi._get(hass, conn, path))
    if before[: len(ours)] == ours:
        return False
    body = {
        "orderedFirewallPolicyIds": {
            "beforeSystemDefined": ours + [i for i in before if i not in ours],
            "afterSystemDefined": [i for i in after if i not in ours],
        }
    }
    await unifi._request(hass, conn, "PUT", path, body)
    check, _ = lists(await unifi._get(hass, conn, path))
    if check[: len(ours)] != ours:
        raise ContainmentError(
            REASON_APPLY_FAILED,
            "The console accepted the new policy order but does not report the containment policies first.",
        )
    return True


async def async_apply(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore, mac: str, preset: str
) -> dict[str, Any]:
    """Contain a client. Plans again from a fresh read with the write key, so a
    stale dry run can never be what is applied. Rolls back on any failure and
    raises ContainmentError with ``created`` and ``rollback`` in its detail."""
    conn = await unifi._network_write_conn(store, secrets)
    if conn is None:
        raise ContainmentError(REASON_WRITE_DISABLED, "UniFi write-back is not enabled or has no write key.")
    if normalize_mac(mac) is None:
        raise ContainmentError(REASON_INVALID_MAC, "That is not a MAC address.")
    snapshot = await _async_snapshot(hass, conn)
    plan = build_plan(snapshot, mac, preset, await _async_home_assistant_addresses(hass))
    site_id = plan["site_id"]
    created_policies: list[dict[str, Any]] = []
    created_acls: list[dict[str, Any]] = []
    reordered: list[list[str]] = []
    try:
        for part in plan["policies"]:
            response = await unifi._request(hass, conn, "POST", f"/sites/{site_id}/firewall/policies", part["body"])
            created_policies.append(
                {
                    "id": _created_id(response),
                    "role": part["role"],
                    "action": part["body"]["action"]["type"],
                    "zone_pair": part["zone_pair"],
                }
            )
        for part in plan["acl_rules"]:
            response = await unifi._request(hass, conn, "POST", f"/sites/{site_id}/acl-rules", part["body"])
            created_acls.append({"id": _created_id(response), "role": part["role"]})
        pairs: dict[tuple[str, str], list[str]] = {}
        for policy in created_policies:
            pairs.setdefault(tuple(policy["zone_pair"]), []).append(policy["id"])  # type: ignore[arg-type]
        for pair, ids in pairs.items():
            if await _async_put_first(hass, conn, site_id, pair, ids):
                reordered.append(list(pair))
    except (UniFiError, ContainmentError, asyncio.CancelledError) as err:
        rollback = await asyncio.shield(_async_delete_all(hass, conn, site_id, created_acls, created_policies))
        if isinstance(err, asyncio.CancelledError):
            raise
        raise ContainmentError(
            REASON_APPLY_FAILED,
            f"Containment failed and was rolled back: {err}"
            if not rollback["remaining"]
            else f"Containment failed and the rollback left {len(rollback['remaining'])} object(s) in place: {err}",
            created={"policies": created_policies, "acl_rules": created_acls},
            rollback=rollback,
        ) from err
    return {
        "mac": plan["mac"],
        "preset": preset,
        "client": plan["client"],
        "policies": created_policies,
        "acl_rules": created_acls,
        "reordered": reordered,
        "limits": plan["limits"],
    }


async def async_release(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore, mac: str
) -> dict[str, Any]:
    """Delete every marked object for ``mac``, ACL rules first."""
    conn = await unifi._network_write_conn(store, secrets)
    if conn is None:
        raise ContainmentError(REASON_WRITE_DISABLED, "UniFi write-back is not enabled or has no write key.")
    normalized = normalize_mac(mac)
    if normalized is None:
        raise ContainmentError(REASON_INVALID_MAC, "That is not a MAC address.")
    snapshot = await _async_snapshot(hass, conn, full=False)
    policies = [
        {"id": str(p.get("id")), "action": (p.get("action") or {}).get("type"), "name": p.get("name")}
        for p in _marked(snapshot["policies"], normalized)
    ]
    acls = [{"id": str(r.get("id")), "name": r.get("name")} for r in _marked(snapshot["acl_rules"], normalized)]
    if not policies and not acls:
        raise ContainmentError(REASON_NOT_CONTAINED, "HA SOC has no containment on the console for this client.")
    for item in [*policies, *acls]:
        unifi._validate_id(item["id"])
    result = await _async_delete_all(hass, conn, snapshot["site_id"], acls, policies)
    if result["remaining"]:
        raise ContainmentError(
            REASON_RELEASE_INCOMPLETE,
            f"Release removed {len(result['deleted'])} object(s); {len(result['remaining'])} remain: "
            + "; ".join(result["errors"]),
            **result,
        )
    return {"mac": normalized, **result}


async def async_list(hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore) -> dict[str, Any]:
    """Every client HA SOC has contained, read from the console's own objects.

    ``healthy`` is false when a marked object was disabled outside HA SOC, or
    when a preset's set is incomplete (one was deleted by hand), so the panel
    can say the client is not as contained as the owner thinks."""
    conn = await unifi._network_conn(store, secrets)
    if conn is None:
        return {"available": False, "error": None, "containments": []}
    try:
        snapshot = await _async_snapshot(hass, conn)
    except (UniFiError, ContainmentError) as err:
        return {"available": False, "error": str(err), "containments": []}
    clients = {normalize_mac(c.get("macAddress")): c for c in snapshot["clients"]}
    grouped: dict[str, dict[str, Any]] = {}
    for kind, rows in (("policies", snapshot["policies"]), ("acl_rules", snapshot["acl_rules"])):
        for row in rows:
            parsed = parse_marker(row.get("description"))
            if not parsed:
                continue
            preset, mac = parsed
            entry = grouped.setdefault(
                mac, {"mac": mac, "preset": preset, "policies": [], "acl_rules": [], "issues": []}
            )
            entry[kind].append(
                {
                    "id": row.get("id"),
                    "name": row.get("name"),
                    "enabled": row.get("enabled"),
                    "action": (row.get("action") or {}).get("type") if kind == "policies" else row.get("action"),
                }
            )
    expected_blocks = {PRESET_QUARANTINE: 2, PRESET_NO_INTERNET: 1, PRESET_LAN_ONLY: 1, PRESET_INTERNET_ONLY: 1}
    out = []
    for mac, entry in sorted(grouped.items()):
        disabled = [o for o in [*entry["policies"], *entry["acl_rules"]] if o.get("enabled") is False]
        if disabled:
            entry["issues"].append(f"{len(disabled)} object(s) disabled outside HA SOC")
        blocks = sum(1 for p in entry["policies"] if p.get("action") == "BLOCK")
        if blocks < expected_blocks.get(entry["preset"], 1):
            entry["issues"].append("a block policy is missing")
        if entry["preset"] == PRESET_QUARANTINE and not entry["acl_rules"]:
            entry["issues"].append("the neighbour block ACL rule is missing")
        entry["healthy"] = not entry["issues"]
        client = clients.get(mac)
        entry["client"] = {"name": client.get("name"), "ip": client.get("ipAddress")} if client else None
        out.append(entry)
    return {"available": True, "error": None, "containments": out}
