"""Offline IP-to-country lookup and the owner-only origins summary.

The database is DB-IP's IP-to-Country Lite CSV (start,end,country per line,
IPv4 and IPv6 mixed). No real network call is ever made; downloads go through
aioclient_mock. Every address here is a documentation or invented value.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import gzip
import json
import os
import stat
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
import homeassistant.util.dt as dt_util

from custom_components.ha_soc import geoip
from custom_components.ha_soc import websocket_api as ws
from custom_components.ha_soc.const import CONF_GEO_LOOKUP_ENABLED, DOMAIN
from custom_components.ha_soc.geoip import GeoDatabaseError, parse_country_csv

# Private config directory per test; see tests/conftest.py.
ISOLATED_CONFIG_DIR = True

ROWS = [
    "1.0.0.0,1.0.0.255,AU",
    "2.0.0.0,2.255.255.255,FR",
    "8.8.8.0,8.8.8.255,US",
    "10.0.0.0,10.255.255.255,ZZ",
    "2001:db8::,2001:db8::ffff,DE",
]
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
DECEMBER = geoip.DOWNLOAD_URL.format(month="2026-12")
NOVEMBER = geoip.DOWNLOAD_URL.format(month="2026-11")


def _gz(lines: list[str]) -> bytes:
    return gzip.compress(("\n".join(lines) + "\n").encode())


# Parsing and lookup ---------------------------------------------------------------


def test_parse_and_lookup() -> None:
    table = parse_country_csv(_gz(ROWS), min_ranges=1)

    # ZZ (unassigned) and IPv6 rows are not kept.
    assert table.ranges == 3
    assert table.lookup("1.0.0.5") == "AU"
    assert table.lookup("2.10.20.30") == "FR"
    assert table.lookup("8.8.8.8") == "US"
    assert table.lookup("9.9.9.9") is None
    assert table.lookup("10.1.1.1") is None
    assert table.lookup("2001:db8::1") is None
    assert table.lookup("not an address") is None

    again = geoip.CountryTable.from_bytes(table.to_bytes())
    assert again.ranges == 3
    assert again.lookup("8.8.8.8") == "US"


@pytest.mark.parametrize(
    "bad_row",
    [
        "1.0.0.0,1.0.0.255,AUS",  # not a two-letter code
        "1.0.0.0,1.0.0.255,au",  # DB-IP publishes upper case
        "1.0.0.0,not-an-ip,AU",
        "1.0.1.0,1.0.0.255,AU",  # start after end
        "0.255.0.0,1.0.0.10,AU",  # overlaps the next range
        "1.0.0.0,AU",  # too few fields
    ],
)
def test_parse_rejects_the_whole_file_on_a_malformed_row(bad_row: str) -> None:
    with pytest.raises(GeoDatabaseError) as err:
        parse_country_csv(_gz([bad_row, *ROWS]), min_ranges=1)
    assert err.value.code == "invalid_file"
    # The message names the row only (an overlap is found on the row after): field
    # text could quote an address.
    assert str(err.value) in ("Row 1 is malformed.", "Row 2 is malformed.")


def test_parse_rejects_oversize_and_short_files() -> None:
    with patch.object(geoip, "MAX_CSV_BYTES", 16), pytest.raises(GeoDatabaseError) as err:
        parse_country_csv(_gz(ROWS), min_ranges=1)
    assert err.value.code == "too_large"

    with pytest.raises(GeoDatabaseError) as err:
        parse_country_csv(_gz(ROWS), min_ranges=4)
    assert err.value.code == "invalid_file"

    with pytest.raises(GeoDatabaseError) as err:
        parse_country_csv(b"not gzip", min_ranges=1)
    assert err.value.code == "invalid_file"

    # A good gzip header over a damaged deflate stream raises zlib.error, not OSError.
    raw = bytearray(_gz(ROWS * 50))
    raw[20:40] = b"\xff" * 20
    with pytest.raises(GeoDatabaseError) as err:
        parse_country_csv(bytes(raw), min_ranges=1)
    assert err.value.code == "invalid_file"


# Download -------------------------------------------------------------------------


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


def _enable(entry: MockConfigEntry) -> None:
    entry.runtime_data.store.async_update_settings(**{CONF_GEO_LOOKUP_ENABLED: True})


async def test_lookup_setting_is_off_by_default(entry: MockConfigEntry) -> None:
    assert entry.runtime_data.store.settings[CONF_GEO_LOOKUP_ENABLED] is False


async def test_update_is_refused_while_the_setting_is_off(
    entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    with pytest.raises(GeoDatabaseError) as err:
        await entry.runtime_data.geoip.async_update(now=NOW)
    assert err.value.code == "disabled"
    assert aioclient_mock.call_count == 0


async def test_update_falls_back_to_last_month_and_persists(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _enable(entry)
    aioclient_mock.get(DECEMBER, status=404)
    aioclient_mock.get(NOVEMBER, content=_gz(ROWS))

    with patch.object(geoip, "MIN_RANGES", 1):
        status = await entry.runtime_data.geoip.async_update(now=NOW)

    assert status["available"] is True
    assert status["month"] == "2026-11"
    assert status["ranges"] == 3
    path = hass.config.path(geoip.DATABASE_DIR, geoip.DATABASE_FILENAME)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert await entry.runtime_data.geoip.async_lookup_many(["8.8.8.8"]) == {"8.8.8.8": "US"}

    # A restart reads the packed file; nothing is downloaded again. Two callers at
    # once both wait for that one read rather than seeing no table.
    fresh = geoip.GeoCountryDatabase(hass, entry.runtime_data.store)
    first, second = await asyncio.gather(fresh.async_status(), fresh.async_status())
    assert first["month"] == second["month"] == "2026-11"
    assert await fresh.async_lookup_many(["1.0.0.1"]) == {"1.0.0.1": "AU"}
    assert aioclient_mock.call_count == 2


async def test_update_rejects_an_oversized_download(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _enable(entry)
    aioclient_mock.get(DECEMBER, content=_gz(ROWS))

    with patch.object(geoip, "MAX_DOWNLOAD_BYTES", 8), pytest.raises(GeoDatabaseError) as err:
        await entry.runtime_data.geoip.async_update(now=NOW)
    assert err.value.code == "too_large"
    assert not os.path.exists(hass.config.path(geoip.DATABASE_DIR, geoip.DATABASE_FILENAME))


async def test_update_reports_a_failed_write(
    entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _enable(entry)
    aioclient_mock.get(DECEMBER, content=_gz(ROWS))

    with patch.object(geoip, "MIN_RANGES", 1), patch.object(
        geoip, "_write_private_sync", side_effect=OSError("disk full")
    ), pytest.raises(GeoDatabaseError) as err:
        await entry.runtime_data.geoip.async_update(now=NOW)
    assert err.value.code == "write_failed"
    assert (await entry.runtime_data.geoip.async_status())["available"] is False


async def test_lookups_stop_when_the_setting_is_turned_off(
    entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _enable(entry)
    aioclient_mock.get(DECEMBER, content=_gz(ROWS))
    with patch.object(geoip, "MIN_RANGES", 1):
        await entry.runtime_data.geoip.async_update(now=NOW)

    entry.runtime_data.store.async_update_settings(**{CONF_GEO_LOOKUP_ENABLED: False})
    assert await entry.runtime_data.geoip.async_lookup_many(["8.8.8.8"]) == {"8.8.8.8": None}


# WebSocket commands -------------------------------------------------------------


async def call(hass: HomeAssistant, user, handler, **fields: Any) -> tuple[Any, str | None]:
    """Run one command through its schema. Returns (result, error code)."""
    connection = MagicMock()
    connection.user = user
    message = {"id": 1, "type": handler._ws_command, **fields}
    handler(hass, connection, handler._ws_schema(message) if handler._ws_schema else message)
    # async_response runs the handler as a background task.
    await hass.async_block_till_done(wait_background_tasks=True)
    if connection.async_handle_exception.called:
        raise connection.async_handle_exception.call_args[0][1]
    if connection.send_error.called:
        return None, connection.send_error.call_args[0][1]
    return connection.send_result.call_args[0][1], None


@pytest.fixture
async def owner(hass: HomeAssistant, entry: MockConfigEntry) -> MockUser:
    return MockUser(name="Owner", is_owner=True).add_to_auth_manager(hass.auth)


@pytest.mark.parametrize(
    "handler", [ws.ws_geo_status, ws.ws_geo_update_database, ws.ws_geo_summary]
)
async def test_geo_commands_are_owner_only(
    hass: HomeAssistant, entry: MockConfigEntry, owner: MockUser, handler
) -> None:
    # The owner exists first: core makes the first user it creates the owner.
    entry.runtime_data.store.async_update_settings(access_level="owner_and_admins")
    admin = await hass.auth.async_create_user("Admin", group_ids=["system-admin"])
    with pytest.raises(Unauthorized):
        await call(hass, admin, handler)


async def test_ws_update_reports_a_refusal_as_an_error(
    hass: HomeAssistant, entry: MockConfigEntry, owner: MockUser
) -> None:
    result, error = await call(hass, owner, ws.ws_geo_update_database)
    assert result is None
    assert error == "disabled"


async def test_ws_update_installs_the_database_and_audits_it(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    owner: MockUser,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    _enable(entry)
    month = dt_util.utcnow().strftime("%Y-%m")
    aioclient_mock.get(geoip.DOWNLOAD_URL.format(month=month), content=_gz(ROWS))
    audit_log = MagicMock()

    with patch.object(geoip, "MIN_RANGES", 1), patch.object(
        entry.runtime_data.audit, "async_log", audit_log
    ):
        result, error = await call(hass, owner, ws.ws_geo_update_database)

    assert error is None
    assert result["available"] is True
    assert result["month"] == month
    audit_log.assert_called_once_with(
        "soc_config_change",
        user_id=owner.id,
        detail={"action": "geo_database_updated", "month": month, "ranges": 3},
    )


def _iso(when: datetime) -> str:
    return when.isoformat()


def _seed(entry: MockConfigEntry, now: datetime) -> AsyncMock:
    """Detections, audit records and UniFi threats from every layer.

    Returns the audit query mock so a test can check what was asked.
    """
    # Both on the current UTC day, whatever time the test runs.
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    earlier, today = day_start + timedelta(minutes=1), day_start + timedelta(minutes=2)
    detections = entry.runtime_data.store.data["detections"]
    detections.clear()
    for det_id, rule, ip, user, seen in (
        # Two sightings of one user and address on one day count once.
        ("d1", "new_ip_login", "1.0.0.5", "u1", today),
        ("d2", "new_ip_login", "1.0.0.5", "u1", earlier),
        ("d3", "new_ip_login", "1.0.0.5", "u3", today),
        ("d4", "brute_force_ip", "8.8.8.8", None, today),
        # Outside the 30-day window.
        ("d5", "new_ip_login", "2.0.0.9", "u1", now - timedelta(days=45)),
    ):
        detections[det_id] = {
            "id": det_id, "rule_id": rule, "severity": "medium", "user_id": user,
            "ip": ip, "ts": _iso(seen), "last_seen": _iso(seen), "status": "open",
            "detail": {},
        }

    records = {
        "login_ok": [
            {"ts": _iso(today), "user_id": "u2", "ip": "2.1.1.1", "detail": {"new_token": True}},
            # A token refresh, not a sign-in.
            {"ts": _iso(today), "user_id": "u2", "ip": "2.9.9.9", "detail": {"new_token": False}},
        ],
        "login_fail": [
            # Same address and day as the brute-force detection: one address-day.
            {"ts": _iso(earlier), "user_id": None, "ip": "8.8.8.8", "detail": {}},
            {"ts": _iso(today), "user_id": None, "ip": "192.168.1.5", "detail": {}},
        ],
        "login_fail_suppressed": [
            {"ts": _iso(today), "ip": None, "detail": {"top_ips": [{"ip": "1.0.0.9", "count": 5}]}},
        ],
    }

    async def query(**kwargs: Any) -> list[dict[str, Any]]:
        # Like AuditLog.async_query: newest first, `where` before the limit.
        rows = sorted(records.get(kwargs.get("category"), []), key=lambda r: r["ts"], reverse=True)
        where = kwargs.get("where")
        return [r for r in rows if where is None or where(r)][: kwargs.get("limit", 200)]

    audit_query = AsyncMock(side_effect=query)
    entry.runtime_data.audit.async_query = audit_query

    now_ms = int(now.timestamp() * 1000)

    def threat(src: str, dst: str, *, src_country=None, ignored=False, age_days=0) -> dict:
        return {
            "id": f"t-{src}-{dst}-{age_days}", "ts": now_ms - age_days * 86_400_000,
            "severity": "high", "action": "block",
            "src": {"ip": src, "port": None, "mac": None, "country": src_country},
            "dst": {"ip": dst, "port": None, "mac": None, "country": None},
            "ignored": ignored,
        }

    entry.runtime_data.unifi_history.state["threats"] = [
        threat("192.168.20.5", "9.9.9.9"),  # outbound, external side has no country
        threat("2.2.2.2", "192.168.20.5", src_country="fr"),  # inbound, UniFi region
        threat("2.2.2.3", "192.168.20.5", ignored=True),
        threat("2.2.2.4", "192.168.20.5", age_days=40),
    ]
    return audit_query


SEEDED_ADDRESSES = (
    "1.0.0.5", "8.8.8.8", "2.1.1.1", "2.9.9.9", "192.168.1.5", "1.0.0.9",
    "9.9.9.9", "2.2.2.2", "2.2.2.3", "2.2.2.4", "192.168.20.5",
)


async def test_summary_counts_countries_per_layer_without_addresses(
    hass: HomeAssistant, entry: MockConfigEntry, owner: MockUser, aioclient_mock: AiohttpClientMocker
) -> None:
    _enable(entry)
    aioclient_mock.get(DECEMBER, content=_gz(ROWS))
    with patch.object(geoip, "MIN_RANGES", 1):
        await entry.runtime_data.geoip.async_update(now=NOW)
    audit_query = _seed(entry, dt_util.utcnow())

    result, error = await call(hass, owner, ws.ws_geo_summary)

    assert error is None
    assert result["days"] == 30
    assert result["lookup_enabled"] is True
    assert result["database"]["available"] is True
    assert result["truncated"] is False
    layers = result["layers"]
    assert layers["logins_ok"] == {
        "unit": "address_days",
        "countries": [{"country": "AU", "count": 2}, {"country": "FR", "count": 1}],
        "unlocated": 0,
        "local": 0,
        "total": 3,
    }
    assert layers["logins_failed"] == {
        "unit": "address_days",
        "countries": [{"country": "AU", "count": 1}, {"country": "US", "count": 1}],
        "unlocated": 0,
        "local": 1,
        "total": 3,
    }
    assert layers["threats"] == {
        "unit": "events",
        "countries": [{"country": "FR", "count": 1}],
        "unlocated": 1,
        "local": 0,
        "total": 2,
    }

    # Country codes and counts only: no address ever leaves the command.
    payload = json.dumps(result)
    assert not [ip for ip in SEEDED_ADDRESSES if ip in payload]

    # The audit layers read only these categories, from the start of the window.
    categories = sorted(c.kwargs["category"] for c in audit_query.call_args_list)
    assert categories == ["login_fail", "login_fail_suppressed", "login_ok"]


async def test_summary_without_the_database_uses_unifi_countries_only(
    hass: HomeAssistant, entry: MockConfigEntry, owner: MockUser
) -> None:
    _seed(entry, dt_util.utcnow())

    result, error = await call(hass, owner, ws.ws_geo_summary, days=90)

    assert error is None
    assert result["days"] == 90
    assert result["lookup_enabled"] is False
    assert result["database"]["available"] is False
    assert result["layers"]["logins_ok"]["countries"] == []
    # The 45-day-old sighting now falls inside the window.
    assert result["layers"]["logins_ok"]["unlocated"] == 4
    # 90 days also brings in the 40-day-old threat, which has no UniFi country.
    assert result["layers"]["threats"]["countries"] == [{"country": "FR", "count": 1}]
    assert result["layers"]["threats"]["unlocated"] == 2


async def test_summary_says_when_an_audit_query_reached_its_limit(
    hass: HomeAssistant, entry: MockConfigEntry, owner: MockUser
) -> None:
    _seed(entry, dt_util.utcnow())
    with patch.object(geoip, "_AUDIT_QUERY_LIMIT", 1):
        result, error = await call(hass, owner, ws.ws_geo_summary)
    assert error is None
    assert result["truncated"] is True
