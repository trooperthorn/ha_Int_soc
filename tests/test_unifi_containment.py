"""Tests for unifi_containment: the plan's bodies and refusals, apply's order,
reordering and rollback, release scoped to marked objects, the health list,
and the owner and write-back gates on the four commands."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_soc import unifi, unifi_containment
from custom_components.ha_soc.audit import IMMEDIATE_FLUSH_CATEGORIES
from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.unifi import UniFiError, _RowList
from custom_components.ha_soc.unifi_containment import (
    ContainmentError,
    build_plan,
    marker_for,
    parse_marker,
)
from custom_components.ha_soc.websocket_api import (
    ws_unifi_containment_apply,
    ws_unifi_containment_list,
    ws_unifi_containment_plan,
    ws_unifi_containment_release,
)

SITE = "site-1"
LAN_ZONE = "zone-lan"
EXT_ZONE = "zone-ext"
IOT_NET = "net-iot"
MAC = "aa:bb:cc:00:00:01"
# The local spec clone (docs/UNIFI-LOCAL-API-CONTRACT.md); the conformance test skips without it, as in CI.
_SPEC_RELATIVE = Path("repos") / "vendor-docs-reference" / "assets" / "unifi-network" / "openapi.json"
SPEC = next(
    (
        candidate
        for candidate in (Path.home() / _SPEC_RELATIVE, *Path("/mnt/c/Users").glob(f"*/{_SPEC_RELATIVE.as_posix()}"))
        if candidate.exists()
    ),
    Path.home() / _SPEC_RELATIVE,
)


def _snapshot(**over: Any) -> dict[str, Any]:
    snap = {
        "site_id": SITE,
        "clients": [
            {"macAddress": MAC.upper(), "name": "Doorbell", "ipAddress": "192.168.20.50", "type": "WIRELESS"},
            {"macAddress": "aa:bb:cc:00:00:09", "name": "Home Assistant", "ipAddress": "192.168.1.10"},
            {"macAddress": "aa:bb:cc:00:00:0a", "name": "Gateway alias", "ipAddress": "192.168.20.1"},
        ],
        "devices": [{"macAddress": "f0:9f:c2:00:00:01", "name": "Hall AP"}],
        "networks": [
            {
                "id": "net-lan",
                "name": "Default",
                "zoneId": LAN_ZONE,
                "ipv4Configuration": {"hostIpAddress": "192.168.1.1", "prefixLength": 24},
            },
            {
                "id": IOT_NET,
                "name": "IoT",
                "zoneId": LAN_ZONE,
                "ipv4Configuration": {
                    "hostIpAddress": "192.168.20.1",
                    "prefixLength": 24,
                    "dhcpConfiguration": {
                        "mode": "SERVER",
                        "dnsServerIpAddressesOverride": ["192.168.1.53", "192.168.20.53", "1.1.1.1"],
                    },
                },
            },
        ],
        "zones": [
            {"id": LAN_ZONE, "name": "Internal", "networkIds": ["net-lan", IOT_NET]},
            {"id": EXT_ZONE, "name": "External", "networkIds": []},
            {"id": "zone-gw", "name": "Gateway", "networkIds": []},
        ],
        "policies": [],
        "acl_rules": [],
    }
    snap.update(over)
    return snap


# --- the plan --------------------------------------------------------------------


def test_marker_round_trip() -> None:
    assert parse_marker(f"note {marker_for('quarantine', MAC)}") == ("quarantine", MAC)
    assert parse_marker("[HA SOC containment] preset=quarantine mac=not-a-mac") is None
    assert parse_marker(None) is None


def test_quarantine_plan_bodies() -> None:
    plan = build_plan(_snapshot(), MAC.upper(), "quarantine", set())
    assert plan["mac"] == MAC and plan["client"]["network"] == "IoT"
    roles = [p["role"] for p in plan["policies"]]
    assert roles == ["block_internet", "block_zone"]
    internet, local = (p["body"] for p in plan["policies"])
    assert internet["destination"] == {"zoneId": EXT_ZONE}
    assert local["destination"] == {"zoneId": LAN_ZONE}
    for body in (internet, local):
        assert body["action"] == {"type": "BLOCK"}
        assert body["source"] == {
            "zoneId": LAN_ZONE,
            "trafficFilter": {"type": "MAC_ADDRESS", "macAddressFilter": {"macAddresses": [MAC]}},
        }
        assert body["description"] == marker_for("quarantine", MAC)
        assert "connectionStateFilter" not in body  # every state: a full cut
    (acl,) = plan["acl_rules"]
    assert acl["body"]["type"] == "MAC" and acl["body"]["action"] == "BLOCK"
    assert acl["body"]["sourceFilter"] == {"type": "MAC_ADDRESSES", "macAddresses": [MAC]}
    assert acl["body"]["networkIdFilter"] == IOT_NET
    assert plan["limits"] and "Gateway zone" in plan["limits"][0]


def test_no_internet_blocks_only_new_connections_and_lan_only_matches() -> None:
    plan = build_plan(_snapshot(), MAC, "no_internet", set())
    (policy,) = plan["policies"]
    assert policy["body"]["connectionStateFilter"] == ["NEW", "INVALID"]
    assert plan["acl_rules"] == []
    alias = build_plan(_snapshot(), MAC, "lan_only", set())
    assert alias["policies"][0]["body"]["destination"] == policy["body"]["destination"]
    assert alias["policies"][0]["body"]["description"] == marker_for("lan_only", MAC)


def test_internet_only_allows_zone_dns_first_and_states_its_limit() -> None:
    plan = build_plan(_snapshot(), MAC, "internet_only", set())
    assert [p["role"] for p in plan["policies"]] == ["allow_dns", "block_zone"]
    allow = plan["policies"][0]["body"]
    # Only the resolver in the same zone on another VLAN needs a hole: the
    # same-VLAN one is switched, and 1.1.1.1 is not in the zone.
    items = allow["destination"]["trafficFilter"]["ipAddressFilter"]["items"]
    assert items == [{"type": "IP_ADDRESS", "value": "192.168.1.53"}]
    assert allow["destination"]["trafficFilter"]["portFilter"]["items"] == [{"type": "PORT_NUMBER", "value": 53}]
    assert allow["ipProtocolScope"] == {"ipVersion": "IPV4", "protocolFilter": {"type": "PRESET", "preset": {"name": "TCP_UDP"}}}
    assert any("same network" in limit for limit in plan["limits"])


@pytest.mark.parametrize(
    ("snapshot", "mac", "reason"),
    [
        (_snapshot(), "not-a-mac", "invalid_mac"),
        (_snapshot(), "f0:9f:c2:00:00:01", "client_is_unifi_device"),
        (_snapshot(), "aa:bb:cc:00:00:99", "client_not_found"),
        (_snapshot(), "aa:bb:cc:00:00:09", "client_is_home_assistant"),
        (_snapshot(), "aa:bb:cc:00:00:0a", "client_is_gateway"),
        (_snapshot(policies=[{"id": "p1", "description": marker_for("no_internet", MAC)}]), MAC, "already_contained"),
        (_snapshot(acl_rules=[{"id": "a1", "description": marker_for("quarantine", MAC)}]), MAC, "already_contained"),
        (_snapshot(zones=[{"id": LAN_ZONE, "name": "Internal"}]), MAC, "zone_not_found"),
        (_snapshot(networks=[]), MAC, "network_not_found"),
    ],
)
def test_plan_refusals(snapshot: dict, mac: str, reason: str) -> None:
    with pytest.raises(ContainmentError) as err:
        build_plan(snapshot, mac, "quarantine", {"192.168.1.10"})
    assert err.value.reason == reason


def test_unknown_preset_is_refused() -> None:
    with pytest.raises(ContainmentError) as err:
        build_plan(_snapshot(), MAC, "house_arrest", set())
    assert err.value.reason == "invalid_preset"


def _schema_required(name: str) -> list[str]:
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    schemas = spec["components"]["schemas"]
    return list(schemas[name].get("required", []))


@pytest.mark.skipif(not SPEC.exists(), reason="the local OpenAPI spec clone is not present")
def test_bodies_carry_every_field_the_spec_requires() -> None:
    plan = build_plan(_snapshot(), MAC, "quarantine", set())
    for part in plan["policies"]:
        for field in _schema_required("Create or update firewall policy"):
            assert field in part["body"], field
    for field in _schema_required("IntegrationMacAclRuleCreateUpdateDto"):
        assert field in plan["acl_rules"][0]["body"], field


# --- apply, release, list against a fake console -------------------------------------


class _Console:
    """A controller holding policies, ACL rules and per-zone-pair ordering."""

    def __init__(self, snapshot: dict[str, Any], *, fail: dict[str, Any] | None = None) -> None:
        self.snapshot = copy.deepcopy(snapshot)
        self.policies: dict[str, dict[str, Any]] = {p["id"]: p for p in self.snapshot.pop("policies")}
        self.acls: dict[str, dict[str, Any]] = {r["id"]: r for r in self.snapshot.pop("acl_rules")}
        # A user ALLOW already first in the IoT-to-External pair.
        self.ordering: dict[tuple[str, str], dict[str, list[str]]] = {}
        self.fail = fail or {}
        self.calls: list[tuple[str, str]] = []
        self._n = 0
        self.ignore_reorder = False

    def _pair(self, path: str) -> tuple[str, str]:
        query = dict(part.split("=") for part in path.split("?", 1)[1].split("&"))
        return query["sourceFirewallZoneId"], query["destinationFirewallZoneId"]

    async def paginated(self, hass, conn, path):
        key = path.rsplit("/", 1)[-1]
        rows = {
            "clients": self.snapshot["clients"],
            "devices": self.snapshot["devices"],
            "networks": self.snapshot["networks"],
            "zones": self.snapshot["zones"],
            "policies": list(self.policies.values()),
            "acl-rules": list(self.acls.values()),
        }[key]
        return _RowList(copy.deepcopy(rows))

    async def get(self, hass, conn, path):
        self.calls.append(("GET", path))
        if "/networks/" in path:
            nid = path.rsplit("/", 1)[-1]
            return next(n for n in self.snapshot["networks"] if n["id"] == nid)
        if "/ordering?" in path:
            pair = self._pair(path)
            order = self.ordering.setdefault(pair, {"beforeSystemDefined": ["user-allow"], "afterSystemDefined": []})
            return {"orderedFirewallPolicyIds": copy.deepcopy(order)}
        raise AssertionError(path)

    async def request(self, hass, conn, method, path, body=None):
        self.calls.append((method, path))
        if (method, path.split("?")[0].rsplit("/", 1)[-1]) in self.fail.get("at", set()) or (
            method == "POST" and self.fail.get("post_number") == self._n + 1
        ):
            self._n += 1
            raise UniFiError("refused", status=400)
        if method == "POST":
            self._n += 1
            new_id = f"obj-{self._n}"
            row = {"id": new_id, **body}
            if path.endswith("/acl-rules"):
                self.acls[new_id] = row
            else:
                self.policies[new_id] = row
                pair = (body["source"]["zoneId"], body["destination"]["zoneId"])
                order = self.ordering.setdefault(pair, {"beforeSystemDefined": ["user-allow"], "afterSystemDefined": []})
                order["beforeSystemDefined"].append(new_id)
            return row
        if method == "DELETE":
            oid = path.rsplit("/", 1)[-1]
            if oid in self.fail.get("delete", set()):
                raise UniFiError("delete refused", status=400)
            (self.acls if "/acl-rules/" in path else self.policies).pop(oid)
            return None
        if method == "PUT" and "/ordering?" in path:
            if not self.ignore_reorder:
                self.ordering[self._pair(path)] = copy.deepcopy(body["orderedFirewallPolicyIds"])
            return body
        raise AssertionError((method, path))


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _configure(entry: MockConfigEntry, *, write: bool = True) -> None:
    runtime = entry.runtime_data
    runtime.store.async_update_settings(unifi_network_host="10.0.0.1", unifi_network_write_enabled=write)
    await runtime.secrets.async_set("unifi_network_api_key", "read-key")
    await runtime.secrets.async_set("unifi_network_write_api_key", "write-key")


def _patched(console: _Console):
    site = unifi._Site(id=SITE, name="Default", reference="default", count=1)
    return (
        patch.object(unifi, "_resolve_site", new=AsyncMock(return_value=site)),
        patch.object(unifi, "_get_paginated", new=AsyncMock(side_effect=console.paginated)),
        patch.object(unifi, "_get", new=AsyncMock(side_effect=console.get)),
        patch.object(unifi, "_request", new=AsyncMock(side_effect=console.request)),
        patch.object(unifi_containment, "_async_home_assistant_addresses", new=AsyncMock(return_value={"192.168.1.10"})),
    )


async def _run(console: _Console, coro_factory):
    p1, p2, p3, p4, p5 = _patched(console)
    with p1, p2, p3, p4, p5:
        return await coro_factory()


async def test_apply_creates_in_order_moves_ours_first_and_release_undoes_it(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot(policies=[{"id": "user-allow", "name": "Mine", "action": {"type": "ALLOW"}, "description": "by hand"}]))
    result = await _run(console, lambda: unifi_containment.async_apply(hass, rt.store, rt.secrets, MAC, "quarantine"))
    posts = [path for method, path in console.calls if method == "POST"]
    assert posts == [f"/sites/{SITE}/firewall/policies"] * 2 + [f"/sites/{SITE}/acl-rules"]
    assert [p["role"] for p in result["policies"]] == ["block_internet", "block_zone"]
    assert [r["role"] for r in result["acl_rules"]] == ["block_l2"]
    # The owner's ALLOW was first in both pairs; ours now lead.
    assert console.ordering[(LAN_ZONE, EXT_ZONE)]["beforeSystemDefined"] == ["obj-1", "user-allow"]
    assert console.ordering[(LAN_ZONE, LAN_ZONE)]["beforeSystemDefined"] == ["obj-2", "user-allow"]
    assert sorted(result["reordered"]) == sorted([[LAN_ZONE, EXT_ZONE], [LAN_ZONE, LAN_ZONE]])

    listed = await _run(console, lambda: unifi_containment.async_list(hass, rt.store, rt.secrets))
    (row,) = listed["containments"]
    assert row["mac"] == MAC and row["preset"] == "quarantine" and row["healthy"] is True
    assert row["client"]["name"] == "Doorbell"

    console.calls.clear()
    released = await _run(console, lambda: unifi_containment.async_release(hass, rt.store, rt.secrets, MAC.upper()))
    deletes = [path for method, path in console.calls if method == "DELETE"]
    assert deletes[0] == f"/sites/{SITE}/acl-rules/obj-3"  # ACL rules first
    assert len(released["deleted"]) == 3 and released["remaining"] == []
    assert list(console.policies) == ["user-allow"]  # the owner's own policy is untouched
    assert console.acls == {}


async def test_apply_needs_write_back(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry, write=False)
    rt = entry.runtime_data
    with pytest.raises(ContainmentError) as err:
        await unifi_containment.async_apply(hass, rt.store, rt.secrets, MAC, "quarantine")
    assert err.value.reason == "write_disabled"


@pytest.mark.parametrize("failing_post", [1, 2, 3])
async def test_a_failed_create_rolls_back_everything_created(
    hass: HomeAssistant, entry: MockConfigEntry, failing_post: int
) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot(), fail={"post_number": failing_post})
    with pytest.raises(ContainmentError) as err:
        await _run(console, lambda: unifi_containment.async_apply(hass, rt.store, rt.secrets, MAC, "quarantine"))
    assert err.value.reason == "apply_failed"
    assert console.policies == {} and console.acls == {}
    assert err.value.detail["rollback"]["remaining"] == []
    assert len(err.value.detail["rollback"]["deleted"]) == failing_post - 1


async def test_an_order_the_console_will_not_take_rolls_back(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot())
    console.ignore_reorder = True
    with pytest.raises(ContainmentError) as err:
        await _run(console, lambda: unifi_containment.async_apply(hass, rt.store, rt.secrets, MAC, "no_internet"))
    assert "does not report the containment policies first" in str(err.value)
    assert console.policies == {}


async def test_rollback_stops_at_an_acl_rule_that_will_not_delete(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot(), fail={"delete": {"obj-3"}})
    console.ignore_reorder = True  # forces the rollback after every create succeeded
    with pytest.raises(ContainmentError) as err:
        await _run(console, lambda: unifi_containment.async_apply(hass, rt.store, rt.secrets, MAC, "quarantine"))
    rollback = err.value.detail["rollback"]
    # The ACL rule would not go, so both gateway blocks were kept as well.
    assert [r["id"] for r in rollback["remaining"]] == ["obj-3", "obj-1", "obj-2"]
    assert rollback["deleted"] == []
    assert "left 3 object(s) in place" in str(err.value)


async def test_release_without_containment_and_incomplete_release(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot())
    with pytest.raises(ContainmentError) as err:
        await _run(console, lambda: unifi_containment.async_release(hass, rt.store, rt.secrets, MAC))
    assert err.value.reason == "not_contained"

    marked = marker_for("no_internet", MAC)
    console = _Console(
        _snapshot(policies=[{"id": "p1", "action": {"type": "BLOCK"}, "description": marked}]),
        fail={"delete": {"p1"}},
    )
    with pytest.raises(ContainmentError) as err:
        await _run(console, lambda: unifi_containment.async_release(hass, rt.store, rt.secrets, MAC))
    assert err.value.reason == "release_incomplete"


async def test_list_flags_objects_changed_outside_ha_soc(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    q = marker_for("quarantine", MAC)
    console = _Console(
        _snapshot(
            policies=[
                {"id": "p1", "action": {"type": "BLOCK"}, "enabled": False, "description": q},
            ],
        )
    )
    listed = await _run(console, lambda: unifi_containment.async_list(hass, rt.store, rt.secrets))
    (row,) = listed["containments"]
    assert row["healthy"] is False
    assert len(row["issues"]) == 3  # disabled, a block missing, the ACL rule missing


async def test_a_truncated_policy_read_refuses_to_plan(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot())
    original = console.paginated

    async def truncated(hass, conn, path):
        rows = await original(hass, conn, path)
        if path.endswith("/firewall/policies"):
            rows.truncated = True
        return rows

    console.paginated = truncated  # type: ignore[method-assign]
    with pytest.raises(ContainmentError) as err:
        await _run(console, lambda: unifi_containment.async_plan(hass, rt.store, rt.secrets, MAC, "quarantine"))
    assert err.value.reason == "incomplete_read"


async def test_plan_reports_whether_apply_is_possible(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _configure(entry, write=False)
    rt = entry.runtime_data
    console = _Console(_snapshot())
    plan = await _run(console, lambda: unifi_containment.async_plan(hass, rt.store, rt.secrets, MAC, "no_internet"))
    assert plan["write_enabled"] is False
    assert not [c for c in console.calls if c[0] in ("POST", "PUT", "DELETE")]


# --- WebSocket --------------------------------------------------------------------------


def _msg(handler, msg: dict) -> dict:
    schema = handler._ws_schema  # type: ignore[attr-defined]
    return schema(msg) if schema else msg


def _connection(*, is_owner: bool) -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=is_owner, id="u1")
    return connection


@pytest.mark.parametrize(
    ("handler", "msg"),
    [
        (ws_unifi_containment_plan, {"type": "ha_soc/unifi_containment/plan", "mac": MAC, "preset": "quarantine"}),
        (ws_unifi_containment_apply, {"type": "ha_soc/unifi_containment/apply", "mac": MAC, "preset": "quarantine"}),
        (ws_unifi_containment_release, {"type": "ha_soc/unifi_containment/release", "mac": MAC}),
        (ws_unifi_containment_list, {"type": "ha_soc/unifi_containment/list"}),
    ],
)
async def test_containment_commands_are_owner_only(
    hass: HomeAssistant, entry: MockConfigEntry, handler, msg: dict
) -> None:
    entry.runtime_data.store.async_update_settings(access_level="owner_and_admins")
    with pytest.raises(Unauthorized):
        handler(hass, _connection(is_owner=False), _msg(handler, {"id": 1, **msg}))


async def test_apply_and_its_failure_are_audited_and_flushed_at_once(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert "unifi_containment" in IMMEDIATE_FLUSH_CATEGORIES
    await _configure(entry)
    rt = entry.runtime_data
    console = _Console(_snapshot())
    connection = _connection(is_owner=True)
    msg = _msg(ws_unifi_containment_apply, {"id": 1, "type": "ha_soc/unifi_containment/apply", "mac": MAC, "preset": "no_internet"})
    with patch.object(rt.audit, "async_log") as log:
        p1, p2, p3, p4, p5 = _patched(console)
        with p1, p2, p3, p4, p5:
            ws_unifi_containment_apply(hass, connection, msg)
            await hass.async_block_till_done()
            assert connection.send_result.called
            ws_unifi_containment_apply(hass, connection, {**msg, "id": 2})
            await hass.async_block_till_done()
    first, second = (c for c in log.call_args_list if c.args[0] == "unifi_containment")
    assert first.kwargs["detail"]["action"] == "contained" and first.kwargs["detail"]["policy_ids"] == ["obj-1"]
    assert second.kwargs["detail"]["action"] == "contain_failed"
    assert second.kwargs["detail"]["reason"] == "already_contained"
    assert connection.send_error.call_args.args[1] == "already_contained"


async def test_bad_preset_is_refused_by_the_schema() -> None:
    import voluptuous as vol

    with pytest.raises(vol.Invalid):
        _msg(ws_unifi_containment_plan, {"id": 1, "type": "ha_soc/unifi_containment/plan", "mac": MAC, "preset": "nuke"})
