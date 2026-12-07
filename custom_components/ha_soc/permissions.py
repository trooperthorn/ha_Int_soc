"""Dashboard/view "permissions matrix": cosmetic visibility, not access control.

Nothing here is enforced by Home Assistant's backend; see docs/security.md.
"""
from __future__ import annotations

import inspect
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .store import HaSocData

_LOGGER = logging.getLogger(__name__)

# Core keeps the legacy default storage dashboard under the None key and, since
# the default-dashboard migration, the real default as a storage dashboard at
# this url_path (lovelace/__init__.py ``_async_migrate_default_config``).
_DEFAULT_URL_PATH = "lovelace"

# The default dashboard's url_path is None, which does not round-trip as a Store key.
_DEFAULT_DASHBOARD_KEY = "__default__"


def _to_storage_key(url_path: str | None) -> str:
    return url_path if url_path is not None else _DEFAULT_DASHBOARD_KEY


def _from_storage_key(key: str) -> str | None:
    return None if key == _DEFAULT_DASHBOARD_KEY else key


def _visible_user_ids(visible: Any) -> list[str] | None:
    """Return the explicit user-id allow-list from a view's `visible`, or None
    when `visible` is not a per-user list at all."""
    if isinstance(visible, list):
        return [
            entry.get("user")
            for entry in visible
            if isinstance(entry, dict) and entry.get("user")
        ]
    return None


def _find_view(config: dict[str, Any], view_path: str) -> dict[str, Any] | None:
    """The view whose ``path`` equals view_path.

    Views without a ``path`` are never matched: a positional index shifts when
    a view is added or reordered, so a stored policy keyed by index would
    silently land on a different view. Writes to such a view are refused with
    ``view_has_no_path`` instead (see ``async_set_view_visibility``).
    """
    views = config.get("views") or []
    for view in views:
        if isinstance(view, dict) and view.get("path") == view_path:
            return view
    return None


def _is_pathless_index(config: dict[str, Any], view_path: str) -> bool:
    """True when view_path is a positional index that names a view with no path."""
    views = config.get("views") or []
    try:
        index = int(view_path)
    except (TypeError, ValueError):
        return False
    return (
        0 <= index < len(views)
        and isinstance(views[index], dict)
        and not views[index].get("path")
    )


def _dashboard_meta(lovelace_config: Any) -> dict[str, Any]:
    """The dashboard's item dict as core holds it on the config object.

    ``LovelaceConfig.config`` is the storage collection item (id, title, icon,
    require_admin, show_in_sidebar, mode) or the YAML ``dashboards:`` entry,
    each with ``url_path`` added; it is None for the legacy default storage
    dashboard. Read from core 2026.10.4 and 2026.12.0
    (lovelace/dashboard.py ``LovelaceConfig.__init__``).
    """
    meta = getattr(lovelace_config, "config", None)
    return meta if isinstance(meta, dict) else {}


class PermissionsMatrix:
    """Manages cosmetic dashboard/view visibility and per-user sidebar hiding.

    Nothing here is enforced server-side.
    """

    def __init__(self, hass: HomeAssistant, store: HaSocData) -> None:
        self.hass = hass
        self.store = store

    def _get_lovelace_data(self) -> Any | None:
        try:
            from homeassistant.components.lovelace.const import LOVELACE_DATA
        except ImportError:
            _LOGGER.warning(
                "Could not import LOVELACE_DATA from "
                "homeassistant.components.lovelace.const on this HA version"
            )
            return None

        try:
            return self.hass.data.get(LOVELACE_DATA)
        except (AttributeError, TypeError):
            _LOGGER.warning(
                "Unexpected shape of hass.data while looking up lovelace runtime data",
                exc_info=True,
            )
            return None

    def _get_dashboards(self) -> dict[str | None, Any] | None:
        lovelace_data = self._get_lovelace_data()
        if lovelace_data is None:
            return None

        dashboards = getattr(lovelace_data, "dashboards", None)
        if dashboards is not None:
            return dashboards

        try:
            dashboards = lovelace_data["dashboards"]
        except (KeyError, TypeError):
            dashboards = None

        if dashboards is None:
            _LOGGER.warning(
                "Could not find 'dashboards' on lovelace runtime data (type %s); "
                "this HA version's lovelace internals may have changed",
                type(lovelace_data),
            )
        return dashboards

    async def async_list_dashboards(self) -> list[dict[str, Any]]:
        """Every dashboard with the metadata the matrix shows and what it may change.

        ``editable_flags``: require_admin / show_in_sidebar can be changed. Only
        storage dashboards that are items of core's dashboards collection have
        them; the panel writes them through core's own
        ``lovelace/dashboards/update`` command, so core validates and records
        the change, and HA SOC's panel-registry diff audits it.
        ``editable_views``: per-view ``visible`` can be written. Core refuses
        every save on a YAML dashboard.
        ``read_only_reason``: ``yaml`` (nothing editable from the UI) or
        ``built_in`` (the legacy default dashboard has no collection item, so
        no flags), else None.
        """
        dashboards = self._get_dashboards()
        if dashboards is None:
            return []

        result: list[dict[str, Any]] = []
        for url_path, lovelace_config in dashboards.items():
            if url_path is None and _DEFAULT_URL_PATH in dashboards:
                # Left behind by core's default-dashboard migration: empty, and
                # no panel points at it any more.
                continue
            meta = _dashboard_meta(lovelace_config)
            mode = getattr(lovelace_config, "mode", None)
            dashboard_id = meta.get("id") if mode == "storage" else None
            editable_views = mode == "storage"
            editable_flags = editable_views and bool(dashboard_id)
            if mode == "yaml":
                read_only_reason: str | None = "yaml"
            elif not editable_flags:
                read_only_reason = "built_in"
            else:
                read_only_reason = None
            result.append(
                {
                    "id": dashboard_id,
                    "url_path": url_path,
                    "title": meta.get("title"),
                    "icon": meta.get("icon"),
                    "mode": mode,
                    "require_admin": meta.get("require_admin"),
                    "show_in_sidebar": meta.get("show_in_sidebar"),
                    "editable_flags": editable_flags,
                    "editable_views": editable_views,
                    "read_only_reason": read_only_reason,
                }
            )
        return result

    async def async_get_dashboard_config(self, url_path: str | None) -> dict[str, Any] | None:
        dashboards = self._get_dashboards()
        if dashboards is None:
            return None

        lovelace_config = dashboards.get(url_path)
        if lovelace_config is None:
            _LOGGER.warning("No lovelace dashboard found for url_path=%s", url_path)
            return None

        try:
            return await lovelace_config.async_load(False)
        except HomeAssistantError as err:
            # ConfigNotFound is a normal never-saved state, not a failure; log it quietly.
            from homeassistant.components.lovelace.const import ConfigNotFound

            if isinstance(err, ConfigNotFound):
                _LOGGER.debug(
                    "Dashboard url_path=%s has no saved configuration yet", url_path
                )
            else:
                _LOGGER.warning(
                    "Failed to load dashboard config for url_path=%s", url_path, exc_info=True
                )
            return None
        except (AttributeError, TypeError):
            _LOGGER.warning(
                "Unexpected lovelace config object shape for url_path=%s",
                url_path,
                exc_info=True,
            )
            return None

    async def async_set_view_visibility(
        self,
        url_path: str | None,
        view_path: str,
        user_ids: list[str],
        *,
        everyone: bool = False,
    ) -> tuple[bool, str | None]:
        """Write a view's ``visible`` and record the intent per user.

        ``everyone`` writes ``visible: true``. Otherwise the listed users get
        ``visible: [{user: ...}]``, and an empty list writes ``visible: false``
        (hidden from everyone). Before 2026.12 an empty list reset the view to
        visible for everyone, so unchecking the last user did the opposite of
        what the matrix showed.
        """
        dashboards = self._get_dashboards()
        if dashboards is None:
            return (False, "lovelace_internals_unavailable")

        lovelace_config = dashboards.get(url_path)
        if lovelace_config is None:
            return (False, "dashboard_not_found")
        if getattr(lovelace_config, "mode", None) == "yaml":
            return (False, "yaml_dashboard_read_only")

        try:
            config = await lovelace_config.async_load(False)
        except HomeAssistantError:
            _LOGGER.warning(
                "Failed to load dashboard %s before setting view visibility",
                url_path,
                exc_info=True,
            )
            return (False, "dashboard_load_failed")
        except (AttributeError, TypeError):
            _LOGGER.warning(
                "Unexpected lovelace config shape for dashboard %s", url_path, exc_info=True
            )
            return (False, "lovelace_internals_unavailable")

        try:
            view = _find_view(config, view_path)
        except (AttributeError, TypeError, KeyError):
            _LOGGER.warning(
                "Unexpected dashboard config shape while locating view %s on %s",
                view_path,
                url_path,
                exc_info=True,
            )
            return (False, "lovelace_internals_unavailable")

        if view is None:
            if _is_pathless_index(config, view_path):
                return (False, "view_has_no_path")
            return (False, "view_not_found")

        previous_user_ids = _visible_user_ids(view.get("visible")) or []

        if everyone:
            view["visible"] = True
        else:
            view["visible"] = [{"user": uid} for uid in user_ids] if user_ids else False

        try:
            await lovelace_config.async_save(config)
        except HomeAssistantError as err:
            if str(err) == "Not supported":
                return (False, "yaml_dashboard_read_only")
            _LOGGER.warning(
                "Failed to save dashboard %s after setting view visibility",
                url_path,
                exc_info=True,
            )
            return (False, "dashboard_save_failed")
        except (AttributeError, TypeError):
            _LOGGER.warning(
                "Unexpected lovelace config object shape saving dashboard %s",
                url_path,
                exc_info=True,
            )
            return (False, "lovelace_internals_unavailable")

        # Users dropped from the list are now expected hidden; "everyone"
        # flips formerly listed users back to visible.
        if everyone:
            expected_policy: dict[str, bool] = {uid: True for uid in previous_user_ids}
        else:
            expected_policy = {uid: True for uid in user_ids}
            for uid in previous_user_ids:
                expected_policy.setdefault(uid, False)

        storage_key = _to_storage_key(url_path)
        for uid, expected_visible in expected_policy.items():
            policy = self.store.get_user_dashboard_policy(uid, storage_key)
            views_policy = dict(policy.get("views") or {})
            views_policy[view_path] = expected_visible
            self.store.async_set_user_dashboard_policy(
                uid, storage_key, {**policy, "views": views_policy}
            )

        return (True, None)

    async def async_push_sidebar_policy(
        self, user_id: str, hidden_dashboard_paths: list[str]
    ) -> tuple[bool, str | None]:
        try:
            from homeassistant.components.frontend import storage as frontend_storage
        except ImportError:
            _LOGGER.warning(
                "Could not import homeassistant.components.frontend.storage on this HA version"
            )
            return (False, "sidebar_store_unavailable")

        try:
            user_store = frontend_storage.async_user_store(self.hass, user_id)
            if inspect.isawaitable(user_store):
                user_store = await user_store
        except (AttributeError, TypeError, HomeAssistantError):
            _LOGGER.warning(
                "Could not reach the frontend user store for user %s", user_id, exc_info=True
            )
            return (False, "sidebar_store_unavailable")

        existing_sidebar: dict[str, Any] = {}
        data = getattr(user_store, "data", None)
        if isinstance(data, dict):
            existing_sidebar = data.get("sidebar") or {}

        if not existing_sidebar:
            getter = getattr(user_store, "async_get_item", None)
            if callable(getter):
                try:
                    fetched = await getter("sidebar")
                    if isinstance(fetched, dict):
                        existing_sidebar = fetched
                except (AttributeError, TypeError, KeyError, HomeAssistantError):
                    _LOGGER.warning(
                        "Could not read existing sidebar customization for user %s; "
                        "proceeding without merging — this user's own panelOrder "
                        "may be overwritten",
                        user_id,
                        exc_info=True,
                    )

        if not isinstance(existing_sidebar, dict):
            existing_sidebar = {}

        panel_order = existing_sidebar.get("panelOrder") or []
        previously_hidden = existing_sidebar.get("hiddenPanels") or []
        merged_hidden = sorted(set(previously_hidden) | set(hidden_dashboard_paths))

        setter = getattr(user_store, "async_set_item", None)
        if not callable(setter):
            _LOGGER.warning("Frontend user store for user %s has no async_set_item", user_id)
            return (False, "sidebar_store_unavailable")

        try:
            await setter(
                "sidebar", {"panelOrder": panel_order, "hiddenPanels": merged_hidden}
            )
        except (AttributeError, TypeError, HomeAssistantError):
            _LOGGER.warning("Failed to push sidebar policy for user %s", user_id, exc_info=True)
            return (False, "sidebar_store_unavailable")

        return (True, None)

    async def async_check_drift(self) -> list[dict[str, Any]]:
        """Compare stored intent against live dashboard configs. Never writes."""
        mismatches: list[dict[str, Any]] = []

        dashboards = self._get_dashboards()
        if dashboards is None:
            return mismatches

        config_cache: dict[str | None, dict[str, Any] | None] = {}
        matrix = self.store.data.get("permissions_matrix", {})

        for user_id, per_dashboard in matrix.items():
            for storage_key, policy in per_dashboard.items():
                views_policy = policy.get("views") or {}
                if not views_policy:
                    continue

                url_path = _from_storage_key(storage_key)
                if url_path not in config_cache:
                    lovelace_config = dashboards.get(url_path)
                    if lovelace_config is None:
                        config_cache[url_path] = None
                    else:
                        try:
                            config_cache[url_path] = await lovelace_config.async_load(False)
                        except (HomeAssistantError, AttributeError, TypeError):
                            _LOGGER.warning(
                                "Could not load dashboard %s for drift check",
                                url_path,
                                exc_info=True,
                            )
                            config_cache[url_path] = None

                config = config_cache[url_path]
                if config is None:
                    continue

                for view_path, expected_visible in views_policy.items():
                    try:
                        view = _find_view(config, view_path)
                    except (AttributeError, TypeError, KeyError):
                        continue
                    if view is None:
                        continue

                    visible = view.get("visible")
                    actual_user_ids = _visible_user_ids(visible)
                    if actual_user_ids is None:
                        actual_visible = True if visible is None else bool(visible)
                    else:
                        actual_visible = user_id in actual_user_ids

                    if actual_visible != bool(expected_visible):
                        mismatches.append(
                            {
                                "url_path": url_path,
                                "view_path": view_path,
                                "user_id": user_id,
                                "expected_visible": bool(expected_visible),
                                "actual_visible": actual_visible,
                            }
                        )

        return mismatches
