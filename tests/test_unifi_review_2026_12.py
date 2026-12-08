"""Tests for the 2026-12-07 UniFi review fixes: the ACL-rule write path, the
HTTP status mapping in _request, the overview's outer timeout, the bounded
detail fan-out, and the multi-site report in data_limits.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_soc import unifi
from custom_components.ha_soc.const import CONF_UNIFI_NETWORK_WRITE_API_KEY, DOMAIN
from custom_components.ha_soc.secrets_store import HaSocSecretStore
from custom_components.ha_soc.store import HaSocData
from custom_components.ha_soc.unifi import UniFiError, async_network_overview


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.fixture
async def store(hass: HomeAssistant) -> HaSocData:
    data = HaSocData(hass)
    await data.async_load()
    return data


@pytest.fixture
async def secrets(hass: HomeAssistant) -> HaSocSecretStore:
    data = HaSocSecretStore(hass)
    await data.async_load()
    return data


class _Resp:
    def __init__(self, status: int, payload=None):
        self.status = status
        self._payload = {} if payload is None else payload
        self.content_length = None
        self.content = self
        self.headers = {}

    async def read(self, _n):
        return json.dumps(self._payload).encode()

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=MagicMock(), history=(), status=self.status, message="error"
            )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class _AclWriteSession:
    """GET returns the rule, then after the PUT returns it with the PUT's flag."""

    def __init__(self, stubborn: bool = False) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.enabled = True
        self.stubborn = stubborn

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url.endswith("/sites"):
            return _Resp(200, {"data": [{"id": "site-1"}]})
        return _Resp(
            200,
            {"id": "acl-1", "index": 2, "metadata": {"origin": "USER_DEFINED"}, "name": "Everything",
             "enabled": self.enabled, "type": "IPV4", "action": "ALLOW"},
        )

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        if not self.stubborn:
            self.enabled = kwargs["json"]["enabled"]
        return _Resp(200, {})


async def _enable_write(entry: MockConfigEntry) -> None:
    runtime = entry.runtime_data
    runtime.store.async_update_settings(unifi_network_write_enabled=True, unifi_network_host="10.0.0.1")
    await runtime.secrets.async_set(CONF_UNIFI_NETWORK_WRITE_API_KEY, "write-key")


async def test_disable_acl_rule_puts_full_object_and_reads_back(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    runtime = entry.runtime_data
    await _enable_write(entry)
    session = _AclWriteSession()
    with patch.object(unifi, "async_get_clientsession", return_value=session):
        result = await unifi.async_disable_acl_rule(hass, runtime.store, runtime.secrets, "acl-1")
    assert result == {"rule_id": "acl-1", "name": "Everything", "enabled_before": True, "enabled_after": False}
    put = next(c for c in session.calls if c[0] == "PUT")
    assert put[1].endswith("/sites/site-1/acl-rules/acl-1")
    assert put[2]["json"]["enabled"] is False
    assert not {"id", "index", "metadata"} & set(put[2]["json"])
    assert put[2]["headers"]["X-API-KEY"] == "write-key"
    assert session.calls[-1][0] == "GET"


async def test_disable_acl_rule_fails_when_read_back_still_enabled(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    runtime = entry.runtime_data
    await _enable_write(entry)
    with patch.object(unifi, "async_get_clientsession", return_value=_AclWriteSession(stubborn=True)):
        with pytest.raises(UniFiError, match="still reports"):
            await unifi.async_disable_acl_rule(hass, runtime.store, runtime.secrets, "acl-1")


async def test_disable_acl_rule_refuses_non_token_id(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    runtime = entry.runtime_data
    await _enable_write(entry)
    with pytest.raises(UniFiError, match="plain token"):
        await unifi.async_disable_acl_rule(hass, runtime.store, runtime.secrets, "../x")


def _conn() -> unifi._Conn:
    return unifi._Conn(host="10.0.0.1", api_key="k", verify_ssl=False, base_path="/proxy/network/integration/v1")


class _StatusSession:
    def __init__(self, status: int) -> None:
        self.status = status

    def get(self, url, **kwargs):
        return _Resp(self.status)


@pytest.mark.parametrize("status", [401, 403])
async def test_request_maps_auth_failures(hass: HomeAssistant, status: int) -> None:
    with patch.object(unifi, "async_get_clientsession", return_value=_StatusSession(status)):
        with pytest.raises(UniFiError, match="Authentication failed"):
            await unifi._get(hass, _conn(), "/sites")


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_request_maps_rate_limit_and_server_errors(hass: HomeAssistant, status: int) -> None:
    # The key never appears in the message; the status does, via aiohttp's text.
    with patch.object(unifi, "async_get_clientsession", return_value=_StatusSession(status)):
        with pytest.raises(UniFiError, match="Could not reach") as err:
            await unifi._get(hass, _conn(), "/sites")
    assert "k'" not in str(err.value)


async def test_overview_timeout_returns_partial_data(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    store.async_update_settings(unifi_network_host="10.0.0.1")
    await secrets.async_set("unifi_network_api_key", "k")

    async def _slow(hass, conn, path):
        await asyncio.sleep(5)
        return {"data": []}

    with (
        patch.object(unifi, "_OVERVIEW_TIMEOUT_SECONDS", 0.05),
        patch.object(unifi, "_get", new=AsyncMock(side_effect=_slow)),
    ):
        o = await async_network_overview(hass, store, secrets)
    assert o["configured"] is True
    assert "did not complete" in o["error"]
    assert o["clients"] == []


async def test_broadcast_detail_is_capped_and_bounded(hass: HomeAssistant) -> None:
    rows = [{"id": f"b-{i}", "name": f"ssid{i}"} for i in range(unifi._MAX_BROADCAST_DETAILS + 4)]
    in_flight = 0
    peak = 0

    async def _get(hass, conn, path):
        nonlocal in_flight, peak
        if "offset=" in path:
            return {"data": rows}
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        in_flight -= 1
        return {"hideName": True}

    with patch.object(unifi, "_get", new=AsyncMock(side_effect=_get)) as get:
        out = await unifi._fetch_broadcast_rows(hass, None, "default")
    detail_calls = [c for c in get.await_args_list if "offset=" not in str(c.args[2])]
    assert len(detail_calls) == unifi._MAX_BROADCAST_DETAILS
    assert out.detail_truncated == 4
    assert len(out) == len(rows)
    assert "hideName" not in out[-1]
    assert peak <= unifi._DETAIL_CONCURRENCY


async def test_device_detail_concurrency_is_bounded(hass: HomeAssistant) -> None:
    devices = [{"id": f"d-{i}"} for i in range(30)]
    in_flight = 0
    peak = 0

    async def _get(hass, conn, path):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        in_flight -= 1
        return {}

    with patch.object(unifi, "_get", new=AsyncMock(side_effect=_get)):
        out = await unifi._fetch_device_details(hass, None, "default", devices)
    assert len(out) == 30
    # One device's two requests run inside one slot, so the slot count bounds the devices in flight.
    assert peak <= unifi._DETAIL_CONCURRENCY


async def test_overview_reports_every_site_it_does_not_show(
    hass: HomeAssistant, store: HaSocData, secrets: HaSocSecretStore
) -> None:
    store.async_update_settings(unifi_network_host="10.0.0.1")
    await secrets.async_set("unifi_network_api_key", "k")

    async def _get(hass, conn, path):
        if path == "/sites":
            return {"data": [{"id": "s1", "name": "Home"}, {"id": "s2", "name": "Barn"}]}
        if path.startswith("/sites/s1/clients") or path.startswith("/sites/s1/devices"):
            return {"data": []}
        raise UniFiError(f"Endpoint not found ({path}).")

    with patch.object(unifi, "_get", new=AsyncMock(side_effect=_get)):
        o = await async_network_overview(hass, store, secrets)
    assert o["site_id"] == "s1"
    assert o["data_limits"]["site_count"] == 2
    assert o["data_limits"]["site_name"] == "Home"


async def test_resolve_site_reads_the_legacy_reference(hass: HomeAssistant) -> None:
    payload = {"data": [{"id": "88f7af54-98f8-306a-a1c7-c9349722b1f6", "internalReference": "default", "name": "Default"}]}
    with patch.object(unifi, "_get", new=AsyncMock(return_value=payload)):
        site = await unifi._resolve_site(hass, _conn())
    assert site.id.startswith("88f7af54")
    assert site.reference == "default"
    assert site.count == 1
