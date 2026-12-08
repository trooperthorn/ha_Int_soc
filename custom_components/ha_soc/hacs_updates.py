"""Force-refresh and update everything HACS has downloaded.

HACS re-checks each repository on its own schedule and only then lets the
update entity show a newer version, so keeping twenty custom integrations
current is a manual round of "Update information" clicks. This module does
that round in one call through HACS's own objects, the way HACS's
``hacs/repository/refresh`` WebSocket command does it, and then installs
through Home Assistant's ``update.install`` service so every download is the
same code path a click on the update entity runs.

HACS internals are not a stable API: every read is defensive and a HACS that
is absent, disabled, or shaped differently is reported as such rather than
guessed at. The design, the owner-only tier, and the owner filter are in
docs/design.md.

Refreshing every downloaded repository one at a time multiplied HACS's own
five to seven GitHub calls per repository by however many repositories are
downloaded, which is where the multi-minute wall time came from. HACS
decorates ``update_repository`` with a concurrency limit of 10 itself, so a
bounded-concurrent refresh here (Semaphore(CONCURRENCY), gather with
exceptions handled per repository) stays inside what HACS already allows
while cutting wall time by roughly the concurrency factor. Per-repository
failure isolation is unchanged: one bad repository still cannot stop the
rest.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
import homeassistant.util.dt as dt_util

from .const import SIGNAL_UPDATE
from .marketplace_compat import (
    get_manager,
    installed_repositories,
    manager_label,
    update_entity_id,
)

if TYPE_CHECKING:
    from .audit import AuditLog

_LOGGER = logging.getLogger(__name__)

AUDIT_CATEGORY_REFRESH = "hacs_refresh_all"
AUDIT_CATEGORY_UPDATE = "hacs_update_all"
AUDIT_CATEGORY_SET_OWNERS = "hacs_set_owners"
AUDIT_CATEGORY_ENABLE_ENTITIES = "hacs_enable_update_entities"

# Why an install cannot run for a row. Core drops an entity that is disabled,
# not loaded, or unavailable from a service call with only a logged warning,
# so an install through such an entity returns without error and does nothing.
# The row says so instead of the run reporting it as installed.
BLOCKED_NO_ENTITY = "no update entity"
BLOCKED_DISABLED = "update entity disabled"
BLOCKED_NOT_LOADED = "update entity not loaded"
BLOCKED_UNAVAILABLE = "update entity unavailable"
NOT_INSTALLED_ERROR = "the install finished but the installed version did not change"

# A refresh is one or more GitHub calls per repository; HACS itself allows up
# to 10 concurrent update_repository() calls (its own @concurrent decorator),
# so 6 stays under that ceiling while leaving headroom for HACS's own
# background refresh, which can run at the same time.
MAX_REPOSITORIES = 200
CONCURRENCY = 6
UPDATE_TIMEOUT_SECONDS = 600
MAX_OWNERS = 50
# A refresh flagged "in progress" longer than this is presumed to have died
# with the process rather than actually still running, so the panel does not
# stay latched busy forever.
STALE_REFRESH_AFTER = timedelta(minutes=30)


class HacsUnavailable(Exception):
    """HACS is not loaded, is disabled, or is not shaped as expected."""


class HacsBusy(Exception):
    """A refresh or an update run is already in progress."""


def _hacs(hass: HomeAssistant) -> Any:
    """The Marketplace manager (core 2026.11+) or the legacy HACS object."""
    label = manager_label(hass)
    hacs = get_manager(hass)
    if hacs is None:
        raise HacsUnavailable(f"{label} is not installed or not loaded")
    try:
        if hacs.system.disabled:
            reason = getattr(hacs.system, "disabled_reason", None)
            raise HacsUnavailable(f"{label} is disabled ({reason})" if reason else f"{label} is disabled")
    except AttributeError as err:
        raise HacsUnavailable(f"{label} runtime data is not shaped as expected") from err
    return hacs


def _downloaded(hacs: Any) -> list[Any]:
    try:
        repos = installed_repositories(hacs)
    except AttributeError as err:
        raise HacsUnavailable("HACS repositories are not readable") from err
    repos.sort(key=lambda r: str(getattr(getattr(r, "data", None), "full_name", "")).lower())
    return repos[:MAX_REPOSITORIES]


def _entity_id(hass: HomeAssistant, repo: Any) -> str | None:
    """The update entity for a repository: platform marketplace (or hacs on older cores), unique id = the repository id."""
    return update_entity_id(hass, repo)


def _release_date(data: Any) -> str | None:
    """ISO 8601 release/update timestamp, defensively: last_updated falls back
    to last_fetched (a datetime), falls back to None. HACS stored last_updated
    as an epoch-like number (possibly 0 or missing); the Marketplace stores
    GitHub's ``pushed_at`` there, an ISO 8601 string. Neither Python API is a
    stable one, so every read here is a getattr with a default.
    """
    last_updated = getattr(data, "last_updated", None)
    if isinstance(last_updated, (int, float)) and last_updated > 0:
        try:
            return datetime.fromtimestamp(last_updated, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    if isinstance(last_updated, str) and last_updated:
        parsed = dt_util.parse_datetime(last_updated)
        if parsed is not None:
            return parsed.isoformat()
    last_fetched = getattr(data, "last_fetched", None)
    if isinstance(last_fetched, datetime):
        try:
            return last_fetched.isoformat()
        except ValueError:
            return None
    return None


def _owner(full_name: str) -> str:
    """The GitHub owner from "owner/repo", lowercased. Always present in
    data.full_name, unlike data.authors (manifest codeowners), which is often
    empty and is why the panel filters on this instead. GitHub owners are
    case-insensitive and the saved filter is lowercased, so the owner is too:
    a chip for "AlexxIT" compared against a saved "alexxit" used to hide
    every row.
    """
    return full_name.split("/", 1)[0].lower() if "/" in full_name else ""


def _blocked_reason(hass: HomeAssistant, entity_id: str | None) -> tuple[bool, bool, str | None]:
    """(disabled, available, reason) for the update entity of a row.

    The Marketplace that replaced HACS in core 2026.11 adopted the HACS update
    entities with their registry flags, so an install that had them disabled
    keeps them disabled. A disabled entity has no state, and a service call
    that names it is a no-op with a warning in the log (helpers/target.py).
    """
    if not entity_id:
        return False, False, BLOCKED_NO_ENTITY
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None and entry.disabled_by is not None:
        return True, False, BLOCKED_DISABLED
    state = hass.states.get(entity_id)
    if state is None:
        return False, False, BLOCKED_NOT_LOADED
    if state.state == STATE_UNAVAILABLE:
        return False, False, BLOCKED_UNAVAILABLE
    return False, True, None


def _row(hass: HomeAssistant, repo: Any) -> dict[str, Any]:
    data = repo.data
    entity_id = _entity_id(hass, repo)
    state = hass.states.get(entity_id) if entity_id else None
    disabled, available, blocked = _blocked_reason(hass, entity_id)
    authors = getattr(data, "authors", None)
    full_name = str(data.full_name)
    return {
        "id": str(data.id),
        "full_name": full_name,
        "owner": _owner(full_name),
        "category": str(data.category),
        "installed_version": getattr(repo, "display_installed_version", None),
        "available_version": getattr(repo, "display_available_version", None),
        "pending_update": bool(getattr(repo, "pending_update", False)),
        "entity_id": entity_id,
        "entity_state": state.state if state else None,
        "entity_disabled": disabled,
        "entity_available": available,
        "blocked_reason": blocked,
        "in_progress": bool(state.attributes.get("in_progress")) if state else False,
        "authors": list(authors) if authors else [],
        "last_updated": _release_date(data),
    }


def _select(
    repos: list[Any],
    owners: list[str] | None,
    repository_ids: list[str] | None,
) -> list[Any]:
    """Narrow the downloaded repositories to act on.

    Explicit repository_ids win outright (a single-row action from the
    table). Otherwise owners narrows by case-insensitive GitHub owner; an
    empty or missing owners list means all repositories.
    """
    if repository_ids:
        wanted_ids = set(repository_ids)
        return [r for r in repos if str(r.data.id) in wanted_ids]
    if owners:
        wanted_owners = {o.lower() for o in owners}
        return [r for r in repos if _owner(str(r.data.full_name)).lower() in wanted_owners]
    return list(repos)


def _progress(last: dict[str, Any]) -> dict[str, Any]:
    """Progress fields from the store, with a stale in-progress flag aged out."""
    in_progress = bool(last.get("refresh_in_progress"))
    started_at = last.get("refresh_started_at")
    if in_progress and started_at:
        try:
            started = dt_util.parse_datetime(started_at)
        except (TypeError, ValueError):
            started = None
        if started is None or dt_util.utcnow() - started > STALE_REFRESH_AFTER:
            in_progress = False
    update_in_progress = bool(last.get("update_in_progress"))
    update_started_at = last.get("update_started_at")
    if update_in_progress and update_started_at:
        try:
            update_started = dt_util.parse_datetime(update_started_at)
        except (TypeError, ValueError):
            update_started = None
        if update_started is None or dt_util.utcnow() - update_started > STALE_REFRESH_AFTER:
            update_in_progress = False
    return {
        "refresh_in_progress": in_progress,
        "refresh_total": int(last.get("refresh_total") or 0),
        "refresh_done": int(last.get("refresh_done") or 0),
        "refresh_failed": int(last.get("refresh_failed") or 0),
        "refresh_started_at": started_at if in_progress else None,
        "update_in_progress": update_in_progress,
        "update_total": int(last.get("update_total") or 0),
        "update_done": int(last.get("update_done") or 0),
        "update_current": last.get("update_current") if update_in_progress else None,
    }


def _owners_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        owner = row["owner"]
        bucket = counts.setdefault(owner, {"count": 0, "pending": 0})
        bucket["count"] += 1
        if row["pending_update"]:
            bucket["pending"] += 1
    summary = [
        {"owner": owner, "count": data["count"], "pending": data["pending"]}
        for owner, data in counts.items()
    ]
    summary.sort(key=lambda s: (-s["count"], s["owner"].lower()))
    return summary


async def async_hacs_status(hass: HomeAssistant, store: Any) -> dict[str, Any]:
    """What HACS has downloaded, which of it has an update waiting, and the
    persisted owner filter and refresh progress.
    """
    last = (store.data.get("hacs_updates") or {}) if hasattr(store, "data") else {}
    owner_filter = list(last.get("owners") or [])
    progress = _progress(last)
    label = manager_label(hass)
    try:
        hacs = _hacs(hass)
        repos = _downloaded(hacs)
    except HacsUnavailable as err:
        return {
            "available": False,
            "reason": str(err),
            "label": label,
            "repositories": [],
            "pending": 0,
            "disabled_entities": 0,
            "last_refresh": last.get("last_refresh"),
            "last_update": last.get("last_update"),
            "owner_filter": owner_filter,
            "owners": [],
            **progress,
        }
    rows = [_row(hass, repo) for repo in repos]
    return {
        "available": True,
        "reason": None,
        "label": label,
        "repositories": rows,
        "pending": sum(1 for r in rows if r["pending_update"]),
        "disabled_entities": sum(1 for r in rows if r["entity_disabled"]),
        "last_refresh": last.get("last_refresh"),
        "last_update": last.get("last_update"),
        "owner_filter": owner_filter,
        "owners": _owners_summary(rows),
        **progress,
    }


async def async_hacs_refresh_all(
    hass: HomeAssistant,
    store: Any,
    audit: "AuditLog",
    *,
    user_id: str | None,
    owners: list[str] | None = None,
    repository_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Re-fetch the selected downloaded repositories' metadata now, bounded
    to CONCURRENCY at a time, as HACS's own refresh does.
    """
    hacs = _hacs(hass)
    all_repos = _downloaded(hacs)
    repos = _select(all_repos, owners, repository_ids)

    last = dict(store.data.get("hacs_updates") or {})
    if _progress(last)["refresh_in_progress"]:
        raise HacsBusy("A HACS refresh is already in progress")

    if not repos:
        audit.async_log(
            AUDIT_CATEGORY_REFRESH,
            user_id=user_id,
            detail={"owners": owners or [], "selected": 0, "refreshed": 0, "failed": []},
            flush=True,
        )
        return {"refreshed": [], "failed": [], "pending_after": [], "at": None, "selected": 0, "owners": owners or []}

    total = len(repos)
    started_at = dt_util.utcnow().isoformat()
    _remember(
        store,
        refresh_in_progress=True,
        refresh_total=total,
        refresh_done=0,
        refresh_failed=0,
        refresh_started_at=started_at,
    )

    refreshed: list[str] = []
    failed: list[dict[str, str]] = []
    semaphore = asyncio.Semaphore(CONCURRENCY)
    done = 0
    fail_count = 0
    lock = asyncio.Lock()

    async def _one(repo: Any) -> None:
        nonlocal done, fail_count
        name = str(repo.data.full_name)
        async with semaphore:
            try:
                await repo.update_repository(ignore_issues=True, force=True)
                async with lock:
                    refreshed.append(name)
                    done += 1
            except Exception as err:  # noqa: BLE001 - one repository must not stop the rest
                _LOGGER.warning("HACS refresh of %s failed: %s", name, err)
                async with lock:
                    failed.append({"full_name": name, "error": str(err)})
                    done += 1
                    fail_count += 1
        _remember(store, refresh_done=done, refresh_failed=fail_count)
        async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_hacs")

    try:
        await asyncio.gather(*(_one(repo) for repo in repos))
        try:
            await hacs.data.async_write()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("HACS data write after refresh failed: %s", err)
        for coordinator in list(getattr(hacs, "coordinators", {}).values()):
            try:
                coordinator.async_update_listeners()
            except Exception:  # noqa: BLE001
                continue
    finally:
        _remember(store, refresh_in_progress=False)
        async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_hacs")

    now = dt_util.utcnow().isoformat()
    _remember(store, last_refresh=now)
    pending = [r["full_name"] for r in (_row(hass, repo) for repo in repos) if r["pending_update"]]
    audit.async_log(
        AUDIT_CATEGORY_REFRESH,
        user_id=user_id,
        detail={
            "owners": owners or [],
            "repository_ids": repository_ids or [],
            "selected": total,
            "refreshed": len(refreshed),
            "failed": failed,
            "pending_after": pending,
        },
        flush=True,
    )
    return {
        "refreshed": refreshed,
        "failed": failed,
        "pending_after": pending,
        "at": now,
        "selected": total,
        "owners": owners or [],
    }


async def async_hacs_update_all(
    hass: HomeAssistant,
    store: Any,
    audit: "AuditLog",
    *,
    user_id: str | None,
    owners: list[str] | None = None,
    repository_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Install every pending update within the selection through update.install.

    Each install runs as the requesting user (``Context(user_id=...)``), so the
    Marketplace checks that user's acceptance of its warning and core's
    logbook names who installed it. A row whose update entity is disabled,
    not loaded, or unavailable is skipped with that reason: core would drop
    the entity from the call with only a log warning. After each call the
    installed version is read back; a version that did not move is a failure,
    whatever the service call returned.
    """
    hacs = _hacs(hass)
    all_repos = _downloaded(hacs)
    repos = _select(all_repos, owners, repository_ids)
    narrowed = bool(owners) or bool(repository_ids)

    last = dict(store.data.get("hacs_updates") or {})
    if _progress(last)["update_in_progress"]:
        raise HacsBusy("An update run is already in progress")

    installed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    plan: list[tuple[Any, dict[str, Any]]] = []
    for repo in repos:
        row = _row(hass, repo)
        if not row["pending_update"]:
            if narrowed:
                skipped.append({"full_name": row["full_name"], "reason": "no update pending"})
            continue
        if row["blocked_reason"]:
            skipped.append({"full_name": row["full_name"], "reason": row["blocked_reason"]})
            continue
        plan.append((repo, row))

    context = Context(user_id=user_id)
    _remember(
        store,
        update_in_progress=bool(plan),
        update_started_at=dt_util.utcnow().isoformat(),
        update_total=len(plan),
        update_done=0,
        update_current=None,
    )
    async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_hacs")
    try:
        for done, (repo, row) in enumerate(plan, start=1):
            _remember(store, update_current=row["full_name"])
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_hacs")
            before = row["installed_version"]
            try:
                async with asyncio.timeout(UPDATE_TIMEOUT_SECONDS):
                    await hass.services.async_call(
                        "update",
                        "install",
                        {"entity_id": row["entity_id"]},
                        blocking=True,
                        context=context,
                    )
            except Exception as err:  # noqa: BLE001 - reported per repository
                _LOGGER.warning("Update of %s failed: %s", row["full_name"], err)
                failed.append({"full_name": row["full_name"], "error": str(err)})
            else:
                after = getattr(repo, "display_installed_version", None)
                if after == before:
                    _LOGGER.warning("Update of %s did not change version %s", row["full_name"], before)
                    failed.append({"full_name": row["full_name"], "error": NOT_INSTALLED_ERROR})
                else:
                    installed.append(
                        {
                            "full_name": row["full_name"],
                            "category": row["category"],
                            "from": before,
                            "to": after,
                            "entity_id": row["entity_id"],
                        }
                    )
            _remember(store, update_done=done)
    finally:
        _remember(store, update_in_progress=False, update_current=None)
        async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_hacs")

    now = dt_util.utcnow().isoformat()
    _remember(store, last_update=now)
    audit.async_log(
        AUDIT_CATEGORY_UPDATE,
        user_id=user_id,
        detail={
            "owners": owners or [],
            "repository_ids": repository_ids or [],
            "installed": installed,
            "skipped": skipped,
            "failed": failed,
        },
        flush=True,
    )
    return {
        "installed": installed,
        "skipped": skipped,
        "failed": failed,
        "at": now,
        # Integrations take effect after a Core restart; dashboard cards and
        # themes load on the next browser refresh. The panel says which.
        "restart_needed": any(i["category"] == "integration" for i in installed),
    }


async def async_enable_update_entities(
    hass: HomeAssistant,
    audit: "AuditLog",
    *,
    user_id: str | None,
    repository_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Re-enable disabled update entities of installed repositories.

    Clearing ``disabled_by`` is the same registry write as the Enable toggle in
    Settings > Entities. Core reloads the owning config entry about 30 seconds
    later (config_entries.RELOAD_AFTER_UPDATE_DELAY), and only then do the
    entities have a state, so the panel tells the user to wait.
    """
    hacs = _hacs(hass)
    repos = _select(_downloaded(hacs), None, repository_ids)
    registry = er.async_get(hass)
    enabled: list[str] = []
    for repo in repos:
        entity_id = _entity_id(hass, repo)
        entry = registry.async_get(entity_id) if entity_id else None
        if entry is None or entry.disabled_by is None:
            continue
        registry.async_update_entity(entity_id, disabled_by=None)
        enabled.append(entity_id)
    audit.async_log(
        AUDIT_CATEGORY_ENABLE_ENTITIES,
        user_id=user_id,
        detail={"enabled": enabled, "repository_ids": repository_ids or []},
        flush=True,
    )
    return {"enabled": enabled, "count": len(enabled), "reload_after_seconds": 30}


async def async_hacs_set_owners(
    store: Any,
    owners: list[str],
    audit: "AuditLog | None" = None,
    *,
    user_id: str | None = None,
) -> list[str]:
    """Persist the owner filter: stripped, lowercased, deduplicated, capped."""
    seen: list[str] = []
    for raw in owners:
        cleaned = raw.strip().lower()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
        if len(seen) >= MAX_OWNERS:
            break
    _remember(store, owners=seen)
    if audit is not None:
        audit.async_log(AUDIT_CATEGORY_SET_OWNERS, user_id=user_id, detail={"owners": seen})
    return seen


def _remember(store: Any, **fields: Any) -> None:
    current = dict(store.data.get("hacs_updates") or {})
    current.update(fields)
    store.data["hacs_updates"] = current
    store.async_schedule_save()
