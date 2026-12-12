"""Tests for mfa_guard.py against core's real authenticator app module.

YubiCloud is replaced at MfaGuard.async_verify_touch; its client has its own tests.
"""
import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pyotp
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from homeassistant.auth import auth_manager_from_config
from homeassistant.core import HomeAssistant

from custom_components.ha_soc import mfa_guard
from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.mfa_guard import (
    LOCKOUT_BASE_SECONDS,
    LOCKOUT_MAX_SECONDS,
    REUSE_WINDOW_SECONDS,
    TOUCH_OUTAGE_ALLOWANCE_SECONDS,
    MfaGuard,
    parse_code,
)
from custom_components.ha_soc.store import HaSocData
from custom_components.ha_soc.yubico_otp import Outcome, YubicoReply

SECRET = "FPPTH34D4E3MI2HG"
KEY_ID = "cccccccccccc"
OTHER_KEY_ID = "cccccccccccb"
TOUCH = KEY_ID + "cbdefghijklnrtuv" * 2
OTHER_TOUCH = OTHER_KEY_ID + "cbdefghijklnrtuv" * 2

VALID = YubicoReply(Outcome.VALID, "OK")
INVALID = YubicoReply(Outcome.INVALID, "REPLAYED_OTP")
UNAVAILABLE = YubicoReply(Outcome.UNAVAILABLE, "timeout")


class Clock:
    """Stands in for the guard's monotonic clock."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Rig:
    """A guard on a live auth manager, with one enrolled user."""

    def __init__(self, hass: HomeAssistant, store: HaSocData, guard: MfaGuard, user, clock: Clock):
        self.hass = hass
        self.store = store
        self.guard = guard
        self.user = user
        self.clock = clock
        self.audit: MagicMock = guard._audit  # noqa: SLF001
        self.verify: AsyncMock = guard.async_verify_touch  # type: ignore[assignment]

    @property
    def module(self):
        return self.hass.auth.get_auth_mfa_module("totp")

    def set(self, method: str = "totp_only", hardening: str = "off") -> None:
        self.store.async_update_settings(mfa_method=method, mfa_hardening=hardening)

    def add_key(self, user_id: str | None = None, key_id: str = KEY_ID) -> None:
        self.store.async_add_mfa_key(key_id, user_id or self.user.id, "Key", "2026-12-11")

    async def sign_in(self, code: str) -> bool:
        return await self.module.async_validate(self.user.id, {"code": code})

    def events(self, category: str) -> list[dict[str, Any]]:
        return [
            call.kwargs["detail"]
            for call in self.audit.async_log.call_args_list
            if call.args[0] == category
        ]


def good_code(steps: int = 0) -> str:
    return pyotp.TOTP(SECRET).at(int(time.time()), steps)


def bad_code() -> str:
    valid = {good_code(steps) for steps in range(-3, 4)}
    return next(code for code in ("000000", *map(str, range(111111, 111120))) if code not in valid)


@pytest.fixture
async def rig(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, freezer) -> Rig:
    freezer.move_to("2026-12-11T12:00:10Z")
    hass.auth = await auth_manager_from_config(hass, [], [{"type": "totp"}])
    user = MockUser(name="Alex").add_to_auth_manager(hass.auth)
    await hass.auth.async_enable_user_mfa(user, "totp", {"secret": SECRET})
    store = HaSocData(hass)
    await store.async_load()
    clock = Clock()
    monkeypatch.setattr(mfa_guard, "_now", clock)
    secrets = MagicMock(async_get=AsyncMock(return_value=None))
    guard = MfaGuard(hass, store, secrets, MagicMock())
    monkeypatch.setattr(guard, "async_verify_touch", AsyncMock(return_value=VALID))
    guard.async_install()
    return Rig(hass, store, guard, user, clock)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("123456", ("123456", None)),
        (" 123456\n", ("123456", None)),
        ("１２３４５６", ("123456", None)),
        (TOUCH, (None, TOUCH)),
        (TOUCH.upper(), (None, TOUCH)),
        ("123456" + TOUCH, ("123456", TOUCH)),
        (TOUCH + "123456", (None, None)),
        ("12345", (None, None)),
        ("1234567", (None, None)),
        (TOUCH[:-1], (None, None)),
        (TOUCH[:-1] + "a", (None, None)),
        ("", (None, None)),
        (None, (None, None)),
    ],
)
def test_parse_code(raw: Any, expected: tuple) -> None:
    assert parse_code(raw) == expected


# method -> has key -> which of (6 digits, touch, 6 digits + touch) sign in
MATRIX = [
    ("totp_only", False, (True, False, False)),
    ("totp_only", True, (True, False, False)),
    ("touch_only", False, (True, False, False)),
    ("touch_only", True, (False, True, True)),
    ("either", False, (True, False, False)),
    ("either", True, (True, True, True)),
    ("both", False, (True, False, False)),
    ("both", True, (False, False, True)),
]


@pytest.mark.parametrize("hardening", ["off", "partial", "enforced"])
@pytest.mark.parametrize(("method", "has_key", "accepted"), MATRIX)
async def test_method_matrix(
    rig: Rig, method: str, has_key: bool, accepted: tuple, hardening: str
) -> None:
    rig.set(method, hardening)
    if has_key:
        rig.add_key()
    codes = (good_code(-1), TOUCH, good_code() + TOUCH)
    assert tuple([await rig.sign_in(code) for code in codes]) == accepted


@pytest.mark.parametrize("method", ["totp_only", "touch_only", "either", "both"])
@pytest.mark.parametrize("has_key", [False, True])
@pytest.mark.parametrize("outcome", [VALID, INVALID, UNAVAILABLE])
async def test_a_wrong_totp_code_never_signs_in(
    rig: Rig, method: str, has_key: bool, outcome: YubicoReply
) -> None:
    rig.set(method)
    rig.verify.return_value = outcome
    if has_key:
        rig.add_key()
    assert not await rig.sign_in(bad_code())
    assert not await rig.sign_in(bad_code() + TOUCH)


@pytest.mark.parametrize("method", ["touch_only", "either", "both"])
async def test_another_users_key_is_rejected_without_asking_yubicloud(
    rig: Rig, method: str
) -> None:
    rig.set(method)
    rig.add_key()
    rig.add_key("someone-else", OTHER_KEY_ID)
    assert not await rig.sign_in(OTHER_TOUCH)
    assert not await rig.sign_in(good_code() + OTHER_TOUCH)
    rig.verify.assert_not_awaited()


async def test_rejected_touch_code(rig: Rig) -> None:
    rig.set("both")
    rig.add_key()
    rig.verify.return_value = INVALID
    assert not await rig.sign_in(good_code() + TOUCH)
    assert rig.store.data["mfa_touch_keys"][KEY_ID]["last_used_at"] is None


async def test_key_use_is_recorded(rig: Rig) -> None:
    rig.set("both")
    rig.add_key()
    assert await rig.sign_in(good_code() + TOUCH)
    assert rig.store.data["mfa_touch_keys"][KEY_ID]["last_used_at"] is not None


# Reuse


async def test_reuse_off(rig: Rig) -> None:
    rig.set("either", "off")
    code = good_code()
    assert await rig.sign_in(code)
    assert await rig.sign_in(code)
    rig.audit.async_log.assert_not_called()


async def test_reuse_partial_reports_only(rig: Rig) -> None:
    rig.set(hardening="partial")
    code = good_code()
    assert await rig.sign_in(code)
    assert await rig.sign_in(code)
    assert rig.events("mfa_code_reused") == [{"blocked": False}]


async def test_reuse_enforced_blocks(rig: Rig) -> None:
    rig.set(hardening="enforced")
    code = good_code()
    assert await rig.sign_in(code)
    assert not await rig.sign_in(code)
    assert rig.events("mfa_code_reused") == [{"blocked": True}]
    assert await rig.sign_in(good_code(-1))


async def test_reuse_is_caught_for_a_full_width_copy(rig: Rig) -> None:
    """pyotp accepts full-width digits, so a copy of a used code must not slip past."""
    rig.set(hardening="enforced")
    code = good_code()
    full_width = "".join(chr(ord(digit) + 0xFEE0) for digit in code)
    assert pyotp.TOTP(SECRET).verify(full_width, valid_window=1)
    assert await rig.sign_in(code)
    assert not await rig.sign_in(full_width)


async def test_two_sign_ins_at_once_use_a_code_once(rig: Rig) -> None:
    """The second sign-in must wait while the first one's touch code is being checked."""
    rig.set("both", "enforced")
    rig.add_key()

    async def slow(_otp: str) -> YubicoReply:
        # asyncio.sleep never wakes while the clock is frozen.
        await rig.hass.async_add_executor_job(time.sleep, 0.05)
        return VALID

    rig.verify.side_effect = slow
    code = good_code() + TOUCH
    results = await asyncio.gather(rig.sign_in(code), rig.sign_in(code))
    assert sorted(results) == [False, True]


async def test_reuse_memory_expires(rig: Rig) -> None:
    rig.set(hardening="enforced")
    code = good_code()
    assert await rig.sign_in(code)
    rig.clock.now += REUSE_WINDOW_SECONDS
    assert await rig.sign_in(code)


async def test_a_code_is_not_used_up_by_a_failed_step(rig: Rig) -> None:
    rig.set("both", "enforced")
    rig.add_key()
    code = good_code()
    rig.verify.return_value = INVALID
    assert not await rig.sign_in(code + TOUCH)
    rig.verify.return_value = VALID
    assert await rig.sign_in(code + TOUCH)


async def test_reused_codes_do_not_count_towards_a_lockout(rig: Rig) -> None:
    rig.set(hardening="enforced")
    code = good_code()
    assert await rig.sign_in(code)
    for _ in range(10):
        assert not await rig.sign_in(code)
    assert rig.guard.locked_seconds(rig.user.id) == 0


# Lockout


async def _fail(rig: Rig, times: int) -> None:
    for _ in range(times):
        assert not await rig.sign_in(bad_code())


async def test_lockout_starts_grows_and_expires(rig: Rig) -> None:
    rig.set(hardening="enforced")
    await _fail(rig, 4)
    assert rig.guard.locked_seconds(rig.user.id) == 0
    expected = LOCKOUT_BASE_SECONDS
    await _fail(rig, 1)
    for _ in range(6):
        assert rig.guard.locked_seconds(rig.user.id) == expected
        assert not await rig.sign_in(good_code())
        rig.clock.now += expected
        assert rig.guard.locked_seconds(rig.user.id) == 0
        await _fail(rig, 5)
        expected = min(expected * 2, LOCKOUT_MAX_SECONDS)
    assert expected == LOCKOUT_MAX_SECONDS
    assert [event["minutes"] for event in rig.events("mfa_lockout")] == [5, 10, 20, 40, 60, 60, 60]

    rig.clock.now += expected
    assert await rig.sign_in(good_code())
    await _fail(rig, 5)
    assert rig.guard.locked_seconds(rig.user.id) == LOCKOUT_BASE_SECONDS


async def test_attempts_during_a_lockout_do_not_extend_it(rig: Rig) -> None:
    rig.set(hardening="enforced")
    await _fail(rig, 5)
    rig.clock.now += 100
    await _fail(rig, 20)
    assert rig.guard.locked_seconds(rig.user.id) == LOCKOUT_BASE_SECONDS - 100


async def test_partial_reports_without_locking(rig: Rig) -> None:
    rig.set(hardening="partial")
    await _fail(rig, 5)
    assert rig.events("mfa_lockout") == [{"blocked": False, "failures": 5}]
    assert await rig.sign_in(good_code())


async def test_off_neither_counts_nor_locks(rig: Rig) -> None:
    rig.set("either", "off")
    await _fail(rig, 12)
    rig.audit.async_log.assert_not_called()
    assert await rig.sign_in(good_code())


async def test_lockout_is_per_user(rig: Rig) -> None:
    rig.set(hardening="enforced")
    other = MockUser(name="Sam").add_to_auth_manager(rig.hass.auth)
    await rig.hass.auth.async_enable_user_mfa(other, "totp", {"secret": SECRET})
    await _fail(rig, 5)
    assert await rig.module.async_validate(other.id, {"code": good_code()})


async def test_leaving_enforced_lifts_the_lockout(rig: Rig) -> None:
    rig.set(hardening="enforced")
    await _fail(rig, 5)
    rig.set(hardening="partial")
    assert await rig.sign_in(good_code())


async def test_clearing_a_user_lifts_the_lockout_but_remembers_used_codes(rig: Rig) -> None:
    rig.set(hardening="enforced")
    code = good_code()
    assert await rig.sign_in(code)
    await _fail(rig, 5)
    rig.guard.async_clear_user(rig.user.id)
    assert not await rig.sign_in(code)
    assert await rig.sign_in(good_code(-1))


# YubiCloud outage


async def test_outage_under_both_accepts_totp_alone_with_an_event(rig: Rig) -> None:
    rig.set("both", "enforced")
    rig.add_key()
    rig.verify.return_value = UNAVAILABLE
    assert await rig.sign_in(good_code() + TOUCH)
    assert rig.events("mfa_touch_unavailable") == [
        {"result": "signed_in_without_touch", "method": "both", "reason": "timeout"}
    ]


async def test_outage_under_touch_only_allows_totp_for_ten_minutes(rig: Rig) -> None:
    rig.set("touch_only", "enforced")
    rig.add_key()
    assert not await rig.sign_in(good_code())
    rig.verify.return_value = UNAVAILABLE
    assert not await rig.sign_in(TOUCH)
    assert await rig.sign_in(good_code())
    assert [event["result"] for event in rig.events("mfa_touch_unavailable")] == [
        "not_checked",
        "signed_in_without_touch",
    ]
    rig.clock.now += TOUCH_OUTAGE_ALLOWANCE_SECONDS
    assert not await rig.sign_in(good_code(-1))


async def test_outage_is_not_counted_as_wrong_codes(rig: Rig) -> None:
    rig.set("touch_only", "enforced")
    rig.add_key()
    rig.verify.return_value = UNAVAILABLE
    for _ in range(10):
        assert not await rig.sign_in(TOUCH)
    assert rig.guard.locked_seconds(rig.user.id) == 0


async def test_an_unknown_key_opens_no_outage_allowance(rig: Rig) -> None:
    rig.set("touch_only")
    rig.add_key()
    rig.verify.return_value = UNAVAILABLE
    assert not await rig.sign_in(OTHER_TOUCH)
    assert not await rig.sign_in(good_code())


# Failure and removal


async def test_a_guard_failure_leaves_cores_check_in_charge(rig: Rig) -> None:
    rig.set("both", "enforced")
    rig.add_key()
    with patch.object(rig.store, "mfa_keys_for", side_effect=RuntimeError("boom")):
        assert await rig.sign_in(good_code() + TOUCH)
        assert not await rig.sign_in(bad_code() + TOUCH)
        assert not await rig.sign_in(TOUCH)
        assert not await rig.sign_in("")


async def test_a_logging_failure_does_not_undo_a_block(rig: Rig) -> None:
    rig.set(hardening="enforced")
    code = good_code()
    assert await rig.sign_in(code)
    rig.audit.async_log.side_effect = RuntimeError("boom")
    assert not await rig.sign_in(code)


async def test_remove_restores_cores_check(rig: Rig) -> None:
    rig.set("both", "enforced")
    rig.add_key()
    rig.guard.async_remove()
    assert "async_validate" not in rig.module.__dict__
    assert not rig.guard.available
    assert await rig.sign_in(good_code())
    assert not await rig.sign_in(bad_code())


async def test_remove_leaves_a_later_wrapper_alone(rig: Rig) -> None:
    rig.set("both", "enforced")
    rig.add_key()
    ours = rig.module.async_validate

    async def later(user_id, user_input):
        return await ours(user_id, user_input)

    rig.module.async_validate = later
    rig.guard.async_remove()
    assert rig.module.async_validate is later
    assert await rig.sign_in(good_code())
    assert not await rig.sign_in(bad_code())


async def test_a_lockout_survives_a_reload(rig: Rig) -> None:
    rig.set(hardening="enforced")
    await _fail(rig, 5)
    rig.guard.async_remove()
    again = MfaGuard(rig.hass, rig.store, MagicMock(), MagicMock())
    again.async_install()
    assert not await rig.sign_in(good_code())


async def test_without_a_totp_module_the_guard_reports_unavailable(hass: HomeAssistant) -> None:
    hass.auth = await auth_manager_from_config(hass, [], [])
    store = HaSocData(hass)
    await store.async_load()
    guard = MfaGuard(hass, store, MagicMock(), MagicMock())
    guard.async_install()
    assert not guard.available
    guard.async_remove()


async def test_codes_are_not_logged_or_stored(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG", logger="custom_components.ha_soc")
    rig.set("both", "enforced")
    rig.add_key()
    code = good_code()
    assert await rig.sign_in(code + TOUCH)
    assert not await rig.sign_in(code + TOUCH)
    rig.verify.return_value = UNAVAILABLE
    assert await rig.sign_in(good_code(-1) + TOUCH)
    written = caplog.text + repr(rig.audit.mock_calls) + repr(rig.store.data)
    written += repr(rig.hass.data[mfa_guard.DATA_STATE])
    assert TOUCH not in written
    assert code not in written


# Through core's login flow


async def test_login_flow_end_to_end(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, freezer
) -> None:
    """A password login still stops at the MFA step, and the step uses the guard."""
    freezer.move_to("2026-12-11T12:00:10Z")
    hass.auth = await auth_manager_from_config(
        hass,
        [{"type": "insecure_example", "users": [{"username": "alex", "password": "pw"}]}],
        [{"type": "totp"}],
    )
    user = MockUser(name="Alex", is_owner=True).add_to_auth_manager(hass.auth)
    provider = hass.auth.auth_providers[0]
    credentials = await provider.async_get_or_create_credentials({"username": "alex"})
    await hass.auth.async_link_user(user, credentials)
    await hass.auth.async_enable_user_mfa(user, "totp", {"secret": SECRET})

    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    assert runtime.mfa_guard.available
    runtime.store.async_update_settings(mfa_method="both", mfa_hardening="enforced")
    runtime.store.async_add_mfa_key(KEY_ID, user.id, "Key", "2026-12-11")
    monkeypatch.setattr(runtime.mfa_guard, "async_verify_touch", AsyncMock(return_value=VALID))

    async def mfa_step() -> dict[str, Any]:
        step = await hass.auth.login_flow.async_init((provider.type, provider.id))
        return await hass.auth.login_flow.async_configure(
            step["flow_id"], {"username": "alex", "password": "pw"}
        )

    step = await mfa_step()
    assert step["step_id"] == "mfa"
    step = await hass.auth.login_flow.async_configure(step["flow_id"], {"code": good_code()})
    assert step["errors"] == {"base": "invalid_code"}
    step = await hass.auth.login_flow.async_configure(
        step["flow_id"], {"code": good_code() + TOUCH}
    )
    assert step["type"] == "create_entry"

    assert await hass.config_entries.async_unload(entry.entry_id)
    step = await mfa_step()
    assert step["step_id"] == "mfa"
    step = await hass.auth.login_flow.async_configure(step["flow_id"], {"code": bad_code()})
    assert step["errors"] == {"base": "invalid_code"}
    step = await hass.auth.login_flow.async_configure(step["flow_id"], {"code": good_code()})
    assert step["type"] == "create_entry"
