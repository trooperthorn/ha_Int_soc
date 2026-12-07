"""Tests for unifi_history: dedup and cursor, bounds by age and count, the
queries, and that the file is its own, written on a long delay."""
from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.ha_soc import unifi_history
from custom_components.ha_soc.const import STORAGE_KEY
from custom_components.ha_soc.unifi_history import (
    DAY_MS,
    UNIFI_HISTORY_SAVE_DELAY,
    UNIFI_HISTORY_STORAGE_KEY,
    UniFiHistory,
)

NOW = 1_765_000_000_000


def _threat(n: int, ts: int | None = None, **over: Any) -> dict[str, Any]:
    row = {
        "id": f"t{n}",
        "ts": NOW + n if ts is None else ts,
        "severity": "high",
        "action": "block",
        "src": {"ip": "198.51.100.7", "mac": None},
        "dst": {"ip": "192.168.1.5", "mac": "aa:bb:cc:00:00:01"},
    }
    row.update(over)
    return row


async def _history(hass: HomeAssistant) -> UniFiHistory:
    history = UniFiHistory(hass)
    await history.async_load()
    return history


async def test_add_threats_dedups_and_moves_cursor_forward_only(hass: HomeAssistant) -> None:
    history = await _history(hass)
    assert history.cursor is None
    added = history.add_threats([_threat(2), _threat(1), _threat(2)])
    assert [r["id"] for r in added] == ["t1", "t2"]
    assert history.cursor == NOW + 2
    assert history.add_threats([_threat(1)]) == []
    # An older row (an SSH fallback read) is stored in order but does not pull the cursor back.
    history.add_threats([_threat(9, ts=NOW - 50)])
    assert [r["id"] for r in history.state["threats"]] == ["t9", "t1", "t2"]
    assert history.cursor == NOW + 2


async def test_threats_are_capped_by_count(hass: HomeAssistant) -> None:
    history = await _history(hass)
    with patch.object(unifi_history, "MAX_THREATS", 5):
        history.add_threats([_threat(i) for i in range(8)])
    assert [r["id"] for r in history.state["threats"]] == ["t3", "t4", "t5", "t6", "t7"]
    # A dropped id may arrive again and is stored again; a kept one is still deduped.
    assert history.add_threats([_threat(7)]) == []


async def test_prune_by_age_and_keeps_connected_clients(hass: HomeAssistant) -> None:
    history = await _history(hass)
    history.add_threats([_threat(1, ts=NOW - 40 * DAY_MS), _threat(2)])
    history.add_client_events(
        [{"ts": NOW - 40 * DAY_MS, "mac": "aa", "kind": "roamed"}, {"ts": NOW, "mac": "aa", "kind": "roamed"}]
    )
    history.replace_clients(
        {
            "old": {"connected": False, "last_seen": NOW - 40 * DAY_MS},
            "here": {"connected": True, "last_seen": NOW - 40 * DAY_MS},
            "recent": {"connected": False, "last_seen": NOW - DAY_MS},
        }
    )
    history.prune(NOW, 30)
    assert [r["id"] for r in history.state["threats"]] == ["t2"]
    assert len(history.state["client_events"]) == 1
    assert set(history.clients) == {"here", "recent"}
    # The pruned id can be stored again.
    assert history.add_threats([_threat(1, ts=NOW + 10)])


async def test_retention_is_clamped(hass: HomeAssistant) -> None:
    history = await _history(hass)
    history.add_threats([_threat(1, ts=NOW - 5 * DAY_MS)])
    history.prune(NOW, 1)  # below the 7-day floor
    assert len(history.state["threats"]) == 1


async def test_query_threats_filters_newest_first(hass: HomeAssistant) -> None:
    history = await _history(hass)
    history.add_threats(
        [
            _threat(1, severity="low", action="alert"),
            _threat(2),
            _threat(3, ignored=True),
            _threat(4, src={"ip": "203.0.113.1"}),
        ]
    )
    assert [r["id"] for r in history.query_threats()] == ["t4", "t3", "t2", "t1"]
    assert [r["id"] for r in history.query_threats(severity="low")] == ["t1"]
    assert [r["id"] for r in history.query_threats(action="alert")] == ["t1"]
    assert [r["id"] for r in history.query_threats(address="203.0.113.1")] == ["t4"]
    assert [r["id"] for r in history.query_threats(address="aa:bb:cc:00:00:01")] == ["t4", "t3", "t2", "t1"]
    assert [r["id"] for r in history.query_threats(include_ignored=False, limit=2)] == ["t4", "t2"]
    assert [r["id"] for r in history.query_threats(since_ms=NOW + 3)] == ["t4", "t3"]
    assert len(history.query_threats(limit=10_000)) == 4


async def test_summary_and_timeline(hass: HomeAssistant) -> None:
    history = await _history(hass)
    history.add_threats([_threat(1), _threat(2, severity="low"), _threat(3, ignored=True)])
    history.add_client_events(
        [
            {"ts": NOW, "mac": "aa", "kind": "connected"},
            {"ts": NOW + 1, "mac": "aa", "kind": "roamed"},
            {"ts": NOW + 2, "mac": "bb", "kind": "roamed"},
        ]
    )
    history.replace_clients({"aa": {"connected": True}, "bb": {"connected": False}})
    summary = history.summary(NOW + 10)
    assert summary["threats_24h"] == 2
    assert summary["threats_by_severity_24h"] == {"high": 1, "low": 1}
    assert summary["top_sources_24h"] == [{"ip": "198.51.100.7", "count": 2}]
    assert summary["client_events_24h"] == {"connected": 1, "disconnected": 0, "roamed": 2, "moved": 0}
    assert summary["clients_tracked"] == 2 and summary["clients_connected"] == 1
    assert [e["kind"] for e in history.client_timeline("AA")] == ["roamed", "connected"]
    assert history.threats_count_since(NOW) == 2


async def test_file_is_its_own_and_written_on_a_long_delay(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer
) -> None:
    history = await _history(hass)
    history.add_threats([_threat(1)])
    freezer.tick(timedelta(seconds=UNIFI_HISTORY_SAVE_DELAY - 5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert UNIFI_HISTORY_STORAGE_KEY not in hass_storage
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [r["id"] for r in hass_storage[UNIFI_HISTORY_STORAGE_KEY]["data"]["threats"]] == ["t1"]
    # Nothing reaches the main store.
    assert STORAGE_KEY not in hass_storage


async def test_survives_restart_and_flush_writes_once(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    history = await _history(hass)
    history.add_threats([_threat(1), _threat(2)])
    history.record_poll({"at": NOW, "source": "v2"})
    await history.async_flush()
    restarted = await _history(hass)
    assert restarted.cursor == NOW + 2
    assert restarted.add_threats([_threat(2)]) == []
    assert restarted.state["meta"]["last_poll"]["source"] == "v2"
    written = hass_storage[UNIFI_HISTORY_STORAGE_KEY]
    await restarted.async_flush()
    assert hass_storage[UNIFI_HISTORY_STORAGE_KEY] is written


async def test_load_tolerates_a_damaged_file(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    hass_storage[UNIFI_HISTORY_STORAGE_KEY] = {
        "version": 1,
        "key": UNIFI_HISTORY_STORAGE_KEY,
        "data": {"threats": ["junk", {"no": "id"}, _threat(1)], "clients": ["x"], "cursor": "soon"},
    }
    history = await _history(hass)
    assert [r["id"] for r in history.state["threats"]] == ["t1"]
    assert history.clients == {}
    assert history.cursor is None
