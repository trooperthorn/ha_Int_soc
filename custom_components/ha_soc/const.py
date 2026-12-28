"""Constants shared across every HA SOC module.

Only values that cross module boundaries live here; module-local constants
stay next to the code that uses them.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform

DOMAIN = "ha_soc"
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

STORAGE_KEY = f"{DOMAIN}.storage"
STORAGE_VERSION_MAJOR = 1
STORAGE_VERSION_MINOR = 0
STORAGE_SAVE_DELAY = 15  # seconds, debounced
# The syslog receiver ring has its own storage file so log traffic never rewrites the main store.
SYSLOG_RING_KEY = f"{DOMAIN}.syslog_ring"
# Log lines are low value and arrive constantly, so the ring file is written at most this often
# (and once more when the entry stops or reloads).
SYSLOG_RING_SAVE_DELAY = 300  # seconds, debounced

# Audit JSONL files and the chain head live here; never written on the event loop.
AUDIT_STORAGE_SUBDIR = f"{DOMAIN}_audit"

# A topic is appended to the signal, e.g. f"{SIGNAL_UPDATE}_users".
SIGNAL_UPDATE = f"{DOMAIN}_update"
# Sent with the normalized client list each time a UniFi network snapshot yields
# one, so the inventory can use the controller as a second source without a
# fetch of its own.
SIGNAL_UNIFI_CLIENTS = f"{DOMAIN}_unifi_clients"
# Sent with the gateway's WAN address when a UniFi snapshot reports one.
SIGNAL_UNIFI_WAN = f"{DOMAIN}_unifi_wan"

# Custom bus event fired for user-built automations (ha_soc_alert).
EVENT_ALERT = f"{DOMAIN}_alert"

ACCESS_LEVEL_OWNER_ONLY = "owner_only"
ACCESS_LEVEL_OWNER_AND_ADMINS = "owner_and_admins"
DEFAULT_ACCESS_LEVEL = ACCESS_LEVEL_OWNER_ONLY
CONF_ACCESS_LEVEL = "access_level"

MFA_POLICY_AUDIT_ONLY = "audit_only"
MFA_POLICY_AUTO_DEACTIVATE = "auto_deactivate"
DEFAULT_MFA_POLICY = MFA_POLICY_AUDIT_ONLY
DEFAULT_MFA_GRACE_PERIOD_DAYS = 14
CONF_MFA_POLICY = "mfa_policy"
CONF_MFA_GRACE_PERIOD_DAYS = "mfa_grace_period_days"

MFA_SCOPE_ADMINS = "admins"
MFA_SCOPE_ALL_USERS = "all_users"
MFA_SCOPES = [MFA_SCOPE_ADMINS, MFA_SCOPE_ALL_USERS]
DEFAULT_MFA_SCOPE = MFA_SCOPE_ADMINS
CONF_MFA_SCOPE = "mfa_policy_scope"
DEFAULT_MFA_EXEMPT_LOCAL_ONLY = False
CONF_MFA_EXEMPT_LOCAL_ONLY = "mfa_exempt_local_only"
DEFAULT_MFA_EXEMPT_DEACTIVATED = True
CONF_MFA_EXEMPT_DEACTIVATED = "mfa_exempt_deactivated"
MFA_OVERRIDE_EXEMPT = "exempt"
MFA_OVERRIDE_REQUIRED = "required"
MFA_OVERRIDES = [MFA_OVERRIDE_EXEMPT, MFA_OVERRIDE_REQUIRED]

# What the sign-in guard accepts and how it reacts; see docs/security.md.
MFA_METHOD_TOTP_ONLY = "totp_only"
MFA_METHOD_TOUCH_ONLY = "touch_only"
MFA_METHOD_EITHER = "either"
MFA_METHOD_BOTH = "both"
MFA_METHODS = [MFA_METHOD_TOTP_ONLY, MFA_METHOD_TOUCH_ONLY, MFA_METHOD_EITHER, MFA_METHOD_BOTH]
MFA_METHODS_NEEDING_KEY = frozenset({MFA_METHOD_TOUCH_ONLY, MFA_METHOD_BOTH})
DEFAULT_MFA_METHOD = MFA_METHOD_TOTP_ONLY
CONF_MFA_METHOD = "mfa_method"
MFA_HARDENING_OFF = "off"
MFA_HARDENING_PARTIAL = "partial"
MFA_HARDENING_ENFORCED = "enforced"
MFA_HARDENING_LEVELS = [MFA_HARDENING_OFF, MFA_HARDENING_PARTIAL, MFA_HARDENING_ENFORCED]
DEFAULT_MFA_HARDENING = MFA_HARDENING_OFF
CONF_MFA_HARDENING = "mfa_hardening"
CONF_YUBICO_CLIENT_ID = "yubico_client_id"
CONF_YUBICO_API_KEY = "yubico_api_key"

AUDIT_MFA_LOCKOUT = "mfa_lockout"
AUDIT_MFA_CODE_REUSED = "mfa_code_reused"
AUDIT_MFA_TOUCH_UNAVAILABLE = "mfa_touch_unavailable"

DEFAULT_AUDIT_RETENTION_DAYS = 90
DEFAULT_AUDIT_MAX_BYTES = 200 * 1024 * 1024  # 200 MB
DEFAULT_SCANNER_ENABLED = True
DEFAULT_SCANNER_NETWORK_CHECKS_ENABLED = False
DEFAULT_RISK_LEARNING_PERIOD_DAYS = 14

CONF_AUDIT_RETENTION_DAYS = "audit_retention_days"
CONF_AUDIT_MAX_BYTES = "audit_max_bytes"
CONF_SCANNER_ENABLED = "scanner_enabled"
CONF_SCANNER_NETWORK_CHECKS_ENABLED = "scanner_network_checks_enabled"
CONF_HYGIENE_SCAN_YAML_DASHBOARDS = "hygiene_scan_yaml_dashboards"
DEFAULT_HYGIENE_SCAN_YAML_DASHBOARDS = False
CONF_DASHBOARD_EDIT_ENABLED = "dashboard_edit_enabled"
DEFAULT_DASHBOARD_EDIT_ENABLED = False
CONF_SSH_COLLECTION_ENABLED = "ssh_collection_enabled"
DEFAULT_SSH_COLLECTION_ENABLED = False
# opt-in: nothing is downloaded and no address is located until the owner turns it on.
CONF_GEO_LOOKUP_ENABLED = "geo_lookup_enabled"
DEFAULT_GEO_LOOKUP_ENABLED = False
# The site-wide account the controller pushes to every adopted device.
CONF_SSH_USERNAME = "ssh_username"
CONF_NVD_API_KEY = "nvd_api_key"
CONF_GITHUB_TOKEN = "github_token"
CONF_RISK_LEARNING_PERIOD_DAYS = "risk_learning_period_days"

CONF_CRASH_FORENSICS_ENABLED = "crash_forensics_enabled"
DEFAULT_CRASH_FORENSICS_ENABLED = True
CONF_HEARTBEAT_INTERVAL_SECONDS = "heartbeat_interval_seconds"
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 30
MIN_HEARTBEAT_INTERVAL_SECONDS = 10
MAX_HEARTBEAT_INTERVAL_SECONDS = 300

SYSLOG_TRANSPORT_DISABLED = "disabled"
SYSLOG_TRANSPORT_UDP = "udp"
SYSLOG_TRANSPORT_TCP = "tcp"
SYSLOG_TRANSPORT_TLS = "tls"
SYSLOG_TRANSPORTS = (
    SYSLOG_TRANSPORT_DISABLED,
    SYSLOG_TRANSPORT_UDP,
    SYSLOG_TRANSPORT_TCP,
    SYSLOG_TRANSPORT_TLS,
)
DEFAULT_SYSLOG_TRANSPORT = SYSLOG_TRANSPORT_DISABLED
DEFAULT_SYSLOG_PORT = 514
DEFAULT_SYSLOG_TLS_VERIFY = True
DEFAULT_SYSLOG_FACILITY = 16  # local0
SYSLOG_FORMAT_RFC5424_JSON = "rfc5424_json"
SYSLOG_FORMAT_CEF = "cef"
SYSLOG_FORMAT_RAW_JSON = "raw_json"
SYSLOG_FORMATS = (
    SYSLOG_FORMAT_RFC5424_JSON,
    SYSLOG_FORMAT_CEF,
    SYSLOG_FORMAT_RAW_JSON,
)
DEFAULT_SYSLOG_FORMAT = SYSLOG_FORMAT_RFC5424_JSON
CONF_SYSLOG_TRANSPORT = "syslog_transport"
CONF_SYSLOG_FORMAT = "syslog_format"
CONF_SYSLOG_HOST = "syslog_host"
CONF_SYSLOG_PORT = "syslog_port"
CONF_SYSLOG_TLS_VERIFY = "syslog_tls_verify"
CONF_SYSLOG_FACILITY = "syslog_facility"

CONF_EXTERNAL_CONNECTIONS_ENABLED = "external_connections_enabled"
CONF_EXTERNAL_CONNECTIONS_CHANGED_AT = "external_connections_changed_at"
# Phase 1: informational master switch only. It does not gate any
# integration's runtime behavior yet; it is surfaced for the owner's
# visibility and stamped with a server-computed timestamp on change.
DEFAULT_EXTERNAL_CONNECTIONS_ENABLED = True

# Slug of the companion HA SOC Probe add-on (ha_soc_probe/config.yaml), used
# to target Supervisor add-on operations such as a remote restart.
PROBE_ADDON_SLUG = "ha_soc_probe"

CONF_SNMP_ENABLED = "snmp_enabled"
CONF_SNMP_LISTEN_ADDRESS = "snmp_listen_address"
CONF_SNMP_PORT = "snmp_port"
CONF_SNMP_USERNAME = "snmp_username"
CONF_SNMP_AUTH_PASSPHRASE = "snmp_auth_passphrase"
CONF_SNMP_PRIV_PASSPHRASE = "snmp_priv_passphrase"
DEFAULT_SNMP_ENABLED = False
DEFAULT_SNMP_PORT = 161

# Optional local-subnet host/port discovery: TCP-connect liveness + banner grab + TLS cert
# read + ARP-table MAC vendor label, stdlib-only in the Probe (no NET_RAW/ICMP). See
# docs/security.md "Netscan capability" and docs/THREAT-MODEL.md's netscan row.
CONF_NETSCAN_ENABLED = "netscan_enabled"
DEFAULT_NETSCAN_ENABLED = False
CONF_NETSCAN_PORT_LIST = "netscan_port_list"
DEFAULT_NETSCAN_PORT_LIST: list[int] = [22, 23, 80, 443, 445, 3389, 8080, 8443]
CONF_NETSCAN_MAX_CONCURRENCY = "netscan_max_concurrency"
DEFAULT_NETSCAN_MAX_CONCURRENCY = 32
# Bus events for automations, off by default (docs/NETWORK-INVENTORY-DESIGN.md, phase 9).
# The second switch adds the MAC and address to the payload; any automation can
# read a bus event, so the default payload names the device by id and label only.
CONF_NETWORK_EVENTS_ENABLED = "network_events_enabled"
CONF_NETWORK_EVENTS_INCLUDE_ADDRESSES = "network_events_include_addresses"
EVENT_NETWORK_DEVICE_NEW = "ha_soc_network_device_new"
EVENT_NETWORK_DEVICE_DOWN = "ha_soc_network_device_down"
EVENT_NETWORK_DEVICE_BACK = "ha_soc_network_device_back"
# Further private IPv4 networks the Probe sweeps besides its own subnets.
CONF_NETSCAN_EXTRA_NETWORKS = "netscan_extra_networks"
NETSCAN_MAX_EXTRA_NETWORKS = 8
NETSCAN_EXTRA_PREFIX_MIN = 22
NETSCAN_EXTRA_PREFIX_MAX = 30
NETSCAN_PORT_MIN = 1
NETSCAN_PORT_MAX = 65535
NETSCAN_MAX_PORT_LIST_ENTRIES = 64
NETSCAN_MAX_CONCURRENCY_MIN = 1
NETSCAN_MAX_CONCURRENCY_MAX = 128

CONF_SYSLOG_RECEIVER_ENABLED = "syslog_receiver_enabled"
CONF_SYSLOG_RECEIVER_PORT = "syslog_receiver_port"
DEFAULT_SYSLOG_RECEIVER_ENABLED = False
# Distinct from the exporter's own port (default 514) and from SNMP's 161, to
# avoid an owner accidentally pointing logspout at HA SOC's own export port.
DEFAULT_SYSLOG_RECEIVER_PORT = 5514
# Bounded ring buffer: most recent N entries kept in the Store, oldest dropped
# first. No rotation-to-disk this phase; see docs/protocol.md's syslog section.
SYSLOG_RECEIVER_MAX_ENTRIES = 2000
# Per-ingest-call batch cap and per-field length caps the Probe's relayed
# batches are bounded to (mirrors NETSCAN_MAX_HOSTS_PER_RESULT's reasoning).
SYSLOG_RECEIVER_MAX_BATCH = 200
SYSLOG_RECEIVER_MESSAGE_MAX = 4096
SYSLOG_RECEIVER_FIELD_MAX = 255
SYSLOG_RECEIVER_STATUS_ERROR_MAX = 200

# Same shape as poll_snmp_config: the Probe's syslog receiver polls this for
# its owner-controlled enabled flag and listen port.
SERVICE_POLL_SYSLOG_RECEIVER_CONFIG = "poll_syslog_receiver_config"
# Field name carrying a batch of received syslog entries inside
# ingest_probe_result's payload, matching netscan_result's single-ingest-
# endpoint shape.
SERVICE_INGEST_SYSLOG_ENTRIES = "syslog_entries"

CONF_UNIFI_NETWORK_HOST = "unifi_network_host"
CONF_UNIFI_NETWORK_API_KEY = "unifi_network_api_key"
CONF_UNIFI_NETWORK_VERIFY_SSL = "unifi_network_verify_ssl"
# Suggestion write-back to the controller: off by default, and only ever with its own write-scoped key.
CONF_UNIFI_NETWORK_WRITE_ENABLED = "unifi_network_write_enabled"
CONF_UNIFI_NETWORK_WRITE_API_KEY = "unifi_network_write_api_key"
DEFAULT_UNIFI_NETWORK_WRITE_ENABLED = False

# Owner decisions on Network Security suggestions (HaSocData.data["network_suggestions"]).
SUGGESTION_STATUS_PLANNED = "planned"
SUGGESTION_STATUS_IGNORED = "ignored"
SUGGESTION_STATUS_APPLIED = "applied"
SUGGESTION_STATUSES = [SUGGESTION_STATUS_PLANNED, SUGGESTION_STATUS_IGNORED, SUGGESTION_STATUS_APPLIED]
# Remediations HA SOC can carry out itself when the write path is on; everything else is manual.
REMEDIATION_DISABLE_FIREWALL_POLICY = "disable_firewall_policy"
REMEDIATION_DISABLE_ACL_RULE = "disable_acl_rule"
# Background UniFi monitor (unifi_monitor.py): off by default. When on, it reads
# the client list and the threat events every interval and keeps the history in
# its own file (unifi_history.py); docs/decisions.md, "UniFi history and monitor".
CONF_UNIFI_MONITOR_ENABLED = "unifi_monitor_enabled"
DEFAULT_UNIFI_MONITOR_ENABLED = False
CONF_UNIFI_MONITOR_INTERVAL = "unifi_monitor_interval"
DEFAULT_UNIFI_MONITOR_INTERVAL = 60
UNIFI_MONITOR_INTERVAL_MIN = 30
UNIFI_MONITOR_INTERVAL_MAX = 600
CONF_UNIFI_HISTORY_RETENTION_DAYS = "unifi_history_retention_days"
DEFAULT_UNIFI_HISTORY_RETENTION_DAYS = 30
# [{"cidr": "203.0.113.0/24", "match": "src"|"dst"|"either", "severities": ["low", ...]}].
# A matching threat is stored with ignored=True and fires no event.
CONF_UNIFI_THREAT_IGNORE_RULES = "unifi_threat_ignore_rules"
UNIFI_THREAT_IGNORE_RULES_MAX = 50
EVENT_UNIFI_THREAT = "ha_soc_unifi_threat"
# Suffixed with connected, disconnected, roamed or moved; fired for watched devices only.
EVENT_UNIFI_CLIENT_PREFIX = "ha_soc_unifi_client_"
CONF_UNIFI_PROTECT_HOST = "unifi_protect_host"
CONF_UNIFI_PROTECT_API_KEY = "unifi_protect_api_key"
CONF_UNIFI_PROTECT_VERIFY_SSL = "unifi_protect_verify_ssl"

# On for a new install; an owner whose console uses a self-signed certificate opts out
# explicitly. An existing install keeps the value it had (see HaSocData.async_load and
# docs/decisions.md).
DEFAULT_UNIFI_VERIFY_SSL = True

# Hardcoded literals; only the host ever comes from the user.
UNIFI_NETWORK_API_PATH = "/proxy/network/integration/v1"
UNIFI_PROTECT_API_PATH = "/proxy/protect/integration/v1"
# The controller's private v2 API. Used for one read route only, traffic-flows
# for threat events, from unifi_threats.py (docs/decisions.md, "UniFi threat
# events"); the Integration API has no threat, IPS or event route.
UNIFI_NETWORK_V2_PATH = "/proxy/network/v2/api/site"

CONF_PIHOLE_HOST = "pihole_host"
CONF_PIHOLE_API_KEY = "pihole_api_key"
CONF_PIHOLE_VERIFY_SSL = "pihole_verify_ssl"
CONF_PIHOLE_IOT_CIDR = "pihole_iot_cidr"
DEFAULT_PIHOLE_VERIFY_SSL = True
PIHOLE_API_PATH = "/api"

# Technitium DNS Server: a parallel, independently-configurable DNS visibility
# source alongside Pi-hole (not a replacement); see docs/decisions.md.
CONF_TECHNITIUM_HOST = "technitium_host"
CONF_TECHNITIUM_API_TOKEN = "technitium_api_token"
CONF_TECHNITIUM_VERIFY_SSL = "technitium_verify_ssl"
DEFAULT_TECHNITIUM_VERIFY_SSL = True
TECHNITIUM_API_PATH = "/api"

# Observe push (docs/design.md, "Observe push"). Off by default; the options flow writes
# these. The URL, host name and interval live in the store; the ingest key is a secret.
CONF_OBSERVE_ENABLED = "observe_enabled"
CONF_OBSERVE_URL = "observe_url"
CONF_OBSERVE_INGEST_KEY = "observe_ingest_key"
CONF_OBSERVE_HOST_NAME = "observe_host_name"
CONF_OBSERVE_INTERVAL = "observe_interval_seconds"
# How to trust an Observe server whose certificate no public CA signed (docs/design.md,
# "Observe push"). Both are public data, so both live in the store; at most one is set.
CONF_OBSERVE_CA_PEM = "observe_ca_pem"
CONF_OBSERVE_FINGERPRINT = "observe_cert_sha256"
DEFAULT_OBSERVE_ENABLED = False
DEFAULT_OBSERVE_INTERVAL = 60
MIN_OBSERVE_INTERVAL = 30
MAX_OBSERVE_INTERVAL = 3600

# Every credential-shaped setting belongs here; async_log and ws_settings_get redact by it.
SECRET_SETTING_KEYS: frozenset[str] = frozenset(
    {
        CONF_NVD_API_KEY,
        CONF_GITHUB_TOKEN,
        CONF_UNIFI_NETWORK_API_KEY,
        CONF_UNIFI_NETWORK_WRITE_API_KEY,
        CONF_UNIFI_PROTECT_API_KEY,
        CONF_PIHOLE_API_KEY,
        CONF_TECHNITIUM_API_TOKEN,
        CONF_SNMP_AUTH_PASSPHRASE,
        CONF_SNMP_PRIV_PASSPHRASE,
        CONF_OBSERVE_INGEST_KEY,
        CONF_YUBICO_API_KEY,
        # Generated, never accepted from the client; listed here so it is
        # masked in every settings representation like any other secret.
        "ssh_private_key",
    }
)
REDACTED_PLACEHOLDER = "[redacted]"

# The only keys ever read out of another integration's config entry; see docs/security.md.
INTEGRATION_LOCATOR_KEYS: tuple[str, ...] = (
    "host",
    "hosts",
    "ip",
    "ip_address",
    "address",
    "url",
    "base_url",
    "device",
    "port",
    "serial_port",
    "serial_url",
    "link",
    "path",
    "usb_path",
    "entity_id",
    "source",
    "source_entity_id",
)

SEVERITY_CRITICAL = "critical"
SEVERITY_HIGH = "high"
SEVERITY_MEDIUM = "medium"
SEVERITY_LOW = "low"
SEVERITY_INFO = "info"
SEVERITY_ORDER = [
    SEVERITY_CRITICAL,
    SEVERITY_HIGH,
    SEVERITY_MEDIUM,
    SEVERITY_LOW,
    SEVERITY_INFO,
]

STATUS_NEW = "new"
STATUS_CONFIRMED = "confirmed"
STATUS_DISMISSED = "dismissed"
STATUS_RESOLVED = "resolved"
# Resolved and dismissed findings never count toward a score or a total.
OPEN_FINDING_STATUSES = (STATUS_NEW, STATUS_CONFIRMED)

# Config entry states that count as failing, as stored in an integration health row.
FAILING_ENTRY_STATES = frozenset(
    {
        ConfigEntryState.SETUP_ERROR.value,
        ConfigEntryState.MIGRATION_ERROR.value,
        ConfigEntryState.FAILED_UNLOAD.value,
    }
)
# A retrying entry is briefly in progress during each attempt.
RETRYING_ENTRY_STATES = frozenset(
    {ConfigEntryState.SETUP_RETRY.value, ConfigEntryState.SETUP_IN_PROGRESS.value}
)

DETECTION_OPEN = "open"
DETECTION_ACK = "ack"
DETECTION_RESOLVED = "resolved"

LEVEL_ENFORCED = "enforced"
LEVEL_COSMETIC = "cosmetic"
LEVEL_BEST_EFFORT = "best_effort"

# Matched exactly against get_addons_info()'s per-addon "name"; slugs are repository-derived.
PROBE_ADDON_NAME = "HA SOC Probe"

SERVICE_INGEST_PROBE_RESULT = "ingest_probe_result"

SECURITY_INTEGRATION_DOMAINS: list[str] = [
    "kidde_homesafe",  # Kidde HomeSafe smoke/CO detectors
    "elkm1",  # Elk-M1 security/alarm panel
    "emporia_vue",  # Emporia Vue energy monitor
    "unifiprotect",  # UniFi Protect cameras/NVR
    "keymaster",  # Lock code/keypad management
]
SECURITY_ENTITY_DOMAINS: list[str] = ["lock", "siren", "valve"]
DEFAULT_SECURITY_SOURCES_ENABLED: dict[str, bool] = dict.fromkeys(
    SECURITY_INTEGRATION_DOMAINS + SECURITY_ENTITY_DOMAINS, True
)
CONF_SECURITY_SOURCES_ENABLED = "security_sources_enabled"

# The one chain this project owns; nothing outside it is ever touched. See docs/security.md.
HA_SOC_RULES_CHAIN = "HA_SOC_RULES"

SERVICE_POLL_FIREWALL_COMMAND = "poll_firewall_command"

# Separate from poll_firewall_command on purpose; see docs/design.md.
SERVICE_POLL_SNMP_CONFIG = "poll_snmp_config"

# Same shape as poll_snmp_config: the Probe's netscan cycle polls this for its
# owner-controlled enabled flag, port list, and concurrency cap.
SERVICE_POLL_NETSCAN_CONFIG = "poll_netscan_config"

# Field name carrying the netscan result list inside ingest_probe_result's payload;
# no separate service is registered for results, matching the single-ingest-endpoint
# shape already used for open_ports, firewall_*, and snmp_status.
SERVICE_INGEST_NETSCAN_RESULT = "netscan_result"

# What the Probe negotiates about its own netscan capability on ingest, so the panel
# never shows netscan controls for a Probe build too old to run it.
NETSCAN_CAPABILITY_TCP_CONNECT = "tcp_connect"
# True when the Probe reports certificates by fingerprint and DER, which only a
# Probe that was offered a known-fingerprint list does (docs/protocol.md,
# "Netscan certificate delivery").
NETSCAN_CAPABILITY_TLS_DER = "tls_der"
# True when the cycle carries responded, arp_after_sweep and rtt_ms per host
# (docs/protocol.md, "Netscan presence"). Presence is only judged on such cycles.
NETSCAN_CAPABILITY_PRESENCE = "presence"
NETSCAN_CAPABILITIES = [
    NETSCAN_CAPABILITY_TCP_CONNECT,
    NETSCAN_CAPABILITY_TLS_DER,
    NETSCAN_CAPABILITY_PRESENCE,
]
# Optional report fields offered to the Probe in the netscan poll response.
NETSCAN_ACCEPTS = [NETSCAN_CAPABILITY_PRESENCE, "gateway"]

FIREWALL_RULE_ACTIONS = ["allow", "deny", "reject"]
# "icmp" writes icmp into iptables and ipv6-icmp into ip6tables.
FIREWALL_RULE_PROTOS = ["tcp", "udp", "icmp"]

# ICMP types by name; the numeric v4 and v6 codes are what the add-on writes and reads back.
FIREWALL_ICMP_TYPES: dict[str, tuple[int | None, int | None]] = {
    "any": (None, None),
    "echo-request": (8, 128),
    "echo-reply": (0, 129),
    "destination-unreachable": (3, 1),
    "time-exceeded": (11, 3),
    "parameter-problem": (12, 4),
    "packet-too-big": (None, 2),
    "router-solicitation": (None, 133),
    "router-advertisement": (None, 134),
    "neighbour-solicitation": (None, 135),
    "neighbour-advertisement": (None, 136),
}

# Port spec grammar shared with the add-on: "443", "8000:8100", "80,443,8000:8100"; at most 15 entries (multiport limit).
FIREWALL_PORTS_MAX_ENTRIES = 15
# Linux IFNAMSIZ is 16 with the terminator; no whitespace so an iptables -S line stays one token per argument.
FIREWALL_INTERFACE_PATTERN = r"^[A-Za-z0-9_.:@-]{1,15}$"
# Comments and log prefixes are single tokens for the same reason; 29 is the kernel's log-prefix limit minus the "HA_SOC:" head.
FIREWALL_COMMENT_PATTERN = r"^[A-Za-z0-9_.-]{1,22}$"
FIREWALL_LOG_PREFIX_HEAD = "HA_SOC:"
FIREWALL_LOG_RATE = "5/min"

# Optional netfilter extensions the add-on probes for; a rule needing one is refused while the add-on reports it absent.
FIREWALL_CAPABILITY_MULTIPORT = "multiport"
FIREWALL_CAPABILITY_COMMENT = "comment"
FIREWALL_CAPABILITY_LOG = "log"
FIREWALL_CAPABILITY_LIMIT = "limit"
FIREWALL_CAPABILITY_REJECT = "reject"
FIREWALL_CAPABILITY_ICMP = "icmp"
FIREWALL_CAPABILITIES = [
    FIREWALL_CAPABILITY_MULTIPORT,
    FIREWALL_CAPABILITY_COMMENT,
    FIREWALL_CAPABILITY_LOG,
    FIREWALL_CAPABILITY_LIMIT,
    FIREWALL_CAPABILITY_REJECT,
    FIREWALL_CAPABILITY_ICMP,
]

# A sourced rule is pinned to its address family; a rule with no source defaults to "both".
FIREWALL_RULE_FAMILY_V4 = "4"
FIREWALL_RULE_FAMILY_V6 = "6"
FIREWALL_RULE_FAMILY_BOTH = "both"
FIREWALL_RULE_FAMILIES = [
    FIREWALL_RULE_FAMILY_V4,
    FIREWALL_RULE_FAMILY_V6,
    FIREWALL_RULE_FAMILY_BOTH,
]

# Bound on add-on-supplied text; the add-on truncates to the same length before sending.
FIREWALL_REPORT_REASON_MAX = 200

# Pending-test state machine (HaSocData.data["firewall"]["pending"]).
FIREWALL_TEST_TESTING = "testing"
FIREWALL_TEST_CONFIRMED = "confirmed"
FIREWALL_TEST_REVERTED = "reverted"
# Window passed with no add-on report yet; the slot stays occupied until one arrives.
FIREWALL_TEST_EXPIRED_UNREPORTED = "expired_unreported"
# Owner cleared the slot by hand; only this and the add-on's own report ever clear it.
FIREWALL_TEST_DISCARDED_UNREPORTED = "discarded_unreported"

DEFAULT_FIREWALL_TEST_WINDOW_SECONDS = 45

# Full design in docs/RESOURCE-WATCHDOG.md.
WATCHDOG_ACTION_ALERT = "alert"
WATCHDOG_ACTION_RESTART = "restart"
WATCHDOG_ACTION_STOP = "stop"
WATCHDOG_ACTIONS = [WATCHDOG_ACTION_ALERT, WATCHDOG_ACTION_RESTART, WATCHDOG_ACTION_STOP]

DEFAULT_WATCHDOG_ENABLED = False  # opt-in: never auto-acts out of the box
DEFAULT_WATCHDOG_CPU_PERCENT = 85
DEFAULT_WATCHDOG_MEMORY_PERCENT = 85
DEFAULT_WATCHDOG_ACTION = WATCHDOG_ACTION_RESTART
DEFAULT_WATCHDOG_SUSTAINED_SAMPLES = 3
DEFAULT_WATCHDOG_INTERVAL_SECONDS = 60
# Past this the container is downgraded to alert-only; see docs/operations.md.
WATCHDOG_MAX_ACTIONS_PER_HOUR = 3

# Provenance score, never a safety score; no surface may say Safe, Verified, or Trusted.
INTEGRATION_TIER_CORE = "core"  # ships inside HA Core; hassfest-validated
INTEGRATION_TIER_HACS = "hacs"  # tracked by HACS from a GitHub repo
INTEGRATION_TIER_CUSTOM = "custom"  # hand-copied / unmanaged custom_components

INTEGRATION_FLAG_CUSTOM_REPO = "custom_repo"
INTEGRATION_FLAG_CUSTOM_SOURCE_LIST = "custom_source_list"

# Hardcoded literal, never built from user input.
GITHUB_API_BASE = "https://api.github.com"

INTEGRATION_SECURITY_CACHE_TTL_HOURS = 24
