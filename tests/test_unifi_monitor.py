"""Tests for unifi_monitor: the client diff, ignore rules, the threat pass and
its cursor, watched-only client events, the timer, and the owner-only reads."""
from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.ha_soc import unifi, unifi_monitor
from custom_components.ha_soc.const import (
    ACCESS_LEVEL_OWNER_AND_ADMINS,
    DOMAIN,
    EVENT_UNIFI_THREAT,
)
from custom_components.ha_soc.unifi import UniFiError, _RowList
from custom_components.ha_soc.unifi_history import UniFiHistory
from custom_components.ha_soc.unifi_monitor import (
    UniFiMonitor,
    compile_ignore_rules,
    diff_clients,
    is_ignored,
    observe_clients,
)
from custom_components.ha_soc.unifi_threats import SOURCE_V2, ThreatFetch
from custom_components.ha_soc.websocket_api import (
    ws_settings_set,
    ws_unifi_history_client,
    ws_unifi_history_summary,
    ws_unifi_history_threats,
)

NOW = 1_765_000_000_000


def _obs(uplink: str | None = "ap-1", wired: bool = False, name: str = "phone") -> dict[str, Any]:
    return {"name": name, "ip": "192.168.1.20", "ssid": None if wired else "Home", "wired": wired,
            "uplink": uplink, "uplink_name": {"ap-1": "Hall AP", "ap-2": "Den AP", "sw-1": "Core"}.get(uplink or "")}


# --- diff ----------------------------------------------------------------------


def test_first_read_is_a_baseline() -> None:
    state, events = diff_clients({}, {"aa": _obs()}, complete=True, now_ms=NOW)
    assert events == []
    assert state["aa"]["connected"] is True and state["aa"]["since"] == NOW


def test_roam_move_connect_and_grace_period_disconnect() -> None:
    previous, _ = diff_clients({}, {"aa": _obs(), "bb": _obs("sw-1", wired=True), "cc": _obs()}, complete=True, now_ms=NOW)
    observed = {"aa": _obs("ap-2"), "bb": _obs("sw-1", wired=True), "dd": _obs()}
    observed["bb"]["uplink"] = "sw-2"
    state, events = diff_clients(previous, observed, complete=True, now_ms=NOW + 60_000)
    kinds = {(e["mac"], e["kind"]) for e in events}
    assert kinds == {("aa", "roamed"), ("bb", "moved"), ("dd", "connected")}
    roam = next(e for e in events if e["kind"] == "roamed")
    assert roam["from_name"] == "Hall AP" and roam["to_name"] == "Den AP"
    # cc missed one complete read: not yet gone.
    assert state["cc"]["connected"] is True and state["cc"]["missed"] == 1
    assert state["aa"]["since"] == NOW  # a roam keeps the session start

    state2, events2 = diff_clients(state, {"aa": _obs("ap-2"), "bb": observed["bb"], "dd": _obs()},
                                   complete=True, now_ms=NOW + 120_000)
    gone = [e for e in events2 if e["kind"] == "disconnected"]
    assert [e["mac"] for e in gone] == ["cc"]
    assert gone[0]["duration_s"] == 0  # last seen at NOW, connected since NOW
    assert state2["cc"]["connected"] is False

    # Coming back reports how long it was away.
    _, events3 = diff_clients(state2, {"cc": _obs()}, complete=True, now_ms=NOW + 180_000)
    back = next(e for e in events3 if e["mac"] == "cc")
    assert back["kind"] == "connected" and back["away_s"] == 180


def test_incomplete_read_judges_no_one_gone() -> None:
    previous, _ = diff_clients({}, {"aa": _obs(), "bb": _obs()}, complete=True, now_ms=NOW)
    for step in range(1, 5):
        previous, events = diff_clients(previous, {"aa": _obs()}, complete=False, now_ms=NOW + step)
        assert not [e for e in events if e["kind"] == "disconnected"]
    assert previous["bb"]["connected"] is True and previous["bb"]["missed"] == 0


def test_observe_clients_resolves_uplink_names_and_ssid() -> None:
    clients = [
        {"macAddress": "AA:BB:CC:00:00:01", "name": "phone", "type": "WIRELESS",
         "uplinkDeviceId": "ap-1", "wifiBroadcastId": "b1", "ipAddress": "192.168.1.20"},
        {"name": "no mac"},
    ]
    devices = [{"id": "ap-1", "name": "Hall AP"}]
    observed = observe_clients(clients, devices, {"b1": "Home"}, NOW // 1000)
    assert list(observed) == ["aa:bb:cc:00:00:01"]
    row = observed["aa:bb:cc:00:00:01"]
    assert row["uplink"] == "ap-1" and row["uplink_name"] == "Hall AP" and row["wired"] is False


# --- ignore rules ------------------------------------------------------------------


def test_ignore_rules_match_side_and_severity() -> None:
    rules = compile_ignore_rules(
        [
            {"cidr": "203.0.113.0/24", "match": "src", "severities": ["low"]},
            {"cidr": "10.0.0.50", "match": "dst"},
            {"cidr": "not a network"},
            "junk",
        ]
    )
    assert len(rules) == 2
    low_from_scanner = {"severity": "low", "src": {"ip": "203.0.113.9"}, "dst": {"ip": "192.168.1.5"}}
    high_from_scanner = {**low_from_scanner, "severity": "high"}
    to_nas = {"severity": "high", "src": {"ip": "198.51.100.1"}, "dst": {"ip": "10.0.0.50"}}
    from_nas = {"severity": "high", "src": {"ip": "10.0.0.50"}, "dst": {"ip": "198.51.100.1"}}
    assert is_ignored(low_from_scanner, rules) is True
    assert is_ignored(high_from_scanner, rules) is False
    assert is_ignored(to_nas, rules) is True
    assert is_ignored(from_nas, rules) is False
    assert is_ignored({"src": {}, "dst": {}}, rules) is False


# --- a whole cycle --------------------------------------------------------------------


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


def _threat(n: int, base: int = NOW, **over: Any) -> dict[str, Any]:
    row = {"id": f"t{n}", "ts": base + n, "severity": "high", "action": "block", "signature": "ET X",
           "signature_id": 1, "category": "Exploit", "src": {"ip": "198.51.100.7", "mac": None, "country": "NL"},
           "dst": {"ip": "192.168.1.5", "mac": "aa:bb:cc:00:00:01", "country": None}, "source": SOURCE_V2}
    row.update(over)
    return row


class _Reader:
    def __init__(self, *fetches: ThreatFetch) -> None:
        self.fetches = list(fetches)
        self.windows: list[tuple[int, int]] = []

    async def async_fetch(self, hass, store, secrets, since_ms, until_ms):
        self.windows.append((since_ms, until_ms))
        return self.fetches.pop(0) if self.fetches else ThreatFetch(source=SOURCE_V2)


def _console(clients: list[dict[str, Any]], *, truncated: bool = False):
    async def _paginated(hass, conn, path):
        if path.endswith("/clients"):
            rows = _RowList(clients)
            rows.truncated = truncated
            return rows
        if path.endswith("/devices"):
            return _RowList([{"id": "ap-1", "name": "Hall AP"}, {"id": "ap-2", "name": "Den AP"}])
        raise UniFiError("no broadcasts")

    return _paginated


async def _configure(entry: MockConfigEntry) -> None:
    runtime = entry.runtime_data
    runtime.store.async_update_settings(unifi_network_host="10.0.0.1", unifi_monitor_enabled=True)
    await runtime.secrets.async_set("unifi_network_api_key", "read-key")


def _client(mac: str, uplink: str) -> dict[str, Any]:
    return {"macAddress": mac, "name": f"c-{mac[-2:]}", "type": "WIRELESS", "uplinkDeviceId": uplink}


async def test_cycle_records_threats_fires_events_and_audits_high(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _configure(entry)
    runtime = entry.runtime_data
    runtime.store.async_update_settings(
        unifi_threat_ignore_rules=[{"cidr": "203.0.113.0/24", "match": "src", "severities": []}]
    )
    # The cycle prunes by the wall clock once time.monotonic() passes
    # PRUNE_EVERY_SECONDS, so rows stamped at the fixed NOW (a date over a year
    # old) survived only on hosts up for less than an hour, such as a fresh CI
    # runner, and were pruned as past retention everywhere else. Stamping them a
    # minute before the real clock keeps them inside retention on any host.
    base = int(dt_util.utcnow().timestamp() * 1000) - 60_000
    reader = _Reader(
        ThreatFetch(
            rows=[_threat(1, base), _threat(2, base, severity="low"), _threat(3, base, src={"ip": "203.0.113.4"})],
            source=SOURCE_V2,
        ),
        ThreatFetch(rows=[_threat(2, base, severity="low")], source=SOURCE_V2),
    )
    monitor = UniFiMonitor(hass, runtime.store, runtime.secrets, runtime.unifi_history,
                           inventory=runtime.inventory, audit=MagicMock(), reader=reader)
    events = async_capture_events(hass, EVENT_UNIFI_THREAT)
    site = unifi._Site(id="s1", name="Default", reference="default", count=1)
    with (
        patch.object(unifi, "_resolve_site", new=AsyncMock(return_value=site)),
        patch.object(unifi, "_get_paginated", new=AsyncMock(side_effect=_console([]))),
    ):
        status = await monitor.async_run_cycle()
        await hass.async_block_till_done()
        assert status["threats_new"] == 3 and status["threats_source"] == SOURCE_V2
        assert reader.windows[0][0] == status["at"] - unifi_monitor.FIRST_THREAT_WINDOW_MS
        # Ignored rows are stored but fire nothing; addresses' MACs are off by default.
        assert [e.data["id"] for e in events] == ["t1", "t2"]
        assert "src_mac" not in events[0].data
        assert runtime.unifi_history.query_threats(address="203.0.113.4")[0]["ignored"] is True
        audit_calls = monitor.audit.async_log.call_args_list
        assert [c.args[0] for c in audit_calls] == ["unifi_threat"]
        assert audit_calls[0].kwargs["detail"]["id"] == "t1"

        status2 = await monitor.async_run_cycle()
    # The second read starts after the stored cursor, and a repeat is not re-fired.
    assert reader.windows[1][0] == base + 3 + 1
    assert status2["threats_new"] == 0
    assert len(events) == 2


async def test_client_events_fire_only_for_watched_devices(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _configure(entry)
    runtime = entry.runtime_data
    runtime.store.async_update_settings(network_events_include_addresses=True)
    runtime.inventory.state["devices"]["d_watch"] = {
        "id": "d_watch", "label": "Kid's tablet", "watched": True, "macs": ["aa:bb:cc:00:00:01"],
    }
    monitor = UniFiMonitor(hass, runtime.store, runtime.secrets, runtime.unifi_history,
                           inventory=runtime.inventory, reader=_Reader())
    roams = async_capture_events(hass, "ha_soc_unifi_client_roamed")
    site = unifi._Site(id="s1", name="Default", reference="default", count=1)
    first = [_client("aa:bb:cc:00:00:01", "ap-1"), _client("aa:bb:cc:00:00:02", "ap-1")]
    second = [_client("aa:bb:cc:00:00:01", "ap-2"), _client("aa:bb:cc:00:00:02", "ap-2")]
    with patch.object(unifi, "_resolve_site", new=AsyncMock(return_value=site)):
        with patch.object(unifi, "_get_paginated", new=AsyncMock(side_effect=_console(first))):
            await monitor.async_run_cycle()
        with patch.object(unifi, "_get_paginated", new=AsyncMock(side_effect=_console(second))):
            status = await monitor.async_run_cycle()
    await hass.async_block_till_done()
    assert status["client_events"] == 2  # both roams are recorded
    assert len(roams) == 1  # only the watched one is announced
    data = roams[0].data
    assert data["device_id"] == "d_watch" and data["label"] == "Kid's tablet"
    assert data["from"] == "Hall AP" and data["to"] == "Den AP"
    assert data["mac"] == "aa:bb:cc:00:00:01"
    assert [e["kind"] for e in runtime.unifi_history.client_timeline("aa:bb:cc:00:00:02")] == ["roamed"]


async def test_failed_client_read_keeps_state_and_reports(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await _configure(entry)
    runtime = entry.runtime_data
    runtime.unifi_history.replace_clients({"aa": {"connected": True, "uplink": "ap-1"}})
    monitor = UniFiMonitor(hass, runtime.store, runtime.secrets, runtime.unifi_history, reader=_Reader())
    with patch.object(unifi, "_resolve_site", new=AsyncMock(side_effect=UniFiError("Timed out"))):
        status = await monitor.async_run_cycle()
    assert status["clients_ok"] is False and status["clients_error"] == "Timed out"
    assert runtime.unifi_history.clients["aa"]["connected"] is True
    assert runtime.unifi_history.summary(NOW)["last_poll"]["clients_error"] == "Timed out"


async def test_timer_runs_only_when_enabled_and_due(
    hass: HomeAssistant, entry: MockConfigEntry, freezer
) -> None:
    runtime = entry.runtime_data
    monitor = runtime.unifi_monitor
    with patch.object(monitor, "async_run_cycle", new=AsyncMock(return_value={})) as cycle:
        freezer.tick(timedelta(seconds=unifi_monitor.TICK_SECONDS + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert cycle.await_count == 0  # off by default

        runtime.store.async_update_settings(unifi_monitor_enabled=True, unifi_monitor_interval=30)
        monitor._last_cycle = 0.0
        freezer.tick(timedelta(seconds=unifi_monitor.TICK_SECONDS + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert cycle.await_count == 1

        # Turning it off in Settings stops the next cycle without a reload.
        runtime.store.async_update_settings(unifi_monitor_enabled=False)
        monitor._last_cycle = 0.0
        freezer.tick(timedelta(seconds=unifi_monitor.TICK_SECONDS + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert cycle.await_count == 1


async def test_unload_stops_the_timer_and_flushes(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    monitor = entry.runtime_data.unifi_monitor
    history = entry.runtime_data.unifi_history
    history.add_threats([_threat(1)])
    with patch.object(history, "async_flush", wraps=history.async_flush) as flush:
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert monitor._unsub is None and monitor._stopped is True
    assert flush.await_count >= 1


def test_interval_is_clamped() -> None:
    assert unifi_monitor.interval_seconds({"unifi_monitor_interval": 5}) == 30
    assert unifi_monitor.interval_seconds({"unifi_monitor_interval": 9999}) == 600
    assert unifi_monitor.interval_seconds({"unifi_monitor_interval": "x"}) == 60
    assert unifi_monitor.interval_seconds({}) == 60


# --- WebSocket ----------------------------------------------------------------------


def _msg(handler, msg: dict) -> dict:
    """What the command receives after HA validates it against its schema."""
    schema = handler._ws_schema  # type: ignore[attr-defined]
    # HA stores False for a command that takes no arguments.
    return schema(msg) if schema else msg


def _connection(*, is_owner: bool) -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=is_owner, id="u1")
    return connection


@pytest.mark.parametrize(
    ("handler", "msg"),
    [
        (ws_unifi_history_summary, {"type": "ha_soc/unifi_history/summary"}),
        (ws_unifi_history_threats, {"type": "ha_soc/unifi_history/threats"}),
        (ws_unifi_history_client, {"type": "ha_soc/unifi_history/client", "mac": "aa"}),
    ],
)
async def test_history_reads_are_owner_only(
    hass: HomeAssistant, entry: MockConfigEntry, handler, msg: dict
) -> None:
    entry.runtime_data.store.async_update_settings(access_level=ACCESS_LEVEL_OWNER_AND_ADMINS)
    with pytest.raises(Unauthorized):
        handler(hass, _connection(is_owner=False), _msg(handler, {"id": 1, **msg}))


async def test_history_reads_for_the_owner(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    history = entry.runtime_data.unifi_history
    history.add_threats([_threat(1), _threat(2, severity="low")])
    history.add_client_events([{"ts": NOW, "mac": "aa:bb:cc:00:00:01", "kind": "roamed"}])
    connection = _connection(is_owner=True)
    ws_unifi_history_threats(
        hass, connection, _msg(ws_unifi_history_threats, {"id": 1, "type": "ha_soc/unifi_history/threats", "severity": "low"})
    )
    assert [r["id"] for r in connection.send_result.call_args.args[1]["threats"]] == ["t2"]
    ws_unifi_history_client(
        hass, connection, _msg(ws_unifi_history_client, {"id": 2, "type": "ha_soc/unifi_history/client", "mac": "AA:BB:CC:00:00:01"})
    )
    assert connection.send_result.call_args.args[1]["events"][0]["kind"] == "roamed"
    ws_unifi_history_summary(hass, connection, _msg(ws_unifi_history_summary, {"id": 3, "type": "ha_soc/unifi_history/summary"}))
    summary = connection.send_result.call_args.args[1]
    assert summary["enabled"] is False and summary["threats_stored"] == 2


async def test_settings_accept_and_normalize_monitor_options(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    connection = _connection(is_owner=True)
    ws_settings_set(
        hass,
        connection,
        _msg(ws_settings_set, {
            "id": 1,
            "type": "ha_soc/settings/set",
            "unifi_monitor_enabled": True,
            "unifi_monitor_interval": 120,
            "unifi_history_retention_days": 14,
            "unifi_threat_ignore_rules": [{"cidr": "203.0.113.7", "match": "src", "severities": ["low", "low"]}],
        }),
    )
    await hass.async_block_till_done()
    settings = entry.runtime_data.store.settings
    assert settings["unifi_monitor_enabled"] is True and settings["unifi_monitor_interval"] == 120
    assert settings["unifi_threat_ignore_rules"] == [{"cidr": "203.0.113.7/32", "match": "src", "severities": ["low"]}]


@pytest.mark.parametrize(
    "bad",
    [
        {"unifi_monitor_interval": 10},
        {"unifi_history_retention_days": 365},
        {"unifi_threat_ignore_rules": [{"cidr": "nope"}]},
        {"unifi_threat_ignore_rules": [{"cidr": "10.0.0.0/8", "match": "sideways"}]},
        {"unifi_threat_ignore_rules": [{"cidr": "10.0.0.0/8", "severities": ["critical"]}]},
    ],
)
async def test_settings_refuse_bad_monitor_options(hass: HomeAssistant, entry: MockConfigEntry, bad: dict) -> None:
    import voluptuous as vol

    with pytest.raises(vol.Invalid):
        _msg(ws_settings_set, {"id": 1, "type": "ha_soc/settings/set", **bad})
