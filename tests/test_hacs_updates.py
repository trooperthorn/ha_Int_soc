"""Tests for hacs_updates.py and the ha_soc/hacs/* commands.

HACS is never installed in this harness, so it is faked at the boundary the
module reads: ``hass.data["hacs"]`` with the attributes HACS's own refresh
command uses (``repositories.list_downloaded``, ``update_repository``,
``data.async_write``, ``coordinators``), an update entity in the registry
with platform ``hacs`` and the repository id as unique id, and a fake
``update.install`` service. What is pinned down: refresh is forced per
repository and one failure does not stop the rest, install goes only to
pending repositories through the entity, both actions are audited, a missing
or disabled HACS is reported rather than guessed, and the two writes are
owner-only.

The Marketplace of core 2026.11+ is faked the same way at its own boundary
(a ``marketplace`` config entry whose runtime_data is the manager, update
entities on platform ``marketplace``). Its migration from HACS kept disabled
update entities disabled, which is the case the skip, verify and enable
tests cover.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import homeassistant.util.dt as dt_util
import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_soc import hacs_updates as hu
from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.websocket_api import (
    ws_hacs_enable_update_entities,
    ws_hacs_refresh_all,
    ws_hacs_set_owners,
    ws_hacs_status,
    ws_hacs_update_all,
)


@pytest.fixture(autouse=True)
def isolated_config_dir(hass: HomeAssistant, tmp_path) -> str:
    hass.config.config_dir = str(tmp_path)
    return str(tmp_path)


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


def _repo(
    repo_id: int,
    full_name: str,
    installed: str,
    available: str,
    *,
    category: str = "integration",
    fail: bool = False,
    authors: list[str] | None = None,
    last_updated: Any = None,
    last_fetched: Any = None,
) -> Any:
    repo = SimpleNamespace(
        data=SimpleNamespace(
            id=repo_id,
            full_name=full_name,
            category=category,
            installed=True,
            authors=authors,
            last_updated=last_updated,
            last_fetched=last_fetched,
        ),
        display_installed_version=installed,
        display_available_version=available,
        update_repository=AsyncMock(side_effect=RuntimeError("github down") if fail else None),
    )
    # HACS derives pending_update from the two versions; the fake does the same.
    repo.pending_update = installed != available
    return repo


@pytest.fixture
def hacs(hass: HomeAssistant):
    """Three downloaded repositories: one pending, one current, one whose refresh fails."""
    repos = [
        _repo(101, "trooperthorn/ha_int_elkm1", "2026.09.05.1", "2026.09.06.1"),
        _repo(102, "trooperthorn/ha_int_davis", "2026.09.04.1", "2026.09.04.1"),
        _repo(103, "someone/broken", "1.0.0", "1.1.0", fail=True),
    ]
    coordinator = MagicMock()
    fake = SimpleNamespace(
        system=SimpleNamespace(disabled=False, disabled_reason=None),
        repositories=SimpleNamespace(list_downloaded=repos),
        data=SimpleNamespace(async_write=AsyncMock()),
        coordinators={"integration": coordinator},
    )
    hass.data["hacs"] = fake
    registry = er.async_get(hass)
    for repo in repos:
        entity_id = registry.async_get_or_create("update", "hacs", str(repo.data.id)).entity_id
        hass.states.async_set(
            entity_id,
            "on" if repo.pending_update else "off",
            {"installed_version": repo.display_installed_version, "latest_version": repo.display_available_version},
        )
    return fake


def _complete_install(hass: HomeAssistant, entity_ids: list[str]) -> None:
    """Do what a real install does to the manager: the installed version
    becomes the available one. hacs_updates reads it back to verify."""
    registry = er.async_get(hass)
    manager = hass.data.get("hacs")
    for config_entry in hass.config_entries.async_entries("marketplace"):
        manager = getattr(config_entry, "runtime_data", None) or manager
    repositories = getattr(manager, "repositories", None)
    repos = getattr(repositories, "list_installed", None) or getattr(repositories, "list_downloaded", [])
    for entity_id in entity_ids:
        entity = registry.async_get(entity_id)
        for repo in repos:
            if entity is not None and str(repo.data.id) == entity.unique_id:
                repo.display_installed_version = repo.display_available_version


class _InstallCalls(list):
    """Entity ids the fake install was asked for; ``users`` holds the user id
    of each call's context."""

    def __init__(self) -> None:
        super().__init__()
        self.users: list[str | None] = []


@pytest.fixture
def install_service(hass: HomeAssistant) -> _InstallCalls:
    """A fake update.install that records the entity ids and the user it ran as."""
    calls = _InstallCalls()

    async def _install(call: ServiceCall) -> None:
        ids = call.data["entity_id"] if isinstance(call.data["entity_id"], list) else [call.data["entity_id"]]
        calls.extend(ids)
        calls.users.append(call.context.user_id)
        _complete_install(hass, ids)

    hass.services.async_register("update", "install", _install)
    return calls


def _connection(is_owner: bool = True) -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=is_owner, id="owner1")
    return connection


async def _call(hass: HomeAssistant, handler, connection: MagicMock, msg: dict) -> MagicMock:
    connection.send_result.reset_mock()
    connection.send_error.reset_mock()
    handler(hass, connection, msg)
    for _ in range(300):
        await hass.async_block_till_done()
        if connection.send_result.called or connection.send_error.called:
            return connection
        await asyncio.sleep(0.01)
    raise AssertionError(f"no reply to {msg['type']}")


async def test_status_without_hacs_is_honest(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    connection = await _call(hass, ws_hacs_status, _connection(), {"id": 1, "type": "ha_soc/hacs/status"})
    status = connection.send_result.call_args[0][1]
    assert status["available"] is False
    assert "not installed" in status["reason"]
    assert status["repositories"] == [] and status["pending"] == 0


async def test_status_lists_downloaded_repositories_and_pending(hass: HomeAssistant, entry: MockConfigEntry, hacs) -> None:
    connection = await _call(hass, ws_hacs_status, _connection(), {"id": 1, "type": "ha_soc/hacs/status"})
    status = connection.send_result.call_args[0][1]
    assert status["available"] is True
    assert [r["full_name"] for r in status["repositories"]] == [
        "someone/broken",
        "trooperthorn/ha_int_davis",
        "trooperthorn/ha_int_elkm1",
    ]
    elk = next(r for r in status["repositories"] if r["id"] == "101")
    assert elk["pending_update"] is True
    assert elk["entity_id"] == "update.hacs_101"
    assert elk["entity_state"] == "on"
    assert elk["owner"] == "trooperthorn"
    assert status["pending"] == 2
    assert status["last_refresh"] is None
    assert status["owner_filter"] == []
    assert status["refresh_in_progress"] is False
    owners = {o["owner"]: o for o in status["owners"]}
    assert owners["trooperthorn"] == {"owner": "trooperthorn", "count": 2, "pending": 1}
    assert owners["someone"] == {"owner": "someone", "count": 1, "pending": 1}


async def test_disabled_hacs_is_reported(hass: HomeAssistant, entry: MockConfigEntry, hacs) -> None:
    hacs.system.disabled = True
    hacs.system.disabled_reason = "rate_limit"
    connection = await _call(hass, ws_hacs_status, _connection(), {"id": 1, "type": "ha_soc/hacs/status"})
    assert "rate_limit" in connection.send_result.call_args[0][1]["reason"]
    connection = await _call(hass, ws_hacs_refresh_all, _connection(), {"id": 2, "type": "ha_soc/hacs/refresh_all"})
    assert connection.send_error.call_args[0][1] == "hacs_unavailable"


async def test_refresh_forces_every_repository_and_survives_a_failure(
    hass: HomeAssistant, entry: MockConfigEntry, hacs
) -> None:
    connection = await _call(hass, ws_hacs_refresh_all, _connection(), {"id": 1, "type": "ha_soc/hacs/refresh_all"})
    result = connection.send_result.call_args[0][1]
    assert sorted(result["refreshed"]) == ["trooperthorn/ha_int_davis", "trooperthorn/ha_int_elkm1"]
    assert result["failed"] == [{"full_name": "someone/broken", "error": "github down"}]
    assert sorted(result["pending_after"]) == ["someone/broken", "trooperthorn/ha_int_elkm1"]
    for repo in hacs.repositories.list_downloaded:
        repo.update_repository.assert_awaited_once_with(ignore_issues=True, force=True)
    hacs.data.async_write.assert_awaited_once()
    hacs.coordinators["integration"].async_update_listeners.assert_called_once()

    records = await entry.runtime_data.audit.async_query(category=hu.AUDIT_CATEGORY_REFRESH, limit=5)
    assert records and records[0]["detail"]["refreshed"] == 2
    assert records[0]["user_id"] == "owner1"
    assert entry.runtime_data.store.data["hacs_updates"]["last_refresh"] == result["at"]


async def test_update_installs_only_pending_through_the_entity(
    hass: HomeAssistant, entry: MockConfigEntry, hacs, install_service
) -> None:
    connection = await _call(hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all"})
    result = connection.send_result.call_args[0][1]
    assert sorted(install_service) == ["update.hacs_101", "update.hacs_103"]
    assert [i["full_name"] for i in result["installed"]] == ["someone/broken", "trooperthorn/ha_int_elkm1"]
    assert result["installed"][1] == {
        "full_name": "trooperthorn/ha_int_elkm1",
        "category": "integration",
        "from": "2026.09.05.1",
        "to": "2026.09.06.1",
        "entity_id": "update.hacs_101",
    }
    assert result["failed"] == [] and result["skipped"] == []
    assert result["restart_needed"] is True
    records = await entry.runtime_data.audit.async_query(category=hu.AUDIT_CATEGORY_UPDATE, limit=5)
    assert records and len(records[0]["detail"]["installed"]) == 2


async def test_update_can_be_limited_to_named_repositories(
    hass: HomeAssistant, entry: MockConfigEntry, hacs, install_service
) -> None:
    connection = await _call(
        hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all", "repository_ids": ["101", "102"]}
    )
    result = connection.send_result.call_args[0][1]
    assert install_service == ["update.hacs_101"]
    assert result["skipped"] == [{"full_name": "trooperthorn/ha_int_davis", "reason": "no update pending"}]


async def test_a_failing_install_is_reported_per_repository(
    hass: HomeAssistant, entry: MockConfigEntry, hacs
) -> None:
    async def _install(call: ServiceCall) -> None:
        if call.data["entity_id"] == "update.hacs_103":
            raise RuntimeError("download failed")
        _complete_install(hass, [call.data["entity_id"]])

    hass.services.async_register("update", "install", _install)
    connection = await _call(hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all"})
    result = connection.send_result.call_args[0][1]
    assert [i["full_name"] for i in result["installed"]] == ["trooperthorn/ha_int_elkm1"]
    assert result["failed"][0]["full_name"] == "someone/broken"
    assert "download failed" in result["failed"][0]["error"]


async def test_row_reads_authors_and_last_updated_from_a_valid_epoch(hass: HomeAssistant) -> None:
    # 2024-01-01T00:00:00+00:00 == 1704067200
    repo = _repo(201, "trooperthorn/x", "1.0", "1.0", authors=["alice", "bob"], last_updated=1704067200)
    row = hu._row(hass, repo)
    assert row["authors"] == ["alice", "bob"]
    assert row["last_updated"] == "2024-01-01T00:00:00+00:00"


async def test_row_defaults_authors_when_missing(hass: HomeAssistant) -> None:
    repo = _repo(202, "trooperthorn/y", "1.0", "1.0", authors=None)
    row = hu._row(hass, repo)
    assert row["authors"] == []


async def test_row_falls_back_to_last_fetched_when_last_updated_is_zero(hass: HomeAssistant) -> None:
    import datetime as dt

    fetched = dt.datetime(2024, 3, 5, 12, 0, 0, tzinfo=dt.timezone.utc)
    repo = _repo(203, "trooperthorn/z", "1.0", "1.0", last_updated=0, last_fetched=fetched)
    row = hu._row(hass, repo)
    assert row["last_updated"] == fetched.isoformat()


async def test_row_last_updated_is_none_when_neither_field_is_usable(hass: HomeAssistant) -> None:
    repo = _repo(204, "trooperthorn/w", "1.0", "1.0", last_updated=None, last_fetched=None)
    row = hu._row(hass, repo)
    assert row["last_updated"] is None


async def test_row_ignores_negative_last_updated_and_falls_back(hass: HomeAssistant) -> None:
    import datetime as dt

    fetched = dt.datetime(2024, 6, 1, tzinfo=dt.timezone.utc)
    repo = _repo(205, "trooperthorn/v", "1.0", "1.0", last_updated=-5, last_fetched=fetched)
    row = hu._row(hass, repo)
    assert row["last_updated"] == fetched.isoformat()


async def test_the_two_writes_are_owner_only(hass: HomeAssistant, entry: MockConfigEntry, hacs) -> None:
    admin = _connection(is_owner=False)
    for handler, msg in (
        (ws_hacs_refresh_all, {"type": "ha_soc/hacs/refresh_all"}),
        (ws_hacs_update_all, {"type": "ha_soc/hacs/update_all"}),
        (ws_hacs_set_owners, {"type": "ha_soc/hacs/set_owners", "owners": ["trooperthorn"]}),
    ):
        with pytest.raises(Unauthorized):
            handler(hass, admin, {"id": 1, **msg})
    for repo in hacs.repositories.list_downloaded:
        repo.update_repository.assert_not_awaited()
    assert "owners" not in (entry.runtime_data.store.data.get("hacs_updates") or {})


async def test_owners_narrows_refresh_to_matching_only(
    hass: HomeAssistant, entry: MockConfigEntry, hacs
) -> None:
    connection = await _call(
        hass,
        ws_hacs_refresh_all,
        _connection(),
        {"id": 1, "type": "ha_soc/hacs/refresh_all", "owners": ["trooperthorn"]},
    )
    result = connection.send_result.call_args[0][1]
    assert sorted(result["refreshed"]) == ["trooperthorn/ha_int_davis", "trooperthorn/ha_int_elkm1"]
    assert result["selected"] == 2
    broken = next(r for r in hacs.repositories.list_downloaded if r.data.id == 103)
    broken.update_repository.assert_not_awaited()


async def test_unknown_owner_refreshes_nothing(hass: HomeAssistant, entry: MockConfigEntry, hacs) -> None:
    connection = await _call(
        hass,
        ws_hacs_refresh_all,
        _connection(),
        {"id": 1, "type": "ha_soc/hacs/refresh_all", "owners": ["nobody"]},
    )
    result = connection.send_result.call_args[0][1]
    assert result == {"refreshed": [], "failed": [], "pending_after": [], "at": None, "selected": 0, "owners": ["nobody"]}
    for repo in hacs.repositories.list_downloaded:
        repo.update_repository.assert_not_awaited()


async def test_repository_ids_win_over_owners(hass: HomeAssistant, entry: MockConfigEntry, hacs) -> None:
    connection = await _call(
        hass,
        ws_hacs_refresh_all,
        _connection(),
        {
            "id": 1,
            "type": "ha_soc/hacs/refresh_all",
            "owners": ["nobody"],
            "repository_ids": ["101"],
        },
    )
    result = connection.send_result.call_args[0][1]
    assert result["refreshed"] == ["trooperthorn/ha_int_elkm1"]
    assert result["selected"] == 1


async def test_owner_match_is_case_insensitive(hass: HomeAssistant, entry: MockConfigEntry, hacs) -> None:
    connection = await _call(
        hass,
        ws_hacs_refresh_all,
        _connection(),
        {"id": 1, "type": "ha_soc/hacs/refresh_all", "owners": ["TrooperThorn"]},
    )
    result = connection.send_result.call_args[0][1]
    assert sorted(result["refreshed"]) == ["trooperthorn/ha_int_davis", "trooperthorn/ha_int_elkm1"]


async def test_owner_filter_matches_a_repo_with_empty_authors(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    # data.authors is manifest codeowners and is often empty; owner still
    # comes from full_name, so the filter must not depend on authors.
    repo = _repo(301, "trooperthorn/no_codeowners", "1.0", "1.1", authors=None)
    fake = SimpleNamespace(
        system=SimpleNamespace(disabled=False, disabled_reason=None),
        repositories=SimpleNamespace(list_downloaded=[repo]),
        data=SimpleNamespace(async_write=AsyncMock()),
        coordinators={},
    )
    hass.data["hacs"] = fake
    selected = hu._select([repo], ["trooperthorn"], None)
    assert selected == [repo]


async def test_set_owners_persists_and_status_reports_it(
    hass: HomeAssistant, entry: MockConfigEntry, hacs
) -> None:
    connection = await _call(
        hass,
        ws_hacs_set_owners,
        _connection(),
        {"id": 1, "type": "ha_soc/hacs/set_owners", "owners": ["TrooperThorn", " trooperthorn ", "Someone"]},
    )
    status = connection.send_result.call_args[0][1]
    assert status["owner_filter"] == ["trooperthorn", "someone"]
    assert entry.runtime_data.store.data["hacs_updates"]["owners"] == ["trooperthorn", "someone"]

    connection = await _call(hass, ws_hacs_status, _connection(), {"id": 2, "type": "ha_soc/hacs/status"})
    assert connection.send_result.call_args[0][1]["owner_filter"] == ["trooperthorn", "someone"]


async def test_refresh_in_progress_cleared_after_an_exception(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    repo = _repo(401, "trooperthorn/x", "1.0", "1.1")

    async def _boom() -> None:
        raise RuntimeError("hacs data write exploded")

    fake = SimpleNamespace(
        system=SimpleNamespace(disabled=False, disabled_reason=None),
        repositories=SimpleNamespace(list_downloaded=[repo]),
        data=SimpleNamespace(async_write=AsyncMock(side_effect=RuntimeError("boom"))),
        coordinators={},
    )
    hass.data["hacs"] = fake
    # hacs.data.async_write failures are swallowed (debug-logged), so force the
    # exception inside the gather itself via a coordinator that raises.
    fake.coordinators = {"x": MagicMock(async_update_listeners=MagicMock(side_effect=RuntimeError("boom")))}
    result = await hu.async_hacs_refresh_all(
        hass, entry.runtime_data.store, entry.runtime_data.audit, user_id="owner1"
    )
    assert result["refreshed"] == ["trooperthorn/x"]
    status = await hu.async_hacs_status(hass, entry.runtime_data.store)
    assert status["refresh_in_progress"] is False


async def test_second_refresh_refused_while_one_is_in_progress(
    hass: HomeAssistant, entry: MockConfigEntry, hacs
) -> None:
    hu._remember(
        entry.runtime_data.store,
        refresh_in_progress=True,
        refresh_total=3,
        refresh_done=0,
        refresh_failed=0,
        refresh_started_at=dt_util.utcnow().isoformat(),
    )
    connection = await _call(hass, ws_hacs_refresh_all, _connection(), {"id": 1, "type": "ha_soc/hacs/refresh_all"})
    assert connection.send_error.call_args[0][1] == "hacs_busy"


async def test_semaphore_caps_in_flight_refreshes(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    in_flight = 0
    peak = 0

    async def _slow_update(**_kwargs: Any) -> None:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1

    repos = []
    for i in range(12):
        repo = _repo(500 + i, f"trooperthorn/pkg{i}", "1.0", "1.1")
        repo.update_repository = AsyncMock(side_effect=_slow_update)
        repos.append(repo)

    fake = SimpleNamespace(
        system=SimpleNamespace(disabled=False, disabled_reason=None),
        repositories=SimpleNamespace(list_downloaded=repos),
        data=SimpleNamespace(async_write=AsyncMock()),
        coordinators={},
    )
    hass.data["hacs"] = fake
    await hu.async_hacs_refresh_all(hass, entry.runtime_data.store, entry.runtime_data.audit, user_id="owner1")
    assert peak <= hu.CONCURRENCY


# --- Marketplace (core 2026.11+) ---------------------------------------------


def _marketplace(hass: HomeAssistant, repos: list[Any], *, disabled: set[int] = frozenset(), unavailable: set[int] = frozenset()):
    """A Marketplace manager in a marketplace config entry, with its update
    entities. Repositories in ``disabled`` get a registry entry disabled by
    the user and no state, as the HACS migration left them."""
    manager = SimpleNamespace(
        system=SimpleNamespace(disabled=False, disabled_reason=None),
        repositories=SimpleNamespace(list_installed=repos, is_default=lambda _id: True),
        data=SimpleNamespace(async_write=AsyncMock()),
        coordinators={},
    )
    config_entry = MockConfigEntry(domain="marketplace")
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = manager
    hass.config.components.add("marketplace")
    registry = er.async_get(hass)
    for repo in repos:
        repo_id = repo.data.id
        entity_id = registry.async_get_or_create(
            "update",
            "marketplace",
            str(repo_id),
            disabled_by=er.RegistryEntryDisabler.USER if repo_id in disabled else None,
        ).entity_id
        if repo_id in disabled:
            continue
        hass.states.async_set(
            entity_id,
            "unavailable" if repo_id in unavailable else ("on" if repo.pending_update else "off"),
        )
    return manager


async def test_marketplace_disabled_and_unavailable_entities_are_skipped(
    hass: HomeAssistant, entry: MockConfigEntry, install_service
) -> None:
    """A disabled update entity is a silent no-op in core; it must show up
    as skipped with its reason, never as installed."""
    _marketplace(
        hass,
        [
            _repo(301, "trooperthorn/ha_int_bond", "2026.12.01.1", "2026.12.05.1"),
            _repo(302, "trooperthorn/dashboard_editor", "1.0.0", "1.1.0"),
            _repo(303, "thomasloven/browser_mod", "2.4.0", "2.5.0"),
        ],
        disabled={301},
        unavailable={302},
    )

    status = await hu.async_hacs_status(hass, entry.runtime_data.store)
    assert status["label"] == "Marketplace"
    assert status["disabled_entities"] == 1
    rows = {r["full_name"]: r for r in status["repositories"]}
    assert rows["trooperthorn/ha_int_bond"]["entity_disabled"] is True
    assert rows["trooperthorn/ha_int_bond"]["blocked_reason"] == hu.BLOCKED_DISABLED
    assert rows["trooperthorn/dashboard_editor"]["blocked_reason"] == hu.BLOCKED_UNAVAILABLE
    assert rows["thomasloven/browser_mod"]["blocked_reason"] is None

    connection = await _call(hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all"})
    result = connection.send_result.call_args[0][1]
    assert install_service == ["update.marketplace_303"]
    assert [i["full_name"] for i in result["installed"]] == ["thomasloven/browser_mod"]
    assert sorted((s["full_name"], s["reason"]) for s in result["skipped"]) == [
        ("trooperthorn/dashboard_editor", hu.BLOCKED_UNAVAILABLE),
        ("trooperthorn/ha_int_bond", hu.BLOCKED_DISABLED),
    ]


async def test_install_runs_as_the_requesting_user(
    hass: HomeAssistant, entry: MockConfigEntry, install_service
) -> None:
    """The Marketplace checks the calling user's warning acceptance, and the
    logbook names the user, so the service call carries their context."""
    _marketplace(hass, [_repo(311, "trooperthorn/ha_int_bond", "1.0", "1.1")])

    await _call(hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all"})

    assert install_service == ["update.marketplace_311"]
    assert install_service.users == ["owner1"]


async def test_install_that_leaves_the_version_unchanged_is_a_failure(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    _marketplace(hass, [_repo(321, "trooperthorn/ha_int_bond", "1.0", "1.1")])

    async def _install_noop(call: ServiceCall) -> None:
        return None

    hass.services.async_register("update", "install", _install_noop)

    connection = await _call(hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all"})
    result = connection.send_result.call_args[0][1]
    assert result["installed"] == []
    assert result["failed"] == [{"full_name": "trooperthorn/ha_int_bond", "error": hu.NOT_INSTALLED_ERROR}]
    assert result["restart_needed"] is False


async def test_a_second_update_run_is_refused_while_one_runs(
    hass: HomeAssistant, entry: MockConfigEntry, install_service
) -> None:
    _marketplace(hass, [_repo(331, "trooperthorn/ha_int_bond", "1.0", "1.1")])
    store = entry.runtime_data.store
    store.data["hacs_updates"] = {
        **(store.data.get("hacs_updates") or {}),
        "update_in_progress": True,
        "update_started_at": dt_util.utcnow().isoformat(),
    }

    connection = await _call(hass, ws_hacs_update_all, _connection(), {"id": 1, "type": "ha_soc/hacs/update_all"})

    assert connection.send_error.call_args[0][1] == "hacs_busy"
    assert install_service == []


async def test_enable_update_entities_clears_disabled_by_and_is_audited(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    _marketplace(
        hass,
        [
            _repo(341, "trooperthorn/ha_int_bond", "1.0", "1.1"),
            _repo(342, "trooperthorn/ha_int_davis", "1.0", "1.0"),
        ],
        disabled={341, 342},
    )

    connection = await _call(
        hass, ws_hacs_enable_update_entities, _connection(), {"id": 1, "type": "ha_soc/hacs/enable_update_entities"}
    )

    result = connection.send_result.call_args[0][1]
    assert sorted(result["enabled"]) == ["update.marketplace_341", "update.marketplace_342"]
    assert result["reload_after_seconds"] == 30
    registry = er.async_get(hass)
    assert registry.async_get("update.marketplace_341").disabled_by is None
    records = await entry.runtime_data.audit.async_query(category=hu.AUDIT_CATEGORY_ENABLE_ENTITIES, limit=5)
    assert records and records[0]["user_id"] == "owner1"


async def test_enable_update_entities_is_owner_only(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    _marketplace(hass, [_repo(351, "trooperthorn/ha_int_bond", "1.0", "1.1")], disabled={351})
    admin = _connection(is_owner=False)

    with pytest.raises(Unauthorized):
        ws_hacs_enable_update_entities(hass, admin, {"id": 1, "type": "ha_soc/hacs/enable_update_entities"})

    assert er.async_get(hass).async_get("update.marketplace_351").disabled_by is not None


async def test_row_reads_marketplace_iso_release_date(hass: HomeAssistant) -> None:
    """The Marketplace stores pushed_at as an ISO string, not an epoch."""
    repo = _repo(361, "trooperthorn/x", "1.0", "1.0", last_updated="2026-12-01T10:00:00Z")
    row = hu._row(hass, repo)
    assert row["last_updated"] == "2026-12-01T10:00:00+00:00"
