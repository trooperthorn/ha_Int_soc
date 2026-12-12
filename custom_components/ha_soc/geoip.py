"""Offline IP-to-country lookup and the owner-only origins summary.

The country of a public address comes from DB-IP's IP-to-Country Lite
database (CC BY 4.0, monthly, no account). The owner turns the lookup on in
Settings and asks for the download; nothing is fetched before that, and no
address is ever sent anywhere: only the public monthly file is downloaded.
The CSV is parsed once into a packed IPv4 range table under
``<config>/ha_soc/`` (mode 0600), which later starts read instead of parsing
again. Countries are worked out when the summary is asked for and are never
stored on detections, audit records or events.

The summary returns country codes and counts per layer (successful logins,
failed logins, UniFi threats), never an address. Design and privacy rules:
docs/decisions.md, "Login and threat origins".
"""
from __future__ import annotations

import asyncio
from array import array
from bisect import bisect_right
from datetime import datetime, timedelta
import gzip
import io
import ipaddress
import json
import logging
import os
import re
import struct
import sys
from typing import Any
import zlib

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import homeassistant.util.dt as dt_util

from .const import CONF_GEO_LOOKUP_ENABLED, DEFAULT_GEO_LOOKUP_ENABLED
from .store import HaSocData

_LOGGER = logging.getLogger(__name__)

# The month-stamped Lite file, for example dbip-country-lite-2026-12.csv.gz.
DOWNLOAD_URL = "https://download.db-ip.com/free/dbip-country-lite-{month}.csv.gz"
DOWNLOAD_TIMEOUT_SECONDS = 120
# The 2026-12 file is 4.5 MB compressed and about 30 MB unpacked.
MAX_DOWNLOAD_BYTES = 16 * 1024 * 1024
MAX_CSV_BYTES = 96 * 1024 * 1024
# A real file has hundreds of thousands of IPv4 ranges; far fewer means a
# truncated or wrong file, which is refused rather than half-used.
MIN_RANGES = 50_000

DATABASE_DIR = "ha_soc"
DATABASE_FILENAME = "geoip-country-ipv4.bin"
ATTRIBUTION = "IP geolocation by DB-IP"
ATTRIBUTION_URL = "https://db-ip.com"

_MAGIC = b"HSGEO1\n"
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
# DB-IP's code for unassigned or reserved space: treated as unlocated.
_UNKNOWN_COUNTRY = "ZZ"
_READ_CHUNK = 64 * 1024

SUMMARY_DAYS = (30, 90)
_AUDIT_QUERY_LIMIT = 5000


class GeoDatabaseError(Exception):
    """A refused update or an unusable file; ``code`` is the WebSocket error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _array(typecode: str, data: bytes = b"") -> array:
    values = array(typecode)
    values.frombytes(data)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def _little_endian(values: array) -> bytes:
    if sys.byteorder == "big":
        values = array(values.typecode, values)
        values.byteswap()
    return values.tobytes()


class CountryTable:
    """Sorted, non-overlapping IPv4 ranges, each with an ISO country code."""

    def __init__(
        self,
        starts: array,
        ends: array,
        index: array,
        countries: list[str],
        meta: dict[str, Any] | None = None,
    ) -> None:
        self._starts = starts
        self._ends = ends
        self._index = index
        self._countries = countries
        self.meta: dict[str, Any] = meta or {}

    @property
    def ranges(self) -> int:
        return len(self._starts)

    def lookup(self, address: str) -> str | None:
        """The country of one IPv4 address, or None when it is not in the table."""
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return None
        if ip.version != 4:
            return None
        value = int(ip)
        position = bisect_right(self._starts, value) - 1
        if position < 0 or value > self._ends[position]:
            return None
        return self._countries[self._index[position]]

    def to_bytes(self) -> bytes:
        header = json.dumps(
            {"countries": self._countries, "ranges": self.ranges, **self.meta}
        ).encode()
        return b"".join(
            (
                _MAGIC,
                struct.pack("<I", len(header)),
                header,
                _little_endian(self._starts),
                _little_endian(self._ends),
                self._index.tobytes(),
            )
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> CountryTable:
        if not data.startswith(_MAGIC):
            raise GeoDatabaseError("invalid_file", "Not a packed country table.")
        offset = len(_MAGIC)
        try:
            (length,) = struct.unpack_from("<I", data, offset)
            header = json.loads(data[offset + 4 : offset + 4 + length])
            count = int(header.pop("ranges"))
            countries = [str(code) for code in header.pop("countries")]
        except (struct.error, ValueError, KeyError, TypeError) as err:
            raise GeoDatabaseError("invalid_file", "The packed table header is unreadable.") from err
        offset += 4 + length
        width = count * 4
        if len(data) != offset + 2 * width + count:
            raise GeoDatabaseError("invalid_file", "The packed table is truncated.")
        starts = _array("I", data[offset : offset + width])
        ends = _array("I", data[offset + width : offset + 2 * width])
        index = _array("B", data[offset + 2 * width :])
        if index and max(index) >= len(countries):
            raise GeoDatabaseError("invalid_file", "The packed table has a bad country index.")
        return cls(starts, ends, index, countries, header)


def _gunzip_capped(raw: bytes) -> bytes:
    out = io.BytesIO()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as unpacked:
            while chunk := unpacked.read(_READ_CHUNK):
                out.write(chunk)
                if out.tell() > MAX_CSV_BYTES:
                    raise GeoDatabaseError("too_large", "The unpacked database is larger than allowed.")
    except (OSError, EOFError, zlib.error) as err:
        raise GeoDatabaseError("invalid_file", "The download is not a gzip file.") from err
    return out.getvalue()


def parse_country_csv(raw_gz: bytes, *, min_ranges: int | None = None) -> CountryTable:
    """Parse DB-IP's gzipped ``start,end,country`` CSV into an IPv4 table.

    Sync and CPU-bound: run it in the executor. Any malformed row refuses the
    whole file, so a damaged download never yields a partly wrong table.
    IPv6 rows and ``ZZ`` rows are skipped.
    """
    if min_ranges is None:
        min_ranges = MIN_RANGES
    text = _gunzip_capped(raw_gz)
    starts, ends, index = array("I"), array("I"), array("B")
    if starts.itemsize != 4:
        raise GeoDatabaseError("invalid_file", "This platform has no 32-bit array type.")
    countries: list[str] = []
    positions: dict[str, int] = {}
    previous_end = -1
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        fields = line.decode("ascii", errors="replace").strip().split(",")
        try:
            if len(fields) != 3:
                raise ValueError("expected three fields")
            first = ipaddress.ip_address(fields[0])
            last = ipaddress.ip_address(fields[1])
            code = fields[2]
            if first.version != last.version or not _COUNTRY_RE.match(code):
                raise ValueError("bad address pair or country")
            if first.version == 6:
                continue
            start, end = int(first), int(last)
            if start > end or start <= previous_end:
                raise ValueError("ranges out of order")
        except ValueError as err:
            # No field text in the message: it would quote an address.
            raise GeoDatabaseError("invalid_file", f"Row {number} is malformed.") from err
        previous_end = end
        if code == _UNKNOWN_COUNTRY:
            continue
        if code not in positions:
            positions[code] = len(countries)
            countries.append(code)
        starts.append(start)
        ends.append(end)
        index.append(positions[code])
    if len(starts) < min_ranges:
        raise GeoDatabaseError(
            "invalid_file", f"The file has {len(starts)} located IPv4 ranges, fewer than expected."
        )
    return CountryTable(starts, ends, index, countries)


def _write_private_sync(path: str, data: bytes) -> None:
    """Write ``data`` atomically with mode 0600 in a 0700 directory."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    os.chmod(directory, 0o700)
    tmp_path = f"{path}.tmp"
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _read_table_sync(path: str) -> CountryTable | None:
    try:
        with open(path, "rb") as file:
            data = file.read()
    except FileNotFoundError:
        return None
    return CountryTable.from_bytes(data)


def _months(now: datetime) -> list[str]:
    """This month, then last month: a new file can appear a day or two late."""
    previous = now.replace(day=1) - timedelta(days=1)
    return [now.strftime("%Y-%m"), previous.strftime("%Y-%m")]


class GeoCountryDatabase:
    """The owner-enabled country table: download, load and lookup."""

    def __init__(self, hass: HomeAssistant, store: HaSocData) -> None:
        self.hass = hass
        self._store = store
        self._path = hass.config.path(DATABASE_DIR, DATABASE_FILENAME)
        self._table: CountryTable | None = None
        self._loaded = False
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self._store.settings.get(CONF_GEO_LOOKUP_ENABLED, DEFAULT_GEO_LOOKUP_ENABLED))

    async def _async_ensure_loaded(self) -> CountryTable | None:
        # Under the lock: a second caller waits for the first read instead of seeing
        # no table, and a read never lands after an update has installed a newer one.
        async with self._lock:
            if not self._loaded:
                try:
                    self._table = await self.hass.async_add_executor_job(_read_table_sync, self._path)
                except (OSError, GeoDatabaseError) as err:
                    _LOGGER.warning(
                        "HA SOC: the country database could not be read (%s)", type(err).__name__
                    )
                    self._table = None
                self._loaded = True
        return self._table

    async def async_status(self) -> dict[str, Any]:
        table = await self._async_ensure_loaded()
        meta = table.meta if table else {}
        return {
            "enabled": self.enabled,
            "available": table is not None,
            "month": meta.get("month"),
            "updated_at": meta.get("updated_at"),
            "ranges": table.ranges if table else 0,
            "attribution": ATTRIBUTION,
            "attribution_url": ATTRIBUTION_URL,
        }

    async def _async_download(self, url: str) -> bytes | None:
        """The file at ``url``, or None when that month is not published."""
        session = async_get_clientsession(self.hass)
        try:
            async with asyncio.timeout(DOWNLOAD_TIMEOUT_SECONDS):
                async with session.get(url, allow_redirects=False) as response:
                    if response.status == 404:
                        return None
                    if response.status != 200:
                        raise GeoDatabaseError(
                            "download_failed", f"The download returned HTTP {response.status}."
                        )
                    stream = response.content
                    body = bytearray()
                    async for chunk in stream.iter_chunked(_READ_CHUNK):
                        body.extend(chunk)
                        if len(body) > MAX_DOWNLOAD_BYTES:
                            raise GeoDatabaseError("too_large", "The download is larger than allowed.")
                    return bytes(body)
        except TimeoutError as err:
            raise GeoDatabaseError("download_failed", "The download timed out.") from err
        except aiohttp.ClientError as err:
            raise GeoDatabaseError(
                "download_failed", f"The download failed ({type(err).__name__})."
            ) from err

    async def async_update(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Download and install this month's file, or last month's when this
        month's is not out yet. Owner-triggered only; refused while the
        setting is off."""
        if not self.enabled:
            raise GeoDatabaseError("disabled", "Turn on the country lookup in Settings first.")
        now = now or dt_util.utcnow()
        async with self._lock:
            for month in _months(now):
                raw = await self._async_download(DOWNLOAD_URL.format(month=month))
                if raw is None:
                    continue
                table = await self.hass.async_add_executor_job(parse_country_csv, raw)
                table.meta = {"month": month, "updated_at": dt_util.utcnow().isoformat()}
                try:
                    await self.hass.async_add_executor_job(
                        _write_private_sync, self._path, table.to_bytes()
                    )
                except OSError as err:
                    raise GeoDatabaseError(
                        "write_failed", f"The database file could not be saved ({type(err).__name__})."
                    ) from err
                self._table, self._loaded = table, True
                break
            else:
                raise GeoDatabaseError(
                    "download_failed", "No database file is published for this or last month."
                )
        return await self.async_status()

    async def async_lookup_many(self, addresses: list[str]) -> dict[str, str | None]:
        """Country per address; every value is None while the lookup is off."""
        table = await self._async_ensure_loaded() if self.enabled else None
        return {address: table.lookup(address) if table else None for address in addresses}


# Origins summary -------------------------------------------------------------


def _public(address: Any) -> bool | None:
    """True for a public address, False for a local one, None for no address."""
    if not address:
        return None
    try:
        return ipaddress.ip_address(str(address)).is_global
    except ValueError:
        return None


def _day(value: Any) -> str | None:
    parsed = dt_util.parse_datetime(str(value)) if value else None
    return dt_util.as_utc(parsed).date().isoformat() if parsed else None


class _Layer:
    """One layer's counting: keys are deduplicated before they are counted."""

    def __init__(self, unit: str) -> None:
        self.unit = unit
        self.keys: set[tuple] = set()
        self.events: list[tuple[str, str | None]] = []
        self.local = 0

    def add(self, address: Any, key: tuple, country: str | None = None) -> None:
        public = _public(address)
        if public is None:
            return
        if not public:
            if key not in self.keys:
                self.keys.add(key)
                self.local += 1
            return
        if self.unit == "events":
            self.events.append((str(address), country))
        elif key not in self.keys:
            self.keys.add(key)
            self.events.append((str(address), country))

    def result(self, countries: dict[str, str | None]) -> dict[str, Any]:
        counts: dict[str, int] = {}
        unlocated = 0
        for address, own in self.events:
            code = own or countries.get(address)
            if code:
                counts[code] = counts.get(code, 0) + 1
            else:
                unlocated += 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return {
            "unit": self.unit,
            "countries": [{"country": code, "count": count} for code, count in ranked],
            "unlocated": unlocated,
            "local": self.local,
            "total": len(self.events) + self.local,
        }


def _unifi_country(value: Any) -> str | None:
    code = str(value or "").strip().upper()
    return code if _COUNTRY_RE.match(code) and code != _UNKNOWN_COUNTRY else None


async def async_build_summary(runtime: Any, *, days: int) -> dict[str, Any]:
    """Country counts per layer over the last ``days``. Never returns an address.

    Successful logins: distinct (user, address, day) from new_ip_login
    detections and login_ok audit records that created a token (a refresh is
    not a sign-in). Failed logins: distinct (address, day) from login_fail
    audit records, the per-address counts in login_fail_suppressed summaries,
    and brute_force_ip detections, so one attacker-day is counted once.
    Threats: UniFi threat events on their external side, not ignored; the
    controller's own country is used first.
    """
    now = dt_util.utcnow()
    since = now - timedelta(days=days)
    since_iso = since.isoformat()
    ok, failed, threats = _Layer("address_days"), _Layer("address_days"), _Layer("events")

    for detection in list(runtime.store.data["detections"].values()):
        seen = detection.get("last_seen") or detection.get("ts")
        parsed = dt_util.parse_datetime(str(seen)) if seen else None
        if parsed is None or dt_util.as_utc(parsed) < since:
            continue
        day, ip = _day(seen), detection.get("ip")
        if detection.get("rule_id") == "new_ip_login":
            ok.add(ip, (detection.get("user_id"), ip, day))
        elif detection.get("rule_id") == "brute_force_ip":
            failed.add(ip, (ip, day))

    # The filters run inside the audit scan, so token refreshes (a login_ok record every
    # half hour per open session) and repeats of one failing address on one day never
    # use up the limit. Only a limit reached on distinct rows truncates the answer.
    audit = runtime.audit
    truncated = False

    def first_per(key: Any) -> Any:
        seen: set[tuple] = set()

        def keep(record: dict[str, Any]) -> bool:
            value = key(record)
            if value is None or value in seen:
                return False
            seen.add(value)
            return True

        return keep

    def sign_in_key(record: dict[str, Any]) -> tuple | None:
        if not (record.get("detail") or {}).get("new_token"):
            return None
        return (record.get("user_id"), record.get("ip"), _day(record.get("ts")))

    def failure_key(record: dict[str, Any]) -> tuple:
        return (record.get("ip"), _day(record.get("ts")))

    for category, where, layer, key in (
        ("login_ok", first_per(sign_in_key), ok, sign_in_key),
        ("login_fail", first_per(failure_key), failed, failure_key),
    ):
        records = await audit.async_query(
            since=since, category=category, limit=_AUDIT_QUERY_LIMIT, where=where
        )
        truncated |= len(records) >= _AUDIT_QUERY_LIMIT
        for record in records:
            layer.add(record.get("ip"), key(record))
    suppressed = await audit.async_query(
        since=since, category="login_fail_suppressed", limit=_AUDIT_QUERY_LIMIT
    )
    truncated |= len(suppressed) >= _AUDIT_QUERY_LIMIT
    for record in suppressed:
        day = _day(record.get("ts"))
        for entry in (record.get("detail") or {}).get("top_ips") or []:
            if isinstance(entry, dict):
                failed.add(entry.get("ip"), (entry.get("ip"), day))

    since_ms = int(since.timestamp() * 1000)
    for row in list(runtime.unifi_history.state.get("threats") or []):
        if row.get("ignored") or int(row.get("ts") or 0) < since_ms:
            continue
        src, dst = row.get("src") or {}, row.get("dst") or {}
        # The external side: the source of an inbound event, the destination
        # of an outbound one.
        side = src if _public(src.get("ip")) else dst
        threats.add(side.get("ip"), (row.get("id"),), _unifi_country(side.get("country")))

    addresses = sorted({address for layer in (ok, failed, threats) for address, _ in layer.events})
    countries = await runtime.geoip.async_lookup_many(addresses)
    database = await runtime.geoip.async_status()
    return {
        "days": days,
        "since": since_iso,
        "lookup_enabled": database["enabled"],
        "database": database,
        # True when an audit query reached its limit: older records in the window are missing.
        "truncated": truncated,
        "layers": {
            "logins_ok": ok.result(countries),
            "logins_failed": failed.result(countries),
            "threats": threats.result(countries),
        },
    }
