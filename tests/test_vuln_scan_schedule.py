"""The periodic vulnerability scan runs when it is due, counted from the last completed scan."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import homeassistant.util.dt as dt_util

from custom_components.ha_soc import VULN_SCAN_INTERVAL
from custom_components.ha_soc.const import (
    DOMAIN,
    STORAGE_KEY,
    STORAGE_VERSION_MAJOR,
    STORAGE_VERSION_MINOR,
)
from custom_components.ha_soc.store import default_store_data
from custom_components.ha_soc.websocket_api import ws_vulns_scan_now

ISOLATED_CONFIG_DIR = True

HOUR = timedelta(hours=1)
# The outbound half of a scan; it runs once per scan while lookups are on.
CORRELATE = "custom_components.ha_soc.vulns.DeviceVulnerabilityTracker._async_correlate_cves"


def _entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    return entry


def _stored(**data: Any) -> dict[str, Any]:
    return {
        "version": STORAGE_VERSION_MAJOR,
        "minor_version": STORAGE_VERSION_MINOR,
        "key": STORAGE_KEY,
        "data": data,
    }


async def _settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_scan_runs_once_a_day_on_a_system_reloaded_more_often(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    scans: list[datetime] = []

    async def _record(*_args: Any) -> list[dict]:
        scans.append(dt_util.utcnow())
        return []

    with patch(CORRELATE, side_effect=_record):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _settle(hass)
        for hour in range(1, 73):
            freezer.tick(HOUR)
            async_fire_time_changed(hass, dt_util.utcnow())
            await _settle(hass)
            if hour % 10 == 0:
                assert await hass.config_entries.async_reload(entry.entry_id)
                await _settle(hass)

    gaps = [later - earlier for earlier, later in zip(scans, scans[1:])]
    assert len(scans) >= 3
    assert all(VULN_SCAN_INTERVAL <= gap <= VULN_SCAN_INTERVAL + HOUR for gap in gaps)

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_store_from_the_previous_release_scans_once_after_start(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The previous release stored no scan time. The scan waits for Home Assistant to have
    started, so it sees update entities that load after this integration's setup."""
    entry = _entry(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "updated")}
    )
    finding_id = f"{device.id}:firmware_outdated"
    previous = default_store_data()
    previous.pop("vulns_meta", None)
    previous["posture_terms"] = {"p_vuln": "2026-12-01T00:00:00+00:00"}
    previous["vuln_findings"] = {
        finding_id: {"id": finding_id, "device_id": device.id, "severity": "medium", "status": "new"}
    }
    hass_storage[STORAGE_KEY] = _stored(**previous)

    hass.set_state(CoreState.starting)
    with patch(CORRELATE, AsyncMock(return_value=[])) as correlate:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _settle(hass)
        correlate.assert_not_awaited()

        update = er.async_get(hass).async_get_or_create(
            "update", "other", "firmware", device_id=device.id, original_device_class="firmware"
        )
        hass.states.async_set(update.entity_id, "off", {"device_class": "firmware"})
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await _settle(hass)
        correlate.assert_awaited_once()

        assert await hass.config_entries.async_reload(entry.entry_id)
        await _settle(hass)
        correlate.assert_awaited_once()

    data = entry.runtime_data.store.data
    assert data["vuln_findings"][finding_id]["status"] == "resolved"
    assert data["posture_terms"]["p_vuln"] == "2026-12-01T00:00:00+00:00"

    assert await hass.config_entries.async_unload(entry.entry_id)
    # Same schema version, so the previous release still loads the file after a downgrade.
    written = hass_storage[STORAGE_KEY]
    assert (written["version"], written["minor_version"]) == (
        STORAGE_VERSION_MAJOR,
        STORAGE_VERSION_MINOR,
    )
    assert dt_util.parse_datetime(written["data"]["vulns_meta"]["last_scan_completed_at"])


@pytest.mark.parametrize(
    ("age", "due"),
    [
        (timedelta(hours=23), False),
        (timedelta(hours=24), True),
        # A clock corrected by a few seconds is not a reason to scan again.
        (timedelta(seconds=-5), False),
        # A time stored while the clock was far ahead must not stop the scan until then.
        (timedelta(days=-400), True),
        (None, True),
    ],
)
async def test_stored_time_decides_whether_a_start_scans(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    age: timedelta | None,
    due: bool,
) -> None:
    last = "not a time" if age is None else (dt_util.utcnow() - age).isoformat()
    hass_storage[STORAGE_KEY] = _stored(vulns_meta={"last_scan_completed_at": last})
    entry = _entry(hass)
    with patch(CORRELATE, AsyncMock(return_value=[])) as correlate:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _settle(hass)
    assert correlate.await_count == int(due)

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_running_scan_neither_delays_setup_nor_counts_until_it_completes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    never = asyncio.Event()

    async def _blocked(*_args: Any) -> list[dict]:
        await never.wait()
        return []

    with patch(CORRELATE, side_effect=_blocked) as correlate:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert correlate.call_count == 1

        # The hourly check does not queue a second scan behind the running one.
        freezer.tick(2 * HOUR)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        runtime = entry.runtime_data
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert correlate.call_count == 1
        assert runtime.store.data["vulns_meta"] == {}

        # The interrupted scan did not complete, so the next setup is due.
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert correlate.call_count == 2

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_scan_with_lookups_off_counts_and_sends_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    hass_storage[STORAGE_KEY] = _stored(settings={"nvd_lookups_enabled": False})
    entry = _entry(hass)
    with patch(CORRELATE, AsyncMock(return_value=[])) as correlate:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _settle(hass)
    correlate.assert_not_awaited()
    assert entry.runtime_data.store.data["vulns_meta"]["last_scan_completed_at"]

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_manual_scan_restarts_the_interval(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    with patch(CORRELATE, AsyncMock(return_value=[])) as correlate:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _settle(hass)
        assert correlate.await_count == 1

        freezer.tick(20 * HOUR)
        connection = MagicMock()
        connection.user.is_owner = connection.user.is_admin = connection.user.is_active = True
        ws_vulns_scan_now(hass, connection, {"id": 1, "type": "ha_soc/vulns/scan_now"})
        await _settle(hass)
        assert correlate.await_count == 2

        freezer.tick(20 * HOUR)
        async_fire_time_changed(hass, dt_util.utcnow())
        await _settle(hass)
        assert correlate.await_count == 2

        freezer.tick(5 * HOUR)
        async_fire_time_changed(hass, dt_util.utcnow())
        await _settle(hass)
        assert correlate.await_count == 3

    assert await hass.config_entries.async_unload(entry.entry_id)
