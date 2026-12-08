"""Tests for unifi_threats: the v2 traffic-flows read (both body forms), the
fallback to the Device SSH block log, and the normalizers."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.ha_soc import unifi, unifi_threats
from custom_components.ha_soc.secrets_store import HaSocSecretStore
from custom_components.ha_soc.store import HaSocData
from custom_components.ha_soc.unifi import UniFiError
from custom_components.ha_soc.unifi_threats import (
    SOURCE_SSH,
    SOURCE_V2,
    UniFiThreatReader,
    normalize_block_row,
    normalize_flow,
)

T0 = 1_765_000_000_000  # ms


@pytest.fixture
async def store(hass: HomeAssistant) -> HaSocData:
    data = HaSocData(hass)
    await data.async_load()
    data.async_update_settings(unifi_network_host="10.0.0.1")
    return data


@pytest.fixture
async def secrets(hass: HomeAssistant) -> HaSocSecretStore:
    data = HaSocSecretStore(hass)
    await data.async_load()
    await data.async_set("unifi_network_api_key", "read-key")
    return data


def _flow(n: int, **over: Any) -> dict[str, Any]:
    flow = {
        "id": f"flow-{n}",
        "time": T0 + n * 1000,
        "risk": "HIGH",
        "action": "blocked",
        "protocol": "TCP",
        "service": "HTTP",
        "in": {"network_name": "IoT"},
        "source": {"ip": "192.168.30.27", "port": 51000 + n, "mac": "AA:BB:CC:00:00:01", "region": None},
        "destination": {"ip": "203.0.113.9", "port": 80, "region": "NL"},
        "ips": {"signature_id": 2010935, "advanced_information": "ET POLICY test", "category_name": "Policy"},
    }
    flow.update(over)
    return flow


def test_normalize_flow_maps_fields() -> None:
    row = normalize_flow(_flow(1))
    assert row == {
        "id": "flow-1",
        "ts": T0 + 1000,
        "severity": "high",
        "action": "block",
        "signature": "ET POLICY test",
        "signature_id": 2010935,
        "category": "Policy",
        "src": {"ip": "192.168.30.27", "port": 51001, "mac": "aa:bb:cc:00:00:01", "country": None},
        "dst": {"ip": "203.0.113.9", "port": 80, "mac": None, "country": "NL"},
        "proto": "TCP",
        "service": "HTTP",
        "interface": "IoT",
        "source": SOURCE_V2,
    }


@pytest.mark.parametrize(
    "flow",
    [
        None,
        "text",
        {"id": "x", "time": T0},  # no ips block: a firewall flow, not a threat
        {"id": "x", "ips": {"signature_id": 1}},  # no time
        {"id": "x", "time": "soon", "ips": {"signature_id": 1}},
    ],
)
def test_normalize_flow_skips_unusable_records(flow: Any) -> None:
    assert normalize_flow(flow) is None


def test_normalize_flow_tolerates_odd_values() -> None:
    row = normalize_flow(
        {
            "time": int(T0 / 1000),  # seconds, not ms
            "risk": "weird",
            "action": "allowed",
            "source": {"ip": "not-an-ip", "mac": "zz"},
            "destination": "nope",
            "ips": {"ips_category": "Scan"},
        }
    )
    assert row is not None
    assert row["ts"] == T0
    assert row["severity"] == "unknown" and row["action"] == "alert"
    assert row["src"]["ip"] is None and row["src"]["mac"] is None
    assert row["dst"]["ip"] is None
    assert row["category"] == "Scan"
    assert row["id"].startswith(str(T0))


def test_normalize_block_row() -> None:
    row = normalize_block_row(
        {
            "id": "65f0",
            "key": "THREAT_BLOCKED_KNOWN_SOURCE_CLIENT",
            "kind": "threat",
            "time": "2025-12-06T05:46:40+00:00",
            "severity": "VERY_HIGH",
            "source": {"address": "192.168.30.27", "mac": "aa:bb:cc:00:00:01"},
            "destination": {"address": "2001:db8::1", "mac": None},
        }
    )
    assert row is not None
    assert row["id"] == "ssh-65f0" and row["severity"] == "high" and row["action"] == "block"
    assert row["signature"] is None and row["category"] == "THREAT_BLOCKED_KNOWN_SOURCE_CLIENT"
    assert row["src"]["ip"] == "192.168.30.27" and row["dst"]["ip"] == "2001:db8::1"
    assert row["source"] == SOURCE_SSH
    assert normalize_block_row({"kind": "firewall", "time": "2025-12-06T05:46:40+00:00"}) is None


class _Console:
    """Fakes unifi._request for /sites and the v2 route."""

    def __init__(self, pages: list[Any], *, filtered_status: int | None = None, refuse: int | None = None):
        self.pages = pages
        self.filtered_status = filtered_status
        self.refuse = refuse
        self.calls: list[tuple[str, str, str, Any]] = []
        self.offset_calls = 0

    async def __call__(self, hass, conn, method, path, body=None):
        self.calls.append((method, conn.base_path, path, body))
        if path == "/sites":
            return {"data": [{"id": "uuid-1", "internalReference": "default", "name": "Default"}]}
        if self.refuse:
            raise UniFiError("refused", status=self.refuse)
        if "pageNumber" in body and self.filtered_status:
            raise UniFiError("bad body", status=self.filtered_status)
        if "pageNumber" in body:
            index = body["pageNumber"]
        else:
            # The offset form advances by the rows it received; serve pages in call order.
            index = self.offset_calls
            self.offset_calls += 1
        return self.pages[index] if index < len(self.pages) else {"data": []}


async def test_filtered_form_reads_and_filters_by_window(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    console = _Console([{"data": [_flow(1), _flow(2), _flow(1), _flow(99)]}])
    with patch.object(unifi, "_request", new=AsyncMock(side_effect=console.__call__)):
        out = await UniFiThreatReader().async_fetch(hass, store, secrets, T0, T0 + 10_000)
    assert out.source == SOURCE_V2 and out.error is None and not out.degraded
    assert [r["id"] for r in out.rows] == ["flow-1", "flow-2"]  # deduped, flow-99 outside the window
    method, base, path, body = console.calls[-1]
    assert method == "POST"
    assert base == "/proxy/network/v2/api/site/default"
    assert path == "/traffic-flows"
    assert body["policy_type"] == ["INTRUSION_PREVENTION"]
    assert body["timestampFrom"] == T0 and body["pageSize"] == 100


async def test_filtered_form_page_ceiling_marks_truncated(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    full = {"data": [_flow(1, id=f"f{i}") for i in range(100)]}
    console = _Console([full] * 20)
    with patch.object(unifi, "_request", new=AsyncMock(side_effect=console.__call__)):
        out = await UniFiThreatReader().async_fetch(hass, store, secrets, T0, T0 + 10_000)
    assert out.truncated is True
    assert sum(1 for c in console.calls if c[2] == "/traffic-flows") == unifi_threats._MAX_PAGES


@pytest.mark.parametrize("status", [400, 405, 422])
async def test_rejected_body_switches_to_offset_form_and_remembers(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore, status: int
) -> None:
    pages = [{"data": [_flow(1), {"id": "fw", "time": T0}], "has_next": True}, {"data": [_flow(2)], "has_next": False}]
    console = _Console(pages, filtered_status=status)
    reader = UniFiThreatReader()
    with patch.object(unifi, "_request", new=AsyncMock(side_effect=console.__call__)):
        out = await reader.async_fetch(hass, store, secrets, T0, T0 + 10_000)
        assert [r["id"] for r in out.rows] == ["flow-1", "flow-2"]
        console.calls.clear()
        await reader.async_fetch(hass, store, secrets, T0, T0 + 10_000)
    # The second read goes straight to the offset form.
    flows = [c for c in console.calls if c[2] == "/traffic-flows"]
    assert flows and all("pageNumber" not in c[3] for c in flows)
    assert flows[0][3]["timeRange"] == "24h"


async def test_other_errors_do_not_fall_back(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    console = _Console([], refuse=500)
    with patch.object(unifi, "_request", new=AsyncMock(side_effect=console.__call__)):
        out = await UniFiThreatReader().async_fetch(hass, store, secrets, T0, T0 + 1)
    assert out.source is None and out.rows == [] and out.error == "refused"


async def test_unconfigured_console_reports_error(hass: HomeAssistant) -> None:
    store = HaSocData(hass)
    await store.async_load()
    secrets = HaSocSecretStore(hass)
    await secrets.async_load()
    out = await UniFiThreatReader().async_fetch(hass, store, secrets, 0, 1)
    assert out.error == "UniFi Network is not configured"


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_refused_route_without_ssh_says_so(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore, status: int
) -> None:
    console = _Console([], refuse=status)
    with patch.object(unifi, "_request", new=AsyncMock(side_effect=console.__call__)):
        out = await UniFiThreatReader().async_fetch(hass, store, secrets, T0, T0 + 1)
    assert out.rows == []
    assert f"({status})" in out.error and "SSH collection is off" in out.error


async def test_refused_route_falls_back_to_ssh_and_rate_limits(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    store.async_update_settings(ssh_collection_enabled=True, ssh_username="admin")
    run = {
        "results": [
            {
                "analysis": {
                    "rows": [
                        {"id": "a1", "key": "THREAT_BLOCKED_V3", "kind": "threat",
                         "time": "2025-12-06T05:46:41+00:00", "severity": "HIGH",
                         "source": {"address": "198.51.100.7"}, "destination": {"address": "192.168.1.5"}},
                        {"id": "a2", "key": "TRAFFIC_BLOCKED_KNOWN_SOURCE_DEVICE", "kind": "firewall",
                         "time": "2025-12-06T05:46:42+00:00", "source": {}, "destination": {}},
                    ]
                }
            }
        ]
    }
    console = _Console([], refuse=401)
    reader = UniFiThreatReader()
    with (
        patch.object(unifi, "_request", new=AsyncMock(side_effect=console.__call__)),
        patch.object(unifi_threats.ssh_devices, "ips_posture", return_value={"host": "192.168.1.1"}),
        patch.object(unifi_threats.ssh_devices, "async_run_commands", new=AsyncMock(return_value=run)) as ssh,
    ):
        out = await reader.async_fetch(hass, store, secrets, 0, 2**62)
        assert out.source == SOURCE_SSH and out.degraded is True
        assert [r["id"] for r in out.rows] == ["ssh-a1"]
        assert "(401)" in out.error
        assert ssh.await_args.args[4] == ["ips_block_log"]
        assert ssh.await_args.kwargs["username"] == "admin"

        console.calls.clear()
        again = await reader.async_fetch(hass, store, secrets, 0, 2**62)
    # The v2 route is not retried within the hour, and SSH is not reopened within five minutes.
    assert not [c for c in console.calls if c[2] == "/traffic-flows"]
    assert ssh.await_count == 1
    assert again.rows == [] and again.degraded is True


async def test_site_reference_must_be_a_plain_token(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    async def _req(hass, conn, method, path, body=None):
        return {"data": [{"id": "uuid-1", "internalReference": "../x"}]}

    with patch.object(unifi, "_request", new=AsyncMock(side_effect=_req)):
        out = await UniFiThreatReader().async_fetch(hass, store, secrets, 0, 1)
    assert "plain token" in out.error
