"""Entity references kept in other integrations' own configuration.

Entity ReMap's structured readers cover automations, scripts, scenes,
dashboards and the modeled helper fields. Two places they never looked, and
where the 2026-10 bulk rename and disable left references dead:

* Config-entry ``data`` and ``options`` of any integration (keymaster's lock
  and door sensor, ventilation_assistant's source sensors). Read through
  ``hass.config_entries``. A value is surfaced only when it parses as an
  entity_id and no key on its path is credential-shaped, so a password,
  token, PIN or code is never returned, logged or persisted, whatever it
  contains.
* Integration storage that keeps entity_ids outside any config entry
  (Alarmo's sensor list). Each source is an explicit reader for one verified
  file layout; no other ``.storage`` file is opened, and inside a source only
  the listed fields are read (Alarmo's users and their codes never are).

Everything here is read-only. Rewrites are entity_remap.py's business and
are opt-in per location; storage sources are never rewritten. Scope, the
matching rule and its limits are in docs/design.md (Entity ReMap).
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
import json
import re
from typing import Any

from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers.storage import STORAGE_DIR

# Core caps an entity_id at 255 characters (MAX_LENGTH_STATE_ENTITY_ID); a
# longer string is not an entity_id whatever its shape.
_MAX_ENTITY_ID_LENGTH = 255

# Deeper nesting than this in a config entry is not configuration a person
# typed; stop rather than recurse without bound.
_MAX_DEPTH = 32

# A key whose last word ends in one of these, or that contains one of the
# substrings, is credential-shaped: nothing under it is read. Matching the
# last word keeps keymaster's alarm_level_or_user_code_entity_id readable
# while api_key, access_token, user_code and pin are skipped. audit.py's
# _is_secret_key is broader on purpose (it would mask that keymaster key);
# docs/decisions.md records why detection uses this narrower rule.
_CREDENTIAL_KEY_SUFFIXES: tuple[str, ...] = (
    "auth",
    "authorization",
    "bearer",
    "cert",
    "certificate",
    "code",
    "cookie",
    "credential",
    "credentials",
    "key",
    "otp",
    "passcode",
    "passphrase",
    "passwd",
    "password",
    "pin",
    "psk",
    "pwd",
    "secret",
    "session",
    "token",
)
_CREDENTIAL_KEY_SUBSTRINGS: tuple[str, ...] = ("password", "secret", "token", "apikey", "api_key")
_KEY_WORD_SPLIT = re.compile(r"[^a-z0-9]+")


def is_credential_key(key: str) -> bool:
    """Whether a mapping key is credential-shaped, so its value is never read."""
    lowered = key.lower()
    if any(part in lowered for part in _CREDENTIAL_KEY_SUBSTRINGS):
        return True
    words = [word for word in _KEY_WORD_SPLIT.split(lowered) if word]
    return bool(words) and words[-1].endswith(_CREDENTIAL_KEY_SUFFIXES)


def is_entity_id(value: Any) -> bool:
    """A string that parses as ``domain.object_id`` under core's own rule."""
    return (
        isinstance(value, str)
        and len(value) <= _MAX_ENTITY_ID_LENGTH
        and valid_entity_id(value)
    )


def format_location(path: tuple[str | int, ...] | list[str | int]) -> str:
    """``("options", "sensors", 2)`` reads as ``options.sensors[2]``."""
    out = ""
    for part in path:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


@dataclass(frozen=True, slots=True)
class EntryReference:
    """One entity_id found in a config entry's data or options.

    ``path`` starts with ``"data"`` or ``"options"``. ``in_key`` marks a hit
    in dictionary-key position, which is reported but never rewritten.
    """

    entity_id: str
    path: tuple[str | int, ...]
    in_key: bool = False

    @property
    def location(self) -> str:
        label = format_location(self.path)
        return f"{label} (dictionary key)" if self.in_key else label

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": list(self.path),
            "label": self.location,
            "rewritable": not self.in_key,
        }


def _iter_entity_ids(
    value: Any, path: tuple[str | int, ...], depth: int
) -> Iterator[EntryReference]:
    if depth > _MAX_DEPTH:
        return
    if isinstance(value, str):
        if is_entity_id(value):
            yield EntryReference(value, path)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str) or is_credential_key(key):
                continue
            if is_entity_id(key):
                yield EntryReference(key, (*path, key), in_key=True)
            yield from _iter_entity_ids(item, (*path, key), depth + 1)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _iter_entity_ids(item, (*path, index), depth + 1)


def entry_entity_references(
    entry: Any, *, skip_keys: frozenset[str] | set[str] = frozenset()
) -> list[EntryReference]:
    """Every entity_id-shaped value in ``entry.data`` and ``entry.options``.

    ``skip_keys`` drops top-level keys another reader already models (the
    helper fields entity_remap.py rewrites in bulk), so one reference is not
    reported twice.
    """
    refs: list[EntryReference] = []
    for section in ("data", "options"):
        mapping = getattr(entry, section, None) or {}
        if not isinstance(mapping, Mapping):
            continue
        for key, value in mapping.items():
            if not isinstance(key, str) or key in skip_keys or is_credential_key(key):
                continue
            if is_entity_id(key):
                refs.append(EntryReference(key, (section, key), in_key=True))
            refs.extend(_iter_entity_ids(value, (section, key), 1))
    return refs


# Integration storage ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StorageReference:
    """One entity_id an integration keeps in its own storage file.

    ``active`` is False when the referencing item is switched off inside the
    integration (an Alarmo sensor or automation with ``enabled: false``), so a
    dead reference there is lower stakes. ``group`` is the integration's own
    grouping for the item, an Alarmo area name for a sensor.
    """

    entity_id: str
    location: str
    active: bool = True
    group: str | None = None


@dataclass(slots=True)
class StorageScan:
    """What one storage source yielded on this pass."""

    domain: str
    name: str
    storage_key: str
    edit_hint: str
    readable: bool
    security_relevant: bool = False
    error: str | None = None
    storage_version: Any = None
    version_verified: bool = False
    references: list[StorageReference] = field(default_factory=list)

    def not_read_summary(self) -> dict[str, Any]:
        return {"domain": self.domain, "name": self.name, "error": self.error}


@dataclass(frozen=True, slots=True)
class StorageSource:
    """An explicit reader for one integration's storage file layout."""

    domain: str
    name: str
    storage_key: str
    verified_versions: frozenset[int]
    edit_hint: str
    extract: Callable[[Mapping[str, Any]], list[StorageReference]]
    # An alarm panel: a dead reference in an enabled item is a security
    # control that looks configured but cannot act.
    security_relevant: bool = False


def _mappings(value: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, Mapping):
                yield item


def _entity_ids(value: Any) -> Iterator[str]:
    """An Alarmo field holding one entity_id or a list of them."""
    if is_entity_id(value):
        yield value
    elif isinstance(value, list):
        for item in value:
            if is_entity_id(item):
                yield item


def _alarmo_references(data: Mapping[str, Any]) -> list[StorageReference]:
    """Sensors, sensor groups and automation triggers and actions.

    Layout verified against nielsfaber/alarmo store.py at storage version 6.3
    (``_data_to_save``): ``sensors``, ``sensor_groups``, ``automations`` and
    ``areas`` are lists of dicts. ``users`` (which holds the arm and disarm
    codes) and ``config`` are never read.
    """
    area_names: dict[Any, str] = {}
    for area in _mappings(data.get("areas")):
        if isinstance(area.get("name"), str):
            area_names[area.get("area_id")] = area["name"]

    refs: list[StorageReference] = []
    for sensor in _mappings(data.get("sensors")):
        entity_id = sensor.get("entity_id")
        if not is_entity_id(entity_id):
            continue
        area = sensor.get("area")
        group = area_names.get(area) or (area if isinstance(area, str) else None)
        refs.append(
            StorageReference(
                entity_id,
                f"sensors (area {group})" if group else "sensors",
                active=sensor.get("enabled", True) is not False,
                group=group,
            )
        )

    for sensor_group in _mappings(data.get("sensor_groups")):
        label = sensor_group.get("name") or sensor_group.get("group_id") or "unnamed"
        for entity_id in _entity_ids(sensor_group.get("entities")):
            refs.append(StorageReference(entity_id, f"sensor group {label}"))

    for automation in _mappings(data.get("automations")):
        label = automation.get("name") or automation.get("automation_id") or "unnamed"
        active = automation.get("enabled", True) is not False
        for trigger in _mappings(automation.get("triggers")):
            for entity_id in _entity_ids(trigger.get("entity_id")):
                refs.append(
                    StorageReference(entity_id, f"automation {label} trigger", active=active)
                )
        for action in _mappings(automation.get("actions")):
            for entity_id in _entity_ids(action.get("entity_id")):
                refs.append(
                    StorageReference(entity_id, f"automation {label} action", active=active)
                )
    return refs


STORAGE_SOURCES: tuple[StorageSource, ...] = (
    StorageSource(
        domain="alarmo",
        name="Alarmo",
        storage_key="alarmo.storage",
        verified_versions=frozenset({6}),
        edit_hint="Edit it in Alarmo's own panel; HA SOC only reads Alarmo's storage.",
        extract=_alarmo_references,
        security_relevant=True,
    ),
)


def _read_storage_file_sync(path: str) -> tuple[Any, str | None]:
    """Parse one storage file; sync, executor-only.

    The error names the failure class only, never file content.
    """
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file), None
    except FileNotFoundError:
        return None, "storage file not found"
    except (OSError, ValueError) as err:
        return None, f"storage file unreadable ({type(err).__name__})"


async def async_read_storage_references(hass: HomeAssistant) -> list[StorageScan]:
    """Read every known storage source whose integration has a config entry.

    A source whose integration is not configured is skipped entirely, even
    when a leftover file exists. A configured one whose file cannot be read
    comes back ``readable=False`` with the reason, so a caller can say the
    result does not cover it instead of reporting an all-clear.
    """
    scans: list[StorageScan] = []
    for source in STORAGE_SOURCES:
        if not hass.config_entries.async_entries(source.domain):
            continue
        path = hass.config.path(STORAGE_DIR, source.storage_key)
        raw, error = await hass.async_add_executor_job(_read_storage_file_sync, path)
        scan = StorageScan(
            domain=source.domain,
            name=source.name,
            storage_key=source.storage_key,
            edit_hint=source.edit_hint,
            readable=False,
            security_relevant=source.security_relevant,
        )
        if error is None:
            if not isinstance(raw, Mapping) or raw.get("key") != source.storage_key:
                error = "storage file has an unexpected key"
            elif not isinstance(raw.get("data"), Mapping):
                error = "storage file has no data section"
        if error is not None:
            scan.error = error
            scans.append(scan)
            continue
        scan.readable = True
        scan.storage_version = raw.get("version")
        scan.version_verified = scan.storage_version in source.verified_versions
        scan.references = source.extract(raw["data"])
        scans.append(scan)
    return scans
