"""Kiosk sign-in and account settings from <config>/ha_soc/access.yaml.

The owner reviews the difference between the file and the instance, then
applies exactly that difference; nothing here acts on the file by itself.
Rationale is in docs/design.md, the trust boundary in docs/security.md.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

import voluptuous as vol
import yaml

from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.network import is_private

from .atomic_json import fsync_directory
from .const import CONF_MFA_POLICY, MFA_POLICY_AUTO_DEACTIVATE
from .dashboard_files import duplicate_key_warnings, include_target
from .mfa_policy import STATE_MISSING, mfa_state
from .store import HaSocData
from .users import UsersManager

POLICY_FILE = "ha_soc/access.yaml"
PROVIDERS_FILE = "ha_soc/auth_providers.yaml"
MAX_FILE_BYTES = 64 * 1024

AUDIT_CATEGORY_WRITE = "access_policy_write"
AUDIT_CATEGORY_APPLIED = "access_policy_applied"

ERR_CONFLICT = "conflict"
ERR_INVALID = "invalid_policy"
ERR_NOT_APPLIED = "not_applied"
ERR_NOT_FOUND = "not_found"
ERR_UNREADABLE = "unreadable"
ERR_FAILED = "apply_failed"

SIGN_IN_TRUSTED = "trusted_address"
SIGN_IN_GENERATED = "password"

GROUPS = {"users": GROUP_ID_USER, "read_only": GROUP_ID_READ_ONLY}

# Supervisor's own addresses: the host gateway and the proxy in front of Core.
_SUPERVISOR_NETWORK = ipaddress.ip_network("172.30.32.0/24")
_APP_NETWORK = ipaddress.ip_network("172.30.33.0/24")
_USER_ID = re.compile(r"^[0-9a-f]{32}$")

TEMPLATE = """\
# HA SOC access policy. Nothing changes until the owner applies it in HA SOC.
version: 1

# Each kiosk gets its own local-only account without administrator rights.
kiosks: []
#  - name: Hall panel
#    user: Hall Kiosk
#    sign_in: trusted_address
#    address: 192.168.1.50
#  - name: Kitchen tablet
#    user: Kitchen Kiosk
#    sign_in: password

# Existing accounts, by name or id. Settings left out are not changed.
accounts: []
#  - user: Guest
#    active: true
#    local_only: true
#    group: read_only
"""


class AccessPolicyError(Exception):
    """A refusal carrying the code the panel branches on."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ParsedPolicy:
    """The file's entries, or the reasons it cannot be used."""

    kiosks: list[dict[str, Any]] = field(default_factory=list)
    accounts: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class _Plan:
    actions: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    kiosks: list[dict[str, Any]] = field(default_factory=list)


def _name(value: Any) -> str:
    if not isinstance(value, str) or not (value := value.strip()) or len(value) > 64:
        raise vol.Invalid("must be text of 1 to 64 characters")
    return value


def _group(value: Any) -> str:
    if value not in GROUPS:
        raise vol.Invalid(
            "must be users or read_only; administrator rights cannot be granted from this file"
        )
    return value


def _address(value: Any) -> str:
    try:
        address = ipaddress.ip_address(str(value))
    except ValueError:
        raise vol.Invalid("must be exactly one address, not a network or host name") from None
    address = getattr(address, "ipv4_mapped", None) or address
    if address in _SUPERVISOR_NETWORK:
        raise vol.Invalid("belongs to Supervisor, not to a kiosk")
    if not is_private(address):
        raise vol.Invalid("must be a private network address")
    return str(address)


def _kiosk(value: dict[str, Any]) -> dict[str, Any]:
    if (value["sign_in"] == SIGN_IN_TRUSTED) != ("address" in value):
        raise vol.Invalid("address is required for trusted_address and not used for password")
    return value


_POLICY_SCHEMA = vol.Schema(
    {
        vol.Required("version"): vol.All(vol.In([1])),
        vol.Optional("kiosks", default=list): vol.All(
            vol.Any(list, vol.All(None, lambda _: [])),
            [
                vol.All(
                    {
                        vol.Required("name"): _name,
                        vol.Required("user"): _name,
                        vol.Required("sign_in"): vol.In([SIGN_IN_TRUSTED, SIGN_IN_GENERATED]),
                        vol.Optional("address"): _address,
                    },
                    _kiosk,
                )
            ],
        ),
        vol.Optional("accounts", default=list): vol.All(
            vol.Any(list, vol.All(None, lambda _: [])),
            [
                {
                    vol.Required("user"): _name,
                    vol.Optional("active"): bool,
                    vol.Optional("local_only"): bool,
                    vol.Optional("group"): _group,
                }
            ],
        ),
    }
)


def _repeated(entries: list[dict[str, Any]], key: str) -> list[str]:
    values = [entry[key] for entry in entries if key in entry]
    return sorted({value for value in values if values.count(value) > 1})


def parse_policy(text: str) -> ParsedPolicy:
    """Check the file on its own, without looking at the instance.

    Messages name a location and a rule, never a value, because an operator
    may paste a password here by mistake.
    """
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as err:
        mark = getattr(err, "problem_mark", None)
        where = f" on line {mark.line + 1}" if mark else ""
        return ParsedPolicy(errors=[f"The file is not valid YAML{where}"])
    if duplicates := duplicate_key_warnings(text):
        return ParsedPolicy(errors=[f"Line {item['line']}: {item['message']}" for item in duplicates])
    if not isinstance(data, dict):
        return ParsedPolicy(errors=["The file must be a mapping with a version key"])
    try:
        checked = _POLICY_SCHEMA(data)
    except vol.MultipleInvalid as err:
        return ParsedPolicy(
            errors=[
                f"{'.'.join(str(part) for part in item.path) or 'file'}: {item.msg}"
                for item in err.errors
            ]
        )
    policy = ParsedPolicy(kiosks=checked["kiosks"], accounts=checked["accounts"])
    for entries, key, label in (
        (policy.kiosks, "name", "Kiosk name"),
        (policy.kiosks, "user", "Kiosk user"),
        (policy.kiosks, "address", "Kiosk address"),
        (policy.accounts, "user", "Account"),
    ):
        policy.errors.extend(
            f"{label} {value} is listed more than once" for value in _repeated(entries, key)
        )
    return policy


def _find_user(ref: str, users: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """The one account with this id or name; a reason when that is ambiguous or impossible."""
    matches = [user for user in users if ref in (user["id"], user["name"])]
    if len(matches) > 1:
        return None, f"More than one account is named {ref}; use its id instead"
    if not matches and _USER_ID.match(ref):
        return None, f"No account has the id {ref}"
    return (matches[0] if matches else None), None


def _group_label(group_ids: list[str]) -> str:
    labels = {GROUP_ID_ADMIN: "administrators", **{v: k for k, v in GROUPS.items()}}
    return ", ".join(sorted(labels.get(group_id, group_id) for group_id in group_ids)) or "none"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def render_auth_providers(trusted: dict[str, str]) -> str:
    """The auth_providers list for these address to user id pairs.

    The homeassistant provider is always present, because a list without it
    removes password sign-in for everyone.
    """
    providers: list[dict[str, Any]] = []
    if trusted:
        networks = {str(ipaddress.ip_network(address)): uid for address, uid in trusted.items()}
        providers.append(
            {
                "type": "trusted_networks",
                "trusted_networks": list(networks),
                "trusted_users": {network: [uid] for network, uid in networks.items()},
                "allow_bypass_login": True,
            }
        )
    providers.append({"type": "homeassistant"})
    return (
        f"# Generated by HA SOC from {POLICY_FILE}. Edits here are overwritten.\n"
        + yaml.safe_dump(providers, sort_keys=False)
    )


def render_policy(policy: ParsedPolicy) -> str:
    """The policy file for these entries, as the panel's click actions write it."""
    return (
        "# HA SOC access policy. Nothing changes until the owner applies it in HA SOC.\n"
        "# Kiosks & Access in the panel rewrites this file; comments added here are not kept.\n"
        + yaml.safe_dump(
            {"version": 1, "kiosks": policy.kiosks, "accounts": policy.accounts},
            sort_keys=False,
            allow_unicode=True,
        )
    )


def _device_candidate(device: dict[str, Any]) -> dict[str, Any] | None:
    """A network inventory device as a kiosk choice; None when it has no usable address."""
    addresses = sorted(
        (item for item in device.get("addresses") or [] if item.get("ip")),
        key=lambda item: str(item.get("since") or ""),
        reverse=True,
    )
    try:
        address = _address(addresses[0]["ip"]) if addresses else None
    except vol.Invalid:
        address = None
    if address is None or ":" in address:
        return None
    notes = []
    if device.get("mac_kind") == "local":
        notes.append(
            "This device uses a private (randomised) MAC address, so its address can change. "
            "Turn that off for your network on the device and give it a fixed IP in UniFi"
        )
    elif len(addresses) > 1:
        notes.append("This device has changed address before. Give it a fixed IP in UniFi")
    unifi = device.get("unifi") or {}
    return {
        "id": device.get("id"),
        "name": device.get("label") or (device.get("display_name") or {}).get("value") or address,
        "address": address,
        "mac": next(iter(device.get("macs") or []), None),
        "wired": unifi.get("wired"),
        "vlan": unifi.get("vlan"),
        "last_seen": device.get("last_seen"),
        "notes": notes,
    }


def _read_sync(path: str) -> str | None:
    """The file's text, or None when it does not exist; sync, executor-only."""
    if os.path.islink(path) or os.path.islink(os.path.dirname(path)):
        raise AccessPolicyError(ERR_UNREADABLE, "The file or its folder is a symbolic link")
    try:
        with open(path, "rb") as file:
            raw = file.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as err:
        raise AccessPolicyError(ERR_UNREADABLE, f"The file could not be read: {err}") from err
    if len(raw) > MAX_FILE_BYTES:
        raise AccessPolicyError(ERR_UNREADABLE, "The file is larger than 64 KiB")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise AccessPolicyError(ERR_UNREADABLE, "The file is not UTF-8 text") from None


def _write_sync(path: str, text: str) -> None:
    """Replace the file atomically with mode 0600; sync, executor-only."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    tmp_path = f"{path}.tmp"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp_path)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise
    fsync_directory(directory)


def _is_included_sync(config_path: str) -> bool:
    """Whether configuration.yaml itself includes the generated file."""
    try:
        with open(config_path, encoding="utf-8") as file:
            return include_target(file.read(), "homeassistant", "auth_providers") == PROVIDERS_FILE
    except (OSError, UnicodeDecodeError):
        return False


class AccessPolicyManager:
    """Reads, saves, reviews and applies the access policy."""

    def __init__(self, hass: HomeAssistant, store: HaSocData, users: UsersManager) -> None:
        self.hass = hass
        self.store = store
        self.users = users
        self._lock = asyncio.Lock()

    def _path(self, relative: str) -> str:
        return self.hass.config.path(*relative.split("/"))

    async def _async_read(self, relative: str) -> str | None:
        return await self.hass.async_add_executor_job(_read_sync, self._path(relative))

    async def _async_write(self, relative: str, text: str) -> None:
        try:
            await self.hass.async_add_executor_job(_write_sync, self._path(relative), text)
        except OSError as err:
            raise AccessPolicyError(ERR_FAILED, f"{relative} could not be written: {err}") from err

    def _running_trust(self) -> tuple[dict[str, list[Any]], bool, list[str]]:
        """What the running Core trusts: users per network, bypass, and other provider types."""
        trusted: dict[str, list[Any]] = {}
        bypass = True
        others: list[str] = []
        for provider in self.hass.auth.auth_providers:
            if provider.type == "trusted_networks":
                users = {str(net): list(ids) for net, ids in provider.trusted_users.items()}
                trusted |= {str(net): users.get(str(net), []) for net in provider.trusted_networks}
                bypass = bypass and bool(provider.config.get("allow_bypass_login"))
            elif provider.type != "homeassistant":
                others.append(provider.type)
        return trusted, bypass, others

    def _mfa_would_deactivate(self, record: dict[str, Any]) -> bool:
        return (
            self.store.settings.get(CONF_MFA_POLICY) == MFA_POLICY_AUTO_DEACTIVATE
            and mfa_state(self.store, record) == STATE_MISSING
        )

    def _plan_kiosks(
        self, policy: ParsedPolicy, users: list[dict[str, Any]], plan: _Plan
    ) -> dict[str, dict[str, Any]]:
        """Desired account settings per kiosk user reference."""
        proxies = getattr(self.hass.http, "trusted_proxies", None) or []
        desired: dict[str, dict[str, Any]] = {}
        for kiosk in policy.kiosks:
            user, reason = _find_user(kiosk["user"], users)
            if reason:
                plan.errors.append(reason)
                continue
            name = kiosk["name"]
            if address := kiosk.get("address"):
                parsed = ipaddress.ip_address(address)
                if any(parsed in ipaddress.ip_network(proxy) for proxy in proxies):
                    plan.errors.append(
                        f"{name}: the address is a trusted proxy, which Home Assistant never signs in"
                    )
                if parsed in _APP_NETWORK:
                    plan.warnings.append(
                        f"{name}: this is an app address, which can move to another app after a "
                        "restart. Use sign_in: password for the kiosk app"
                    )
                if user and "homeassistant" in user["auth_provider_types"]:
                    plan.warnings.append(f"{name}: this account can also still sign in by password")
            projected = {
                **(user or {"id": "", "is_active": True, "is_admin": False}),
                "local_only": True,
            }
            if self._mfa_would_deactivate(projected):
                plan.warnings.append(
                    f"{name}: the MFA policy will deactivate this account after the grace period. "
                    "Exempt it in Users & Access"
                )
            if user and not user["is_active"]:
                plan.warnings.append(f"{name}: this account is deactivated and cannot sign in")
            desired[user["id"] if user else kiosk["user"]] = {"user": user, "local_only": True}
            plan.kiosks.append(
                {
                    "name": name,
                    "user": user["name"] if user else kiosk["user"],
                    "user_id": user["id"] if user else None,
                    "sign_in": kiosk["sign_in"],
                    "address": kiosk.get("address"),
                    "has_password": bool(user and "homeassistant" in user["auth_provider_types"]),
                }
            )
        if len(desired) != len(plan.kiosks):
            plan.errors.append("Two kiosks use the same account; each kiosk needs its own")
        return desired

    def _plan_accounts(
        self,
        policy: ParsedPolicy,
        users: list[dict[str, Any]],
        desired: dict[str, dict[str, Any]],
        plan: _Plan,
    ) -> None:
        """Merge the accounts section over what the kiosks need."""
        merged: set[str] = set()
        for account in policy.accounts:
            user, reason = _find_user(account["user"], users)
            key = user["id"] if user else account["user"]
            if user is None and key not in desired:
                plan.errors.append(reason or f"No account is named {key}")
                continue
            if key in merged:
                plan.errors.append(f"Account {account['user']} is listed more than once")
            merged.add(key)
            if key in desired and account.get("local_only") is False:
                plan.errors.append(f"{account['user']}: a kiosk account must stay local-only")
            entry = desired.setdefault(key, {"user": user, "account_only": True})
            entry.update({k: v for k, v in account.items() if k != "user"})

    def _plan_actions(self, desired: dict[str, dict[str, Any]], plan: _Plan) -> None:
        for key, want in desired.items():
            user = want["user"]
            if user is None:
                plan.actions.append(
                    {
                        "action": "create_user",
                        "user": key,
                        "group": want.get("group", "users"),
                        "local_only": True,
                        "active": want.get("active", True),
                    }
                )
                continue
            if user["is_owner"]:
                plan.errors.append(f"{user['name']} is the owner, which this file cannot change")
                continue
            is_admin = GROUP_ID_ADMIN in user["groups"]
            if is_admin and "account_only" not in want and "group" not in want:
                plan.errors.append(
                    f"{user['name']} is an administrator; a kiosk needs an account without those rights"
                )
                continue
            changes: dict[str, list[Any]] = {}
            if "active" in want and want["active"] != user["is_active"]:
                changes["active"] = [user["is_active"], want["active"]]
            if "group" in want and user["groups"] != [GROUPS[want["group"]]]:
                changes["group"] = [_group_label(user["groups"]), want["group"]]
            if "local_only" in want and want["local_only"] != user["local_only"]:
                changes["local_only"] = [user["local_only"], want["local_only"]]
            if changes:
                plan.actions.append(
                    {
                        "action": "update_user",
                        "user": user["name"],
                        "user_id": user["id"],
                        "changes": changes,
                    }
                )

    async def _async_plan(self, text: str | None) -> _Plan:
        plan = _Plan()
        policy = parse_policy(text) if text is not None else ParsedPolicy()
        plan.errors.extend(policy.errors)
        if not plan.errors:
            users = await self.users.async_list_users()
            desired = self._plan_kiosks(policy, users, plan)
            self._plan_accounts(policy, users, desired, plan)
            self._plan_actions(desired, plan)
            plan.errors = list(dict.fromkeys(plan.errors))
        if plan.errors:
            plan.actions = []
        return plan

    async def _async_plan_provider(self, plan: _Plan) -> dict[str, Any]:
        """Add the provider file action to the plan and say how far along sign-in is."""
        include = f"homeassistant:\n  auth_providers: !include {PROVIDERS_FILE}\n"
        info: dict[str, Any] = {"path": PROVIDERS_FILE, "include": include, "status": "not_needed"}
        on_disk = await self._async_read(PROVIDERS_FILE)
        kiosks = [kiosk for kiosk in plan.kiosks if kiosk["sign_in"] == SIGN_IN_TRUSTED]
        if plan.errors or (not kiosks and on_disk is None):
            return info

        wanted = {
            str(ipaddress.ip_network(kiosk["address"])): [kiosk["user_id"]] for kiosk in kiosks
        }
        trusted, bypass, others = self._running_trust()
        dropped = sorted(set(trusted) - set(wanted)) + others
        if dropped:
            plan.warnings.append(
                f"Home Assistant now accepts sign-in through {', '.join(dropped)}, which "
                f"{PROVIDERS_FILE} does not contain. That stops once the file is in use"
            )
        rendered = self._render(kiosks)
        if rendered is None or on_disk != rendered:
            plan.actions.append(
                {
                    "action": "write_auth_providers",
                    "path": PROVIDERS_FILE,
                    "addresses": [kiosk["address"] for kiosk in kiosks],
                }
            )
            info["status"] = "pending_apply"
        elif trusted == wanted and not others and (bypass or not wanted):
            info["status"] = "active"
        elif await self.hass.async_add_executor_job(
            _is_included_sync, self.hass.config.path("configuration.yaml")
        ):
            info["status"] = "restart_required"
        else:
            info["status"] = "not_included"
        return info

    @staticmethod
    def _render(kiosks: list[dict[str, Any]]) -> str | None:
        """The provider file, or None while a kiosk account does not exist yet."""
        if any(kiosk["user_id"] is None for kiosk in kiosks):
            return None
        return render_auth_providers({kiosk["address"]: kiosk["user_id"] for kiosk in kiosks})

    async def async_state(self) -> dict[str, Any]:
        """The file, what applying it would change, and the id of that review."""
        text: str | None = None
        exists = True
        try:
            text = await self._async_read(POLICY_FILE)
            exists = text is not None
            plan = await self._async_plan(text)
            provider = await self._async_plan_provider(plan)
        except AccessPolicyError as err:
            plan = _Plan(errors=[err.message])
            provider = {"path": PROVIDERS_FILE, "include": "", "status": "not_needed"}
        sha256 = _sha256(text) if text is not None else None
        review_id = None
        if not plan.errors:
            review_id = _sha256(json.dumps([sha256, plan.kiosks, plan.actions], sort_keys=True))
        return {
            "path": POLICY_FILE,
            "exists": exists,
            "content": text,
            "sha256": sha256,
            "template": TEMPLATE,
            "errors": plan.errors,
            "warnings": plan.warnings,
            "actions": plan.actions,
            "kiosks": plan.kiosks,
            "provider": provider,
            "review_id": review_id,
        }

    async def async_candidates(self, devices: list[dict[str, Any]]) -> dict[str, Any]:
        """The network devices and accounts a kiosk can be made from, without typing either."""
        text = await self._async_read(POLICY_FILE)
        policy = parse_policy(text) if text is not None else ParsedPolicy()
        by_address = {kiosk.get("address"): kiosk["name"] for kiosk in policy.kiosks}
        users = await self.users.async_list_users()
        by_user: dict[str, str] = {}
        for kiosk in policy.kiosks:
            user, _ = _find_user(kiosk["user"], users)
            if user:
                by_user[user["id"]] = kiosk["name"]
        candidates = [item for item in map(_device_candidate, devices) if item]
        for item in candidates:
            item["kiosk"] = by_address.get(item["address"])
        candidates.sort(key=lambda item: str(item["name"]).lower())
        accounts = []
        for user in users:
            reason = None
            if user["is_owner"]:
                reason = "The owner cannot be a kiosk account"
            elif GROUP_ID_ADMIN in user["groups"]:
                reason = "An administrator cannot be a kiosk account"
            accounts.append(
                {
                    "id": user["id"],
                    "name": user["name"],
                    "is_active": user["is_active"],
                    "local_only": user["local_only"],
                    "kiosk": by_user.get(user["id"]),
                    "reason": reason,
                }
            )
        accounts.sort(key=lambda item: str(item["name"]).lower())
        return {"devices": candidates, "accounts": accounts}

    async def _async_edit(self, expected_sha256: str | None, edit: Any) -> None:
        """Rewrite the policy file after ``edit`` changed its parsed entries."""
        async with self._lock:
            current = await self._async_read(POLICY_FILE)
            if (None if current is None else _sha256(current)) != expected_sha256:
                raise AccessPolicyError(ERR_CONFLICT, "The file changed on disk since it was loaded")
            policy = parse_policy(current) if current is not None else ParsedPolicy()
            if policy.errors:
                raise AccessPolicyError(
                    ERR_INVALID, "Fix the access file first: " + "; ".join(policy.errors)
                )
            edit(policy)
            content = render_policy(policy)
            if errors := parse_policy(content).errors:
                raise AccessPolicyError(ERR_INVALID, "; ".join(errors))
            await self._async_write(POLICY_FILE, content)

    async def async_set_kiosk(
        self,
        name: str,
        user: str,
        sign_in: str,
        address: str | None,
        expected_sha256: str | None,
    ) -> None:
        """Add the kiosk to the file, or replace the one with this name. Applies nothing."""
        kiosk = {"name": name, "user": user, "sign_in": sign_in}
        if address is not None:
            kiosk["address"] = address

        def edit(policy: ParsedPolicy) -> None:
            for index, existing in enumerate(policy.kiosks):
                if existing["name"] == name:
                    policy.kiosks[index] = kiosk
                    return
            policy.kiosks.append(kiosk)

        await self._async_edit(expected_sha256, edit)

    async def async_remove_kiosk(self, name: str, expected_sha256: str | None) -> None:
        """Take the kiosk out of the file. Its account is left as it is."""

        def edit(policy: ParsedPolicy) -> None:
            kept = [kiosk for kiosk in policy.kiosks if kiosk["name"] != name]
            if len(kept) == len(policy.kiosks):
                raise AccessPolicyError(ERR_NOT_FOUND, "No kiosk has that name")
            policy.kiosks[:] = kept

        await self._async_edit(expected_sha256, edit)

    async def async_save(self, content: str, expected_sha256: str | None) -> None:
        """Write the policy file; refuses a stale digest or an unusable file."""
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise AccessPolicyError(ERR_INVALID, "The file is larger than 64 KiB")
        if errors := parse_policy(content).errors:
            raise AccessPolicyError(ERR_INVALID, "; ".join(errors))
        async with self._lock:
            current = await self._async_read(POLICY_FILE)
            if (None if current is None else _sha256(current)) != expected_sha256:
                raise AccessPolicyError(ERR_CONFLICT, "The file changed on disk since it was loaded")
            await self._async_write(POLICY_FILE, content)

    async def async_apply(self, review_id: str) -> tuple[list[dict[str, Any]], str | None]:
        """Carry out the reviewed actions; returns those done and why it stopped early."""
        async with self._lock:
            state = await self.async_state()
            if state["errors"]:
                raise AccessPolicyError(ERR_INVALID, "; ".join(state["errors"]))
            if state["review_id"] != review_id:
                raise AccessPolicyError(
                    ERR_CONFLICT, "The file or an account changed since the review. Review it again"
                )
            done: list[dict[str, Any]] = []
            created: dict[str, str] = {}
            for action in state["actions"]:
                if action["action"] == "create_user":
                    try:
                        record = await self.users.async_create_user(
                            action["user"], group_ids=[GROUPS[action["group"]]], local_only=True
                        )
                    except (ValueError, HomeAssistantError) as err:
                        return done, f"{action['user']} could not be created: {err}"
                    created[action["user"]] = record["id"]
                    done.append({**action, "user_id": record["id"]})
                    if not action["active"] and not await self.users.async_update_user(
                        record["id"], is_active=False
                    ):
                        return done, f"{action['user']} could not be deactivated"
                elif action["action"] == "update_user":
                    new = {key: change[1] for key, change in action["changes"].items()}
                    changes: dict[str, Any] = {}
                    if "active" in new:
                        changes["is_active"] = new["active"]
                    if "local_only" in new:
                        changes["local_only"] = new["local_only"]
                    if "group" in new:
                        changes["group_ids"] = [GROUPS[new["group"]]]
                    if not await self.users.async_update_user(action["user_id"], **changes):
                        return done, f"{action['user']} could not be updated"
                    done.append(action)
                else:
                    kiosks = [
                        {**kiosk, "user_id": kiosk["user_id"] or created[kiosk["user"]]}
                        for kiosk in state["kiosks"]
                        if kiosk["sign_in"] == SIGN_IN_TRUSTED
                    ]
                    try:
                        await self._async_write(PROVIDERS_FILE, self._render(kiosks) or "")
                    except AccessPolicyError as err:
                        return done, err.message
                    done.append(action)
            return done, None

    async def async_issue_password(self, kiosk_name: str) -> dict[str, Any]:
        """Give a password kiosk a new generated password, returned once."""
        async with self._lock:
            state = await self.async_state()
            if state["errors"]:
                raise AccessPolicyError(ERR_INVALID, "; ".join(state["errors"]))
            kiosk = next(
                (
                    item
                    for item in state["kiosks"]
                    if item["name"] == kiosk_name and item["sign_in"] == SIGN_IN_GENERATED
                ),
                None,
            )
            if kiosk is None:
                raise AccessPolicyError(ERR_NOT_FOUND, "No password kiosk has that name")
            if kiosk["user_id"] is None or any(
                action.get("user_id") == kiosk["user_id"] for action in state["actions"]
            ):
                raise AccessPolicyError(ERR_NOT_APPLIED, "Apply the policy for this kiosk first")
            result, reason = await self.users.async_issue_password(kiosk["user_id"])
            if result is None:
                raise AccessPolicyError(
                    reason or ERR_FAILED,
                    "Another account already uses this kiosk's user name"
                    if reason == "username_taken"
                    else "The password could not be set",
                )
            return {**result, "user_id": kiosk["user_id"]}
