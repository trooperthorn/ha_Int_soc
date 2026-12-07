"""Permissions matrix against core's real lovelace shapes.

Core keeps each dashboard's metadata on ``LovelaceConfig.config`` (the storage
collection item or the YAML ``dashboards:`` entry); the collection itself is a
local variable in ``lovelace/__init__.py`` and is not reachable. These tests
build the same shapes with core's own ``LovelaceStorage`` / ``LovelaceYAML``
classes so a change in core's constructor shows up here.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.components.lovelace.dashboard import LovelaceStorage, LovelaceYAML
from homeassistant.const import EVENT_PANELS_UPDATED
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_soc.audit import _panel_diff, _panel_snapshot
from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.permissions import PermissionsMatrix
from custom_components.ha_soc.store import HaSocData


class _FakeStorageDashboard:
    """Stands in for LovelaceStorage where a test needs a stored view config."""

    mode = "storage"

    def __init__(self, config: dict[str, Any] | None, views: list[dict[str, Any]]) -> None:
        self.config = config
        self.saved: dict[str, Any] | None = None
        self._views = views

    async def async_load(self, force: bool) -> dict[str, Any]:
        return {"views": self._views}

    async def async_save(self, config: dict[str, Any]) -> None:
        self.saved = config


@pytest.fixture
async def matrix(hass: HomeAssistant) -> PermissionsMatrix:
    store = HaSocData(hass)
    await store.async_load()
    return PermissionsMatrix(hass, store)


def _lovelace(hass: HomeAssistant, dashboards: dict[str | None, Any]) -> None:
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards=dashboards)


async def test_list_reads_metadata_from_config(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    storage_item = {
        "id": "dashboard_ops",
        "url_path": "dashboard-ops",
        "title": "Operations",
        "icon": "mdi:radar",
        "mode": "storage",
        "require_admin": True,
        "show_in_sidebar": False,
    }
    default_item = {
        "id": "lovelace",
        "url_path": "lovelace",
        "title": "Overview",
        "icon": "mdi:view-dashboard",
        "mode": "storage",
        "require_admin": False,
        "show_in_sidebar": True,
    }
    yaml_conf = {
        "mode": "yaml",
        "filename": "dashboards/wall.yaml",
        "title": "Wall",
        "require_admin": False,
        "show_in_sidebar": True,
    }
    _lovelace(
        hass,
        {
            None: LovelaceStorage(hass, None),
            "lovelace": LovelaceStorage(hass, default_item),
            "dashboard-ops": LovelaceStorage(hass, storage_item),
            "dashboard-wall": LovelaceYAML(hass, "dashboard-wall", yaml_conf),
        },
    )

    rows = {row["url_path"]: row for row in await matrix.async_list_dashboards()}

    # The legacy None entry is dropped once core migrated it to "lovelace".
    assert set(rows) == {"lovelace", "dashboard-ops", "dashboard-wall"}
    ops = rows["dashboard-ops"]
    assert ops["id"] == "dashboard_ops"
    assert ops["title"] == "Operations"
    assert ops["icon"] == "mdi:radar"
    assert ops["require_admin"] is True
    assert ops["show_in_sidebar"] is False
    assert ops["editable_flags"] is True
    assert ops["editable_views"] is True
    assert ops["read_only_reason"] is None

    wall = rows["dashboard-wall"]
    assert wall["title"] == "Wall"
    assert wall["id"] is None
    assert wall["editable_flags"] is False
    assert wall["editable_views"] is False
    assert wall["read_only_reason"] == "yaml"


async def test_list_keeps_legacy_default_without_migration(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    _lovelace(hass, {None: LovelaceStorage(hass, None)})

    (row,) = await matrix.async_list_dashboards()

    assert row["url_path"] is None
    assert row["editable_views"] is True
    assert row["editable_flags"] is False
    assert row["read_only_reason"] == "built_in"


async def test_empty_user_list_hides_view_from_everyone(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    dashboard = _FakeStorageDashboard(
        {"id": "ops", "url_path": "dashboard-ops"},
        [{"path": "lights", "visible": [{"user": "u1"}]}],
    )
    _lovelace(hass, {"dashboard-ops": dashboard})

    ok, reason = await matrix.async_set_view_visibility("dashboard-ops", "lights", [])

    assert (ok, reason) == (True, None)
    assert dashboard.saved is not None
    assert dashboard.saved["views"][0]["visible"] is False
    # The user who lost access is now expected hidden, so drift sees it.
    policy = matrix.store.get_user_dashboard_policy("u1", "dashboard-ops")
    assert policy["views"]["lights"] is False


async def test_everyone_writes_true_and_restores_listed_users(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    dashboard = _FakeStorageDashboard(
        {"id": "ops", "url_path": "dashboard-ops"},
        [{"path": "lights", "visible": [{"user": "u1"}]}],
    )
    _lovelace(hass, {"dashboard-ops": dashboard})

    ok, _ = await matrix.async_set_view_visibility(
        "dashboard-ops", "lights", [], everyone=True
    )

    assert ok
    assert dashboard.saved["views"][0]["visible"] is True
    policy = matrix.store.get_user_dashboard_policy("u1", "dashboard-ops")
    assert policy["views"]["lights"] is True


async def test_listed_users_written_as_user_entries(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    dashboard = _FakeStorageDashboard(
        {"id": "ops", "url_path": "dashboard-ops"},
        [{"path": "lights", "visible": [{"user": "u1"}]}],
    )
    _lovelace(hass, {"dashboard-ops": dashboard})

    ok, _ = await matrix.async_set_view_visibility("dashboard-ops", "lights", ["u2"])

    assert ok
    assert dashboard.saved["views"][0]["visible"] == [{"user": "u2"}]
    assert matrix.store.get_user_dashboard_policy("u1", "dashboard-ops")["views"]["lights"] is False
    assert matrix.store.get_user_dashboard_policy("u2", "dashboard-ops")["views"]["lights"] is True


async def test_view_without_path_is_refused(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    dashboard = _FakeStorageDashboard(
        {"id": "ops", "url_path": "dashboard-ops"}, [{"title": "No path"}]
    )
    _lovelace(hass, {"dashboard-ops": dashboard})

    ok, reason = await matrix.async_set_view_visibility("dashboard-ops", "0", ["u1"])

    assert (ok, reason) == (False, "view_has_no_path")
    assert dashboard.saved is None


async def test_yaml_dashboard_is_refused_before_loading(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    _lovelace(
        hass,
        {
            "dashboard-wall": LovelaceYAML(
                hass, "dashboard-wall", {"mode": "yaml", "filename": "wall.yaml"}
            )
        },
    )

    ok, reason = await matrix.async_set_view_visibility("dashboard-wall", "main", ["u1"])

    assert (ok, reason) == (False, "yaml_dashboard_read_only")


async def test_drift_reads_visible_false_as_hidden(
    hass: HomeAssistant, matrix: PermissionsMatrix
) -> None:
    dashboard = _FakeStorageDashboard(
        {"id": "ops", "url_path": "dashboard-ops"},
        [{"path": "lights", "visible": False}],
    )
    _lovelace(hass, {"dashboard-ops": dashboard})
    matrix.store.async_set_user_dashboard_policy(
        "u1", "dashboard-ops", {"views": {"lights": True}}
    )

    drift = await matrix.async_check_drift()

    assert drift == [
        {
            "url_path": "dashboard-ops",
            "view_path": "lights",
            "user_id": "u1",
            "expected_visible": True,
            "actual_visible": False,
        }
    ]


def test_panel_diff_reports_added_removed_and_changed_fields() -> None:
    previous = {
        "lovelace": {"title": "Overview", "require_admin": False, "show_in_sidebar": True, "icon": None},
        "old": {"title": "Old", "require_admin": False, "show_in_sidebar": True, "icon": None},
    }
    current = {
        "lovelace": {"title": "Overview", "require_admin": True, "show_in_sidebar": True, "icon": None},
        "new": {"title": "New", "require_admin": False, "show_in_sidebar": True, "icon": None},
    }

    assert _panel_diff(previous, current) == {
        "added": ["new"],
        "removed": ["old"],
        "changed": [
            {"url_path": "lovelace", "fields": {"require_admin": {"from": False, "to": True}}}
        ],
    }


async def test_panels_updated_record_carries_the_diff(hass: HomeAssistant) -> None:
    """A flag write through core's lovelace/dashboards/update lands as one record
    that says which dashboard changed and how."""
    panel = SimpleNamespace(
        sidebar_title="Operations",
        sidebar_icon="mdi:radar",
        require_admin=False,
        show_in_sidebar=True,
    )
    hass.data["frontend_panels"] = {"dashboard-ops": panel}
    assert _panel_snapshot(hass)["dashboard-ops"]["require_admin"] is False

    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    runtime.audit._async_schedule_flush = MagicMock()

    panel.show_in_sidebar = False
    hass.bus.async_fire(EVENT_PANELS_UPDATED)
    await hass.async_block_till_done()

    # Setup itself registers panels (frontend, HA SOC's own), each with its
    # own record; the write under test is the newest one.
    records = [
        record
        for record in runtime.audit._buffer
        if record["category"] == "dashboard_panels_change"
    ]
    assert records[-1]["detail"]["changed"] == [
        {"url_path": "dashboard-ops", "fields": {"show_in_sidebar": {"from": True, "to": False}}}
    ]
    assert records[-1]["detail"]["added"] == []
    assert records[-1]["detail"]["removed"] == []
