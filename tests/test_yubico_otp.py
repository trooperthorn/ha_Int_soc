"""Tests for yubico_otp.py: signing, reply checks and outcome mapping. No live calls."""
import base64
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from homeassistant.core import HomeAssistant

from custom_components.ha_soc import yubico_otp
from custom_components.ha_soc.yubico_otp import Outcome, async_test_credentials, async_verify, sign

API_KEY = base64.b64encode(b"0123456789abcdefghij").decode()
KEY = base64.b64decode(API_KEY)
OTP = "cccccccccccc" + "cbdefghijklnrtuv" * 2


def answer(
    aioclient_mock: AiohttpClientMocker,
    status: str = "OK",
    *,
    key: bytes = KEY,
    http_status: int = 200,
    **overrides: str,
) -> list[dict[str, str]]:
    """Answer like YubiCloud, signed with ``key``. Returns the list of requests seen."""
    seen: list[dict[str, str]] = []

    async def reply(method, url, data):
        query = {name: values[0] for name, values in parse_qs(urlsplit(str(url)).query).items()}
        seen.append(query)
        fields = {
            "t": "2026-12-11T00:00:00Z0001",
            "otp": query["otp"],
            "nonce": query["nonce"],
            "status": status,
            **overrides,
        }
        fields.setdefault("h", sign(fields, key))
        body = "\r\n".join(f"{name}={value}" for name, value in fields.items())
        return AiohttpClientMockResponse(method, url, status=http_status, text=body)

    aioclient_mock.get(yubico_otp.VERIFY_URL, side_effect=reply)
    return seen


def test_signature_matches_an_independent_calculation() -> None:
    """Fixed vector, calculated with openssl: the pairs are sorted and not URL-encoded."""
    params = {"nonce": "aQnFAOWSfoBWhVqNwYnm", "id": "1", "otp": OTP}
    assert sign(params, KEY) == "OnQufhGOBrE67nUSLTj5hsezi18="


async def test_valid_code(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    seen = answer(aioclient_mock)
    reply = await async_verify(hass, "42", API_KEY, OTP)
    assert reply.outcome is Outcome.VALID

    request = seen[0]
    signature = request.pop("h")
    assert signature == sign(request, KEY)
    assert set(request) == {"id", "nonce", "otp"}
    assert 16 <= len(request["nonce"]) <= 40


async def test_every_request_uses_a_new_nonce(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    seen = answer(aioclient_mock)
    await async_verify(hass, "42", API_KEY, OTP)
    await async_verify(hass, "42", API_KEY, OTP)
    assert seen[0]["nonce"] != seen[1]["nonce"]


@pytest.mark.parametrize("status", ["BAD_OTP", "REPLAYED_OTP", "REPLAYED_REQUEST"])
async def test_rejected_code(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: str
) -> None:
    answer(aioclient_mock, status)
    assert (await async_verify(hass, "42", API_KEY, OTP)).outcome is Outcome.INVALID


@pytest.mark.parametrize(
    "status",
    [
        "BAD_SIGNATURE",
        "MISSING_PARAMETER",
        "NO_SUCH_CLIENT",
        "OPERATION_NOT_ALLOWED",
        "BACKEND_ERROR",
        "NOT_ENOUGH_ANSWERS",
        "SOMETHING_NEW",
    ],
)
async def test_service_errors_are_not_wrong_codes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: str
) -> None:
    answer(aioclient_mock, status)
    reply = await async_verify(hass, "42", API_KEY, OTP)
    assert (reply.outcome, reply.status) == (Outcome.UNAVAILABLE, status)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"key": b"another key"}, "reply_signature_mismatch"),
        ({"h": ""}, "reply_signature_mismatch"),
        ({"nonce": "0" * 32}, "reply_content_mismatch"),
        ({"otp": "c" * 44}, "reply_content_mismatch"),
    ],
)
async def test_forged_or_mismatched_ok_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, overrides: dict, reason: str
) -> None:
    answer(aioclient_mock, "OK", **overrides)
    reply = await async_verify(hass, "42", API_KEY, OTP)
    assert (reply.outcome, reply.status) == (Outcome.INVALID, reason)


@pytest.mark.parametrize("error", [TimeoutError(), aiohttp.ClientConnectionError("boom")])
async def test_unreachable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, error: Exception
) -> None:
    aioclient_mock.get(yubico_otp.VERIFY_URL, exc=error)
    assert (await async_verify(hass, "42", API_KEY, OTP)).outcome is Outcome.UNAVAILABLE


async def test_http_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    answer(aioclient_mock, "OK", http_status=503)
    reply = await async_verify(hass, "42", API_KEY, OTP)
    assert (reply.outcome, reply.status) == (Outcome.UNAVAILABLE, "http_503")


@pytest.mark.parametrize(
    ("client_id", "api_key"), [(None, API_KEY), ("42", None), ("42", "not base64!")]
)
async def test_missing_credentials_send_nothing(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    client_id: str | None,
    api_key: str | None,
) -> None:
    reply = await async_verify(hass, client_id, api_key, OTP)
    assert (reply.outcome, reply.status) == (Outcome.UNAVAILABLE, "not_configured")
    assert aioclient_mock.call_count == 0


async def test_credentials_are_good_when_the_dummy_code_is_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    answer(aioclient_mock, "BAD_OTP")
    assert await async_test_credentials(hass, "42", API_KEY) is None


@pytest.mark.parametrize("status", ["NO_SUCH_CLIENT", "BAD_SIGNATURE", "BACKEND_ERROR"])
async def test_credentials_are_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: str
) -> None:
    answer(aioclient_mock, status)
    assert await async_test_credentials(hass, "42", API_KEY) == status


async def test_credentials_need_a_correctly_signed_reply(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    answer(aioclient_mock, "BAD_OTP", key=b"another key")
    assert await async_test_credentials(hass, "42", API_KEY) == "reply_signature_mismatch"


async def test_the_code_is_never_logged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG", logger="custom_components.ha_soc")
    aioclient_mock.get(
        yubico_otp.VERIFY_URL, exc=aiohttp.ClientError(f"{yubico_otp.VERIFY_URL}?otp={OTP}")
    )
    reply = await async_verify(hass, "42", API_KEY, OTP)
    assert OTP not in caplog.text
    assert OTP not in reply.status
