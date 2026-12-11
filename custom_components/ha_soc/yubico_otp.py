"""Client for YubiCloud's OTP validation protocol 2.0.

Outcome mapping and the outage rules are in docs/security.md, "Touch codes".
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import hmac
import logging
import re
import secrets as token_source
from urllib.parse import urlencode

import aiohttp
from yarl import URL

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

VERIFY_URL = "https://api.yubico.com/wsapi/2.0/verify"
TIMEOUT_SECONDS = 5
_MAX_BODY_BYTES = 4096

PUBLIC_ID_LENGTH = 12
OTP_LENGTH = 44
_MODHEX = "cbdefghijklnrtuv"
OTP_RE = re.compile(rf"[{_MODHEX}]{{{OTP_LENGTH}}}")

# Well formed, but no key produced it: the service answers BAD_OTP, signed, only when
# the client ID and API key are right.
_PROBE_OTP = "c" * PUBLIC_ID_LENGTH + (_MODHEX * 2)

STATUS_OK = "OK"
STATUS_BAD_OTP = "BAD_OTP"
_REJECTED_STATUSES = frozenset({STATUS_BAD_OTP, "REPLAYED_OTP", "REPLAYED_REQUEST"})
_CREDENTIAL_STATUSES = frozenset(
    {"BAD_SIGNATURE", "NO_SUCH_CLIENT", "OPERATION_NOT_ALLOWED", "not_configured"}
)


class Outcome(StrEnum):
    """What a validation attempt means for the sign-in."""

    VALID = "valid"
    INVALID = "invalid"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class YubicoReply:
    """One validation result. ``status`` never contains the code."""

    outcome: Outcome
    status: str


def public_id(otp: str) -> str:
    """The key's fixed, non-secret identifier."""
    return otp[:PUBLIC_ID_LENGTH]


def valid_client_id(value: str) -> bool:
    return re.fullmatch(r"[0-9]{1,12}", value) is not None


def decode_api_key(value: str | None) -> bytes | None:
    """The raw signing key, or None when the text is not usable base64."""
    if not value:
        return None
    try:
        return base64.b64decode(value.strip(), validate=True) or None
    except (binascii.Error, ValueError):
        return None


def sign(params: dict[str, str], key: bytes) -> str:
    """HMAC-SHA1 over the sorted, unescaped key=value pairs."""
    message = "&".join(f"{name}={params[name]}" for name in sorted(params))
    return base64.b64encode(hmac.new(key, message.encode(), hashlib.sha1).digest()).decode()


def _parse(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in body.splitlines():
        name, separator, value = line.strip().partition("=")
        if separator:
            fields[name] = value
    return fields


def _signature_matches(fields: dict[str, str], key: bytes) -> bool:
    unsigned = {name: value for name, value in fields.items() if name != "h"}
    return hmac.compare_digest(sign(unsigned, key).encode(), fields.get("h", "").encode())


async def _async_request(
    hass: HomeAssistant, client_id: str, key: bytes, otp: str
) -> tuple[dict[str, str], str] | str:
    """The parsed reply and the nonce sent, or a short failure reason."""
    nonce = token_source.token_hex(16)
    params = {"id": client_id, "nonce": nonce, "otp": otp}
    params["h"] = sign(params, key)
    # Encoded here because a base64 signature can contain "+".
    url = URL(f"{VERIFY_URL}?{urlencode(params)}", encoded=True)
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    return f"http_{response.status}"
                raw = await response.content.read(_MAX_BODY_BYTES)
    except TimeoutError:
        return "timeout"
    except aiohttp.ClientError as err:
        # The class name only: the exception text can hold the URL, and so the code.
        return f"unreachable_{type(err).__name__}"
    return _parse(raw.decode("utf-8", "replace")), nonce


async def async_verify(
    hass: HomeAssistant, client_id: str | None, api_key: str | None, otp: str
) -> YubicoReply:
    """Ask YubiCloud whether ``otp`` is a fresh code from a genuine key."""
    key = decode_api_key(api_key)
    if not client_id or key is None:
        return YubicoReply(Outcome.UNAVAILABLE, "not_configured")

    answer = await _async_request(hass, client_id, key, otp)
    if isinstance(answer, str):
        return YubicoReply(Outcome.UNAVAILABLE, answer)

    fields, nonce = answer
    status = fields.get("status", "no_status")
    if status == STATUS_OK:
        if not _signature_matches(fields, key):
            return YubicoReply(Outcome.INVALID, "reply_signature_mismatch")
        if fields.get("otp") != otp or fields.get("nonce") != nonce:
            return YubicoReply(Outcome.INVALID, "reply_content_mismatch")
        return YubicoReply(Outcome.VALID, status)
    if status in _REJECTED_STATUSES:
        return YubicoReply(Outcome.INVALID, status)
    return YubicoReply(Outcome.UNAVAILABLE, status[:40])


async def async_test_credentials(
    hass: HomeAssistant, client_id: str | None, api_key: str | None
) -> str | None:
    """None when YubiCloud accepts the credentials, otherwise the reason."""
    key = decode_api_key(api_key)
    if not client_id or key is None:
        return "not_configured"
    answer = await _async_request(hass, client_id, key, _PROBE_OTP)
    if isinstance(answer, str):
        return answer
    fields, _nonce = answer
    status = fields.get("status", "no_status")
    if status != STATUS_BAD_OTP:
        return status[:40]
    return None if _signature_matches(fields, key) else "reply_signature_mismatch"


def describe_failure(reason: str) -> str:
    """A sentence for the settings page."""
    if reason == "not_configured":
        return "Enter the YubiCloud client ID and API key first. The API key must be base64 text."
    if reason in _CREDENTIAL_STATUSES or reason == "reply_signature_mismatch":
        return f"YubiCloud did not accept the client ID and API key ({reason})."
    return f"YubiCloud could not be reached or did not answer normally ({reason})."
