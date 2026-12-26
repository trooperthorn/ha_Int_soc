"""Versioned persistence for HA SOC's configuration and finding state.

This Store holds settings, the permissions matrix, and finding lifecycle
state. It never holds the audit log (audit.py) or any secret value
(secrets_store.py).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, TypedDict

import homeassistant.util.dt as dt_util
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError
from homeassistant.util.json import SerializationError

from .const import (
    DEFAULT_ACCESS_LEVEL,
    DEFAULT_AUDIT_MAX_BYTES,
    DEFAULT_AUDIT_RETENTION_DAYS,
    DEFAULT_CRASH_FORENSICS_ENABLED,
    DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_DASHBOARD_EDIT_ENABLED,
    DEFAULT_EXTERNAL_CONNECTIONS_ENABLED,
    DEFAULT_GEO_LOOKUP_ENABLED,
    DEFAULT_HYGIENE_SCAN_YAML_DASHBOARDS,
    DEFAULT_MFA_EXEMPT_DEACTIVATED,
    DEFAULT_MFA_EXEMPT_LOCAL_ONLY,
    DEFAULT_MFA_GRACE_PERIOD_DAYS,
    DEFAULT_MFA_HARDENING,
    DEFAULT_MFA_METHOD,
    DEFAULT_MFA_POLICY,
    DEFAULT_MFA_SCOPE,
    DEFAULT_NETSCAN_ENABLED,
    DEFAULT_NETSCAN_MAX_CONCURRENCY,
    DEFAULT_NETSCAN_PORT_LIST,
    DEFAULT_PIHOLE_VERIFY_SSL,
    DEFAULT_SCANNER_ENABLED,
    DEFAULT_SCANNER_NETWORK_CHECKS_ENABLED,
    DEFAULT_SECURITY_SOURCES_ENABLED,
    DEFAULT_SNMP_ENABLED,
    DEFAULT_SNMP_PORT,
    DEFAULT_SSH_COLLECTION_ENABLED,
    DEFAULT_SYSLOG_FACILITY,
    DEFAULT_SYSLOG_FORMAT,
    DEFAULT_SYSLOG_PORT,
    DEFAULT_OBSERVE_ENABLED,
    DEFAULT_OBSERVE_INTERVAL,
    DEFAULT_SYSLOG_RECEIVER_ENABLED,
    DEFAULT_SYSLOG_RECEIVER_PORT,
    DEFAULT_SYSLOG_TLS_VERIFY,
    DEFAULT_SYSLOG_TRANSPORT,
    DEFAULT_TECHNITIUM_VERIFY_SSL,
    DEFAULT_UNIFI_HISTORY_RETENTION_DAYS,
    DEFAULT_UNIFI_MONITOR_ENABLED,
    DEFAULT_UNIFI_MONITOR_INTERVAL,
    DEFAULT_UNIFI_NETWORK_WRITE_ENABLED,
    DEFAULT_UNIFI_VERIFY_SSL,
    DETECTION_RESOLVED,
    STATUS_DISMISSED,
    STATUS_NEW,
    STATUS_RESOLVED,
    STORAGE_KEY,
    STORAGE_SAVE_DELAY,
    SYSLOG_RING_KEY,
    SYSLOG_RING_SAVE_DELAY,
    STORAGE_VERSION_MAJOR,
    STORAGE_VERSION_MINOR,
    SYSLOG_RECEIVER_MAX_ENTRIES,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_EVIDENCE_RETENTION_DAYS = 365

DEFAULT_NVD_LOOKUPS_ENABLED = True

_EVIDENCE_FINDING_TABLES = ("vuln_findings", "misconfig_findings", "scanner_findings")


class SettingsData(TypedDict):
    # Secret values never live here; they are in secrets_store.py.
    audit_retention_days: int
    audit_max_bytes: int
    syslog_transport: str
    syslog_format: str
    syslog_host: str | None
    syslog_port: int
    syslog_tls_verify: bool
    syslog_facility: int
    # Syslog RECEIVER (opposite direction, e.g. logspout forwarding container
    # logs to HA SOC over UDP): off by default, distinct port from the exporter.
    syslog_receiver_enabled: bool
    # Observe push; the ingest key is a secret and lives in secrets_store.py.
    observe_enabled: bool
    observe_url: str | None
    observe_host_name: str | None
    observe_interval_seconds: int
    observe_ca_pem: str | None
    observe_cert_sha256: str | None
    syslog_receiver_port: int
    evidence_retention_days: int
    scanner_enabled: bool
    scanner_network_checks_enabled: bool
    # Off by default: reading YAML dashboards is a wider trust boundary; see docs/security.md.
    hygiene_scan_yaml_dashboards: bool
    # Off by default: the owner opts in before any admin can rewrite a dashboard file.
    dashboard_edit_enabled: bool
    # Off by default: the owner opts in before HA SOC opens an SSH session to a device.
    ssh_collection_enabled: bool
    # The device SSH account the UniFi controller pushes site-wide.
    ssh_username: str | None
    nvd_lookups_enabled: bool
    # Off by default: the owner opts in before the DB-IP country file is downloaded (geoip.py).
    geo_lookup_enabled: bool
    # Phase 1: informational master switch only, does not gate any integration's
    # runtime behavior yet. Server-stamped ISO timestamp of the last change.
    external_connections_enabled: bool
    external_connections_changed_at: str | None
    # Sparse rule id -> {parameter: value}; read effective values via detections.thresholds().
    detection_thresholds: dict[str, dict[str, Any]]
    access_level: str
    mfa_policy: str
    mfa_grace_period_days: int
    mfa_policy_scope: str
    mfa_exempt_local_only: bool
    mfa_exempt_deactivated: bool
    mfa_method: str
    mfa_hardening: str
    # Not a credential on its own; the matching API key lives in the secret store.
    yubico_client_id: str | None
    # domain -> included in Security Integrations Health; a missing domain means enabled.
    security_sources_enabled: dict[str, bool]
    # Empty host means "not configured"; API keys live in the secret store.
    unifi_network_host: str | None
    # Suggestion write-back; the write key lives in the secret store.
    unifi_network_write_enabled: bool
    unifi_network_verify_ssl: bool
    # Background monitor (unifi_monitor.py) and its history file; off by default.
    unifi_monitor_enabled: bool
    unifi_monitor_interval: int
    unifi_history_retention_days: int
    unifi_threat_ignore_rules: list[dict[str, Any]]
    unifi_protect_host: str | None
    unifi_protect_verify_ssl: bool
    # Empty host means "not configured"; the app password lives in the secret store.
    pihole_host: str | None
    pihole_verify_ssl: bool
    pihole_iot_cidr: str | None
    # Technitium: host and token are optional keys written by the panel; only the flag is defaulted.
    technitium_verify_ssl: bool
    # SNMP credentials live in the secret store.
    snmp_enabled: bool
    snmp_listen_address: str | None
    snmp_port: int
    snmp_username: str | None
    # Netscan carries no credentials; the whole config lives here.
    netscan_enabled: bool
    netscan_port_list: list[int]
    netscan_max_concurrency: int
    netscan_extra_networks: list[str]
    network_events_enabled: bool
    network_events_include_addresses: bool
    # See crash_forensics.py's module docstring for why this is a heartbeat
    # file rather than a Supervisor-reported flag.
    crash_forensics_enabled: bool
    heartbeat_interval_seconds: int


class StoreData(TypedDict):
    """Shape of the JSON persisted under .storage/ha_soc.storage."""

    settings: SettingsData
    # {seq, hash, at} mirror of the audit chain's last flushed head; None until the first flush.
    audit_head: dict[str, Any] | None
    # user_id -> dashboard url_path -> {"views": {view_path: bool}, "sidebar_hidden": bool}
    permissions_matrix: dict[str, dict[str, Any]]
    # finding_id -> finding record (see vulns.py / health.py / scanner.py for field shapes)
    vuln_findings: dict[str, dict[str, Any]]
    misconfig_findings: dict[str, dict[str, Any]]
    scanner_findings: dict[str, dict[str, Any]]
    # detection_id -> detection record (see detections.py)
    detections: dict[str, dict[str, Any]]
    # user_id -> behavioral baselines learned by the detection engine
    user_baselines: dict[str, dict[str, Any]]
    # daily posture-score snapshots for the dashboard's 30d sparkline
    posture_history: list[dict[str, Any]]
    # posture term -> ISO timestamp of the FIRST time it computed from real data
    posture_terms: dict[str, str]
    # {"last_pass_completed_at": ISO}, written by detections.py, read by risk.py
    detections_meta: dict[str, Any]
    # {"last_scan_completed_at": ISO}, written and read by vulns.py; empty until the first scan
    vulns_meta: dict[str, Any]
    # config_entry_id -> rolling 24h health counters (health.py writes, risk.py reads)
    integration_health: dict[str, dict[str, Any]]
    # user_id -> ISO timestamp MFA non-compliance was first observed; cleared on compliance
    mfa_grace_started: dict[str, str]
    # user_id -> "exempt" | "required"; honoured only while local-only or deactivated
    mfa_overrides: dict[str, str]
    # YubiKey public ID -> {user_id, label, added_at, last_used_at}
    mfa_touch_keys: dict[str, dict[str, Any]]
    # latest result from the HA SOC Probe add-on; None until it has reported once
    host_probe: dict[str, Any] | None
    # vid:pid:serial_number -> {ignored_at, ignored_by, raw_name} (see peripherals.py)
    peripheral_ignored: dict[str, dict[str, Any]]
    # finding_id -> {status, at, by, detail} for Network Security suggestions (see network_security.py)
    network_suggestions: dict[str, dict[str, Any]]
    # See firewall.py's module docstring for the state machine.
    firewall: dict[str, Any]
    # "github": per-repo provenance cache keyed "owner/repo"; "refreshed_at": last refresh
    integration_security: dict[str, Any]
    # Config only; breach counters and usage history are never persisted.
    resource_watchdog: dict[str, Any]
    # user_id -> view_id -> {"order": [section_id, ...], "hidden": [section_id, ...]}
    panel_layout: dict[str, dict[str, dict[str, Any]]]
    # last bounded, non-secret runtime report from the Probe's snmpd supervisor
    snmp_status: dict[str, Any] | None
    # last netscan cycle's discovered hosts, from the Probe; owner-only to read
    # (LAN service map = reconnaissance asset, see docs/security.md).
    netscan_result: dict[str, Any] | None
    # Bounded ring buffer of received syslog entries (most recent
    # SYSLOG_RECEIVER_MAX_ENTRIES kept, oldest dropped first). No long-term
    # persistence/rotation this phase; see syslog_receiver.py's module docstring.
    syslog_receiver_entries: list[dict[str, Any]]
    # last bounded, non-secret runtime report from the Probe's syslog receiver
    # supervisor (enabled/running, entry count, last-received timestamp).
    syslog_receiver_status: dict[str, Any] | None
    # ISO timestamp of the owner's last "rescan now" request; the Probe's poll
    # loop compares this against what it last actioned (see netscan.py's
    # run script) and triggers an out-of-cycle scan on a change. None until
    # the first request.
    netscan_rescan_requested_at: str | None
    # source slug -> {"seq", "hash", "at"}: the last external audit record accepted per source
    external_audit_heads: dict[str, dict[str, Any]]
    # UniFi configuration baseline (CM-6) and the drift transitions since it:
    # {"baseline": {accepted_at, accepted_by, digest, snapshot} | None, "history": [...]}
    unifi_ledger: dict[str, Any]
    # {"host_keys": {host: {"fingerprint", "pinned_at"}}}: trust on first
    # use, and a later mismatch is refused rather than re-pinned.
    unifi_ssh: dict[str, Any]
    # When the owner last forced a HACS refresh or update from the panel.
    hacs_updates: dict[str, Any]


def default_store_data() -> StoreData:
    """Return a fresh, empty StoreData structure."""
    return StoreData(
        settings=SettingsData(
            audit_retention_days=DEFAULT_AUDIT_RETENTION_DAYS,
            audit_max_bytes=DEFAULT_AUDIT_MAX_BYTES,
            syslog_transport=DEFAULT_SYSLOG_TRANSPORT,
            syslog_format=DEFAULT_SYSLOG_FORMAT,
            syslog_host=None,
            syslog_port=DEFAULT_SYSLOG_PORT,
            syslog_tls_verify=DEFAULT_SYSLOG_TLS_VERIFY,
            syslog_facility=DEFAULT_SYSLOG_FACILITY,
            syslog_receiver_enabled=DEFAULT_SYSLOG_RECEIVER_ENABLED,
            observe_enabled=DEFAULT_OBSERVE_ENABLED,
            observe_url=None,
            observe_host_name=None,
            observe_interval_seconds=DEFAULT_OBSERVE_INTERVAL,
            observe_ca_pem=None,
            observe_cert_sha256=None,
            syslog_receiver_port=DEFAULT_SYSLOG_RECEIVER_PORT,
            evidence_retention_days=DEFAULT_EVIDENCE_RETENTION_DAYS,
            scanner_enabled=DEFAULT_SCANNER_ENABLED,
            scanner_network_checks_enabled=DEFAULT_SCANNER_NETWORK_CHECKS_ENABLED,
            hygiene_scan_yaml_dashboards=DEFAULT_HYGIENE_SCAN_YAML_DASHBOARDS,
            dashboard_edit_enabled=DEFAULT_DASHBOARD_EDIT_ENABLED,
            ssh_collection_enabled=DEFAULT_SSH_COLLECTION_ENABLED,
            ssh_username=None,
            nvd_lookups_enabled=DEFAULT_NVD_LOOKUPS_ENABLED,
            geo_lookup_enabled=DEFAULT_GEO_LOOKUP_ENABLED,
            external_connections_enabled=DEFAULT_EXTERNAL_CONNECTIONS_ENABLED,
            external_connections_changed_at=None,
            detection_thresholds={},
            access_level=DEFAULT_ACCESS_LEVEL,
            mfa_policy=DEFAULT_MFA_POLICY,
            mfa_grace_period_days=DEFAULT_MFA_GRACE_PERIOD_DAYS,
            mfa_policy_scope=DEFAULT_MFA_SCOPE,
            mfa_exempt_local_only=DEFAULT_MFA_EXEMPT_LOCAL_ONLY,
            mfa_exempt_deactivated=DEFAULT_MFA_EXEMPT_DEACTIVATED,
            mfa_method=DEFAULT_MFA_METHOD,
            mfa_hardening=DEFAULT_MFA_HARDENING,
            yubico_client_id=None,
            security_sources_enabled=dict(DEFAULT_SECURITY_SOURCES_ENABLED),
            unifi_network_host=None,
            unifi_network_write_enabled=DEFAULT_UNIFI_NETWORK_WRITE_ENABLED,
            unifi_network_verify_ssl=DEFAULT_UNIFI_VERIFY_SSL,
            unifi_monitor_enabled=DEFAULT_UNIFI_MONITOR_ENABLED,
            unifi_monitor_interval=DEFAULT_UNIFI_MONITOR_INTERVAL,
            unifi_history_retention_days=DEFAULT_UNIFI_HISTORY_RETENTION_DAYS,
            unifi_threat_ignore_rules=[],
            unifi_protect_host=None,
            unifi_protect_verify_ssl=DEFAULT_UNIFI_VERIFY_SSL,
            pihole_host=None,
            pihole_verify_ssl=DEFAULT_PIHOLE_VERIFY_SSL,
            pihole_iot_cidr=None,
            technitium_verify_ssl=DEFAULT_TECHNITIUM_VERIFY_SSL,
            snmp_enabled=DEFAULT_SNMP_ENABLED,
            snmp_listen_address=None,
            snmp_port=DEFAULT_SNMP_PORT,
            snmp_username=None,
            netscan_enabled=DEFAULT_NETSCAN_ENABLED,
            netscan_port_list=list(DEFAULT_NETSCAN_PORT_LIST),
            netscan_max_concurrency=DEFAULT_NETSCAN_MAX_CONCURRENCY,
            netscan_extra_networks=[],
            network_events_enabled=False,
            network_events_include_addresses=False,
            crash_forensics_enabled=DEFAULT_CRASH_FORENSICS_ENABLED,
            heartbeat_interval_seconds=DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        ),
        audit_head=None,
        permissions_matrix={},
        vuln_findings={},
        misconfig_findings={},
        scanner_findings={},
        detections={},
        user_baselines={},
        posture_history=[],
        posture_terms={},
        detections_meta={},
        vulns_meta={},
        integration_health={},
        mfa_grace_started={},
        mfa_overrides={},
        mfa_touch_keys={},
        host_probe=None,
        peripheral_ignored={},
        network_suggestions={},
        firewall={
            "known_rules": None,
            "known_rules_reported_at": None,
            "pending": None,
            "history": [],
        },
        integration_security={"github": {}, "refreshed_at": None},
        unifi_ledger={"baseline": None, "history": []},
        unifi_ssh={"host_keys": {}},
        hacs_updates={"last_refresh": None, "last_update": None},
        resource_watchdog={
            "enabled": False,
            "default_cpu_percent": 85,
            "default_memory_percent": 85,
            "default_action": "restart",
            "sustained_samples": 3,
            "interval_seconds": 60,
            # slug -> {cpu_percent, memory_percent, action, enabled}; missing keys inherit the defaults
            "overrides": {},
            # slug -> {"memory_mb": int|None, "cpus": float|None} Docker caps for the Probe to apply
            "hard_limits": {},
            # slug -> {"status": applied|failed|denied, "detail", "at"}, the Probe's last report
            "hard_limit_state": {},
        },
        panel_layout={},
        snmp_status=None,
        netscan_result=None,
        netscan_rescan_requested_at=None,
        external_audit_heads={},
        syslog_receiver_entries=[],
        syslog_receiver_status=None,
    )


# (host key, verify key) of each direct connection whose verify default changed to True.
_TLS_VERIFY_PAIRS = (
    ("unifi_network_host", "unifi_network_verify_ssl"),
    ("unifi_protect_host", "unifi_protect_verify_ssl"),
    ("pihole_host", "pihole_verify_ssl"),
    ("technitium_host", "technitium_verify_ssl"),
)


# The StoreData field that is persisted in its own file (see HaSocData._ring_store).
_RING_FIELD = "syslog_receiver_entries"


class StoreSaveError(HomeAssistantError):
    """The HA SOC store could not be written to disk."""


class HaSocStore(Store[StoreData]):
    """Store subclass carrying HA SOC's migration history.

    Core's Store logs a failed write and swallows it, so a caller that saves
    "now" cannot tell success from failure. The subclass counts failures so
    ``HaSocData.async_save_now`` can raise.
    """

    save_failures = 0
    last_save_error: str | None = None
    # Called with True after a write succeeds and False after it fails, whichever path
    # (delayed or direct) started it. Core swallows delayed write errors, so this is the
    # only way for the owner to learn that a delayed write did not happen.
    on_write_result: Callable[[bool], None] | None = None

    async def _async_write_data(self, data: dict[str, Any]) -> None:
        try:
            await super()._async_write_data(data)
        except (WriteError, SerializationError, OSError) as err:
            self.save_failures += 1
            self.last_save_error = str(err)
            if self.on_write_result is not None:
                self.on_write_result(False)
            raise
        if self.on_write_result is not None:
            self.on_write_result(True)

    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: dict[str, Any],
    ) -> dict[str, Any]:
        _LOGGER.debug(
            "No migration needed from %s.%s", old_major_version, old_minor_version
        )
        return old_data


class HaSocData:
    """Thin manager around the Store: load-once, mutate-in-memory, debounced save."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # private + atomic: the file is written 0o600 via temp file and rename, like core's auth store.
        self._store = HaSocStore(
            hass,
            STORAGE_VERSION_MAJOR,
            STORAGE_KEY,
            private=True,
            atomic_writes=True,
            minor_version=STORAGE_VERSION_MINOR,
        )
        # The syslog ring lives in its own file so that log traffic never rewrites the
        # monolithic store (about 1.2 MB of the ring at the default bound).
        self._ring_store = HaSocStore(
            hass,
            STORAGE_VERSION_MAJOR,
            SYSLOG_RING_KEY,
            private=True,
            atomic_writes=True,
            minor_version=STORAGE_VERSION_MINOR,
        )
        self._ring_dirty = False
        self._ring_flushing = False
        self._ring_store.on_write_result = self._on_ring_write_result
        # True while the ring has been found in the monolithic file and the ring file has
        # not yet been written; the main payload keeps the entries until it has.
        self._ring_in_main = False
        self.data: StoreData = default_store_data()
        # Runtime-only cache resolved lazily by probe.py; never persisted.
        self.supervisor_user_id: str | None = None

    def _main_payload(self) -> dict[str, Any]:
        """The data written to the monolithic store: everything except the syslog ring.

        While a ring found in an older monolithic file has not yet reached its own file,
        it stays in the payload so that a crash at any moment leaves it in one of the two.
        """
        if self._ring_in_main:
            return dict(self.data)
        return {k: v for k, v in self.data.items() if k != _RING_FIELD}

    def _on_ring_write_result(self, ok: bool) -> None:
        """Track the ring file's state after every write attempt, delayed or direct."""
        if ok:
            self._ring_in_main = False
            return
        self._ring_dirty = True
        if not self._ring_flushing:
            # A delayed write failed: try again later rather than waiting for the next line.
            self._ring_store.async_delay_save(self._ring_payload, SYSLOG_RING_SAVE_DELAY)

    def _ring_payload(self) -> dict[str, Any]:
        # Core calls this when it writes, so the flag clears exactly when the data is taken.
        self._ring_dirty = False
        return {"entries": self.data.get(_RING_FIELD) or []}

    async def _async_load_ring(self, legacy: Any) -> None:
        """Load the ring from its own file.

        An older install kept the ring inside the monolithic store. That copy is used when
        the ring file does not exist yet. The ring file is written first, and only after that
        write succeeds does the monolithic store stop carrying the entries and get a save
        scheduled, so at every point in time at least one of the two files holds them. If
        the write fails the entries stay in the monolithic store and the write is retried
        on flush.
        """
        stored = await self._ring_store.async_load()
        entries = stored.get("entries") if isinstance(stored, dict) else None
        if isinstance(entries, list):
            self.data[_RING_FIELD] = entries[-SYSLOG_RECEIVER_MAX_ENTRIES:]  # type: ignore[literal-required]
        elif isinstance(legacy, list) and legacy:
            self.data[_RING_FIELD] = legacy[-SYSLOG_RECEIVER_MAX_ENTRIES:]  # type: ignore[literal-required]
            self._ring_in_main = True
            self._ring_dirty = True
            await self._async_flush_ring()
            if not self._ring_in_main:
                self.async_schedule_save()
        else:
            self.data[_RING_FIELD] = []  # type: ignore[literal-required]

    async def async_load(self) -> bool:
        """Load persisted state. Returns True if a prior save existed."""
        stored = await self._store.async_load()
        legacy_ring = stored.get(_RING_FIELD) if isinstance(stored, dict) else None
        if stored is not None:
            # Merge onto defaults so a Store from an older minor version cannot KeyError.
            defaults = default_store_data()
            defaults.update(stored)  # type: ignore[typeddict-item]
            # update() merges one level deep, so the nested settings dict is re-merged separately.
            settings_defaults = default_store_data()["settings"]
            settings_defaults.update(stored.get("settings") or {})  # type: ignore[typeddict-item]
            self._migrate_legacy_learning_period(settings_defaults)
            self._pin_legacy_tls_verification(settings_defaults, stored.get("settings") or {})
            defaults["settings"] = settings_defaults
            self.data = defaults
        await self._async_load_ring(legacy_ring)
        return stored is not None

    @staticmethod
    def _pin_legacy_tls_verification(merged: dict[str, Any], stored: dict[str, Any]) -> None:
        """Keep an existing connection's old behaviour when the default turned on.

        Before the default changed, a connection whose verify flag was never saved
        ran unverified. For a connection with a host and no saved flag, write the
        old value (False) so the upgrade does not break it; the Repairs issue
        raised from the same data tells the owner. A connection with no host has
        nothing to keep and takes the new default.
        """
        for host_key, verify_key in _TLS_VERIFY_PAIRS:
            if stored.get(host_key) and verify_key not in stored:
                merged[verify_key] = False

    @staticmethod
    def _migrate_legacy_learning_period(settings: dict[str, Any]) -> None:
        """Copy risk_learning_period_days into the per-rule learning_days.

        Rule ids are literal strings because store.py must not import
        detections.py (detections imports this module).
        """
        legacy = settings.pop("risk_learning_period_days", None)
        if legacy is None:
            return
        thresholds = settings.setdefault("detection_thresholds", {})
        for rule in ("new_ip_login", "off_hours_anomaly"):
            thresholds.setdefault(rule, {}).setdefault("learning_days", legacy)
        _LOGGER.info(
            "HA SOC: migrated risk_learning_period_days=%s into the per-rule "
            "learning_days detection thresholds",
            legacy,
        )

    def async_schedule_save(self) -> None:
        """Debounced save, safe to call after every small mutation."""
        self._store.async_delay_save(self._main_payload, STORAGE_SAVE_DELAY)

    async def async_save_now(self) -> None:
        """Write the store immediately, cancelling any pending debounced save.

        Raises StoreSaveError when the file could not be written. The in-memory
        data is kept and another debounced save is scheduled, because core clears
        the pending save before it writes: without that, changes still waiting
        in the debounce window would reach the disk only if a later change
        happened to schedule a save.
        """
        await self._async_write_now(rearm=True)

    async def _async_write_now(self, *, rearm: bool) -> None:
        failures = self._store.save_failures
        error: StoreSaveError | None = None
        try:
            await self._store.async_save(self._main_payload())
        except StoreSaveError as err:
            error = err
        except Exception as err:  # noqa: BLE001 - any write failure is one error to callers
            error = StoreSaveError(f"Could not save the HA SOC store: {err}")
            error.__cause__ = err
        if error is None and self._store.save_failures != failures:
            error = StoreSaveError(
                f"Could not save the HA SOC store: {self._store.last_save_error}"
            )
        if error is not None:
            if rearm:
                self.async_schedule_save()
            raise error

    async def async_flush(self) -> None:
        """Write now so a reload or unload keeps changes made inside the debounce window.

        Never raises: teardown must finish, and the failure is logged. Does not
        schedule a retry, because a timer or final-write listener left behind by
        a stopped entry could later overwrite what the next instance wrote.
        """
        try:
            await self._async_write_now(rearm=False)
        except StoreSaveError:
            _LOGGER.exception("HA SOC could not flush its store while stopping")
        await self._async_flush_ring()

    async def _async_flush_ring(self) -> None:
        """Write the syslog ring now if it changed since its last write. Never raises."""
        if not self._ring_dirty:
            return
        self._ring_flushing = True
        try:
            await self._ring_store.async_save(self._ring_payload())
        except Exception:  # noqa: BLE001 - teardown must finish
            self._ring_dirty = True
            _LOGGER.exception("HA SOC could not write the syslog ring file")
        finally:
            self._ring_flushing = False

    @property
    def settings(self) -> SettingsData:
        return self.data["settings"]

    def async_update_settings(self, **changes: Any) -> None:
        self.data["settings"].update(changes)  # type: ignore[typeddict-item]
        self.async_schedule_save()

    def external_audit_head(self, source: str) -> dict[str, Any] | None:
        heads = self.data.setdefault("external_audit_heads", {})  # type: ignore[misc]
        head = heads.get(source)
        return dict(head) if isinstance(head, dict) else None

    def async_set_external_audit_head(self, source: str, head: dict[str, Any]) -> None:
        """The head only advances; a regressing call is a replay and is dropped."""
        heads = self.data.setdefault("external_audit_heads", {})  # type: ignore[misc]
        current = heads.get(source)
        if isinstance(current, dict) and int(current.get("seq", 0)) >= int(head["seq"]):
            return
        heads[source] = head
        self.async_schedule_save()

    def async_set_audit_head(self, head: dict[str, Any]) -> None:
        """Record the audit chain's flushed head ({seq, hash, at}).

        The mirror only ever advances; a regressing call is dropped.
        """
        current = self.data.get("audit_head")
        if isinstance(current, dict):
            try:
                if int(current.get("seq", 0)) >= int(head["seq"]):
                    return
            except (TypeError, ValueError, KeyError):
                pass
        self.data["audit_head"] = head
        self.async_schedule_save()

    def get_user_dashboard_policy(self, user_id: str, url_path: str) -> dict[str, Any]:
        return (
            self.data["permissions_matrix"]
            .get(user_id, {})
            .get(url_path, {"views": {}, "sidebar_hidden": False})
        )

    def async_set_user_dashboard_policy(
        self, user_id: str, url_path: str, policy: dict[str, Any]
    ) -> None:
        self.data["permissions_matrix"].setdefault(user_id, {})[url_path] = policy
        self.async_schedule_save()

    def async_purge_user(self, user_id: str) -> None:
        """Garbage-collect stale matrix entries for a deleted user."""
        self.data["permissions_matrix"].pop(user_id, None)
        self.data["user_baselines"].pop(user_id, None)
        self.data["mfa_grace_started"].pop(user_id, None)
        self.data["mfa_overrides"].pop(user_id, None)
        self.data["panel_layout"].pop(user_id, None)
        self.async_remove_mfa_keys(user_id)
        self.async_schedule_save()

    def mfa_keys_for(self, user_id: str) -> dict[str, dict[str, Any]]:
        """This user's YubiKeys: public ID -> record."""
        return {
            public_id: key
            for public_id, key in self.data["mfa_touch_keys"].items()
            if key.get("user_id") == user_id
        }

    def async_add_mfa_key(self, public_id: str, user_id: str, label: str, at: str) -> None:
        self.data["mfa_touch_keys"][public_id] = {
            "user_id": user_id,
            "label": label,
            "added_at": at,
            "last_used_at": None,
        }
        self.async_schedule_save()

    def async_touch_mfa_key(self, public_id: str, at: str) -> None:
        """Record a successful sign-in with this key."""
        if (key := self.data["mfa_touch_keys"].get(public_id)) is not None:
            key["last_used_at"] = at
            self.async_schedule_save()

    def async_remove_mfa_keys(self, user_id: str, public_id: str | None = None) -> int:
        """Remove one of a user's keys, or all of them. Returns how many were removed."""
        doomed = [
            key_id for key_id in self.mfa_keys_for(user_id) if public_id in (None, key_id)
        ]
        for key_id in doomed:
            del self.data["mfa_touch_keys"][key_id]
        if doomed:
            self.async_schedule_save()
        return len(doomed)

    def async_reset_mfa_grace(self) -> None:
        """Start every grace period again on the next policy pass."""
        self.data["mfa_grace_started"].clear()
        self.async_schedule_save()

    def async_set_mfa_override(self, user_id: str, override: str | None) -> None:
        if override is None:
            self.data["mfa_overrides"].pop(user_id, None)
        else:
            self.data["mfa_overrides"][user_id] = override
        self.async_schedule_save()

    def get_user_panel_layout(self, user_id: str, view_id: str) -> dict[str, Any]:
        """Return {"order", "hidden"} for one user's view, or {} when never customized."""
        return self.data["panel_layout"].get(user_id, {}).get(view_id, {})

    def async_set_user_panel_layout(
        self, user_id: str, view_id: str, order: list[str], hidden: list[str]
    ) -> None:
        self.data["panel_layout"].setdefault(user_id, {})[view_id] = {
            "order": order,
            "hidden": hidden,
        }
        self.async_schedule_save()

    def _findings_table(self, table: str) -> dict[str, dict[str, Any]]:
        return self.data[table]  # type: ignore[literal-required]

    def async_upsert_finding(self, table: str, finding_id: str, finding: dict[str, Any]) -> None:
        existing = self._findings_table(table).get(finding_id)
        if existing is not None:
            if existing.get("status") == STATUS_RESOLVED and existing.get("status_by") is None:
                # Resolved by the system when the condition went away, and now seen again: reopen.
                finding["status"] = STATUS_NEW
                finding["status_by"] = None
                finding["status_at"] = None
            else:
                # Must overwrite, not setdefault: producers set "status": "new" unconditionally.
                finding["status"] = existing.get("status", "new")
                finding["status_by"] = existing.get("status_by")
                finding["status_at"] = existing.get("status_at")
            finding["note"] = existing.get("note")
            finding["first_seen"] = existing.get("first_seen", finding.get("first_seen"))
        self._findings_table(table)[finding_id] = finding
        self.async_schedule_save()

    def async_set_finding_status(
        self, table: str, finding_id: str, status: str, *, by_user_id: str | None, note: str | None, at: str
    ) -> dict[str, Any] | None:
        """Set a finding's status; returns ``{"old_status": ...}`` or None for an unknown id."""
        finding = self._findings_table(table).get(finding_id)
        if finding is None:
            return None
        old_status = finding.get("status")
        finding["status"] = status
        finding["status_by"] = by_user_id
        finding["status_at"] = at
        if note is not None:
            finding["note"] = note
        self.async_schedule_save()
        return {"old_status": old_status}

    def async_upsert_detection(self, detection_id: str, detection: dict[str, Any]) -> None:
        """Insert or replace a detection row, preserving analyst state.

        The branch is a no-op when the caller passes the existing dict
        object back (detections.py does).
        """
        existing = self.data["detections"].get(detection_id)
        if existing is not None and existing is not detection:
            detection["status"] = existing.get("status", detection.get("status"))
            for key in ("status_by", "status_at", "previous_status"):
                if key in existing:
                    detection[key] = existing[key]
        self.data["detections"][detection_id] = detection
        self.async_schedule_save()

    def async_set_detection_status(
        self,
        detection_id: str,
        status: str,
        *,
        by_user_id: str | None = None,
        at: str | None = None,
    ) -> dict[str, Any] | None:
        """Set a detection's status, recording who, when, and what it was.

        Returns the mutated detection, or None when no such detection
        exists (nothing changed, nothing should be audited).
        """
        detection = self.data["detections"].get(detection_id)
        if detection is None:
            return None
        detection["previous_status"] = detection.get("status")
        detection["status"] = status
        detection["status_by"] = by_user_id
        detection["status_at"] = at
        self.async_schedule_save()
        return detection

    def async_note_detection_pass_completed(self, at_iso: str) -> None:
        """Record that a detection pass finished (read by risk.py)."""
        self.data["detections_meta"]["last_pass_completed_at"] = at_iso
        self.async_schedule_save()

    def async_note_vuln_scan_completed(self, at_iso: str) -> None:
        """Record that a vulnerability scan finished (read by vulns.py)."""
        self.data["vulns_meta"]["last_scan_completed_at"] = at_iso
        self.async_schedule_save()

    def async_prune_evidence(self, now: datetime) -> dict[str, int]:
        """Prune closed-out evidence older than evidence_retention_days.

        Only resolved detections and resolved/dismissed findings are
        eligible. Returns per-table removal counts.
        """
        retention_days = self.settings.get(
            "evidence_retention_days", DEFAULT_EVIDENCE_RETENTION_DAYS
        )
        cutoff = dt_util.as_utc(now) - timedelta(days=retention_days)
        removed: dict[str, int] = {}

        def _is_expired(record: dict[str, Any], fallback_keys: tuple[str, ...]) -> bool:
            for key in ("status_at", *fallback_keys):
                raw = record.get(key)
                if raw:
                    moment = dt_util.parse_datetime(raw)
                    if moment is not None:
                        return moment < cutoff
            # No parseable timestamp: keep the record rather than guess its age.
            return False

        detections = self.data["detections"]
        expired_ids = [
            det_id
            for det_id, det in detections.items()
            if det.get("status") == DETECTION_RESOLVED
            and _is_expired(det, ("last_seen", "ts"))
        ]
        for det_id in expired_ids:
            del detections[det_id]
        removed["detections"] = len(expired_ids)

        for table in _EVIDENCE_FINDING_TABLES:
            findings = self._findings_table(table)
            expired_ids = [
                finding_id
                for finding_id, finding in findings.items()
                if finding.get("status") in (STATUS_RESOLVED, STATUS_DISMISSED)
                and _is_expired(finding, ("last_seen", "first_seen"))
            ]
            for finding_id in expired_ids:
                del findings[finding_id]
            removed[table] = len(expired_ids)

        if any(removed.values()):
            self.async_schedule_save()
            _LOGGER.debug("HA SOC evidence retention pruned: %s", removed)
        return removed

    def async_mark_posture_term_computed(self, term: str, at_iso: str) -> None:
        """Record the FIRST time a posture term computed from real data.

        Only the first stamp is ever kept.
        """
        terms = self.data["posture_terms"]
        if term not in terms:
            terms[term] = at_iso
            self.async_schedule_save()

    def async_append_posture_snapshot(self, snapshot: dict[str, Any], *, max_days: int = 90) -> None:
        history = self.data["posture_history"]
        history.append(snapshot)
        if len(history) > max_days:
            del history[: len(history) - max_days]
        self.async_schedule_save()

    def async_set_suggestion_decision(
        self, finding_id: str, status: str | None, *, by_user_id: str | None, at: str, detail: Any = None
    ) -> None:
        decisions = self.data.setdefault("network_suggestions", {})  # type: ignore[misc]
        if status is None:
            decisions.pop(finding_id, None)
        else:
            decisions[finding_id] = {"status": status, "at": at, "by": by_user_id, "detail": detail}
        self.async_schedule_save()

    def async_set_unifi_ssh(self, value: dict[str, Any]) -> None:
        """Replace the SSH host-key pin table wholesale."""
        self.data["unifi_ssh"] = value
        self.async_schedule_save()

    def async_set_unifi_ledger(self, ledger: dict[str, Any]) -> None:
        """Replace the UniFi baseline and drift history wholesale.

        config_ledger.py owns the shape and always reads-modifies-writes the
        whole structure, so a partial setter would only invite two writers
        with different ideas of what is in it.
        """
        self.data["unifi_ledger"] = ledger
        self.async_schedule_save()

    def async_set_host_probe_result(self, result: dict[str, Any]) -> None:
        self.data["host_probe"] = result
        self.async_schedule_save()

    def async_set_snmp_status(self, status: dict[str, Any]) -> None:
        self.data["snmp_status"] = status
        self.async_schedule_save()

    def async_set_netscan_result(self, result: dict[str, Any]) -> None:
        self.data["netscan_result"] = result
        self.async_schedule_save()

    def async_set_syslog_receiver_status(self, status: dict[str, Any]) -> None:
        self.data["syslog_receiver_status"] = status
        self.async_schedule_save()

    def async_append_syslog_entries(
        self, entries: list[dict[str, Any]], *, max_entries: int = SYSLOG_RECEIVER_MAX_ENTRIES
    ) -> None:
        """Append received syslog entries to the bounded ring buffer.

        Oldest entries are dropped first once the buffer exceeds
        ``max_entries``; there is no rotation-to-disk in this phase (see
        syslog_receiver.py's module docstring).
        """
        if not entries:
            return
        buffer = self.data.setdefault("syslog_receiver_entries", [])  # type: ignore[misc]
        buffer.extend(entries)
        if len(buffer) > max_entries:
            del buffer[: len(buffer) - max_entries]
        # Only the ring file is written, on a long delay; the monolithic store is untouched.
        self._ring_dirty = True
        self._ring_store.async_delay_save(self._ring_payload, SYSLOG_RING_SAVE_DELAY)

    def async_request_netscan_rescan(self, at: str) -> None:
        """Record an owner "rescan now" request; the Probe picks it up on its
        next poll (see ha_soc_probe_netscan's run script)."""
        self.data["netscan_rescan_requested_at"] = at
        self.async_schedule_save()

    def async_set_peripheral_ignored(
        self, key: str, ignored: bool, *, by_user_id: str | None, raw_name: str, at: str
    ) -> None:
        if ignored:
            self.data["peripheral_ignored"][key] = {
                "ignored_at": at,
                "ignored_by": by_user_id,
                "raw_name": raw_name,
            }
        else:
            self.data["peripheral_ignored"].pop(key, None)
        self.async_schedule_save()
