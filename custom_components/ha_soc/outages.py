"""Outages: since when an entity is unavailable, and one line per likely cause.

``OutageTracker`` remembers when each outage began, across restarts.
``outage_report`` adds those times to the entity reliability list and groups the
entities that have been unavailable for longer than a grace period. The rules
and their reasons are in docs/design.md, "Outages".
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_RESTORED,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
import homeassistant.util.dt as dt_util

from .const import DOMAIN
from .entity_reliability import (
    CAUSE_DEVICE_REACHABLE,
    CAUSE_ENTRY_NOT_LOADED,
    CAUSE_ORPHAN,
    CAUSE_SOURCE_OFFLINE,
    NORMAL_UNKNOWN_DOMAINS,
    list_unreliable_entities,
    live_devices,
)
from .store import HaSocStore

_LOGGER = logging.getLogger(__name__)

OUTAGES_STORAGE_KEY = f"{DOMAIN}.outages"
OUTAGES_STORAGE_VERSION = 1
OUTAGES_SAVE_INTERVAL = timedelta(minutes=5)

OUTAGE_GRACE = timedelta(minutes=5)
# A battery device reports rarely, so one missed report says little.
BATTERY_OUTAGE_GRACE = timedelta(minutes=60)

NETWORK_MIN_DEVICES = 3

KIND_INTEGRATION = "integration"
KIND_NETWORK = "network"
KIND_DEVICE = "device"
KIND_PARTIAL_DEVICE = "partial_device"
KIND_LEFTOVER = "leftover"
KIND_ENTITY = "entity"
KINDS = (
    KIND_INTEGRATION,
    KIND_NETWORK,
    KIND_DEVICE,
    KIND_PARTIAL_DEVICE,
    KIND_LEFTOVER,
    KIND_ENTITY,
)


def _is_reading(state: State) -> bool:
    if state.state == STATE_UNKNOWN:
        return state.domain in NORMAL_UNKNOWN_DOMAINS
    return state.state != STATE_UNAVAILABLE


@callback
def _may_change_an_outage(data: EventStateChangedData) -> bool:
    """Drop the ordinary changes, from one reading to the next, before a listener job runs."""
    old, new = data["old_state"], data["new_state"]
    if new is None:
        return False
    if new.state == STATE_UNAVAILABLE:
        return old is None or old.state != STATE_UNAVAILABLE
    return old is None or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)


class OutageTracker:
    """When each unavailable entity last stopped having a reading."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = HaSocStore(
            hass,
            OUTAGES_STORAGE_VERSION,
            OUTAGES_STORAGE_KEY,
            private=True,
            atomic_writes=True,
        )
        # Registry ID, or the entity ID of an entity without one, to {"since": epoch, "exact": bool}.
        self._outages: dict[str, dict[str, Any]] = {}
        self._saved: dict[str, dict[str, Any]] = {}
        self._unsubs: list[CALLBACK_TYPE] = []

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        outages = stored.get("outages") if isinstance(stored, dict) else None
        if isinstance(outages, dict):
            self._outages = {
                key: {"since": float(row["since"]), "exact": row.get("exact") is True}
                for key, row in outages.items()
                if isinstance(row, dict) and isinstance(row.get("since"), (int, float))
            }
        self._saved = dict(self._outages)

    @callback
    def async_start(self) -> None:
        for state in self.hass.states.async_all():
            self._note(state, None)
        self._unsubs = [
            self.hass.bus.async_listen(
                EVENT_STATE_CHANGED, self._on_state_changed, event_filter=_may_change_an_outage
            ),
            async_track_time_interval(self.hass, self._async_tick, OUTAGES_SAVE_INTERVAL),
        ]

    async def async_stop(self) -> None:
        """Stop listening and write what changed. Safe to call twice."""
        while self._unsubs:
            self._unsubs.pop()()
        await self._async_save_if_changed()

    def _key(self, entity_id: str) -> str:
        entry = er.async_get(self.hass).async_get(entity_id)
        return entry.id if entry is not None else entity_id

    @callback
    def _on_state_changed(self, event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) is not None:
            self._note(new, event.data["old_state"])

    def _note(self, state: State, previous: State | None) -> None:
        if state.state == STATE_UNAVAILABLE:
            self._outages.setdefault(
                self._key(state.entity_id),
                {
                    "since": state.last_changed_timestamp,
                    "exact": previous is not None and _is_reading(previous),
                },
            )
        elif _is_reading(state):
            self._outages.pop(self._key(state.entity_id), None)

    async def _async_tick(self, _now: Any = None) -> None:
        # Core gives every enabled registry entity a state only once it has started.
        if self.hass.state is CoreState.running:
            self._forget_entities_without_a_state()
        await self._async_save_if_changed()

    def _forget_entities_without_a_state(self) -> None:
        registry = er.async_get(self.hass)
        for key in list(self._outages):
            entry = registry.async_get(key)
            if self.hass.states.get(entry.entity_id if entry is not None else key) is None:
                del self._outages[key]

    async def _async_save_if_changed(self) -> None:
        if self._outages == self._saved:
            return
        snapshot = dict(self._outages)
        failures = self._store.save_failures
        await self._store.async_save({"outages": snapshot})
        # Core logs a failed write and swallows it; leaving _saved alone retries at the next tick.
        if self._store.save_failures == failures:
            self._saved = snapshot

    def outage(self, state: State) -> tuple[float, bool]:
        """Epoch seconds the outage began, and whether its beginning was seen."""
        row = self._outages.get(self._key(state.entity_id))
        if row is None:
            return state.last_changed_timestamp, False
        return row["since"], row["exact"]


def _iso(timestamp: float) -> str:
    return dt_util.utc_from_timestamp(timestamp).isoformat()


def _has_battery(entity_registry: er.EntityRegistry, device_id: str) -> bool:
    return any(
        (entry.device_class or entry.original_device_class) == "battery"
        for entry in er.async_entries_for_device(
            entity_registry, device_id, include_disabled_entities=True
        )
    )


def _entry_loaded(hass: HomeAssistant, entry_id: str | None) -> bool:
    entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    return entry is None or entry.state is ConfigEntryState.LOADED


def _provided_devices(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry_id: str
) -> set[str]:
    """Devices the config entry provides an entity for right now."""
    devices = set()
    for entity in er.async_entries_for_config_entry(entity_registry, entry_id):
        state = hass.states.get(entity.entity_id)
        if entity.device_id and state is not None and not state.attributes.get(ATTR_RESTORED):
            devices.add(entity.device_id)
    return devices


def _networks_out(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, rows: list[dict[str, Any]]
) -> dict[str, tuple[set[str], int]]:
    """Config entries with enough devices out at once to blame what they share."""
    out: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if row["cause"] == CAUSE_SOURCE_OFFLINE and row["device_id"] and row["config_entry_id"]:
            out[row["config_entry_id"]].add(row["device_id"])
    networks = {}
    for entry_id, devices in out.items():
        if len(devices) < NETWORK_MIN_DEVICES:
            continue
        total = len(_provided_devices(hass, entity_registry, entry_id))
        if 2 * len(devices) >= total:
            networks[entry_id] = (devices, total)
    return networks


def _line_of(
    hass: HomeAssistant,
    row: dict[str, Any],
    networks: dict[str, tuple[set[str], int]],
    live: set[tuple[str, str | None]],
) -> tuple[str, str]:
    """The kind of outage behind this row, and the ID of what is out."""
    entry_id, device_id = row["config_entry_id"], row["device_id"]
    if row["cause"] == CAUSE_ENTRY_NOT_LOADED:
        return KIND_INTEGRATION, entry_id
    if row["cause"] == CAUSE_ORPHAN:
        return KIND_LEFTOVER, entry_id or row["platform"] or row["entity_id"]
    if device_id is None:
        return KIND_ENTITY, row["entity_id"]
    if row["cause"] == CAUSE_DEVICE_REACHABLE:
        return KIND_PARTIAL_DEVICE, device_id
    owner_id = dr.async_get(hass).async_get(device_id).config_entry_id
    if not _entry_loaded(hass, owner_id):
        return KIND_INTEGRATION, owner_id
    for candidate in (owner_id, entry_id):
        if candidate in networks and device_id in networks[candidate][0]:
            return KIND_NETWORK, candidate
    # The integration the device belongs to still reads it, so only this entity is out.
    if (device_id, owner_id) in live:
        return KIND_ENTITY, row["entity_id"]
    return KIND_DEVICE, device_id


@callback
def outage_report(hass: HomeAssistant, tracker: OutageTracker) -> dict[str, Any]:
    """The entity reliability list with outage times, plus one line per likely cause.

    Each unavailable row is either settling, which means it is inside its grace
    period, or carries in ``outage`` the key of the line it belongs to.
    """
    entity_registry = er.async_get(hass)
    report = list_unreliable_entities(hass)
    now = dt_util.utcnow().timestamp()
    began: dict[str, tuple[float, bool]] = {}
    lasting: list[dict[str, Any]] = []
    for row in report["entities"]:
        row.update(since=None, since_exact=None, settling=False, outage=None)
        if row["state"] != STATE_UNAVAILABLE:
            continue
        since, exact = tracker.outage(hass.states.get(row["entity_id"]))
        began[row["entity_id"]] = (since, exact)
        grace = (
            BATTERY_OUTAGE_GRACE
            if row["device_id"] and _has_battery(entity_registry, row["device_id"])
            else OUTAGE_GRACE
        )
        row.update(
            since=_iso(since), since_exact=exact, settling=now - since < grace.total_seconds()
        )
        if not row["settling"]:
            lasting.append(row)

    networks = _networks_out(hass, entity_registry, lasting)
    live = live_devices(hass)
    members: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in lasting:
        members[_line_of(hass, row, networks, live)].append(row)

    lines = []
    for (kind, target), rows in members.items():
        key = f"{kind}:{target}"
        for row in rows:
            row["outage"] = key
        first, exact = min(began[row["entity_id"]] for row in rows)
        entry_id = target if kind in (KIND_INTEGRATION, KIND_NETWORK) else rows[0]["config_entry_id"]
        entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
        platform = entry.domain if entry is not None else rows[0]["platform"]
        if kind in (KIND_DEVICE, KIND_PARTIAL_DEVICE):
            title = rows[0]["device_name"] or rows[0]["name"]
        elif kind == KIND_ENTITY:
            title = rows[0]["name"]
        else:
            title = entry.title if entry is not None else platform
        devices_out, devices_total = networks[target] if kind == KIND_NETWORK else ((), None)
        lines.append(
            {
                "key": key,
                "kind": kind,
                "title": title,
                "platform": platform,
                "config_entry_id": entry_id,
                "config_entry_state": entry.state.value if entry is not None else None,
                "since": _iso(first),
                "since_exact": exact,
                "latest": _iso(max(began[row["entity_id"]][0] for row in rows)),
                "entity_count": len(rows),
                "devices_out": len(devices_out) or None,
                "devices_total": devices_total,
            }
        )
    lines.sort(key=lambda line: (KINDS.index(line["kind"]), -line["entity_count"], line["title"]))
    return {
        **report,
        "outages": lines,
        "settling": sum(1 for row in report["entities"] if row["settling"]),
    }


@callback
def devices_without_entities(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Devices of loaded integrations that nothing in Home Assistant reads or controls.

    Services, hubs, parents and disabled devices are left out: having no entity
    is normal for them.
    """
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    has_dependents = {device.via_device_id for device in device_registry.devices} | {
        child.parent_device_id for child in device_registry.child_devices
    }
    physical = [
        device
        for device in device_registry.devices
        if device.entry_type is not dr.DeviceEntryType.SERVICE
    ]
    rows = []
    for device in (*physical, *device_registry.child_devices):
        if device.disabled_by is not None or device.id in has_dependents:
            continue
        entry = hass.config_entries.async_get_entry(device.config_entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            continue
        if er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        ):
            continue
        rows.append(
            {
                "device_id": device.id,
                "name": device.name_by_user or device.name or device.id,
                "config_entry_title": entry.title,
                "platform": entry.domain,
            }
        )
    rows.sort(key=lambda row: (row["platform"], row["name"]))
    return rows
