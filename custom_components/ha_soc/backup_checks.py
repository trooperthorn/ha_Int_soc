"""Rules over core's stored automatic backup settings. Pure: no I/O and no clock.

health.py reads `.storage/backup` and raises the findings; the reasoning is in
docs/operations.md and docs/decisions.md.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import homeassistant.util.dt as dt_util

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
OVERDUE_MARGIN = timedelta(days=2)
# A first backup may still be running, so an attempt counts as failed only after this.
FIRST_BACKUP_GRACE = timedelta(hours=6)
LOCAL_AGENT_IDS = frozenset({"hassio.local", "backup.local"})


def select_fields(raw: dict[str, Any]) -> dict[str, Any]:
    """The fields the checks use. The password is reduced to whether one is set."""
    config = ((raw.get("data") or {}).get("config")) or {}
    create = config.get("create_backup") or {}
    agents = config.get("agents") or {}
    return {
        "password_set": create.get("password") is not None,
        "agent_ids": sorted(agents),
        "unprotected_agents": sorted(
            agent_id
            for agent_id, agent in agents.items()
            if isinstance(agent, dict) and agent.get("protected") is False
        ),
        "schedule": config.get("schedule"),
        "last_attempted": config.get("last_attempted_automatic_backup"),
        "last_completed": config.get("last_completed_automatic_backup"),
        "target_agent_ids": create.get("agent_ids") or [],
        "include_all_addons": bool(create.get("include_all_addons")),
        "include_addons": create.get("include_addons") or [],
    }


def overdue_after(schedule: Any) -> timedelta | None:
    """The age at which the last backup is overdue, or None when nothing is scheduled.

    Raises ValueError for a schedule this version does not know.
    """
    if not isinstance(schedule, dict):
        raise ValueError("no schedule in the backup store")
    recurrence = schedule.get("recurrence")
    if recurrence == "never":
        return None
    if recurrence == "daily":
        return timedelta(days=1) + OVERDUE_MARGIN
    if recurrence != "custom_days":
        raise ValueError("unknown backup recurrence")
    days = sorted({_WEEKDAYS.index(day) for day in schedule.get("days") or []})
    if not days:
        return None
    gaps = [later - earlier for earlier, later in zip(days, [*days[1:], days[0] + 7], strict=True)]
    return timedelta(days=max(gaps)) + OVERDUE_MARGIN


def _timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    parsed = dt_util.parse_datetime(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None:
        raise ValueError("unreadable backup time")
    return parsed


def backup_age(fields: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Whether backups are scheduled and overdue.

    Raises ValueError when the stored values cannot be judged, which includes a
    last backup dated in the future.
    """
    limit = overdue_after(fields["schedule"])
    completed = _timestamp(fields["last_completed"])
    attempted = _timestamp(fields["last_attempted"])
    if completed is not None and completed - now > timedelta(days=1):
        raise ValueError("the last backup is dated in the future")
    if limit is None:
        overdue = False
    elif completed is not None:
        overdue = now - completed > limit
    else:
        overdue = attempted is not None and now - attempted > FIRST_BACKUP_GRACE
    return {
        "scheduled": limit is not None,
        "last_completed": completed.isoformat() if completed is not None else None,
        "limit_days": limit.days if limit is not None else None,
        "overdue": overdue,
    }


def is_local_only(fields: dict[str, Any]) -> bool:
    targets = set(fields["target_agent_ids"])
    return bool(targets) and targets <= LOCAL_AGENT_IDS


def uncovered_apps(fields: dict[str, Any], apps: dict[str, dict[str, Any] | None]) -> list[str]:
    """Names of the running apps that the automatic backup leaves out."""
    if fields["include_all_addons"]:
        return []
    included = set(fields["include_addons"])
    return sorted(
        (
            info.get("name") or slug
            for slug, info in apps.items()
            if isinstance(info, dict) and info.get("state") == "started" and slug not in included
        ),
        key=str.casefold,
    )
