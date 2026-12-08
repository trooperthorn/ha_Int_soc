"""The background UniFi monitor: client presence and threat events.

Off by default (CONF_UNIFI_MONITOR_ENABLED). When the owner turns it on, every
interval it does two read-only passes and records what changed in the history
file (unifi_history.py):

* Clients. It reads the documented /clients, /devices and /wifi/broadcasts
  collections (not the panel's full overview fan-out) and compares each
  client's uplink with the last cycle: a new client is "connected", a
  wireless client on a different access point has "roamed", a wired client on
  a different switch has "moved", and a client missing for
  DISCONNECT_AFTER_MISSED consecutive complete reads is "disconnected". A read
  that is truncated or partial judges no one gone, for the same reason the
  configuration ledger refuses to compare a partial fetch: absence from an
  incomplete list is not evidence.
* Threats. It reads the events after the stored cursor through
  unifi_threats.UniFiThreatReader, marks the ones the owner's ignore rules
  match, and stores them.

Bus events: ``ha_soc_unifi_threat`` for every new threat that is not ignored,
and ``ha_soc_unifi_client_<kind>`` only for clients the owner marked watched in
the network inventory, so automations are not flooded with every phone's
roams. MACs and addresses are in the payload only when the owner allowed them
for network events (CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES). High-severity
threats are also audited.

The timer ticks every TICK_SECONDS and a cycle runs when the configured
interval has passed, so enabling, disabling or changing the interval in
Settings takes effect without a reload.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from datetime import timedelta
from typing import Any

import homeassistant.util.dt as dt_util
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from . import unifi
from .const import (
    CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES,
    CONF_UNIFI_HISTORY_RETENTION_DAYS,
    CONF_UNIFI_MONITOR_ENABLED,
    CONF_UNIFI_MONITOR_INTERVAL,
    CONF_UNIFI_THREAT_IGNORE_RULES,
    DEFAULT_UNIFI_HISTORY_RETENTION_DAYS,
    DEFAULT_UNIFI_MONITOR_ENABLED,
    DEFAULT_UNIFI_MONITOR_INTERVAL,
    EVENT_UNIFI_CLIENT_PREFIX,
    EVENT_UNIFI_THREAT,
    SIGNAL_UPDATE,
    UNIFI_MONITOR_INTERVAL_MAX,
    UNIFI_MONITOR_INTERVAL_MIN,
)
from .unifi import UniFiError
from .unifi_history import (
    DAY_MS,
    EVENT_CONNECTED,
    EVENT_DISCONNECTED,
    EVENT_MOVED,
    EVENT_ROAMED,
    UniFiHistory,
)
from .unifi_threats import UniFiThreatReader

_LOGGER = logging.getLogger(__name__)

TICK_SECONDS = 30
# One cycle must finish inside this budget; the next tick starts a fresh one.
CYCLE_BUDGET_SECONDS = 45
# A client absent from this many consecutive complete reads is disconnected.
# The toolkit judged one missed poll enough; one dropped association would then
# read as a disconnect and a reconnect a minute apart.
DISCONNECT_AFTER_MISSED = 2
# First read after the monitor is enabled looks back this far for threats.
FIRST_THREAT_WINDOW_MS = DAY_MS
PRUNE_EVERY_SECONDS = 3600

SIGNAL_TOPIC = "unifi_history"
AUDIT_CATEGORY_THREAT = "unifi_threat"

MATCH_SIDES = ("src", "dst", "either")


def interval_seconds(settings: dict[str, Any]) -> int:
    try:
        value = int(settings.get(CONF_UNIFI_MONITOR_INTERVAL, DEFAULT_UNIFI_MONITOR_INTERVAL))
    except (TypeError, ValueError):
        value = DEFAULT_UNIFI_MONITOR_INTERVAL
    return max(UNIFI_MONITOR_INTERVAL_MIN, min(UNIFI_MONITOR_INTERVAL_MAX, value))


# --- ignore rules -------------------------------------------------------------


def compile_ignore_rules(raw: Any) -> list[tuple[Any, str, frozenset[str]]]:
    """The stored rules as (network, side, severities). Invalid entries are
    dropped here as well as refused on save, so a hand-edited store cannot
    break a cycle."""
    rules = []
    for rule in raw if isinstance(raw, list) else []:
        if not isinstance(rule, dict):
            continue
        try:
            network = ipaddress.ip_network(str(rule.get("cidr")), strict=False)
        except ValueError:
            continue
        side = rule.get("match") if rule.get("match") in MATCH_SIDES else "either"
        severities = frozenset(str(s) for s in rule.get("severities") or [])
        rules.append((network, side, severities))
    return rules


def _in(network: Any, address: Any) -> bool:
    if not address:
        return False
    try:
        return ipaddress.ip_address(address) in network
    except ValueError:
        return False


def is_ignored(row: dict[str, Any], rules: list[tuple[Any, str, frozenset[str]]]) -> bool:
    src = (row.get("src") or {}).get("ip")
    dst = (row.get("dst") or {}).get("ip")
    for network, side, severities in rules:
        if severities and row.get("severity") not in severities:
            continue
        if side in ("src", "either") and _in(network, src):
            return True
        if side in ("dst", "either") and _in(network, dst):
            return True
    return False


# --- client diff --------------------------------------------------------------


def observe_clients(
    clients_raw: list[dict[str, Any]],
    devices_raw: list[dict[str, Any]],
    broadcast_map: dict[str, str],
    now_s: int,
) -> dict[str, dict[str, Any]]:
    """MAC -> what this read says about the client."""
    device_names: dict[str, str] = {}
    for device in devices_raw:
        device_id = unifi._first(device, "id", "_id", "deviceId")
        if device_id:
            device_names[str(device_id)] = str(
                unifi._first(device, "name", "model", default="") or device_id
            )
    observed: dict[str, dict[str, Any]] = {}
    for raw in clients_raw:
        row = unifi._normalize_client(raw, {}, broadcast_map, now_s)
        mac = row.get("mac")
        if not mac:
            continue
        uplink = row.get("ap_id") or row.get("ap_mac")
        observed[mac] = {
            "name": row.get("name"),
            "ip": row.get("ipv4"),
            "ssid": row.get("ssid"),
            "wired": bool(row.get("wired")),
            "uplink": uplink,
            "uplink_name": device_names.get(str(uplink)) if uplink else None,
        }
    return observed


def diff_clients(
    previous: dict[str, dict[str, Any]],
    observed: dict[str, dict[str, Any]],
    *,
    complete: bool,
    now_ms: int,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """The next presence state and the events between the two reads.

    The first read (an empty previous state) is a baseline: it records every
    client and reports nothing, so enabling the monitor does not announce
    the whole network as newly connected."""
    baseline = not previous
    state: dict[str, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    for mac, obs in observed.items():
        prev = previous.get(mac)
        record = {
            **obs,
            "connected": True,
            "since": now_ms,
            "last_seen": now_ms,
            "missed": 0,
        }
        if prev and prev.get("connected"):
            record["since"] = prev.get("since") or now_ms
            before = prev.get("uplink")
            if obs["uplink"] and before and obs["uplink"] != before:
                events.append(
                    _event(
                        now_ms, mac, EVENT_MOVED if obs["wired"] else EVENT_ROAMED, obs,
                        from_id=before, from_name=prev.get("uplink_name"),
                    )
                )
        elif not baseline:
            event = _event(now_ms, mac, EVENT_CONNECTED, obs)
            if prev and prev.get("last_seen"):
                event["away_s"] = max(0, (now_ms - prev["last_seen"]) // 1000)
            events.append(event)
        state[mac] = record
    for mac, prev in previous.items():
        if mac in observed:
            continue
        if not prev.get("connected") or not complete:
            state[mac] = prev
            continue
        missed = int(prev.get("missed") or 0) + 1
        if missed < DISCONNECT_AFTER_MISSED:
            state[mac] = {**prev, "missed": missed}
            continue
        state[mac] = {**prev, "connected": False, "missed": missed}
        event = _event(now_ms, mac, EVENT_DISCONNECTED, prev)
        if prev.get("since"):
            event["duration_s"] = max(0, ((prev.get("last_seen") or now_ms) - prev["since"]) // 1000)
        events.append(event)
    return state, events


def _event(
    now_ms: int,
    mac: str,
    kind: str,
    client: dict[str, Any],
    *,
    from_id: str | None = None,
    from_name: str | None = None,
) -> dict[str, Any]:
    event = {
        "ts": now_ms,
        "mac": mac,
        "kind": kind,
        "name": client.get("name"),
        "ip": client.get("ip"),
        "ssid": client.get("ssid"),
        "wired": bool(client.get("wired")),
        "to_id": client.get("uplink"),
        "to_name": client.get("uplink_name"),
    }
    if kind in (EVENT_ROAMED, EVENT_MOVED):
        event["from_id"] = from_id
        event["from_name"] = from_name
    return event


# --- the service ----------------------------------------------------------------


class UniFiMonitor:
    """Runs the two passes on a timer while the owner has the monitor on."""

    def __init__(
        self,
        hass: HomeAssistant,
        store,
        secrets,
        history: UniFiHistory,
        *,
        inventory=None,
        audit=None,
        reader: UniFiThreatReader | None = None,
    ) -> None:
        self.hass = hass
        self.store = store
        self.secrets = secrets
        self.history = history
        self.inventory = inventory
        self.audit = audit
        self.reader = reader or UniFiThreatReader()
        self._unsub = None
        self._task: asyncio.Task | None = None
        self._last_cycle = 0.0
        self._last_prune = 0.0
        self._stopped = False

    @property
    def enabled(self) -> bool:
        return bool(self.store.settings.get(CONF_UNIFI_MONITOR_ENABLED, DEFAULT_UNIFI_MONITOR_ENABLED))

    @callback
    def async_start(self) -> None:
        if self._unsub is None and not self._stopped:
            self._unsub = async_track_time_interval(
                self.hass, self._async_tick, timedelta(seconds=TICK_SECONDS)
            )

    async def async_stop(self) -> None:
        self._stopped = True
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - stopping
                pass
        await self.history.async_flush()

    @callback
    def _async_tick(self, _now=None) -> None:
        if self._stopped or not self.enabled:
            return
        if self._task is not None and not self._task.done():
            return
        if time.monotonic() - self._last_cycle < interval_seconds(self.store.settings):
            return
        self._last_cycle = time.monotonic()
        self._task = self.hass.async_create_background_task(
            self.async_run_cycle(), "HA SOC UniFi monitor cycle"
        )

    async def async_run_cycle(self) -> dict[str, Any]:
        """One cycle: clients, then threats. Never raises; returns the status it records."""
        now_ms = int(dt_util.utcnow().timestamp() * 1000)
        status: dict[str, Any] = {
            "at": now_ms,
            "clients_ok": False,
            "clients_error": None,
            "clients_complete": False,
            "client_events": 0,
            "threats_source": None,
            "threats_degraded": False,
            "threats_truncated": False,
            "threats_error": None,
            "threats_new": 0,
        }
        try:
            async with asyncio.timeout(CYCLE_BUDGET_SECONDS):
                await self._clients_pass(now_ms, status)
                await self._threats_pass(now_ms, status)
        except asyncio.TimeoutError:
            status["clients_error"] = status["clients_error"] or (
                None if status["clients_ok"] else "The cycle ran out of time."
            )
            status["threats_error"] = status["threats_error"] or "The cycle ran out of time."
        except Exception as err:  # noqa: BLE001 - the timer must keep running
            _LOGGER.exception("HA SOC UniFi monitor cycle failed")
            status["threats_error"] = status["threats_error"] or f"Unexpected error: {err}"
        if time.monotonic() - self._last_prune >= PRUNE_EVERY_SECONDS:
            self._last_prune = time.monotonic()
            self.history.prune(now_ms, self._retention_days())
        self.history.record_poll(status)
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{SIGNAL_TOPIC}")
        return status

    def _retention_days(self) -> int:
        try:
            return int(
                self.store.settings.get(
                    CONF_UNIFI_HISTORY_RETENTION_DAYS, DEFAULT_UNIFI_HISTORY_RETENTION_DAYS
                )
            )
        except (TypeError, ValueError):
            return DEFAULT_UNIFI_HISTORY_RETENTION_DAYS

    async def _clients_pass(self, now_ms: int, status: dict[str, Any]) -> None:
        try:
            conn = await unifi._network_conn(self.store, self.secrets)
            if conn is None:
                status["clients_error"] = "UniFi Network is not configured"
                return
            site = await unifi._resolve_site(self.hass, conn)
            clients_raw = await unifi._get_paginated(self.hass, conn, f"/sites/{site.id}/clients")
            devices_raw = await unifi._get_paginated(self.hass, conn, f"/sites/{site.id}/devices")
        except UniFiError as err:
            status["clients_error"] = str(err)
            return
        try:
            broadcasts = await unifi._get_paginated(self.hass, conn, f"/sites/{site.id}/wifi/broadcasts")
        except UniFiError:
            broadcasts = []
        complete = not getattr(clients_raw, "truncated", False) and not getattr(
            clients_raw, "partial_error", None
        )
        observed = observe_clients(
            list(clients_raw), list(devices_raw), unifi._broadcast_map(list(broadcasts)), now_ms // 1000
        )
        state, events = diff_clients(self.history.clients, observed, complete=complete, now_ms=now_ms)
        self.history.replace_clients(state)
        self.history.add_client_events(events)
        status.update(clients_ok=True, clients_complete=complete, client_events=len(events))
        self._fire_client_events(events)

    async def _threats_pass(self, now_ms: int, status: dict[str, Any]) -> None:
        cursor = self.history.cursor
        since = cursor + 1 if cursor is not None else now_ms - FIRST_THREAT_WINDOW_MS
        fetch = await self.reader.async_fetch(self.hass, self.store, self.secrets, since, now_ms)
        status.update(
            threats_source=fetch.source,
            threats_degraded=fetch.degraded,
            threats_truncated=fetch.truncated,
            threats_error=fetch.error,
        )
        rules = compile_ignore_rules(self.store.settings.get(CONF_UNIFI_THREAT_IGNORE_RULES))
        for row in fetch.rows:
            row["ignored"] = is_ignored(row, rules)
        added = self.history.add_threats(fetch.rows)
        status["threats_new"] = len(added)
        self._fire_threat_events(added)

    def _with_addresses(self) -> bool:
        return bool(self.store.settings.get(CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES))

    def _fire_threat_events(self, rows: list[dict[str, Any]]) -> None:
        with_addresses = self._with_addresses()
        for row in rows:
            if row.get("ignored"):
                continue
            src = row.get("src") or {}
            dst = row.get("dst") or {}
            payload: dict[str, Any] = {
                "id": row["id"],
                "severity": row.get("severity"),
                "action": row.get("action"),
                "signature": row.get("signature"),
                "signature_id": row.get("signature_id"),
                "category": row.get("category"),
                "src_ip": src.get("ip"),
                "dst_ip": dst.get("ip"),
                "src_country": src.get("country"),
                "dst_country": dst.get("country"),
                "source": row.get("source"),
            }
            if with_addresses:
                payload["src_mac"] = src.get("mac")
                payload["dst_mac"] = dst.get("mac")
            self.hass.bus.async_fire(EVENT_UNIFI_THREAT, payload)
            if row.get("severity") == "high" and self.audit is not None:
                self.audit.async_log(
                    AUDIT_CATEGORY_THREAT,
                    detail={
                        "id": row["id"],
                        "action": row.get("action"),
                        "signature_id": row.get("signature_id"),
                        "category": row.get("category"),
                        "src_ip": src.get("ip"),
                        "dst_ip": dst.get("ip"),
                        "source": row.get("source"),
                    },
                )

    def _watched(self) -> dict[str, dict[str, Any]]:
        if self.inventory is None:
            return {}
        devices = (getattr(self.inventory, "state", None) or {}).get("devices") or {}
        return {
            mac: device
            for device in devices.values()
            if device.get("watched")
            for mac in device.get("macs") or []
        }

    def _fire_client_events(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        watched = self._watched()
        if not watched:
            return
        with_addresses = self._with_addresses()
        for event in events:
            device = watched.get(event["mac"])
            if device is None:
                continue
            payload: dict[str, Any] = {
                "device_id": device.get("id"),
                "label": device.get("label"),
                "name": event.get("name"),
                "ssid": event.get("ssid"),
                "wired": event.get("wired"),
                "to": event.get("to_name"),
            }
            if "from_name" in event:
                payload["from"] = event.get("from_name")
            for key in ("away_s", "duration_s"):
                if key in event:
                    payload[key] = event[key]
            if with_addresses:
                payload["mac"] = event["mac"]
                payload["ip"] = event.get("ip")
            self.hass.bus.async_fire(f"{EVENT_UNIFI_CLIENT_PREFIX}{event['kind']}", payload)
