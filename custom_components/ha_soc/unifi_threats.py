"""UniFi threat events: the one private controller route HA SOC reads.

The Integration API has no threat, IPS, alarm or event route (all 44 paths of
the Network 10.4.57 specification were searched; docs/UNIFI-LOCAL-API-CONTRACT.md).
The controller's own UI reads Suricata alerts and blocks through its private
v2 ``traffic-flows`` route, which carries the signature, category and risk
that the gateway's ``ace.alert`` rows do not. This module reads that route,
read-only, with the Network read key, and nothing else private.

When the console refuses the route (401, 403 or 404: the key may not be
accepted there, or the release has no such route), it falls back to the
read-only Device SSH ``ips_block_log`` command when the owner has enabled
SSH collection, rate-limited so the background monitor does not open a
session every cycle. Those rows are blocks only and carry no signature; the
result says so with ``source`` and ``degraded``.

The wire shapes were taken from the request and response handling in
Crosstalk Solutions' unifi-toolkit (MIT) and are reimplemented here; see
docs/decisions.md, "UniFi threat events", for what is verified and what is not.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant

from . import ssh_devices, unifi
from .const import (
    CONF_SSH_COLLECTION_ENABLED,
    CONF_SSH_USERNAME,
    DEFAULT_SSH_COLLECTION_ENABLED,
    UNIFI_NETWORK_V2_PATH,
)
from .secrets_store import HaSocSecretStore
from .store import HaSocData
from .unifi import UniFiError, _Conn

_LOGGER = logging.getLogger(__name__)

# The only v2 route this project calls. The contract test asserts it.
TRAFFIC_FLOWS_ROUTE = "traffic-flows"

_PAGE_SIZE = 100
_MAX_PAGES = 10
# Statuses that mean "this release does not take the filtered body": switch to
# the older limit/offset body and remember the choice for the host.
_BODY_REJECTED = frozenset({400, 405, 422})
# Statuses that mean "this key may not use the route" or "there is no route".
_ROUTE_REFUSED = frozenset({401, 403, 404})
# After a refusal, the v2 route is tried again after this long.
_V2_RETRY_SECONDS = 3600
# The SSH fallback opens at most one session per this many seconds.
SSH_MIN_INTERVAL_SECONDS = 300

SOURCE_V2 = "v2"
SOURCE_SSH = "ssh"

# Every filter key the filtered body carries, sent empty so nothing but the
# policy type and the time window narrows the result.
_EMPTY_FILTERS = (
    "risk", "action", "direction", "protocol", "policy", "service",
    "source_host", "source_mac", "source_ip", "source_port", "source_network_id",
    "source_domain", "source_zone_id", "source_region",
    "destination_host", "destination_mac", "destination_ip", "destination_port",
    "destination_network_id", "destination_domain", "destination_zone_id",
    "destination_region", "in_network_id", "out_network_id", "next_ai_query",
    "except_for",
)

_SITE_REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAC_RE = re.compile(r"(?i)^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")

_SEVERITIES = ("high", "medium", "low")
_SSH_SEVERITY = {"VERY_HIGH": "high", "HIGH": "high", "MEDIUM": "medium", "LOW": "low", "VERY_LOW": "low"}
_ACTIONS = {"allowed": "alert", "alert": "alert", "blocked": "block", "dropped": "block", "rejected": "block", "block": "block"}


@dataclass
class ThreatFetch:
    """One read of the threat source.

    rows: normalized events, oldest first.
    source: SOURCE_V2, SOURCE_SSH, or None when nothing could be read.
    degraded: True when the rows came from the SSH fallback (blocks only, no
      signature), so the panel can say the picture is partial.
    truncated: the page ceiling stopped the read with more rows waiting.
    error: why the read failed or fell back; None on a clean v2 read.
    """

    rows: list[dict[str, Any]] = field(default_factory=list)
    source: str | None = None
    degraded: bool = False
    truncated: bool = False
    error: str | None = None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _millis(value: Any) -> int | None:
    """Epoch milliseconds from a value that may be seconds or milliseconds."""
    number = _int(value)
    if number is None or number <= 0:
        return None
    # Ten digits is seconds until the year 2286; milliseconds have thirteen.
    return number * 1000 if number < 10**11 else number


def _address(value: Any) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(str(value)))
    except ValueError:
        return None


def _mac(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    return text if _MAC_RE.match(text) else None


def _endpoint(value: Any) -> dict[str, Any]:
    side = value if isinstance(value, dict) else {}
    country = side.get("region") or side.get("country")
    return {
        "ip": _address(side.get("ip")),
        "port": _int(side.get("port")),
        "mac": _mac(side.get("mac")),
        # The v2 "region" field holds the ISO country code.
        "country": str(country)[:8] if country else None,
    }


def normalize_flow(event: Any) -> dict[str, Any] | None:
    """One v2 traffic-flow record as a threat row, or None for a record that
    is not an IPS event or has no usable time."""
    if not isinstance(event, dict):
        return None
    ips = event.get("ips")
    if not isinstance(ips, dict) or not ips:
        return None
    ts = _millis(event.get("time") or event.get("timestamp"))
    if ts is None:
        return None
    src = _endpoint(event.get("source"))
    dst = _endpoint(event.get("destination"))
    raw_id = event.get("id") or event.get("_id")
    row_id = str(raw_id) if raw_id else f"{ts}-{src['ip']}-{dst['ip']}-{src['port']}-{dst['port']}"
    risk = str(event.get("risk") or "").lower()
    action = _ACTIONS.get(str(event.get("action") or "").lower(), "unknown")
    inbound = event.get("in")
    interface = inbound.get("network_name") if isinstance(inbound, dict) else inbound
    signature_id = _int(ips.get("signature_id"))
    return {
        "id": row_id[:128],
        "ts": ts,
        "severity": risk if risk in _SEVERITIES else "unknown",
        "action": action,
        "signature": _text(ips.get("advanced_information") or ips.get("signature")),
        "signature_id": signature_id,
        "category": _text(ips.get("category_name") or ips.get("ips_category")),
        "src": src,
        "dst": dst,
        "proto": _text(event.get("protocol")),
        "service": _text(event.get("service")),
        "interface": _text(interface),
        "source": SOURCE_V2,
    }


def _text(value: Any, limit: int = 256) -> str | None:
    if value in (None, ""):
        return None
    return str(value)[:limit]


def normalize_block_row(row: Any) -> dict[str, Any] | None:
    """One parsed SSH ``ips_block_log`` row (unifi_ips.parse_block_log) as a
    threat row. Firewall-policy blocks are not threats and are skipped."""
    if not isinstance(row, dict) or row.get("kind") != "threat":
        return None
    when = row.get("time")
    try:
        ts = int(datetime.fromisoformat(str(when)).timestamp() * 1000) if when else None
    except ValueError:
        ts = None
    if ts is None:
        return None
    src = row.get("source") if isinstance(row.get("source"), dict) else {}
    dst = row.get("destination") if isinstance(row.get("destination"), dict) else {}
    return {
        "id": f"ssh-{row.get('id') or ts}"[:128],
        "ts": ts,
        "severity": _SSH_SEVERITY.get(str(row.get("severity") or "").upper(), "unknown"),
        "action": "block",
        # The gateway does not persist the Suricata signature on this release.
        "signature": None,
        "signature_id": None,
        "category": _text(row.get("key")),
        "src": {"ip": _address(src.get("address")), "port": None, "mac": _mac(src.get("mac")), "country": None},
        "dst": {"ip": _address(dst.get("address")), "port": None, "mac": _mac(dst.get("mac")), "country": None},
        "proto": None,
        "service": None,
        "interface": None,
        "source": SOURCE_SSH,
    }


def _filtered_body(since_ms: int, until_ms: int, page: int) -> dict[str, Any]:
    body: dict[str, Any] = {
        "timestampFrom": since_ms,
        "timestampTo": until_ms,
        "pageNumber": page,
        "pageSize": _PAGE_SIZE,
        "skip_count": False,
        "policy_type": ["INTRUSION_PREVENTION"],
        "search_text": "",
    }
    for key in _EMPTY_FILTERS:
        body[key] = []
    return body


def _flows(payload: Any) -> list[Any]:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return data
    if isinstance(payload, list):
        return payload
    return []


class UniFiThreatReader:
    """Reads threat events for one console, remembering per host which body
    form the route takes and when it last refused, so a refusal does not cost
    a failing request every cycle."""

    def __init__(self) -> None:
        self._offset_form: set[str] = set()
        self._refused_until: dict[str, float] = {}
        self._last_ssh: dict[str, float] = {}

    async def async_fetch(
        self,
        hass: HomeAssistant,
        store: HaSocData,
        secrets: HaSocSecretStore,
        since_ms: int,
        until_ms: int,
    ) -> ThreatFetch:
        """Threat rows with since_ms <= ts <= until_ms. Never raises."""
        try:
            conn = await unifi._network_conn(store, secrets)
        except UniFiError as err:
            return ThreatFetch(error=str(err))
        if conn is None:
            return ThreatFetch(error="UniFi Network is not configured")

        refusal: str | None = None
        now = time.monotonic()
        if self._refused_until.get(conn.host, 0.0) <= now:
            try:
                return await self._fetch_v2(hass, conn, since_ms, until_ms)
            except UniFiError as err:
                if err.status not in _ROUTE_REFUSED:
                    return ThreatFetch(error=str(err))
                self._refused_until[conn.host] = now + _V2_RETRY_SECONDS
                refusal = f"The console refused the threat-events route ({err.status})."
                _LOGGER.info("UniFi v2 traffic-flows refused (%s); using the SSH block log", err.status)
            except Exception as err:  # noqa: BLE001 - the monitor must keep running
                _LOGGER.exception("Unexpected error reading UniFi threat events")
                return ThreatFetch(error=f"Unexpected error: {err}")
        else:
            refusal = "The console refused the threat-events route; retrying it hourly."

        fetch = await self._fetch_ssh(hass, store, secrets, since_ms, until_ms)
        fetch.error = " ".join(part for part in (refusal, fetch.error) if part) or None
        return fetch

    async def _fetch_v2(
        self, hass: HomeAssistant, conn: _Conn, since_ms: int, until_ms: int
    ) -> ThreatFetch:
        site = await unifi._resolve_site(hass, conn)
        reference = site.reference or "default"
        if not _SITE_REF_RE.match(reference):
            raise UniFiError("The console reported a site name that is not a plain token.")
        v2 = _Conn(
            host=conn.host,
            api_key=conn.api_key,
            verify_ssl=conn.verify_ssl,
            base_path=f"{UNIFI_NETWORK_V2_PATH}/{reference}",
        )
        path = f"/{TRAFFIC_FLOWS_ROUTE}"
        if conn.host not in self._offset_form:
            try:
                return await self._filtered(hass, v2, path, since_ms, until_ms)
            except UniFiError as err:
                if err.status not in _BODY_REJECTED:
                    raise
                self._offset_form.add(conn.host)
        return await self._offset(hass, v2, path, since_ms, until_ms)

    async def _filtered(
        self, hass: HomeAssistant, conn: _Conn, path: str, since_ms: int, until_ms: int
    ) -> ThreatFetch:
        out = ThreatFetch(source=SOURCE_V2)
        seen: set[str] = set()
        for page in range(_MAX_PAGES):
            payload = await unifi._request(hass, conn, "POST", path, _filtered_body(since_ms, until_ms, page))
            flows = _flows(payload)
            for flow in flows:
                row = normalize_flow(flow)
                if row and row["id"] not in seen and since_ms <= row["ts"] <= until_ms:
                    seen.add(row["id"])
                    out.rows.append(row)
            if len(flows) < _PAGE_SIZE:
                break
        else:
            out.truncated = True
        out.rows.sort(key=lambda r: r["ts"])
        return out

    async def _offset(
        self, hass: HomeAssistant, conn: _Conn, path: str, since_ms: int, until_ms: int
    ) -> ThreatFetch:
        """The older body: a fixed 24-hour window paged by has_next. The time
        filter is applied here because this form ignores timestamps."""
        out = ThreatFetch(source=SOURCE_V2)
        seen: set[str] = set()
        offset = 0
        for _page in range(_MAX_PAGES):
            payload = await unifi._request(
                hass, conn, "POST", path, {"limit": _PAGE_SIZE, "offset": offset, "timeRange": "24h"}
            )
            flows = _flows(payload)
            for flow in flows:
                row = normalize_flow(flow)
                if row and row["id"] not in seen and since_ms <= row["ts"] <= until_ms:
                    seen.add(row["id"])
                    out.rows.append(row)
            has_next = isinstance(payload, dict) and bool(payload.get("has_next"))
            if not flows or not has_next:
                break
            offset += len(flows)
        else:
            out.truncated = True
        out.rows.sort(key=lambda r: r["ts"])
        return out

    async def _fetch_ssh(
        self,
        hass: HomeAssistant,
        store: HaSocData,
        secrets: HaSocSecretStore,
        since_ms: int,
        until_ms: int,
    ) -> ThreatFetch:
        settings = store.settings
        if not settings.get(CONF_SSH_COLLECTION_ENABLED, DEFAULT_SSH_COLLECTION_ENABLED):
            return ThreatFetch(error="Device SSH collection is off, so there is no fallback source.")
        posture = ssh_devices.ips_posture(store) or {}
        host = posture.get("host")
        username = settings.get(CONF_SSH_USERNAME)
        if not host or not username:
            return ThreatFetch(
                error="Run the Threat Management posture over Device SSH once so HA SOC knows the gateway."
            )
        now = time.monotonic()
        if now - self._last_ssh.get(host, -SSH_MIN_INTERVAL_SECONDS) < SSH_MIN_INTERVAL_SECONDS:
            return ThreatFetch(source=SOURCE_SSH, degraded=True)
        self._last_ssh[host] = now
        try:
            run = await ssh_devices.async_run_commands(
                hass, store, secrets, host, ["ips_block_log"], username=username
            )
        except ssh_devices.SshDeviceError as err:
            return ThreatFetch(source=SOURCE_SSH, degraded=True, error=str(err))
        results = run.get("results") or []
        analysis = results[0].get("analysis") if results else None
        rows = analysis.get("rows") if isinstance(analysis, dict) else None
        out = ThreatFetch(source=SOURCE_SSH, degraded=True)
        for raw in rows or []:
            row = normalize_block_row(raw)
            if row and since_ms <= row["ts"] <= until_ms:
                out.rows.append(row)
        out.rows.sort(key=lambda r: r["ts"])
        return out
