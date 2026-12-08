"""The UniFi history: threat events and client presence, in their own file.

The background monitor (unifi_monitor.py) writes here; the panel reads it
through owner-only WebSocket commands. It lives in its own Store file, written
at most every UNIFI_HISTORY_SAVE_DELAY seconds and once more on stop, for the
same reason the syslog ring and the network inventory do: a minute-by-minute
feed must never rewrite the main store (docs/decisions.md, "Supervisor calls
and flash writes").

Every collection is bounded twice, by age (the owner's retention setting) and
by count, so neither a long uptime nor a noisy network can grow the file
without limit.
"""
from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .store import HaSocStore

_LOGGER = logging.getLogger(__name__)

UNIFI_HISTORY_STORAGE_KEY = f"{DOMAIN}.unifi_history"
UNIFI_HISTORY_STORAGE_VERSION = 1
UNIFI_HISTORY_SAVE_DELAY = 300  # seconds, debounced

MAX_THREATS = 10_000
MAX_CLIENT_EVENTS = 20_000
# Clients the presence tracker remembers between cycles. A client that has been
# disconnected longer than the retention window is forgotten first.
MAX_CLIENTS = 5_000
DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 90
# Rows one query returns at most.
MAX_QUERY_ROWS = 500

DAY_MS = 86_400_000

EVENT_CONNECTED = "connected"
EVENT_DISCONNECTED = "disconnected"
EVENT_ROAMED = "roamed"
EVENT_MOVED = "moved"  # a wired client seen on a different switch or port
CLIENT_EVENT_KINDS = (EVENT_CONNECTED, EVENT_DISCONNECTED, EVENT_ROAMED, EVENT_MOVED)


def empty_state() -> dict[str, Any]:
    return {
        "threats": [],
        "client_events": [],
        "clients": {},
        # Newest threat time read so far, in ms. The next read starts after it.
        "cursor": None,
        "meta": {"last_poll": None},
    }


def _ts(row: Any) -> int:
    value = row.get("ts") if isinstance(row, dict) else None
    return value if isinstance(value, int) else 0


class UniFiHistory:
    """Owns the history Store file."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = HaSocStore(
            hass,
            UNIFI_HISTORY_STORAGE_VERSION,
            UNIFI_HISTORY_STORAGE_KEY,
            private=True,
            atomic_writes=True,
        )
        self.state: dict[str, Any] = empty_state()
        self._threat_ids: set[str] = set()
        self._dirty = False

    # --- persistence -------------------------------------------------------

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        state = empty_state()
        if isinstance(stored, dict):
            threats = [r for r in stored.get("threats") or [] if isinstance(r, dict) and r.get("id")]
            state["threats"] = sorted(threats, key=_ts)[-MAX_THREATS:]
            events = [e for e in stored.get("client_events") or [] if isinstance(e, dict)]
            state["client_events"] = sorted(events, key=_ts)[-MAX_CLIENT_EVENTS:]
            if isinstance(stored.get("clients"), dict):
                state["clients"] = {
                    str(k): v for k, v in stored["clients"].items() if isinstance(v, dict)
                }
            if isinstance(stored.get("cursor"), int):
                state["cursor"] = stored["cursor"]
            if isinstance(stored.get("meta"), dict):
                state["meta"].update(stored["meta"])
        self.state = state
        self._threat_ids = {str(r["id"]) for r in state["threats"]}

    def _payload(self) -> dict[str, Any]:
        self._dirty = False
        return self.state

    def _schedule_save(self) -> None:
        self._dirty = True
        self._store.async_delay_save(self._payload, UNIFI_HISTORY_SAVE_DELAY)

    async def async_flush(self) -> None:
        """Write now if anything changed. Called when the entry stops; never raises."""
        if not self._dirty:
            return
        try:
            await self._store.async_save(self._payload())
        except Exception:  # noqa: BLE001 - teardown must finish
            self._dirty = True
            _LOGGER.exception("HA SOC could not write the UniFi history file")

    # --- writes ------------------------------------------------------------

    @property
    def cursor(self) -> int | None:
        return self.state["cursor"]

    @property
    def clients(self) -> dict[str, dict[str, Any]]:
        return self.state["clients"]

    def add_threats(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Store the rows not seen before and return them, oldest first.

        The cursor only moves forward, to the newest time stored, so a read
        that returned nothing (or an SSH read between its five-minute slots)
        leaves the next read's window where it was."""
        added: list[dict[str, Any]] = []
        for row in sorted(rows, key=_ts):
            row_id = str(row.get("id") or "")
            if not row_id or row_id in self._threat_ids:
                continue
            self._threat_ids.add(row_id)
            added.append(row)
        if not added:
            return []
        threats = self.state["threats"]
        in_order = not threats or _ts(added[0]) >= _ts(threats[-1])
        threats.extend(added)
        if not in_order:
            threats.sort(key=_ts)
        self._cap_threats()
        newest = _ts(added[-1])
        if self.state["cursor"] is None or newest > self.state["cursor"]:
            self.state["cursor"] = newest
        self._schedule_save()
        return added

    def add_client_events(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        log = self.state["client_events"]
        log.extend(events)
        if len(log) > MAX_CLIENT_EVENTS:
            del log[: len(log) - MAX_CLIENT_EVENTS]
        self._schedule_save()

    def replace_clients(self, clients: dict[str, dict[str, Any]]) -> None:
        if len(clients) > MAX_CLIENTS:
            # Keep the most recently seen.
            keep = sorted(clients.items(), key=lambda kv: kv[1].get("last_seen") or 0, reverse=True)
            clients = dict(keep[:MAX_CLIENTS])
        self.state["clients"] = clients
        self._schedule_save()

    def record_poll(self, status: dict[str, Any]) -> None:
        """What the last cycle saw; shown in the panel so a failing source is visible."""
        self.state["meta"]["last_poll"] = status
        self._schedule_save()

    def prune(self, now_ms: int, retention_days: int) -> None:
        days = max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, int(retention_days)))
        cutoff = now_ms - days * DAY_MS
        before = (len(self.state["threats"]), len(self.state["client_events"]), len(self.state["clients"]))
        self.state["threats"] = [r for r in self.state["threats"] if _ts(r) >= cutoff]
        self._threat_ids = {str(r["id"]) for r in self.state["threats"]}
        self.state["client_events"] = [e for e in self.state["client_events"] if _ts(e) >= cutoff]
        self.state["clients"] = {
            mac: c
            for mac, c in self.state["clients"].items()
            if c.get("connected") or (c.get("last_seen") or 0) >= cutoff
        }
        after = (len(self.state["threats"]), len(self.state["client_events"]), len(self.state["clients"]))
        if after != before:
            self._schedule_save()

    def _cap_threats(self) -> None:
        threats = self.state["threats"]
        if len(threats) > MAX_THREATS:
            for row in threats[: len(threats) - MAX_THREATS]:
                self._threat_ids.discard(str(row.get("id")))
            del threats[: len(threats) - MAX_THREATS]

    # --- reads -------------------------------------------------------------

    def query_threats(
        self,
        *,
        since_ms: int | None = None,
        severity: str | None = None,
        action: str | None = None,
        address: str | None = None,
        include_ignored: bool = True,
        limit: int = MAX_QUERY_ROWS,
    ) -> list[dict[str, Any]]:
        """Newest first, filtered, at most ``limit`` (and never more than MAX_QUERY_ROWS)."""
        limit = max(1, min(MAX_QUERY_ROWS, int(limit)))
        out: list[dict[str, Any]] = []
        for row in reversed(self.state["threats"]):
            if since_ms is not None and _ts(row) < since_ms:
                break
            if severity and row.get("severity") != severity:
                continue
            if action and row.get("action") != action:
                continue
            if not include_ignored and row.get("ignored"):
                continue
            if address and address not in (
                (row.get("src") or {}).get("ip"),
                (row.get("dst") or {}).get("ip"),
                (row.get("src") or {}).get("mac"),
                (row.get("dst") or {}).get("mac"),
            ):
                continue
            out.append(row)
            if len(out) >= limit:
                break
        return out

    def client_timeline(self, mac: str, *, limit: int = MAX_QUERY_ROWS) -> list[dict[str, Any]]:
        mac = mac.lower()
        limit = max(1, min(MAX_QUERY_ROWS, int(limit)))
        out = [e for e in reversed(self.state["client_events"]) if e.get("mac") == mac]
        return out[:limit]

    def summary(self, now_ms: int) -> dict[str, Any]:
        day_ago = now_ms - DAY_MS
        recent = [r for r in self.state["threats"] if _ts(r) >= day_ago and not r.get("ignored")]
        by_severity = Counter(r.get("severity") or "unknown" for r in recent)
        by_action = Counter(r.get("action") or "unknown" for r in recent)
        sources = Counter(
            (r.get("src") or {}).get("ip") for r in recent if (r.get("src") or {}).get("ip")
        )
        events_24h = Counter(
            e.get("kind") for e in self.state["client_events"] if _ts(e) >= day_ago
        )
        connected = sum(1 for c in self.state["clients"].values() if c.get("connected"))
        return {
            "threats_24h": len(recent),
            "threats_by_severity_24h": dict(by_severity),
            "threats_by_action_24h": dict(by_action),
            "top_sources_24h": [{"ip": ip, "count": n} for ip, n in sources.most_common(5)],
            "client_events_24h": {kind: events_24h.get(kind, 0) for kind in CLIENT_EVENT_KINDS},
            "clients_tracked": len(self.state["clients"]),
            "clients_connected": connected,
            "threats_stored": len(self.state["threats"]),
            "client_events_stored": len(self.state["client_events"]),
            "oldest_threat_ts": _ts(self.state["threats"][0]) if self.state["threats"] else None,
            "last_poll": self.state["meta"].get("last_poll"),
        }

    def threats_count_since(self, since_ms: int) -> int:
        count = 0
        for row in reversed(self.state["threats"]):
            if _ts(row) < since_ms:
                break
            if not row.get("ignored"):
                count += 1
        return count
