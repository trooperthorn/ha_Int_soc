"""Regression tests for the December 2026 security review findings.

Each test names the finding it pins: owner-only network reads, the YAML
alias walk, the Technitium token in error text, the failed-login flood and
size-cap eviction in the audit log, audited finding status changes, and the
Probe syslog receiver's parser, sender limit and source address.
"""
from __future__ import annotations

from datetime import timedelta
import importlib.util
from pathlib import Path
import sys
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
import homeassistant.util.dt as dt_util

from custom_components.ha_soc import dashboard_files as df
from custom_components.ha_soc.audit import (
    CAP_EVICTED_CATEGORY,
    LOGIN_FAIL_SUPPRESSED_CATEGORY,
    AuditLog,
    _LOGIN_FAIL_PER_IP_PER_WINDOW,
    _LOGIN_FAIL_TOTAL_PER_WINDOW,
)
from custom_components.ha_soc.const import (
    ACCESS_LEVEL_OWNER_AND_ADMINS,
    CONF_TECHNITIUM_API_TOKEN,
    DOMAIN,
)
from custom_components.ha_soc.detections import RULE_AUDIT_CAP_EVICTION
from custom_components.ha_soc.probe import INGEST_SERVICE_SCHEMA
from custom_components.ha_soc.secrets_store import HaSocSecretStore
from custom_components.ha_soc.store import HaSocData
from custom_components.ha_soc.syslog_export import _CEF_EVENT_NAMES, _CEF_HIGH_7, _CEF_VERY_HIGH_9
from custom_components.ha_soc.syslog_receiver import (
    async_config_for_probe,
    parse_syslog_line as core_parse_syslog_line,
)
from custom_components.ha_soc.technitium import async_technitium_overview
from custom_components.ha_soc.websocket_api import (
    ws_misconfig_set_status,
    ws_network_overview,
    ws_network_security_overview,
    ws_scanner_set_status,
    ws_unifi_ledger_get,
    ws_unifi_network_references,
    ws_vulns_set_status,
)

PROBE_RECEIVER = (
    Path(__file__).resolve().parents[1] / "ha_soc_probe" / "rootfs" / "usr" / "lib" / "ha_soc" / "syslog_receiver.py"
)


def _probe_receiver():
    sys.path.insert(0, str(PROBE_RECEIVER.parent))
    try:
        spec = importlib.util.spec_from_file_location("ha_soc_probe_syslog_receiver_review", PROBE_RECEIVER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(PROBE_RECEIVER.parent))
    return module


def _ws_connection(*, is_owner: bool, user_id: str = "owner1") -> MagicMock:
    connection = MagicMock()
    connection.user = MagicMock(is_admin=True, is_owner=is_owner, id=user_id)
    return connection


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


# --- owner-only LAN map and firewall ruleset -------------------------------


@pytest.mark.parametrize(
    ("handler", "msg_type"),
    [
        (ws_network_overview, "ha_soc/network/overview"),
        (ws_unifi_ledger_get, "ha_soc/unifi_ledger/get"),
        (ws_network_security_overview, "ha_soc/network_security/overview"),
    ],
)
async def test_network_map_reads_are_owner_only_even_for_admins(
    hass: HomeAssistant, entry: MockConfigEntry, handler, msg_type: str
) -> None:
    entry.runtime_data.store.async_update_settings(access_level=ACCESS_LEVEL_OWNER_AND_ADMINS)
    with pytest.raises(Unauthorized):
        handler(hass, _ws_connection(is_owner=False, user_id="admin1"), {"id": 1, "type": msg_type})


async def test_network_references_is_owner_only_even_for_admins(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.runtime_data.store.async_update_settings(access_level=ACCESS_LEVEL_OWNER_AND_ADMINS)
    with pytest.raises(Unauthorized):
        ws_unifi_network_references(
            hass,
            _ws_connection(is_owner=False, user_id="admin1"),
            {"id": 1, "type": "ha_soc/unifi/network_references", "network_id": "n1"},
        )


# --- YAML alias expansion in the dashboard validator ------------------------


def _alias_bomb(levels: int = 9, fanout: int = 10) -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, levels + 1):
        refs = ", ".join(f"*a{level - 1}" for _ in range(fanout))
        lines.append(f"a{level}: &a{level} [{refs}]")
    return "\n".join(lines) + "\n"


async def test_alias_bomb_validates_in_linear_time(hass: HomeAssistant) -> None:
    """Ten aliases per level, nine levels: a billion paths, a few hundred bytes."""
    content = _alias_bomb()
    started = time.monotonic()
    verdict = await df.async_validate(hass, content)
    assert time.monotonic() - started < 5
    assert verdict["valid"] is True


async def test_aliased_duplicate_key_is_reported_once(hass: HomeAssistant) -> None:
    content = "base: &b {k: 1, k: 2}\nuse1: *b\nuse2: *b\n"
    verdict = await df.async_validate(hass, content)
    assert len([w for w in verdict["warnings"] if "Duplicate key" in w["message"]]) == 1


async def test_oversized_content_is_refused_before_parsing(hass: HomeAssistant) -> None:
    content = "k: " + "x" * (df.MAX_FILE_BYTES + 1) + "\n"
    with patch.object(df.yaml, "compose_all", side_effect=AssertionError("parsed")):
        verdict = await df.async_validate(hass, content)
    assert verdict["valid"] is False
    assert "larger than the edit limit" in verdict["errors"][0]["message"]


async def test_deep_nesting_is_an_error_not_a_crash(hass: HomeAssistant) -> None:
    content = "[" * 5000 + "]" * 5000 + "\n"
    verdict = await df.async_validate(hass, content)
    assert verdict["valid"] is False


# --- Technitium token in error text ------------------------------------------


async def test_technitium_server_error_does_not_echo_the_token(hass: HomeAssistant, aioclient_mock) -> None:
    store = HaSocData(hass)
    await store.async_load()
    secrets = HaSocSecretStore(hass)
    await secrets.async_load()
    store.async_update_settings(technitium_host="dns.local")
    await secrets.async_set(CONF_TECHNITIUM_API_TOKEN, "tok-SECRET-1234")
    aioclient_mock.get("https://dns.local/api/settings/get", status=500)

    out = await async_technitium_overview(hass, store, secrets)
    assert out["reachable"] is False
    assert "500" in out["error"]
    assert "tok-SECRET-1234" not in out["error"]
    assert "token=" not in out["error"]


# --- audit log: failed-login flood and size-cap eviction --------------------


async def _make_audit(hass: HomeAssistant, tmp_path: Any) -> AuditLog:
    store = HaSocData(hass)
    await store.async_load()
    audit = AuditLog(hass, store)
    audit._dir_path = str(tmp_path / "audit")
    return audit


async def test_failed_login_flood_is_capped_and_summarised(hass: HomeAssistant, tmp_path: Any) -> None:
    audit = await _make_audit(hass, tmp_path)
    await audit.async_start()
    try:
        flood = _LOGIN_FAIL_PER_IP_PER_WINDOW + 25
        for _ in range(flood):
            audit._on_failed_login("203.0.113.9")
        audit._on_failed_login("198.51.100.4")
        # End the window as the flush timer would once a minute has passed.
        audit._login_fail_window_start -= 61
        await audit._async_flush()
        await audit._async_flush()

        fails = await audit.async_query(category="login_fail", limit=1000)
        assert len([r for r in fails if r["ip"] == "203.0.113.9"]) == _LOGIN_FAIL_PER_IP_PER_WINDOW
        assert len([r for r in fails if r["ip"] == "198.51.100.4"]) == 1

        summaries = await audit.async_query(category=LOGIN_FAIL_SUPPRESSED_CATEGORY, limit=10)
        assert len(summaries) == 1
        detail = summaries[0]["detail"]
        assert detail["suppressed"] == 25
        assert detail["top_ips"][0] == {"ip": "203.0.113.9", "count": 25}
    finally:
        await audit.async_stop()


async def test_failed_logins_from_many_addresses_hit_the_total_limit(hass: HomeAssistant, tmp_path: Any) -> None:
    """Rotating addresses (an IPv6 /64, say) cannot dodge the cap."""
    audit = await _make_audit(hass, tmp_path)
    await audit.async_start()
    try:
        for index in range(_LOGIN_FAIL_TOTAL_PER_WINDOW + 40):
            audit._on_failed_login(f"2001:db8::{index:x}")
        audit._login_fail_window_start -= 61
        await audit._async_flush()
        await audit._async_flush()
        fails = await audit.async_query(category="login_fail", limit=5000)
        assert len(fails) == _LOGIN_FAIL_TOTAL_PER_WINDOW
        summaries = await audit.async_query(category=LOGIN_FAIL_SUPPRESSED_CATEGORY, limit=10)
        assert summaries[0]["detail"]["suppressed"] == 40
    finally:
        await audit.async_stop()


async def test_a_quiet_window_writes_no_summary(hass: HomeAssistant, tmp_path: Any) -> None:
    audit = await _make_audit(hass, tmp_path)
    await audit.async_start()
    try:
        audit._on_failed_login("203.0.113.9")
        audit._login_fail_window_start -= 61
        await audit._async_flush()
        assert await audit.async_query(category=LOGIN_FAIL_SUPPRESSED_CATEGORY, limit=10) == []
    finally:
        await audit.async_stop()


async def _log_on_day(audit: AuditLog, when, count: int) -> None:
    with patch("custom_components.ha_soc.audit.dt_util.utcnow", return_value=when):
        for index in range(count):
            audit.async_log(
                "service_call",
                user_id=f"user-{index}",
                domain="light",
                service="turn_on",
                detail={"padding": "x" * 400},
            )
        await audit._async_flush()


async def test_size_cap_inside_retention_is_chained_and_detected(hass: HomeAssistant, tmp_path: Any) -> None:
    audit = await _make_audit(hass, tmp_path)
    now = dt_util.utcnow()
    await _log_on_day(audit, now - timedelta(days=3), 5)
    await _log_on_day(audit, now - timedelta(days=2), 5)
    # Well under the 90-day retention, but over a tiny cap.
    audit._store.async_update_settings(audit_max_bytes=1)
    audit._last_retention = None
    audit.async_log("service_call", user_id="now", domain="light", service="turn_on")
    await audit._async_flush()
    await audit._async_flush()

    evicted = await audit.async_query(category=CAP_EVICTED_CATEGORY, limit=10)
    assert len(evicted) == 1
    detail = evicted[0]["detail"]
    assert detail["files"] == 2
    assert detail["retention_days"] == audit._store.settings["audit_retention_days"]
    assert detail["oldest_day"] == (now - timedelta(days=3)).date().isoformat()


async def test_age_expiry_alone_writes_no_cap_record(hass: HomeAssistant, tmp_path: Any) -> None:
    audit = await _make_audit(hass, tmp_path)
    now = dt_util.utcnow()
    await _log_on_day(audit, now - timedelta(days=200), 3)
    audit.async_log("service_call", user_id="now", domain="light", service="turn_on")
    await audit._async_flush()
    await audit._async_flush()
    assert await audit.async_query(category=CAP_EVICTED_CATEGORY, limit=10) == []


async def test_cap_eviction_raises_a_high_detection(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    runtime = entry.runtime_data
    runtime.audit.async_log(
        CAP_EVICTED_CATEGORY,
        detail={
            "files": 2,
            "bytes": 4096,
            "oldest_day": "2026-12-01",
            "newest_day": "2026-12-02",
            "max_bytes": 1,
            "retention_days": 90,
        },
    )
    await runtime.audit._async_flush()
    detections = await runtime.detections._rule_audit_cap_eviction(dt_util.utcnow(), [], {})
    assert len(detections) == 1
    assert detections[0]["rule_id"] == RULE_AUDIT_CAP_EVICTION
    assert detections[0]["severity"] == "high"
    assert detections[0]["detail"]["files"] == 2


def test_new_categories_have_names_and_severities() -> None:
    assert CAP_EVICTED_CATEGORY in _CEF_EVENT_NAMES and CAP_EVICTED_CATEGORY in _CEF_VERY_HIGH_9
    assert LOGIN_FAIL_SUPPRESSED_CATEGORY in _CEF_EVENT_NAMES and LOGIN_FAIL_SUPPRESSED_CATEGORY in _CEF_HIGH_7
    assert "finding_status_changed" in _CEF_EVENT_NAMES


# --- finding status changes are audited -------------------------------------


@pytest.mark.parametrize(
    ("handler", "msg_type", "table"),
    [
        (ws_scanner_set_status, "ha_soc/scanner/set_status", "scanner_findings"),
        (ws_misconfig_set_status, "ha_soc/misconfig/set_status", "misconfig_findings"),
        (ws_vulns_set_status, "ha_soc/vulns/set_status", "vuln_findings"),
    ],
)
async def test_finding_status_change_is_audited(
    hass: HomeAssistant, entry: MockConfigEntry, handler, msg_type: str, table: str
) -> None:
    runtime = entry.runtime_data
    runtime.store.async_upsert_finding(table, "f1", {"id": "f1", "status": "new", "title": "t"})
    connection = _ws_connection(is_owner=True)
    handler(hass, connection, {"id": 1, "type": msg_type, "finding_id": "f1", "status": "dismissed", "note": "known"})
    await hass.async_block_till_done()
    connection.send_result.assert_called_once_with(1, {"ok": True})

    await runtime.audit._async_flush()
    logged = await runtime.audit.async_query(category="finding_status_changed", limit=5)
    assert logged[0]["user_id"] == "owner1"
    assert logged[0]["detail"] == {
        "table": table,
        "finding_id": "f1",
        "old_status": "new",
        "new_status": "dismissed",
        "note": "known",
    }


@pytest.mark.parametrize(
    ("handler", "msg_type"),
    [
        (ws_scanner_set_status, "ha_soc/scanner/set_status"),
        (ws_misconfig_set_status, "ha_soc/misconfig/set_status"),
        (ws_vulns_set_status, "ha_soc/vulns/set_status"),
    ],
)
async def test_unknown_finding_is_not_found(hass: HomeAssistant, entry: MockConfigEntry, handler, msg_type: str) -> None:
    connection = _ws_connection(is_owner=True)
    handler(hass, connection, {"id": 1, "type": msg_type, "finding_id": "nope", "status": "dismissed"})
    await hass.async_block_till_done()
    assert connection.send_error.call_args[0][1] == "not_found"
    connection.send_result.assert_not_called()


# --- syslog receiver ---------------------------------------------------------


def _structured_data_bomb(count: int = 30000) -> str:
    return "<1>1 - - - - - " + "[]" * count


def _parse(which: str, line: str) -> dict:
    # The two copies differ only in how the receipt time is passed.
    if which == "core":
        return core_parse_syslog_line(line, receipt_time=dt_util.utcnow())
    return _probe_receiver().parse_syslog_line(line, dt_util.utcnow())


@pytest.mark.parametrize("parse", ["core", "probe"])
def test_structured_data_parse_is_linear(parse: str) -> None:
    started = time.monotonic()
    entry = _parse(parse, _structured_data_bomb())
    assert time.monotonic() - started < 2
    assert entry["format"] == "rfc5424"


@pytest.mark.parametrize("parse", ["core", "probe"])
def test_structured_data_is_still_stripped(parse: str) -> None:
    line = '<165>1 2026-12-04T10:00:00Z host app 1 ID47 [ex@1 a="1"] [ex@2 b="[x]"]  hello there'
    assert _parse(parse, line)["message"] == "hello there"


def test_probe_limiter_caps_one_sender_and_spares_others() -> None:
    module = _probe_receiver()
    limiter = module._SourceLimiter(rate=1.0, burst=5.0)
    allowed = sum(limiter.allow("10.0.0.5", 100.0) for _ in range(50))
    assert allowed == 5
    assert limiter.allow("10.0.0.6", 100.0) is True
    # Refills at the configured rate.
    assert limiter.allow("10.0.0.5", 102.0) is True


def test_probe_limiter_table_is_bounded() -> None:
    module = _probe_receiver()
    limiter = module._SourceLimiter(max_sources=3)
    for index in range(10):
        limiter.allow(f"10.0.0.{index}", 1.0)
    assert len(limiter._buckets) == 3


def _datagram(module, data: bytes, addr: tuple[str, int], accepts: set[str]):
    import collections

    buffer = collections.deque(maxlen=2)
    counters = {"rate_limited": 0, "overflow": 0}
    protocol = module._SyslogProtocol(buffer, counters, accepts)
    protocol.datagram_received(data, addr)
    return buffer, counters, protocol


def test_probe_records_the_sender_address_only_when_accepted() -> None:
    module = _probe_receiver()
    line = b"<13>Dec  4 10:00:00 claimed-host app: hi"
    buffer, _, _ = _datagram(module, line, ("198.51.100.50", 514), {"source_ip"})
    assert buffer[0]["source_ip"] == "198.51.100.50"
    assert buffer[0]["hostname"] == "claimed-host"
    buffer, _, _ = _datagram(module, line, ("198.51.100.50", 514), set())
    assert "source_ip" not in buffer[0]


def test_probe_counts_buffer_overflow_and_truncates_datagrams() -> None:
    module = _probe_receiver()
    buffer, counters, protocol = _datagram(module, b"x" * 70000, ("10.0.0.1", 514), set())
    assert len(buffer[0]["message"]) <= module.MESSAGE_MAX
    protocol.datagram_received(b"two", ("10.0.0.1", 514))
    protocol.datagram_received(b"three", ("10.0.0.1", 514))
    assert counters["overflow"] == 1


async def test_core_offers_the_new_fields_and_accepts_them() -> None:
    config = await async_config_for_probe({})
    assert set(config["accepts"]) == {"source_ip", "dropped"}
    base = await async_config_for_probe({})
    assert base["generation"] == config["generation"]
    INGEST_SERVICE_SCHEMA(
        {
            "probe_secret": "s",
            "syslog_entries": [
                {"format": "raw", "timestamp": "t", "message": "m", "source_ip": "fe80::1"}
            ],
            "syslog_receiver_status": {"enabled": True, "running": True, "dropped": 7},
        }
    )


def test_probe_drops_root_after_binding(monkeypatch) -> None:
    module = _probe_receiver()
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module.os, "setgroups", lambda groups: calls.append(("setgroups", groups)))
    monkeypatch.setattr(module.os, "setgid", lambda gid: calls.append(("setgid", gid)))
    monkeypatch.setattr(module.os, "setuid", lambda uid: calls.append(("setuid", uid)))
    assert module._drop_privileges() is True
    assert [name for name, _ in calls] == ["setgroups", "setgid", "setuid"]
    monkeypatch.setattr(module.os, "geteuid", lambda: 65534)
    assert module._drop_privileges() is False


def test_ingest_schema_still_rejects_unknown_entry_keys() -> None:
    import voluptuous as vol

    with pytest.raises(vol.Invalid):
        INGEST_SERVICE_SCHEMA(
            {"probe_secret": "s", "syslog_entries": [{"format": "raw", "timestamp": "t", "message": "m", "x": 1}]}
        )

