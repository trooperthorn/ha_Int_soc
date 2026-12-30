"""Entity reliability: which states are unavailable or unknown, and why.

Backs the dashboard's Entity reliability card and its drill-down. Read-only:
it looks at the state machine and the entity, device and config-entry
registries and changes nothing.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_RESTORED,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

# Domains whose resting state is unknown: a button never pressed, an event never fired.
NORMAL_UNKNOWN_DOMAINS = frozenset(
    {
        "ai_task",
        "assist_satellite",
        "button",
        "conversation",
        "event",
        "image",
        "input_button",
        "notify",
        "scene",
        "stt",
        "tts",
        "wake_word",
    }
)

# A value in these says when something was last used, or which firmware is known, not that the device answers.
_NOT_A_READING_DOMAINS = NORMAL_UNKNOWN_DOMAINS | {"update"}

CAUSE_ORPHAN = "orphan"
CAUSE_ENTRY_NOT_LOADED = "entry_not_loaded"
CAUSE_DEVICE_REACHABLE = "device_reachable"
CAUSE_SOURCE_OFFLINE = "source_offline"
CAUSE_NO_VALUE = "no_value"
CAUSE_NORMAL_UNKNOWN = "normal_unknown"
CAUSES = (
    CAUSE_ORPHAN,
    CAUSE_ENTRY_NOT_LOADED,
    CAUSE_DEVICE_REACHABLE,
    CAUSE_SOURCE_OFFLINE,
    CAUSE_NO_VALUE,
    CAUSE_NORMAL_UNKNOWN,
)


@callback
def entity_state_counts(hass: HomeAssistant) -> dict[str, int]:
    """The card's numbers; unknown leaves out the domains that rest at unknown."""
    states = hass.states.async_all()
    unknown = [s for s in states if s.state == STATE_UNKNOWN]
    normal_unknown = sum(1 for s in unknown if s.domain in NORMAL_UNKNOWN_DOMAINS)
    return {
        "unavailable": sum(1 for s in states if s.state == STATE_UNAVAILABLE),
        "unknown": len(unknown) - normal_unknown,
        "normal_unknown": normal_unknown,
        "total": len(states),
    }


def _shows_device_answers(state: State) -> bool:
    """Whether this state is a reading taken from the device."""
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return False
    if state.domain in _NOT_A_READING_DOMAINS:
        return False
    return not (
        state.domain == "binary_sensor"
        and state.state == STATE_OFF
        and state.attributes.get(ATTR_DEVICE_CLASS) == BinarySensorDeviceClass.CONNECTIVITY
    )


@callback
def live_devices(hass: HomeAssistant) -> set[tuple[str, str | None]]:
    """The (device, config entry) pairs where an entity has a reading from the device."""
    entity_registry = er.async_get(hass)
    live: set[tuple[str, str | None]] = set()
    for state in hass.states.async_all():
        if not _shows_device_answers(state):
            continue
        registry_entry = entity_registry.async_get(state.entity_id)
        if registry_entry is not None and registry_entry.device_id:
            live.add((registry_entry.device_id, registry_entry.config_entry_id))
    return live


@callback
def list_unreliable_entities(hass: HomeAssistant) -> dict[str, Any]:
    """Every unavailable or unknown state with its integration, device and cause.

    An unavailable entity whose config entry is not loaded gets entry_not_loaded
    even when its state was restored, because the entry is what to fix. An
    unavailable entity on a device where another entity of the same config entry
    has a real reading is device_reachable: the device answers and the
    integration marks this one unavailable by design (a zone control while its
    zone is off). Any other unavailable entity, including one with no config
    entry (YAML, templates), is source_offline.
    """
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    live = live_devices(hass)
    rows: list[dict[str, Any]] = []
    for state in hass.states.async_all():
        if state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            continue
        registry_entry = entity_registry.async_get(state.entity_id)
        config_entry = (
            hass.config_entries.async_get_entry(registry_entry.config_entry_id)
            if registry_entry is not None and registry_entry.config_entry_id
            else None
        )
        device = (
            device_registry.async_get(registry_entry.device_id)
            if registry_entry is not None and registry_entry.device_id
            else None
        )
        if state.state == STATE_UNKNOWN:
            cause = (
                CAUSE_NORMAL_UNKNOWN
                if state.domain in NORMAL_UNKNOWN_DOMAINS
                else CAUSE_NO_VALUE
            )
        elif config_entry is not None and config_entry.state is not ConfigEntryState.LOADED:
            cause = CAUSE_ENTRY_NOT_LOADED
        elif state.attributes.get(ATTR_RESTORED):
            cause = CAUSE_ORPHAN
        elif (
            device is not None
            and (device.id, registry_entry.config_entry_id) in live
        ):
            cause = CAUSE_DEVICE_REACHABLE
        else:
            cause = CAUSE_SOURCE_OFFLINE
        rows.append(
            {
                "entity_id": state.entity_id,
                "name": state.name,
                "state": state.state,
                "platform": registry_entry.platform if registry_entry is not None else None,
                "config_entry_id": config_entry.entry_id if config_entry is not None else None,
                "config_entry_title": config_entry.title if config_entry is not None else None,
                "config_entry_state": config_entry.state.value if config_entry is not None else None,
                "device_id": device.id if device is not None else None,
                "device_name": (device.name_by_user or device.name) if device is not None else None,
                "cause": cause,
            }
        )
    rows.sort(key=lambda row: (CAUSES.index(row["cause"]), row["platform"] or "", row["entity_id"]))
    return {
        "entities": rows,
        "counts": {cause: sum(1 for row in rows if row["cause"] == cause) for cause in CAUSES},
    }
