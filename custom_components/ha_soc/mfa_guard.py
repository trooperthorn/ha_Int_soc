"""Guard around core's authenticator app (TOTP) check at sign-in.

Core keeps the secrets, enrollment and login flow. This wraps the live module's
``async_validate`` to add touch codes, code reuse protection and a lockout.
Design, limits and failure behavior: docs/security.md, "Multi-factor sign-in".
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import re
import time
from typing import Any
import unicodedata

from homeassistant.auth.mfa_modules.totp import INPUT_FIELD_CODE, TotpAuthModule
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.http import current_request
import homeassistant.util.dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .audit import AuditLog
from .const import (
    AUDIT_MFA_CODE_REUSED,
    AUDIT_MFA_LOCKOUT,
    AUDIT_MFA_TOUCH_UNAVAILABLE,
    CONF_MFA_HARDENING,
    CONF_MFA_METHOD,
    CONF_YUBICO_API_KEY,
    CONF_YUBICO_CLIENT_ID,
    DOMAIN,
    MFA_HARDENING_ENFORCED,
    MFA_HARDENING_OFF,
    MFA_METHOD_BOTH,
    MFA_METHOD_EITHER,
    MFA_METHOD_TOTP_ONLY,
    MFA_METHOD_TOUCH_ONLY,
)
from .secrets_store import HaSocSecretStore
from .store import HaSocData
from .yubico_otp import OTP_RE, Outcome, YubicoReply, async_verify, public_id

_LOGGER = logging.getLogger(__name__)

# Longer than the 90 seconds one code stays valid under core's one-step window.
REUSE_WINDOW_SECONDS = 120
LOCKOUT_FAILURES = 5
LOCKOUT_BASE_SECONDS = 5 * 60
LOCKOUT_MAX_SECONDS = 60 * 60
TOUCH_OUTAGE_ALLOWANCE_SECONDS = 10 * 60

TOTP_MODULE_ID = "totp"

_INPUT_RE = re.compile(rf"(?P<totp>[0-9]{{6}})?(?P<touch>{OTP_RE.pattern})?")

Validate = Callable[[str, dict[str, Any]], Awaitable[bool]]


@dataclass
class _UserState:
    """Sign-in bookkeeping for one user. Times are monotonic seconds."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    failures: int = 0
    lockouts: int = 0
    locked_until: float = 0.0
    totp_allowed_until: float = 0.0
    accepted: dict[str, float] = field(default_factory=dict, repr=False)


# In hass.data so a reload of the entry does not clear a lockout. Never persisted.
DATA_STATE: HassKey[dict[str, _UserState]] = HassKey(f"{DOMAIN}_mfa_guard")


def _now() -> float:
    return time.monotonic()


def parse_code(raw: Any) -> tuple[str | None, str | None]:
    """Split sign-in input into its 6-digit and touch parts; (None, None) when neither."""
    # NFKC because pyotp compares that way: a full-width copy of a used code must match it.
    text = unicodedata.normalize("NFKC", str(raw or "")).strip().lower()
    match = _INPUT_RE.fullmatch(text)
    return (match["totp"], match["touch"]) if match else (None, None)


class MfaGuard:
    """Installs and removes the wrapper, and decides each MFA step."""

    def __init__(
        self,
        hass: HomeAssistant,
        store: HaSocData,
        secrets: HaSocSecretStore,
        audit: AuditLog,
    ) -> None:
        self.hass = hass
        self._store = store
        self._secrets = secrets
        self._audit = audit
        self._active = False
        self._installed: list[tuple[TotpAuthModule, Any, Any]] = []
        self._states = hass.data.setdefault(DATA_STATE, {})

    @property
    def available(self) -> bool:
        """True when core has an authenticator app module for the guard to cover."""
        return bool(self._installed)

    @callback
    def async_install(self) -> None:
        self._active = True
        for module in self.hass.auth.auth_mfa_modules:
            if not isinstance(module, TotpAuthModule):
                continue
            previous = module.__dict__.get("async_validate")
            wrapper = self._wrap(module.async_validate)
            module.async_validate = wrapper  # type: ignore[method-assign]
            self._installed.append((module, wrapper, previous))
        if not self._installed:
            _LOGGER.warning(
                "Home Assistant has no authenticator app (TOTP) module loaded, "
                "so HA SOC's sign-in hardening and touch codes do nothing"
            )

    @callback
    def async_remove(self) -> None:
        """Restore core's check. A wrapper someone else has since wrapped just passes through."""
        self._active = False
        for module, wrapper, previous in self._installed:
            if module.__dict__.get("async_validate") is not wrapper:
                continue
            if previous is None:
                del module.__dict__["async_validate"]
            else:
                module.async_validate = previous  # type: ignore[method-assign]
        self._installed.clear()

    @callback
    def async_clear_user(self, user_id: str) -> None:
        """Forget a user's failures and lockout, keeping the codes already used."""
        if (state := self._states.get(user_id)) is None:
            return
        state.failures = 0
        state.lockouts = 0
        state.locked_until = 0.0
        state.totp_allowed_until = 0.0

    @callback
    def locked_seconds(self, user_id: str) -> int:
        """Seconds left on a user's lockout, 0 when not locked."""
        state = self._states.get(user_id)
        if state is None or self._hardening != MFA_HARDENING_ENFORCED:
            return 0
        return max(0, round(state.locked_until - _now()))

    @property
    def _hardening(self) -> str:
        return self._store.settings.get(CONF_MFA_HARDENING, MFA_HARDENING_OFF)

    @property
    def _method(self) -> str:
        return self._store.settings.get(CONF_MFA_METHOD, MFA_METHOD_TOTP_ONLY)

    async def async_verify_touch(self, otp: str) -> YubicoReply:
        return await async_verify(
            self.hass,
            self._store.settings.get(CONF_YUBICO_CLIENT_ID),
            await self._secrets.async_get(CONF_YUBICO_API_KEY),
            otp,
        )

    def _wrap(self, original: Validate) -> Validate:
        async def async_validate(user_id: str, user_input: dict[str, Any]) -> bool:
            if not self._active or (
                self._hardening == MFA_HARDENING_OFF and self._method == MFA_METHOD_TOTP_ONLY
            ):
                return await original(user_id, user_input)
            state = self._states.setdefault(user_id, _UserState())
            async with state.lock:
                try:
                    return await self._async_decide(original, state, user_id, user_input)
                except Exception:
                    _LOGGER.exception(
                        "HA SOC's sign-in guard failed; only the authenticator app code is checked"
                    )
                totp, _touch = parse_code(user_input.get(INPUT_FIELD_CODE))
                return await original(user_id, {INPUT_FIELD_CODE: totp or ""})

        return async_validate

    async def _async_decide(
        self,
        original: Validate,
        state: _UserState,
        user_id: str,
        user_input: dict[str, Any],
    ) -> bool:
        now = _now()
        hardening = self._hardening
        if hardening == MFA_HARDENING_ENFORCED and now < state.locked_until:
            return False

        keys = self._store.mfa_keys_for(user_id)
        method = self._method if keys else MFA_METHOD_TOTP_ONLY
        totp, touch = parse_code(user_input.get(INPUT_FIELD_CODE))

        allowance = method == MFA_METHOD_TOUCH_ONLY and now < state.totp_allowed_until
        if not _has_required_parts(method, totp, touch, allowance):
            return self._failed(state, user_id, now)
        if touch is not None and public_id(touch) not in keys:
            return self._failed(state, user_id, now)

        if totp is not None:
            if not await original(user_id, {INPUT_FIELD_CODE: totp}):
                return self._failed(state, user_id, now)
            if hardening != MFA_HARDENING_OFF and state.accepted.get(totp, 0.0) > now:
                blocked = hardening == MFA_HARDENING_ENFORCED
                self._report(AUDIT_MFA_CODE_REUSED, user_id, {"blocked": blocked})
                if blocked:
                    return False

        if touch is None:
            if allowance:
                self._report(
                    AUDIT_MFA_TOUCH_UNAVAILABLE,
                    user_id,
                    {"result": "signed_in_without_touch", "method": method},
                )
        else:
            reply = await self.async_verify_touch(touch)
            if reply.outcome is Outcome.INVALID:
                return self._failed(state, user_id, now)
            if reply.outcome is Outcome.UNAVAILABLE:
                if totp is None:
                    if method == MFA_METHOD_TOUCH_ONLY:
                        state.totp_allowed_until = _now() + TOUCH_OUTAGE_ALLOWANCE_SECONDS
                    self._report(
                        AUDIT_MFA_TOUCH_UNAVAILABLE,
                        user_id,
                        {"result": "not_checked", "method": method, "reason": reply.status},
                    )
                    return False
                self._report(
                    AUDIT_MFA_TOUCH_UNAVAILABLE,
                    user_id,
                    {
                        "result": "signed_in_without_touch",
                        "method": method,
                        "reason": reply.status,
                    },
                )
            else:
                self._store.async_touch_mfa_key(public_id(touch), dt_util.utcnow().isoformat())

        self._succeeded(state, totp)
        return True

    @callback
    def _succeeded(self, state: _UserState, totp: str | None) -> None:
        now = _now()
        state.failures = 0
        state.lockouts = 0
        state.locked_until = 0.0
        state.accepted = {code: until for code, until in state.accepted.items() if until > now}
        if totp is not None:
            state.accepted[totp] = now + REUSE_WINDOW_SECONDS

    @callback
    def _failed(self, state: _UserState, user_id: str, now: float) -> bool:
        """Count a wrong code. Always False, so callers can return it."""
        if self._hardening == MFA_HARDENING_OFF:
            return False
        state.failures += 1
        if state.failures < LOCKOUT_FAILURES:
            return False
        enforced = self._hardening == MFA_HARDENING_ENFORCED
        detail: dict[str, Any] = {"blocked": enforced, "failures": state.failures}
        state.failures = 0
        if enforced:
            seconds = min(LOCKOUT_BASE_SECONDS * 2**state.lockouts, LOCKOUT_MAX_SECONDS)
            state.lockouts += 1
            state.locked_until = now + seconds
            detail["minutes"] = seconds // 60
        self._report(AUDIT_MFA_LOCKOUT, user_id, detail)
        return False

    @callback
    def _report(self, category: str, user_id: str, detail: dict[str, Any]) -> None:
        """Audit a sign-in event. A logging failure must not change the decision."""
        try:
            request = current_request.get()
            self._audit.async_log(
                category,
                user_id=user_id,
                ip=request.remote if request is not None else None,
                detail=detail,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("HA SOC could not record a sign-in event")


def _has_required_parts(
    method: str, totp: str | None, touch: str | None, totp_allowed: bool
) -> bool:
    """Whether the parts entered are the ones the method asks for."""
    if method == MFA_METHOD_BOTH:
        return totp is not None and touch is not None
    if method == MFA_METHOD_EITHER:
        return totp is not None or touch is not None
    if method == MFA_METHOD_TOUCH_ONLY:
        return touch is not None or (totp is not None and totp_allowed)
    return totp is not None and touch is None
