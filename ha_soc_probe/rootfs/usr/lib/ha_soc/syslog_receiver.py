#!/usr/bin/env python3
"""Syslog RECEIVER for the HA SOC Probe. Stdlib only.

Long-running companion to netscan.py's one-shot-cycle design: this process
stays up for the life of the s6 service. It periodically polls Core (the
same poll/apply pattern as ha_soc_probe_snmp's `run` script) for the
owner-controlled enabled flag and listen port, runs (or stops) an asyncio
UDP syslog listener accordingly, parses each received line with the same
best-effort RFC 3164/5424 logic as the Core-side
custom_components/ha_soc/syslog_receiver.py module (duplicated here rather
than imported, since the Probe container has no access to the Core add-on's
Python package), buffers entries in a bounded in-memory deque (drop-oldest
on overflow -- Core is only pushed to periodically, not continuously, so
bursts must not grow this process's memory without bound), and periodically
POSTs a batch to Core via ingest_probe_result alongside status, the same
Supervisor-proxied, probe-secret-authenticated call every other Probe
service uses.

UDP only this phase; see docs/security.md's syslog receiver section for the
documented TCP/TLS follow-up.
"""
from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

SCANNER_VERSION = "syslog_receiver/1.0"

POLL_INTERVAL_SECONDS = 30
BATCH_INTERVAL_SECONDS = 10
BATCH_MAX = 200
BUFFER_MAX = 2000
MESSAGE_MAX = 4096
FIELD_MAX = 255
# Anything past a parsed entry's bounds is discarded anyway; RFC 5424
# section 6.1 only requires receivers to accept 480 octets.
DATAGRAM_MAX = 8192
SOURCE_IP_MAX = 45
# Per-sender flood limit. Core drains BATCH_MAX entries every
# BATCH_INTERVAL_SECONDS (20 a second); one sender may use that rate with a
# short burst on top, so a single host cannot flush everyone else's entries.
SOURCE_RATE_PER_SECOND = 20.0
SOURCE_BURST = 200.0
SOURCES_MAX = 1024

_RFC5424_RE = re.compile(
    r"^<(?P<pri>\d{1,3})>(?P<version>\d{1,2})\s+"
    r"(?P<timestamp>\S+)\s+(?P<hostname>\S+)\s+(?P<app>\S+)\s+"
    r"(?P<procid>\S+)\s+(?P<msgid>\S+)\s+(?P<rest>.*)$"
)
_RFC3164_RE = re.compile(
    r"^<(?P<pri>\d{1,3})>"
    r"(?P<timestamp>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<hostname>\S+)\s+"
    r"(?P<tag>[^:\[\s]+)(?:\[(?P<pid>\d+)\])?:\s*(?P<message>.*)$"
)
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    )
}
_SEVERITY_NAMES = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"]


def _bound(value, max_length: int) -> str:
    text = str(value if value is not None else "")
    return text[:max_length]


def _pri_to_facility_severity(pri: str):
    try:
        pri_int = int(pri)
    except ValueError:
        pri_int = 13
    pri_int = max(0, min(pri_int, 191))
    return pri_int // 8, pri_int % 8


# Sender clocks may run ahead of the receiver by this much, and a local-time
# sender's wall clock may differ from UTC by a whole zone offset (UTC-12 to UTC+14).
_RFC3164_SKEW = timedelta(minutes=10)
_RFC3164_MAX_ZONE_OFFSET = timedelta(hours=14)
_RFC3164_MIN_ZONE_OFFSET = timedelta(minutes=30)
# How far a local-time line may sit from a whole zone offset and still count as one.
_RFC3164_ZONE_TOLERANCE = timedelta(minutes=2)
_RFC3164_ZONE_STEP = 15 * 60  # seconds; every real zone is a multiple of 15 minutes


def _rfc3164_timestamp(raw: str, receipt_time: datetime) -> str:
    """Best-effort parse of "Mmm DD HH:MM:SS" into a UTC ISO timestamp.

    RFC 3164 carries neither a year nor a zone, so both are inferred from the
    receipt time. The year is the latest one (starting next year, because a
    sender ahead of UTC can already be in January) for which the date exists
    and is not later than the receipt time plus the largest zone offset; a
    February 29 therefore resolves to the last leap year. A wall clock within
    ``_RFC3164_SKEW`` of the receipt time is taken as UTC (clock skew). One
    that differs by a whole zone offset (a multiple of 15 minutes from 30
    minutes to 14 hours), to within two minutes, is taken as the sender's
    local time and shifted by that offset. A time in the future that
    matches neither is clamped to the receipt time, since a line cannot be
    sent before it is received. Anything else is older than the receipt and is
    kept as UTC. When nothing parses, the receipt time is returned.
    """
    try:
        month = _MONTHS[raw[:3]]
        rest = raw[3:].strip()
        day_str, time_str = rest.split(None, 1)
        day = int(day_str)
        hour, minute, second = (int(part) for part in time_str.split(":"))
        limit = receipt_time + _RFC3164_MAX_ZONE_OFFSET + _RFC3164_SKEW
        candidate = None
        # Eight years back always contains a leap year, including across 2100.
        for year in range(receipt_time.year + 1, receipt_time.year - 8, -1):
            try:
                attempt = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
            except ValueError:
                continue
            if attempt <= limit:
                candidate = attempt
                break
        if candidate is None:
            return receipt_time.isoformat()
        delta = receipt_time - candidate
        if abs(delta) <= _RFC3164_SKEW:
            return candidate.isoformat()
        steps = round(delta.total_seconds() / _RFC3164_ZONE_STEP)
        offset = timedelta(seconds=steps * _RFC3164_ZONE_STEP)
        if (
            _RFC3164_MIN_ZONE_OFFSET <= abs(offset) <= _RFC3164_MAX_ZONE_OFFSET
            and abs(delta - offset) <= _RFC3164_ZONE_TOLERANCE
        ):
            return (candidate + offset).isoformat()
        if candidate > receipt_time:
            return receipt_time.isoformat()
        return candidate.isoformat()
    except (KeyError, ValueError, IndexError):
        return receipt_time.isoformat()


def parse_syslog_line(line: str, receipt_time: datetime, default_hostname: str = "homeassistant") -> dict:
    """Mirror of the Core-side syslog_receiver.parse_syslog_line(); kept in
    sync manually since the two run in separate Python environments."""
    raw = line.rstrip("\r\n")

    match = _RFC5424_RE.match(raw)
    if match:
        facility, severity = _pri_to_facility_severity(match.group("pri"))
        rest = match.group("rest")
        message = rest
        # The structured-data field's NILVALUE is a bare "-" (RFC 5424 6.3);
        # strip it before any "[...]" element(s) so it never leaks into the message.
        if message.startswith("-"):
            message = message[1:].lstrip()
        # One index walks the elements; slicing the remainder after each
        # one made a datagram of many "[]" quadratic to parse.
        pos, end = 0, len(message)
        while pos < end and message[pos] == "[":
            depth = 0
            for idx in range(pos, end):
                ch = message[idx]
                if ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                    if depth == 0:
                        pos = idx + 1
                        while pos < end and message[pos].isspace():
                            pos += 1
                        break
            else:
                break
        message = message[pos:]
        timestamp = match.group("timestamp")
        if timestamp == "-":
            timestamp = receipt_time.isoformat()
        return {
            "format": "rfc5424",
            "facility": facility,
            "severity": severity,
            "severity_name": _SEVERITY_NAMES[severity],
            "timestamp": timestamp,
            "hostname": _bound(match.group("hostname"), FIELD_MAX),
            "app_name": _bound(match.group("app"), FIELD_MAX),
            "message": _bound(message, MESSAGE_MAX),
            "raw": False,
        }

    match = _RFC3164_RE.match(raw)
    if match:
        facility, severity = _pri_to_facility_severity(match.group("pri"))
        return {
            "format": "rfc3164",
            "facility": facility,
            "severity": severity,
            "severity_name": _SEVERITY_NAMES[severity],
            "timestamp": _rfc3164_timestamp(match.group("timestamp"), receipt_time),
            "hostname": _bound(match.group("hostname"), FIELD_MAX),
            "app_name": _bound(match.group("tag"), FIELD_MAX),
            "message": _bound(match.group("message"), MESSAGE_MAX),
            "raw": False,
        }

    return {
        "format": "raw",
        "facility": None,
        "severity": None,
        "severity_name": None,
        "timestamp": receipt_time.isoformat(),
        "hostname": default_hostname,
        "app_name": None,
        "message": _bound(raw, MESSAGE_MAX),
        "raw": True,
    }


class _SourceLimiter:
    """A token bucket per sender address, so one chatty or hostile host
    cannot push every other sender's entries out of the bounded buffer
    before Core drains it. The table is bounded; when it is full the
    longest-idle sender is forgotten."""

    def __init__(
        self,
        rate: float = SOURCE_RATE_PER_SECOND,
        burst: float = SOURCE_BURST,
        max_sources: int = SOURCES_MAX,
    ) -> None:
        self._rate = rate
        self._burst = burst
        self._max_sources = max_sources
        self._buckets: "collections.OrderedDict[str, list[float]]" = collections.OrderedDict()

    def allow(self, source: str, now: float) -> bool:
        bucket = self._buckets.pop(source, None)
        if bucket is None:
            if len(self._buckets) >= self._max_sources:
                self._buckets.popitem(last=False)
            bucket = [self._burst, now]
        tokens, last = bucket
        tokens = min(self._burst, tokens + (now - last) * self._rate)
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self._buckets[source] = [tokens, now]
        return allowed


class _SyslogProtocol(asyncio.DatagramProtocol):
    def __init__(
        self,
        buffer: "collections.deque[dict]",
        counters: dict,
        accepts: "set[str]",
        limiter: "_SourceLimiter | None" = None,
    ) -> None:
        self._buffer = buffer
        self._counters = counters
        self._accepts = accepts
        self._limiter = limiter or _SourceLimiter()

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: D102
        source = str(addr[0]) if addr else ""
        if not self._limiter.allow(source, time.monotonic()):
            self._counters["rate_limited"] += 1
            return
        try:
            # Bounded before decoding: nothing past this is ever kept, and a
            # 64 KiB datagram should cost no more to parse than a short one.
            line = data[:DATAGRAM_MAX].decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - never let a bad datagram kill the listener
            return
        entry = parse_syslog_line(line, datetime.now(timezone.utc))
        if "source_ip" in self._accepts:
            # The hostname field is whatever the sender claims; the address
            # the datagram came from is recorded beside it.
            entry["source_ip"] = _bound(source, SOURCE_IP_MAX)
        if len(self._buffer) == self._buffer.maxlen:
            self._counters["overflow"] += 1
        self._buffer.append(entry)


def _drop_privileges() -> bool:
    """Become nobody once the listener holds its socket. The port is the
    owner's choice and may be below 1024, so the bind happens as root; the
    parsing of what arrives on it never does. Returns True if a drop
    happened. glibc and musl both apply setuid to every thread."""
    if os.geteuid() != 0:
        return False
    import pwd

    nobody = pwd.getpwnam("nobody")
    os.setgroups([])
    os.setgid(nobody.pw_gid)
    os.setuid(nobody.pw_uid)
    return True


def _post_ingest(ingest_url: str, supervisor_token: str, payload: dict) -> int:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        ingest_url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {supervisor_token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.URLError:
        return 0


def _poll_config(poll_url: str, supervisor_token: str, probe_secret: str, generation: str) -> dict:
    payload = json.dumps({"generation": generation, "probe_secret": probe_secret}).encode("utf-8")
    request = urllib.request.Request(
        poll_url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {supervisor_token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.URLError:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed.get("service_response", parsed) if isinstance(parsed, dict) else {}


def _bind_socket(port: int) -> socket.socket:
    """Bind the listener's UDP socket. Done as root, before any event loop
    reader exists for it, so the privilege drop can come before asyncio
    ever reads a datagram."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))  # nosec B104 - Probe is host_network
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


async def _run_listener(
    sock: socket.socket, buffer: "collections.deque[dict]", counters: dict, accepts: "set[str]"
) -> asyncio.DatagramTransport:
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _SyslogProtocol(buffer, counters, accepts), sock=sock
    )
    return transport


async def _async_main(poll_url: str, ingest_url: str) -> int:
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN", "")
    probe_secret = os.environ.get("PROBE_SECRET", "")
    if not supervisor_token or not probe_secret:
        print("syslog_receiver: missing SUPERVISOR_TOKEN or PROBE_SECRET; refusing to run", file=sys.stderr)
        return 1

    buffer: "collections.deque[dict]" = collections.deque(maxlen=BUFFER_MAX)
    transport: asyncio.DatagramTransport | None = None
    current_generation = ""
    current_port: int | None = None
    last_batch_at = 0.0
    running = False
    error: str | None = None
    dropped_privileges = False
    counters = {"rate_limited": 0, "overflow": 0}
    # Optional entry and status fields the integration says it accepts; an
    # older integration's schema rejects unknown keys, so it gets none.
    accepts: "set[str]" = set()

    while True:
        config = await asyncio.get_running_loop().run_in_executor(
            None, _poll_config, poll_url, supervisor_token, probe_secret, current_generation
        )
        enabled = bool(config.get("enabled", False))
        generation = config.get("generation", current_generation)
        port = config.get("port", current_port)
        accepted = config.get("accepts")
        if isinstance(accepted, list):
            accepts.clear()
            accepts.update(str(item) for item in accepted)

        if not enabled:
            if transport is not None:
                transport.close()
                transport = None
                running = False
            current_generation = generation
        elif generation != current_generation or (enabled and transport is None):
            if dropped_privileges:
                # A new bind may need root (a port below 1024) and this
                # process gave root up. Exit cleanly; s6 starts the service
                # again as root and the next bind happens there.
                if transport is not None:
                    transport.close()
                print("syslog_receiver: listener settings changed; restarting to rebind", file=sys.stderr)
                return 0
            if transport is not None:
                transport.close()
                transport = None
            try:
                sock = _bind_socket(int(port))
                # The drop comes before asyncio gets the socket: the event
                # loop registers its reader before create_datagram_endpoint
                # returns, so dropping afterwards could parse a datagram as
                # root. Datagrams that arrive now wait in the kernel buffer.
                dropped_privileges = _drop_privileges() or dropped_privileges
                transport = await _run_listener(sock, buffer, counters, accepts)
                running = True
                error = None
                current_port = int(port)
            except OSError as err:
                running = False
                error = f"{type(err).__name__}: {err}"
            current_generation = generation

        # Batch + status report, on its own shorter cadence than the config poll.
        now = time.monotonic()
        if now - last_batch_at >= BATCH_INTERVAL_SECONDS:
            batch = []
            while buffer and len(batch) < BATCH_MAX:
                batch.append(buffer.popleft())
            status = {
                "enabled": enabled,
                "running": running,
                "generation": current_generation or None,
                "port": current_port,
                "entry_count": len(buffer),
                "last_received_at": batch[-1]["timestamp"] if batch else None,
                "error": error,
            }
            if "dropped" in accepts:
                status["dropped"] = counters["rate_limited"] + counters["overflow"]
            payload = {
                "syslog_receiver_status": status,
                "probe_secret": probe_secret,
            }
            if batch:
                payload["syslog_entries"] = batch
            await asyncio.get_running_loop().run_in_executor(
                None, _post_ingest, ingest_url, supervisor_token, payload
            )
            last_batch_at = now

        await asyncio.sleep(min(POLL_INTERVAL_SECONDS, BATCH_INTERVAL_SECONDS))


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="HA SOC Probe syslog receiver")
    parser.add_argument("--poll-url", required=True)
    parser.add_argument("--ingest-url", required=True)
    args = parser.parse_args()

    try:
        return asyncio.run(_async_main(args.poll_url, args.ingest_url))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
