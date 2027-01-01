import type { HomeAssistant } from "../types";
import type { LayoutState } from "../customize";

/** Thin typed wrappers over hass.callWS for every ha_soc/* command. */

export interface HaSocUser {
  id: string;
  name: string | null;
  is_owner: boolean;
  is_admin: boolean;
  is_active: boolean;
  local_only: boolean;
  groups: string[];
  mfa_enabled: boolean;
  mfa_modules: string[];
  // Where the account stands against the MFA policy; see docs/security.md.
  mfa_state: MfaState;
  mfa_key_count: number;
  mfa_override: MfaOverride | null;
  mfa_locked_seconds: number;
  last_login_at: string | null;
  last_login_ip: string | null;
  llat_count: number;
  llat_oldest_days: number | null;
  account_age_days: number | null;
  auth_provider_types: string[];
  // False when no credential comes from the homeassistant auth provider; the Users view renders "MFA not assessable".
  mfa_assessable: boolean;
}

export interface RiskFactor {
  name: string;
  // Pre-clamp contribution; applied_points is the post-clamp share, optional for older backends. See docs/protocol.md.
  points: number;
  applied_points?: number;
  detail: string;
}

export interface RiskResult {
  user_id: string;
  score: number;
  band: "low" | "moderate" | "high" | "critical";
  factors: RiskFactor[];
}

export interface PostureResult {
  score: number;
  grade: "A" | "B" | "C" | "D" | "F";
  // Provisional until every posture term has computed from real data at least once; see docs/protocol.md.
  provisional: boolean;
  missing_terms: string[];
  term_computed_at?: Record<string, string | null>;
  breakdown: Record<string, number>;
}

export interface Detection {
  id: string;
  rule_id: string;
  severity: "critical" | "high" | "medium" | "low" | "info";
  user_id: string | null;
  ip: string | null;
  ts: string;
  last_seen: string;
  status: "open" | "ack" | "resolved";
  title: string;
  detail: Record<string, unknown>;
}

export interface AuditEvent {
  ts: string;
  user_id: string | null;
  category: string;
  domain: string | null;
  service: string | null;
  entity_ids: string[];
  ip: string | null;
  attempted_user: string | null;
  detail: Record<string, unknown>;
}

export interface Finding {
  id: string;
  severity: string;
  status: string;
  first_seen: string;
  last_seen: string;
  [key: string]: unknown;
}

export interface DashboardSummary {
  posture: PostureResult;
  posture_history: { date: string; score: number; grade: string }[];
  open_detections_count: number;
  users_at_risk_count: number;
  total_users_count: number;
  critical_high_vuln_count: number;
  risk_band_counts: Record<string, number>;
  mfa_counts: { enabled: number; disabled: number; exempt: number };
  detection_severity_counts: Record<string, number>;
  // unknown leaves out normal_unknown, the domains that rest at unknown (entity_reliability.py).
  entity_state_counts: { unavailable: number; unknown: number; normal_unknown: number; total: number };
  // Lines of outages.py's outage_report(), not entities; incomplete until startup_settled.
  outage_counts: { outages: number; settling: number; startup_settled: boolean };
}

// Mirrors entity_reliability.py's list_unreliable_entities().
export type EntityReliabilityCause =
  | "orphan"
  | "entry_not_loaded"
  | "device_reachable"
  | "source_offline"
  | "no_value"
  | "normal_unknown";

export interface EntityReliabilityRow {
  entity_id: string;
  name: string;
  state: "unavailable" | "unknown";
  platform: string | null;
  config_entry_id: string | null;
  config_entry_title: string | null;
  config_entry_state: string | null;
  device_id: string | null;
  device_name: string | null;
  cause: EntityReliabilityCause;
  // Null on unknown rows. since_exact is false when the outage was already running when first seen.
  since: string | null;
  since_exact: boolean | null;
  settling: boolean;
  outage: string | null;
}

export type OutageKind = "integration" | "network" | "device" | "partial_device" | "leftover" | "entity";

// Mirrors outages.py's outage_report().
export interface OutageLine {
  key: string;
  kind: OutageKind;
  title: string;
  platform: string | null;
  config_entry_id: string | null;
  config_entry_state: string | null;
  since: string;
  since_exact: boolean;
  latest: string;
  entity_count: number;
  devices_out: number | null;
  devices_total: number | null;
}

export interface DeviceWithoutEntities {
  device_id: string;
  name: string;
  config_entry_title: string;
  platform: string;
}

export interface EntityReliabilityReport {
  entities: EntityReliabilityRow[];
  counts: Record<EntityReliabilityCause, number>;
  outages: OutageLine[];
  settling: number;
  devices_without_entities: DeviceWithoutEntities[];
  startup_settled: boolean;
}

// Mirrors vulns.py's DEVICE_STATUS_*: live availability, a separate axis from severity.
export type DeviceStatus = "available" | "partial" | "unavailable" | "disabled" | "no_entities";

export interface DeviceOverviewRow {
  device_id: string;
  name: string;
  vendor: string;
  os: string;
  risk_score: number;
  total_findings: number;
  severity_counts: { critical: number; high: number; medium: number; low: number };
  status: DeviceStatus;
}

export interface DeviceOverview {
  devices: DeviceOverviewRow[];
  status_counts: Record<DeviceStatus, number>;
  by_vendor: Record<string, number>;
  combined_risk_score: number;
}

// Mirrors health.py's ISSUE_CATEGORY_*: at most one category per integration, priority-ordered.
export type IntegrationIssueCategory =
  | "credential"
  | "failing"
  | "communication"
  | "collection"
  | "errors"
  | "debug_logging"
  | "disabled";

export interface IntegrationIssueRow {
  entry_id: string;
  domain: string;
  title: string;
  state: string;
  reason: string | null;
  disabled_by: string | null;
  error_count_24h: number;
  unavailable_ratio: number;
  retry_transitions_24h: number;
  issue_category: IntegrationIssueCategory;
}

export interface IntegrationOverview {
  integrations: IntegrationIssueRow[];
  category_counts: Record<IntegrationIssueCategory, number>;
}

// Mirrors probe.py's async_probe_overview(): a three-way answer, never silently-empty data.
export interface OpenPort {
  port: number;
  proto: "tcp" | "udp";
  process?: string | null;
  // Absent/null from an older add-on, or when the bind address is IPv6 (not decoded, see run.sh).
  address?: string | null;
  interface?: string | null;
}

export interface HostProbeResult {
  open_ports: OpenPort[];
  // Every host interface except loopback, from the scanner; absent on reports from older add-on builds.
  interfaces?: string[] | null;
  scanner_version: string | null;
  reported_at: string;
}

export interface ProbeOverview {
  supervisor: boolean;
  installed: boolean;
  running: boolean;
  version: string | null;
  update_available: boolean;
  result: HostProbeResult | null;
}

// Mirrors firewall.py's RULE_SCHEMA / pending-test state machine; the add-on's report (known_rules) is the final word.
export type FirewallRuleAction = "allow" | "deny" | "reject";
// "icmp" is written as icmp into iptables and ipv6-icmp into ip6tables.
export type FirewallRuleProto = "tcp" | "udp" | "icmp";
// Address family a rule targets; the server derives it from the source or destination address and rejects a contradiction.
export type FirewallRuleFamily = "4" | "6" | "both";
// Mirrors const.py's FIREWALL_ICMP_TYPES: [name, v4 code, v6 code]; null means the type does not exist in that family.
export const FIREWALL_ICMP_TYPES: [string, number | null, number | null][] = [
  ["any", null, null],
  ["echo-request", 8, 128],
  ["echo-reply", 0, 129],
  ["destination-unreachable", 3, 1],
  ["time-exceeded", 11, 3],
  ["parameter-problem", 12, 4],
  ["packet-too-big", null, 2],
  ["router-solicitation", null, 133],
  ["router-advertisement", null, 134],
  ["neighbour-solicitation", null, 135],
  ["neighbour-advertisement", null, 136],
];
// Optional netfilter extensions the add-on reports; a missing report (null) refuses nothing client-side.
export type FirewallCapability = "multiport" | "comment" | "log" | "limit" | "reject" | "icmp";

export interface FirewallRule {
  action: FirewallRuleAction;
  proto: FirewallRuleProto;
  // "443", "8000:8100", or "80,443,8000:8100" (at most 15 entries); null for icmp rules.
  ports?: string | null;
  // Legacy single port on records persisted before the ports grammar; the server normalizes it into ports.
  port?: number | null;
  icmp_type?: string | null;
  source?: string | null;
  destination?: string | null;
  interface?: string | null;
  log?: boolean;
  comment?: string | null;
  // Optional: records persisted before the dual-stack change carry no family; absent means "both".
  family?: FirewallRuleFamily;
  // Set by the server at read time on every "6"/"both" rule while the add-on reports ipv6_supported=false.
  partially_applied?: boolean;
}

// "expired" is the pre-rename spelling of "expired_unreported"; "discarded_unreported" appears only on history entries.
export type FirewallTestStatus =
  | "testing"
  | "confirmed"
  | "reverted"
  | "expired"
  | "expired_unreported"
  | "discarded_unreported";

export interface FirewallPendingTest {
  test_id: string;
  proposed_rules: FirewallRule[];
  status: FirewallTestStatus;
  requested_by: string;
  requested_at: string;
  // null until the add-on's poll applies it; still "testing" but not live on the host yet.
  applied_at: string | null;
  // Propose time plus window until applied_at is set, then re-anchored to applied_at plus window_seconds.
  expires_at: string;
  window_seconds: number;
  resolved_at?: string;
  resolved_by?: string;
  // The add-on's bounded reason for a resolution; only present on archived history records.
  reason?: string | null;
}

export interface FirewallStatus {
  known_rules: FirewallRule[] | null;
  known_rules_reported_at: string | null;
  // Whether ip6tables works on the host per the add-on's last report (`ip6tables -S`); null until a report carried it.
  ipv6_supported?: boolean | null;
  // Which optional extensions the add-on found on the host; null until an add-on that probes them has reported.
  capabilities?: Partial<Record<FirewallCapability, boolean>> | null;
  pending: FirewallPendingTest | null;
  history: FirewallPendingTest[];
}

// Mirrors netscan.py's schemas: one open port found on a discovered host.
export interface NetscanTlsInfo {
  subject?: string | null;
  issuer?: string | null;
  not_after?: string | null;
  self_signed?: boolean | null;
}

export interface NetscanOpenPort {
  port: number;
  banner?: string | null;
  service_guess?: string | null;
  tls?: NetscanTlsInfo | null;
}

export interface NetscanHost {
  ip: string;
  mac?: string | null;
  // Best-effort label from the Probe's static, explicitly non-exhaustive OUI table; never identity.
  vendor?: string | null;
  open_ports?: NetscanOpenPort[] | null;
}

// Mirrors probe.py's INGEST_SERVICE_SCHEMA netscan_capabilities allowlist (const.py's NETSCAN_CAPABILITIES).
export type NetscanCapability = "tcp_connect" | "tls_der" | "presence";

export interface NetscanResult {
  hosts: NetscanHost[];
  capabilities?: Partial<Record<NetscanCapability, boolean>> | null;
  scanner_version: string | null;
  reported_at: string;
}

export interface NetscanStatus {
  enabled: boolean;
  port_list: number[] | null;
  max_concurrency: number | null;
  result: NetscanResult | null;
  // Owner-added networks. swept is null when the Probe does not report which networks it swept.
  extra_networks: { network: string; swept: boolean | null; hosts: number }[];
  trial: NetscanTrial | null;
}

// A try-before-add sweep of one network. hosts is null until the Probe answers.
export interface NetscanTrial {
  id: string;
  network: string;
  requested_at: string;
  completed_at: string | null;
  refused: string | null;
  host_count?: number;
  hosts: { ip: string; open_ports: number[] }[] | null;
}

// Mirrors inventory.py's NetworkInventory.overview(); see docs/NETWORK-INVENTORY-DESIGN.md.
export type InventoryVerdict = "unacknowledged" | "acknowledged" | "ignored";

export interface InventoryDevice {
  id: string;
  identity: "mac" | "address";
  macs: string[];
  mac_kind: "global" | "local" | null;
  addresses: { ip: string; since: string }[];
  names: { value: string; source: string; ts: string }[];
  display_name: { value: string; source: string } | null;
  label: string | null;
  vendor: { value: string; source: string } | null;
  first_seen: string;
  last_seen: string;
  verdict: InventoryVerdict;
  sources: string[];
  ports: Record<string, InventoryPort>;
  baseline: boolean;
  ha_device_id: string | null;
  recent_changes: InventoryChange[];
  // "gateway" is the host's default next hop, "dns" a DNS server the host is configured with.
  roles: ("gateway" | "dns")[];
  watched: boolean;
  // Presence is judged only on cycles from a Probe that reports it; absent until then.
  presence: { from: string; to: string }[];
  missed_cycles?: number;
  down_since?: string;
  // A TCP connect or refusal time, not an ICMP round trip.
  rtt_ms?: number;
  // Present once the UniFi controller has listed the device.
  unifi?: { vlan: number | string | null; ssid: string | null; wired: boolean };
}

export interface InventoryPort {
  first_seen: string;
  last_seen: string;
  service: string | null;
  confidence: string | null;
  closed_at?: string | null;
  cert_sha256?: string;
  cert_since?: string;
}

// Mirrors inventory.py's CHANGE_EVENT_KINDS. `alert` is true when the change raised a detection.
export interface InventoryChange {
  ts: string;
  device_id: string;
  kind:
    | "port_opened"
    | "port_closed"
    | "cert_changed"
    | "cert_renewed"
    | "identity_shift"
    | "device_down"
    | "device_back"
    | "duplicate_address";
  minutes_away?: number | null;
  alert?: boolean;
  port?: number;
  previous?: string;
  sha256?: string;
  reasons?: ("two_addresses" | "ports_and_certificate")[];
}

// Mirrors netscan.py's parse_certificate(). self_signed means subject equals issuer.
export interface InventoryCert {
  sha256: string;
  subject: string | null;
  issuer: string | null;
  not_before: string | null;
  not_after: string | null;
  self_signed: boolean | null;
  unreadable: boolean;
}

export interface InventoryOverview {
  devices: InventoryDevice[];
  certs: Record<string, InventoryCert>;
  events: { enabled: boolean; include_addresses: boolean };
  network: {
    gateway_ip: string | null;
    dns_servers: string[];
    roles_source: "probe" | "supervisor" | null;
    wan: { kind: "public" | "private" | "cgnat"; at: string } | null;
  };
  counts: Record<InventoryVerdict, number>;
  learning_started_at: string | null;
  learning_hours: number;
  last_cycle_at: string | null;
  cycles: number;
  cap: number;
  cap_reached_at: string | null;
  netscan_enabled: boolean;
}

// Mirrors peripherals.py's async_peripheral_overview(), built on core's own USB discovery data.
export interface AssignedIntegration {
  entry_id: string;
  domain: string;
  title: string;
}

export interface PeripheralDevice {
  key: string;
  raw_name: string;
  tty_path: string;
  by_id_path: string | null;
  vid: string;
  pid: string;
  serial_number: string | null;
  assigned_integration: AssignedIntegration | null;
  ignored: boolean;
}

export interface PeripheralOverview {
  available: boolean;
  devices: PeripheralDevice[];
  total_count: number;
  unassigned_count: number;
}

// Mirrors probe.py's INGEST_SERVICE_SCHEMA "syslog_receiver_status" shape.
export interface SyslogReceiverStatus {
  enabled: boolean;
  running: boolean;
  generation?: string | null;
  port?: number | null;
  entry_count?: number | null;
  last_received_at?: string | null;
  error?: string | null;
  reported_at?: string;
}

// Mirrors custom_components/ha_soc/syslog_receiver.py's parse_syslog_line() output shape.
export interface SyslogReceiverEntry {
  format: "rfc3164" | "rfc5424" | "raw";
  facility: number | null;
  severity: number | null;
  severity_name: string | null;
  timestamp: string;
  hostname: string | null;
  app_name: string | null;
  message: string;
  raw: boolean;
}

export interface SyslogReceiverEntriesResult {
  entries: SyslogReceiverEntry[];
  total: number;
  status: SyslogReceiverStatus | null;
}

// Mirrors store.py's SettingsData exactly; the same object backs the native options-flow dialog.
export type AccessLevel = "owner_only" | "owner_and_admins";
export type MfaPolicy = "audit_only" | "auto_deactivate";
export type MfaScope = "admins" | "all_users";
export type MfaMethod = "totp_only" | "touch_only" | "either" | "both";
export type MfaHardening = "off" | "partial" | "enforced";
export type MfaState = "enrolled" | "missing" | "exempt" | "not_assessable" | "out_of_scope";
export type MfaOverride = "exempt" | "required";
export type SyslogTransport = "disabled" | "udp" | "tcp" | "tls";
export type SyslogPayloadFormat = "rfc5424_json" | "cef" | "raw_json";

export interface HaSocSettings {
  audit_retention_days: number;
  audit_max_bytes: number;
  syslog_transport: SyslogTransport;
  syslog_format: SyslogPayloadFormat;
  syslog_host: string | null;
  syslog_port: number;
  syslog_tls_verify: boolean;
  syslog_facility: number;
  // Syslog RECEIVER: the opposite direction (e.g. the "logspout" HA add-on
  // forwarding every container's stdout/stderr over syslog+udp). No
  // credentials; carries no masked-secret fields.
  syslog_receiver_enabled: boolean;
  syslog_receiver_port: number;
  syslog_receiver_status?: SyslogReceiverStatus | null;
  syslog_status?: {
    enabled: boolean;
    transport: SyslogTransport;
    format: SyslogPayloadFormat;
    host_configured: boolean;
    connected: boolean;
    queued: number;
    sent: number;
    dropped: number;
    last_sent_at: string | null;
    last_error: string | null;
  };
  // Retention for resolved/dismissed detections and findings, distinct from audit retention.
  evidence_retention_days: number;
  scanner_enabled: boolean;
  scanner_network_checks_enabled: boolean;
  // Reads YAML-mode dashboard files for the unused-resource check; off by default.
  hygiene_scan_yaml_dashboards: boolean;
  // Owner opt-in for the Dashboard Files editor; off by default.
  dashboard_edit_enabled: boolean;
  // Owner opt-in for device SSH collection; off by default.
  ssh_collection_enabled: boolean;
  // The site-wide device account the UniFi controller pushes.
  ssh_username: string | null;
  // The generated private key, always masked; there is no way to set it.
  ssh_private_key?: string | null;
  ssh_private_key_set?: boolean;
  // Device manufacturer and model strings go to NIST's NVD only while this is on.
  nvd_lookups_enabled: boolean;
  // Opt-in: the DB-IP country file is downloaded and addresses located only while this is on.
  geo_lookup_enabled: boolean;
  // Phase 1 informational master switch only; does not gate any integration's
  // runtime behavior yet. changed_at is server-stamped, never client-set.
  external_connections_enabled: boolean;
  external_connections_changed_at: string | null;
  // Secrets come back masked ("[redacted]" or ""); send a new value to change one, nothing or the placeholder to leave it.
  nvd_api_key: string | null;
  nvd_api_key_set?: boolean;
  github_token?: string | null;
  github_token_set?: boolean;
  // UniFi suggestion write-back: off by default, and only with its own write-scoped key.
  unifi_network_write_enabled: boolean;
  unifi_network_write_api_key?: string | null;
  unifi_network_write_api_key_set?: boolean;
  // UniFi background monitor: off by default. Interval 30 to 600 s, retention 7 to 90 days.
  unifi_monitor_enabled?: boolean;
  unifi_monitor_interval?: number;
  unifi_history_retention_days?: number;
  unifi_threat_ignore_rules?: UniFiThreatIgnoreRule[];
  // Sparse per-rule threshold overrides: send only the changed fields, the server merges per field.
  detection_thresholds: Record<string, Record<string, number | boolean>>;
  access_level: AccessLevel;
  mfa_policy: MfaPolicy;
  mfa_grace_period_days: number;
  mfa_policy_scope: MfaScope;
  mfa_exempt_local_only: boolean;
  mfa_exempt_deactivated: boolean;
  mfa_method: MfaMethod;
  mfa_hardening: MfaHardening;
  // YubiCloud credentials; the API key is a masked secret like nvd/github above.
  yubico_client_id: string | null;
  yubico_api_key?: string | null;
  yubico_api_key_set?: boolean;
  security_sources_enabled: Record<string, boolean>;
  // UniFi Network / Protect connections; the API keys are masked secrets like nvd/github above.
  unifi_network_host: string | null;
  unifi_network_api_key?: string | null;
  unifi_network_api_key_set?: boolean;
  unifi_network_verify_ssl: boolean;
  unifi_protect_host: string | null;
  unifi_protect_api_key?: string | null;
  unifi_protect_api_key_set?: boolean;
  unifi_protect_verify_ssl: boolean;
  // Pi-hole v6 connection; same host/verify_ssl/masked-secret shape as UniFi.
  pihole_host: string | null;
  pihole_api_key?: string | null;
  pihole_api_key_set?: boolean;
  pihole_verify_ssl: boolean;
  pihole_iot_cidr: string | null;
  // Technitium DNS Server connection: a parallel, independently-configurable
  // source alongside Pi-hole; stateless API token instead of a masked app password.
  technitium_host: string | null;
  technitium_api_token?: string | null;
  technitium_api_token_set?: boolean;
  technitium_verify_ssl: boolean;
  // Optional Probe-hosted SNMPv3 AuthPriv listener; passphrases are masked and never returned.
  snmp_enabled: boolean;
  // Owner-only; the Scanner tab's Network Scan card sets it.
  netscan_enabled?: boolean;
  // Bus events about network devices, set in the Network Devices tab. Both default off.
  network_events_enabled?: boolean;
  network_events_include_addresses?: boolean;
  snmp_listen_address: string | null;
  snmp_port: number;
  snmp_username: string | null;
  snmp_auth_passphrase?: string | null;
  snmp_auth_passphrase_set?: boolean;
  snmp_priv_passphrase?: string | null;
  snmp_priv_passphrase_set?: boolean;
  snmp_status?: {
    enabled: boolean;
    running: boolean;
    generation?: string | null;
    listen_address?: string | null;
    port?: number | null;
    error?: string | null;
    reported_at?: string;
    // Server-derived: the Probe has not yet reported on the configuration Core now holds.
    pending?: boolean;
    // Server-derived: no report within the Probe's heartbeat window, so the fields may be outdated.
    stale?: boolean;
  } | null;
  // Why the stored SNMP configuration cannot be served; the Probe is told SNMP is off meanwhile.
  snmp_config_error?: string | null;
}

// Mirrors integration_security.py's async_integration_security_overview(): provenance, not safety.
export type IntegrationTier = "core" | "hacs" | "custom";

export interface IntegrationGithubSignals {
  stars: number | null;
  forks: number | null;
  archived: boolean;
  pushed_at: string | null;
  commit_verified: boolean | null;
  has_release: boolean | null;
  latest_release_tag: string | null;
  collected_at: string;
  error?: string;
}

export interface IntegrationSecurityRow {
  domain: string;
  name: string;
  tier: IntegrationTier;
  is_custom: boolean;
  quality_scale: string | null;
  integration_type: string | null;
  version: string | null;
  license_present: boolean | null;
  repo_url: string | null;
  flags: string[];
  scanner_findings: number;
  github: IntegrationGithubSignals | null;
}

export interface IntegrationSecurityOverview {
  github_configured: boolean;
  hacs_installed: boolean;
  hacs_source_introspectable: boolean;
  tier_counts: Record<IntegrationTier, number>;
  integrations: IntegrationSecurityRow[];
  refreshed_at: string | null;
}

// Mirrors containers.py's async_container_resources(); stat fields are null when the Supervisor omits them.
export interface ContainerResource {
  slug: string;
  name: string;
  kind: "addon" | "core" | "supervisor";
  state: string | null;
  version: string | null;
  update_available: boolean;
  cpu_percent: number | null;
  memory_usage: number | null; // bytes
  memory_limit: number | null; // bytes
  memory_percent: number | null;
  network_rx: number | null;
  network_tx: number | null;
  blk_read: number | null;
  blk_write: number | null;
  flags: string[];
}

export interface ContainerResourceOverview {
  available: boolean;
  reason: string | null;
  containers: ContainerResource[];
  generated_at: string;
}

// Mirrors resource_watchdog.py; see docs/RESOURCE-WATCHDOG.md.
export type WatchdogAction = "alert" | "restart" | "stop";

export interface WatchdogOverride {
  cpu_percent?: number | null;
  memory_percent?: number | null;
  action?: WatchdogAction;
  enabled?: boolean;
}

export interface WatchdogHardLimit {
  memory_mb: number | null;
  cpus: number | null;
}

export interface WatchdogConfig {
  enabled: boolean;
  default_cpu_percent: number;
  default_memory_percent: number;
  default_action: WatchdogAction;
  sustained_samples: number;
  interval_seconds: number;
  overrides: Record<string, WatchdogOverride>;
  hard_limits: Record<string, WatchdogHardLimit>;
}

export interface WatchdogHistorySample {
  ts: string;
  cpu_percent: number | null;
  memory_percent: number | null;
  memory_usage: number | null;
}

export interface WatchdogContainerState {
  breach_count: number;
  last_outcome: string | null;
  history: WatchdogHistorySample[];
}

export interface WatchdogHardLimitState {
  status: string; // applied | failed | denied | unknown
  detail: string | null;
  at: string;
}

export interface WatchdogStatus {
  config: WatchdogConfig;
  hard_limit_state: Record<string, WatchdogHardLimitState>;
  running: boolean;
  containers: Record<string, WatchdogContainerState>;
}

export interface WatchdogSetPayload {
  enabled?: boolean;
  default_cpu_percent?: number;
  default_memory_percent?: number;
  default_action?: WatchdogAction;
  sustained_samples?: number;
  interval_seconds?: number;
  override?: {
    slug: string;
    cpu_percent?: number | null;
    memory_percent?: number | null;
    action?: WatchdogAction;
    enabled?: boolean;
    clear?: boolean;
  };
  hard_limit?: { slug: string; memory_mb?: number | null; cpus?: number | null };
}

// Mirrors crash_forensics.py's _rank_suspects()/summary.json shape.
export interface CrashForensicsSuspect {
  kind: string;
  subject: string;
  evidence: string;
  file: string;
  rank: number;
}

// Mirrors crash_forensics.py's sync_list_bundles().
export interface CrashBundle {
  id: string;
  ts: string | null;
  classification: "clean_reboot" | "kernel_fault" | "silent_stop" | "core_restart" | null;
  gap_seconds: number | null;
  suspects: CrashForensicsSuspect[];
  size_bytes: number;
  path: string;
  files?: string[];
}

// Mirrors crash_forensics.py's async_check_and_collect()'s self.last_check.
export interface CrashForensicsLastCheck {
  checked_at: string;
  heartbeat: { ts: string; boot_id: string; core_started: string | null } | null;
  last_stop: { ts: string; reason: string } | null;
  unclean: boolean;
  bundle?: Record<string, unknown>;
}

// Mirrors crash_forensics.py's CrashForensics.status().
export interface CrashForensicsStatus {
  enabled: boolean;
  heartbeat_interval_seconds: number;
  last_check: CrashForensicsLastCheck | null;
  bundles: CrashBundle[];
}

export const fetchCrashForensicsStatus = (hass: HomeAssistant) =>
  ws<CrashForensicsStatus>(hass, { type: "ha_soc/crash_forensics/status" });

// The bundle id travels as bundle_id: "id" is the protocol's message id and
// hass.callWS overwrites it.
export const fetchCrashBundleFile = (hass: HomeAssistant, bundleId: string, file: string) =>
  ws<{ content: string }>(hass, {
    type: "ha_soc/crash_forensics/bundle",
    bundle_id: bundleId,
    file,
  }).then(
    (r) => r.content
  );

// Owner-only, audited; runs a dry-run collection pass against the current boot.
export const crashForensicsCollectNow = (hass: HomeAssistant) =>
  ws<CrashForensicsLastCheck>(hass, { type: "ha_soc/crash_forensics/collect_now" });

// Bundle files this integration ever writes (crash_forensics.py: BUNDLE_FILES).
export const CRASH_BUNDLE_FILES = [
  "host-journal-prev-boot.txt",
  "kernel.txt",
  "supervisor.txt",
  "core.txt",
  "host-info.json",
  "resolution-info.json",
  "supervisor-info.json",
  "os-info.json",
  "containers.json",
  "fault-log.txt",
  "watchdog-history.json",
  "summary.json",
] as const;

// Mirrors unifi.py's normalized contract; every per-row field is nullable and renders as a dash when absent.
export interface UniFiIntegrationMatch {
  domain: string;
  title: string;
  entry_id: string;
  state: string;
  healthy: boolean;
  failing: boolean;
}

export interface UniFiBandwidth {
  rx_bytes: number;
  tx_bytes: number;
  total_bytes: number;
}

export interface NetworkClientRow {
  name: string;
  ipv4: string | null;
  ipv6: string | null;
  mac: string | null;
  vlan: number | string | null;
  ssid: string | null;
  wired: boolean;
  uptime: number | null; // seconds
  bandwidth: UniFiBandwidth | null;
  last_seen: number | null; // epoch seconds
  integration_match: UniFiIntegrationMatch | null;
  // AP attribution. Not a Clients-table column; the Wi-Fi join section reads
  // it. "ap" is the resolved display name, null when neither identifier
  // named a device this snapshot listed.
  ap: string | null;
  ap_id: string | null;
  ap_mac: string | null;
}

export interface NetworkDeviceRow extends NetworkClientRow {
  model: string | null;
  state: string | null;
  // Devices table drops IPv6/Uptime; firmware_updatable replaces uptime.
  firmware_updatable: boolean | null;
}

// Mirrors unifi.py's _normalize_acl_filter: one side of an ACL rule.
export interface AclFilter {
  match_type: string | null;
  ip_or_subnets: string[];
  ports: number[];
  networks: string[];
  macs: string[];
}

// Mirrors unifi.py's _normalize_acl_rule; field availability depends on the controller's Integration API version.
export interface AclRule {
  order: number;
  id: string | null;
  name: string | null;
  // "IPV4" | "MAC": the endpoint-filter shape sourceFilter/destinationFilter use.
  rule_type: string | null;
  action: string | null;
  enabled: boolean | null;
  // metadata.origin verbatim, plus derived custom (true only for USER_DEFINED; null when origin was not reported).
  origin: string | null;
  custom: boolean | null;
  protocols: string[];
  networks: string[];
  ports: number[];
  source: AclFilter;
  destination: AclFilter;
}

export interface AclReport {
  available: boolean;
  error: string | null;
  endpoint: string | null;
  endpoints_tried: string[];
  rules: AclRule[];
}

// Mirrors unifi.py's _normalize_firewall_traffic_filter: one side of a Firewall Policy. See docs/protocol.md.
export interface FirewallTrafficFilter {
  zone: string | null;
  filter_type: string | null;
  networks: string[];
  ip_or_subnets: string[];
  macs: string[];
  domains: string[];
  applications: number[];
  application_categories: number[];
  match_opposite: boolean | null;
  ports: string[];
  ports_from_list: boolean;
}

// Mirrors unifi.py's _normalize_firewall_policy: one zone-based Firewall Policy, separate from ACL Rules.
export interface FirewallPolicy {
  order: number;
  id: string | null;
  name: string | null;
  description: string | null;
  enabled: boolean | null;
  action: string | null;
  // ALLOW-only: whether UniFi auto-creates the mirrored return-traffic policy; null for BLOCK/REJECT.
  allow_return_traffic: boolean | null;
  origin: string | null;
  custom: boolean | null;
  logging_enabled: boolean | null;
  ip_version: string | null;
  protocol: string | null;
  connection_state_filter: string[] | null;
  scheduled: boolean;
  networks: string[];
  ports: string[];
  source: FirewallTrafficFilter;
  destination: FirewallTrafficFilter;
}

export interface FirewallZone {
  id: string;
  name: string;
  networks: string[];
}

export interface FirewallPoliciesReport {
  available: boolean;
  error: string | null;
  rules: FirewallPolicy[];
  zones: FirewallZone[];
}

// Mirrors unifi.py's correlate_server_ports_with_rules.
export interface ServerPort {
  port: number;
  proto: string | null;
  address: string | null;
  process: string | null;
  covered_by: string[];
  network_scoped_by: string[];
  status: "covered" | "network_scoped" | "uncovered";
}

export interface ServerPortsReport {
  available: boolean;
  server_ips: string[];
  ports: ServerPort[];
}

export interface NetworkWan {
  port: string | null;
  up: boolean | null;
  rx_rate_bps: number | null;
  tx_rate_bps: number | null;
  ip: string | null;
}

export interface ProtectCamera {
  id: string | null;
  name: string;
  ip: string | null;
  mac: string | null;
  is_recording: boolean | null;
  last_ring: number | null; // epoch seconds
  channels: string[];
  channel_count: number;
  state: string | null;
  online: boolean | null;
  // Deep link into the Protect console (https://<host>/protect/dashboard/devices/<id>).
  link: string | null;
}

export interface ProtectEvent {
  id: string | null;
  type: string | null;
  smart_detect_types: string[];
  score: number | null;
  start: number | null; // epoch seconds
  end: number | null; // epoch seconds
  duration: number | null; // seconds
  thumbnail: boolean;
  thumbnail_link: string | null;
  license_plate: string | null;
  camera: string | null;
}

export interface ProtectStatus {
  configured: boolean;
  reachable: boolean;
  error: string | null;
  host: string | null;
  camera_count: number;
  cameras_online: number;
  cameras: ProtectCamera[];
  events: ProtectEvent[];
  events_error: string | null;
}

// Mirrors unifi_wifi.py. A finding states what the SSID's configuration
// refuses, never that a client failed: no UniFi source reports an
// association failure at all.
export type WifiFindingSeverity = "blocking" | "possible" | "unknown";

export interface WifiFinding {
  code: string;
  severity: WifiFindingSeverity;
  message: string;
}

export interface WifiApScope {
  type: "ALL" | "DEVICES" | "DEVICE_TAGS";
  device_names: string[];
  unresolved: number;
  tag_count: number;
  total_aps?: number | null;
}

export interface WifiSsidReadiness {
  id: string | null;
  ssid: string;
  enabled: boolean | null;
  kind: string | null;
  security: string | null;
  frequencies: number[];
  network: string | null;
  hide_name: boolean | null;
  client_filter: { action: "ALLOW" | "BLOCK"; count: number } | null;
  blackout_days: number | null;
  ap_scope: WifiApScope;
  // Whether this looks like the IoT network (broadcast type IOT_OPTIMIZED, or
  // "iot" anywhere in the name). Chooses the SSID the view opens on; every
  // SSID stays selectable.
  likely_iot: boolean;
  findings: WifiFinding[];
}

export interface WifiAbsentClient {
  mac: string;
  name: string;
  ssid: string | null;
  first_seen: number | null;
  last_seen: number | null;
  absent_seconds: number | null;
}

export interface WifiJoinReport {
  available: boolean;
  ssids: WifiSsidReadiness[];
  absent_clients: WifiAbsentClient[];
  absent_available: boolean;
}

// A capped or partial fetch is labelled rather than passed off as the whole site.
export interface NetworkDataLimits {
  clients_truncated: boolean;
  clients_partial_error: string | null;
  devices_truncated: boolean;
  devices_partial_error: string | null;
  device_details_skipped: number;
  ssid_details_skipped?: number;
  // Only the first site is read; a count above one means other sites are not shown.
  site_count?: number | null;
  site_name?: string | null;
}

export interface NetworkOverview {
  configured: boolean;
  reachable: boolean;
  error: string | null;
  site_id: string | null;
  status: string;
  internet_connected: boolean | null;
  wan: NetworkWan;
  wireless_client_count: number;
  wired_client_count: number;
  total_client_count: number;
  clients_per_ssid: { ssid: string; count: number }[];
  clients: NetworkClientRow[];
  devices: NetworkDeviceRow[];
  acl: AclReport;
  firewall_policies: FirewallPoliciesReport;
  server_ports: ServerPortsReport;
  wifi_join: WifiJoinReport;
  failing_endpoint_count: number;
  generated_at: string;
  protect: ProtectStatus;
  // What the snapshot could not deliver; mirrors unifi.py's data_limits.
  data_limits?: NetworkDataLimits;
  // Subnet picker for the Firewall Rules builder (Scanner tab); name + CIDR only.
  networks: { name: string; ip_subnet: string | null }[];
}

// Mirrors pihole.py's async_pihole_overview().
export interface PiHoleGroup {
  id: number | null;
  name: string | null;
  enabled: boolean | null;
  comment: string | null;
}

export interface PiHoleClient {
  client: string | null;
  name: string | null;
  comment: string | null;
  group_ids: number[];
  group_names: string[];
  default_group_only: boolean;
}

export interface PiHoleSummary {
  total: number | null;
  blocked: number | null;
  percent_blocked: number | null;
  unique_domains: number | null;
}

export interface PiHoleOverview {
  configured: boolean;
  reachable: boolean;
  error: string | null;
  blocking_enabled: boolean | null;
  summary: PiHoleSummary | null;
  groups: PiHoleGroup[];
  clients: PiHoleClient[];
  iot_cidr: string | null;
  iot_clients_scoped: boolean | null;
  top_blocked_domains: { domain: string | null; count: number | null }[];
  recent_blocked: string[];
  generated_at: string;
}

// Mirrors technitium.py's async_technitium_overview().
export interface TechnitiumZone {
  name: string | null;
  type: string | null;
  disabled: boolean | null;
}

export interface TechnitiumRecord {
  name: string | null;
  type: string | null;
  ttl: number | null;
  disabled: boolean | null;
  data: Record<string, unknown>;
}

export interface TechnitiumSummary {
  total: number | null;
  blocked: number | null;
  percent_blocked: number | null;
  unique_domains: number | null;
}

export interface TechnitiumOverview {
  configured: boolean;
  reachable: boolean;
  error: string | null;
  blocking_enabled: boolean | null;
  summary: TechnitiumSummary | null;
  zones: TechnitiumZone[];
  records: Record<string, TechnitiumRecord[]>;
  top_blocked_domains: { domain: string | null; count: number | null }[];
  recent_blocked: string[];
  generated_at: string;
}

// Mirrors network_security.py's build_findings() plus decorate_findings().
export type SuggestionStatus = "planned" | "ignored" | "applied";
export type RemediationKind = "disable_firewall_policy" | "disable_acl_rule";

// A change HA SOC can carry out itself when write-back is on; null means the fix is manual.
export interface SuggestionRemediation {
  kind: RemediationKind;
  target_id: string;
  label: string;
  reversible: string;
}

export interface SuggestionDecision {
  status: SuggestionStatus;
  at: string;
  by: string | null;
  detail: Record<string, unknown> | null;
}

export interface NetworkSecurityFinding {
  id: string;
  severity: string;
  category: string;
  title: string;
  detail: string;
  remediation: SuggestionRemediation | null;
  decision: SuggestionDecision | null;
}

// Mirrors network_security.py's _client_summaries(): a lightweight projection of the Network tab's client rows.
export interface NetworkSecurityClient {
  name: string | null;
  ipv4: string | null;
  ipv6: string | null;
  mac: string | null;
  vlan: string | number | null;
}

// Mirrors network_security.py's async_network_security_overview().
export interface NetworkSecurityOverview {
  acl: AclReport;
  firewall_policies: FirewallPoliciesReport;
  server_ports: ServerPortsReport;
  clients: NetworkSecurityClient[];
  unifi_reachable: boolean;
  unifi_error: string | null;
  pihole: PiHoleOverview;
  technitium: TechnitiumOverview;
  findings: NetworkSecurityFinding[];
  // The gateway's Threat Management posture from the last ips_config read, or
  // null when the gateway has never been read from the Device SSH card.
  ips_posture: StoredIpsPosture | null;
  // True only when the owner enabled write-back in Settings; Apply is offered only then.
  write_enabled: boolean;
  generated_at: string;
}

// Mirrors security_health.py's async_security_overview().
export interface SecurityEntityRow {
  entity_id: string;
  name: string | null;
  domain: string;
  // Null on a registry entity with no state object; such a row has problem true and reason "no state (integration not loaded)".
  state: string | null;
  device_class: string | null;
  problem: boolean;
  // Why problem is true: the problem state or the no-state explanation; null on a healthy row.
  reason: string | null;
  battery_entity_id: string | null;
  battery_level: number | null;
  low_battery: boolean;
  config_entry_id: string | null;
  platform: string | null;
}

export interface SecurityIntegrationRow {
  entry_id: string | null;
  domain: string;
  title: string | null;
  state: string | null;
  installed: boolean;
}

export interface SecurityOverview {
  entities: SecurityEntityRow[];
  integrations: SecurityIntegrationRow[];
  problem_count: number;
  low_battery_count: number;
  sources_enabled: Record<string, boolean>;
}

// Mirrors system_log's LogEntry.to_dict() exactly; a genuine core command, so called directly rather than proxied.
export interface HaLogEntry {
  name: string;
  message: string[];
  level: string;
  source: [string, number];
  timestamp: number;
  exception: string;
  count: number;
  first_occurred: number;
}

// Mirrors entity_remap.py's async_find_references()/async_apply_remap(); nothing implies a fix until apply returns.
// "integration" is another integration's config entry (rewritten only per location, on request);
// "storage" is an integration's own storage file such as Alarmo's (never rewritten).
export type EntityRemapKind =
  | "automation"
  | "script"
  | "scene"
  | "dashboard"
  | "helper"
  | "integration"
  | "storage"
  | "other";

export interface EntityRemapLocation {
  // Present on config-entry locations: the exact path rewriteEntryReference sends back.
  path?: (string | number)[];
  label: string;
  rewritable: boolean;
  // Storage locations: false when the referencing item is switched off inside the integration.
  active?: boolean;
}

export interface EntityRemapReferenceItem {
  kind: EntityRemapKind;
  id: string;
  name: string;
  editable: boolean;
  reason: string | null;
  template_only: boolean;
  domain?: string;
  rewritable?: boolean;
  locations?: EntityRemapLocation[];
  entry_disabled?: boolean;
}

// A configured storage source this pass could not read; a result without it is not an all-clear.
export interface StorageSourceNotRead {
  domain: string;
  name: string;
  error: string | null;
}

export interface EntityRemapReport {
  entity_id: string;
  automation: EntityRemapReferenceItem[];
  script: EntityRemapReferenceItem[];
  scene: EntityRemapReferenceItem[];
  dashboard: EntityRemapReferenceItem[];
  helper: EntityRemapReferenceItem[];
  // Optional for older backends.
  integration?: EntityRemapReferenceItem[];
  storage?: EntityRemapReferenceItem[];
  other: EntityRemapReferenceItem[];
  total_count: number;
  editable_count: number;
  rewritable_count?: number;
  sources_not_read?: StorageSourceNotRead[];
  paths: { automation: string; script: string; scene: string };
}

export interface EntityRemapApplyResult {
  old_entity_id: string;
  new_entity_id: string;
  fixed: Partial<Record<EntityRemapKind, number>>;
  errors: string[];
  // Pre-rewrite snapshot paths under .storage/ha_soc_remap/ (kept 30 days); optional for older backends.
  backups?: string[];
}

// Mirrors entity_remap.py's async_rewrite_entry_reference(): one location of one config entry.
export interface EntryReferenceRewriteResult {
  entry_id: string;
  domain: string;
  title: string;
  location: string;
  old_entity_id: string;
  new_entity_id: string;
  backup: string;
  reload_scheduled: boolean;
}

export interface BrokenEntityReference {
  entity_id: string;
  // "missing": no registry entry and no state; "disabled": a registry entry with disabled_by set.
  status?: "missing" | "disabled" | null;
  disabled_by?: string | null;
  referenced_by: {
    kind: string;
    name: string;
    location?: string;
    domain?: string;
    entry_id?: string;
    active?: boolean;
  }[];
}

export interface StorageSourceSummary {
  domain: string;
  name: string;
  readable: boolean;
  security_relevant: boolean;
  error: string | null;
  storage_version: unknown;
  version_verified: boolean;
  reference_count: number;
  // Alarmo areas: enabled sensors and how many of them still resolve.
  groups: { name: string; active: number; usable: number }[];
}

export interface EntityReferenceScan {
  broken: BrokenEntityReference[];
  sources_not_read?: StorageSourceNotRead[];
  storage_sources?: StorageSourceSummary[];
}

// Mirrors entity_remap.py's async_disable_precheck().
export interface DisablePrecheckEntity {
  entity_id: string;
  registry_status: "enabled" | "disabled" | "not_in_registry";
  disabled_by: string | null;
  referenced: boolean;
  reference_count: number;
  references: {
    kind: string;
    name: string;
    template_only: boolean;
    locations?: string[];
    active?: boolean;
  }[];
  warning: string | null;
}

export interface DisablePrecheckResult {
  entities: DisablePrecheckEntity[];
  referenced_count: number;
  sources_not_read: StorageSourceNotRead[];
}

export interface AccessInfo {
  is_owner: boolean;
  access_level: AccessLevel;
  allowed: boolean;
}

export interface VersionInfo {
  version: string | null;
}

const ws = <T>(hass: HomeAssistant, msg: Record<string, unknown>) => hass.callWS<T>(msg);

export const fetchUsers = (hass: HomeAssistant) =>
  ws<{ users: HaSocUser[] }>(hass, { type: "ha_soc/users/list" }).then((r) => r.users);

export const fetchUserDetail = (hass: HomeAssistant, userId: string) =>
  ws(hass, { type: "ha_soc/users/detail", user_id: userId });

export const createUser = (
  hass: HomeAssistant,
  name: string,
  groupIds?: string[],
  localOnly?: boolean
) => ws(hass, { type: "ha_soc/users/create", name, group_ids: groupIds, local_only: localOnly });

export const updateUser = (hass: HomeAssistant, userId: string, changes: Record<string, unknown>) =>
  ws(hass, { type: "ha_soc/users/update", user_id: userId, ...changes });

export const deactivateUser = (hass: HomeAssistant, userId: string) =>
  ws(hass, { type: "ha_soc/users/deactivate", user_id: userId });

export const deleteUser = (hass: HomeAssistant, userId: string) =>
  ws(hass, { type: "ha_soc/users/delete", user_id: userId });

export const revokeToken = (hass: HomeAssistant, userId: string, tokenId: string) =>
  ws(hass, { type: "ha_soc/users/revoke_token", user_id: userId, token_id: tokenId });

export const revokeAllSessions = (hass: HomeAssistant, userId: string) =>
  ws<{ revoked: number }>(hass, { type: "ha_soc/users/revoke_all_sessions", user_id: userId });

// revoke_sessions defaults true server-side; the client always sends it explicitly so the audit record reflects a choice.
export const setPassword = (
  hass: HomeAssistant,
  userId: string,
  password: string,
  revokeSessions: boolean
) =>
  ws<{ ok: boolean; sessions_revoked: number }>(hass, {
    type: "ha_soc/users/set_password",
    user_id: userId,
    password,
    revoke_sessions: revokeSessions,
  });

export const resetMfa = (hass: HomeAssistant, userId: string, revokeSessions: boolean) =>
  ws<{ modules: string[]; keys_removed: number; sessions_revoked: number }>(hass, {
    type: "ha_soc/users/reset_mfa",
    user_id: userId,
    revoke_sessions: revokeSessions,
  });

export const setMfaOverride = (hass: HomeAssistant, userId: string, override: MfaOverride | null) =>
  ws<{ ok: boolean }>(hass, {
    type: "ha_soc/users/set_mfa_override",
    user_id: userId,
    override: override,
  });

export interface MfaKey {
  public_id: string;
  label: string;
  added_at: string;
  last_used_at: string | null;
}

export interface MfaKeys {
  user_id: string;
  keys: MfaKey[];
  method: MfaMethod;
  guard_available: boolean;
  yubicloud_configured: boolean;
}

// Without a user id these act on the signed-in user; another user's id is owner-only.
const forUser = (userId?: string) => (userId ? { user_id: userId } : {});

export const fetchMfaKeys = (hass: HomeAssistant, userId?: string) =>
  ws<MfaKeys>(hass, { type: "ha_soc/mfa/keys/list", ...forUser(userId) });

export const addMfaKey = (hass: HomeAssistant, otp: string, label: string, userId?: string) =>
  ws<MfaKeys>(hass, { type: "ha_soc/mfa/keys/add", otp: otp, label: label, ...forUser(userId) });

export const removeMfaKey = (hass: HomeAssistant, publicId: string, userId?: string) =>
  ws<MfaKeys>(hass, { type: "ha_soc/mfa/keys/remove", public_id: publicId, ...forUser(userId) });

// Core's own enrollment commands, not ha_soc/*.
export interface MfaSetupStep {
  type: "form" | "create_entry" | "abort";
  flow_id: string;
  errors?: Record<string, string> | null;
  description_placeholders?: Record<string, string> | null;
}

export const fetchOwnMfaModules = (hass: HomeAssistant) =>
  hass
    .callWS<{ mfa_modules: { id: string; name: string; enabled: boolean }[] }>({ type: "auth/current_user" })
    .then((user) => user.mfa_modules);

export const startMfaSetup = (hass: HomeAssistant, moduleId: string) =>
  hass.callWS<MfaSetupStep>({ type: "auth/setup_mfa", mfa_module_id: moduleId });

export const answerMfaSetup = (hass: HomeAssistant, flowId: string, code: string) =>
  hass.callWS<MfaSetupStep>({ type: "auth/setup_mfa", flow_id: flowId, user_input: { code } });

export const fetchLiveSessions = (hass: HomeAssistant) =>
  ws<{ sessions: Record<string, unknown>[] }>(hass, { type: "ha_soc/sessions/list" }).then(
    (r) => r.sessions
  );

export const queryAudit = (
  hass: HomeAssistant,
  params: { since?: string; until?: string; user_id?: string; category?: string; ip?: string; limit?: number } = {}
) => ws<{ events: AuditEvent[] }>(hass, { type: "ha_soc/audit/query", ...params }).then((r) => r.events);

export const verifyAuditChain = (hass: HomeAssistant) =>
  ws<{
    ok: boolean;
    records_checked: number;
    first_break_seq: number | null;
    // 1 when the whole chain was re-checked; greater when verification restarted at the retention anchor.
    verified_from_seq: number;
    expired_through: string | null;
  }>(hass, {
    type: "ha_soc/audit/verify_chain",
  });

// Per-category record counts and byte shares for the newest audit day only.
export interface AuditCategoryStat {
  category: string;
  records: number;
  bytes: number;
  byte_share: number;
}

export interface AuditCategoryStats {
  day: string | null;
  files: number;
  total_records: number;
  total_bytes: number;
  categories: AuditCategoryStat[];
}

export const fetchAuditCategoryStats = (hass: HomeAssistant) =>
  ws<AuditCategoryStats>(hass, { type: "ha_soc/audit/category_stats" });

// One dashboard as permissions.py lists it. Metadata comes from core's own
// dashboard item; editable_* say what the matrix may change and
// read_only_reason says why not ("yaml": core refuses every save on a YAML
// dashboard; "built_in": the legacy default dashboard has no item, so no flags).
export interface PermissionsDashboard {
  id: string | null;
  url_path: string | null;
  title: string | null;
  icon: string | null;
  mode: string | null;
  require_admin: boolean | null;
  show_in_sidebar: boolean | null;
  editable_flags: boolean;
  editable_views: boolean;
  read_only_reason: "yaml" | "built_in" | null;
}

export const fetchDashboards = (hass: HomeAssistant) =>
  ws<{ dashboards: PermissionsDashboard[] }>(hass, { type: "ha_soc/permissions/dashboards/list" }).then(
    (r) => r.dashboards
  );

export const fetchDashboardConfig = (hass: HomeAssistant, urlPath: string | null) =>
  ws<{ config: Record<string, unknown> }>(hass, {
    type: "ha_soc/permissions/dashboard_config",
    url_path: urlPath,
  }).then((r) => r.config);

// everyone writes visible: true; otherwise the listed users, and an empty
// list writes visible: false (hidden from everyone).
export const setViewVisibility = (
  hass: HomeAssistant,
  urlPath: string | null,
  viewPath: string,
  userIds: string[],
  everyone = false
) =>
  ws(hass, {
    type: "ha_soc/permissions/view_visibility/set",
    url_path: urlPath,
    view_path: viewPath,
    user_ids: userIds,
    everyone,
  });

// require_admin / show_in_sidebar go through core's own admin command, the
// same one Settings > Dashboards uses, so core validates and stores them.
// HA SOC audits the result from the panel registry diff (dashboard_panels_change).
export const setDashboardFlags = (
  hass: HomeAssistant,
  dashboardId: string,
  flags: { require_admin?: boolean; show_in_sidebar?: boolean }
) => ws(hass, { type: "lovelace/dashboards/update", dashboard_id: dashboardId, ...flags });

export const pushSidebarPolicy = (hass: HomeAssistant, userId: string, hiddenPaths: string[]) =>
  ws(hass, {
    type: "ha_soc/permissions/sidebar/push",
    user_id: userId,
    hidden_dashboard_paths: hiddenPaths,
  });

export const checkDrift = (hass: HomeAssistant) =>
  ws<{ drift: Record<string, unknown>[] }>(hass, { type: "ha_soc/permissions/drift/check" }).then(
    (r) => r.drift
  );

export const fetchRisk = (hass: HomeAssistant) =>
  ws<{ risk: Record<string, RiskResult> }>(hass, { type: "ha_soc/risk/list" }).then((r) => r.risk);

export const fetchPosture = (hass: HomeAssistant) =>
  ws<PostureResult>(hass, { type: "ha_soc/risk/posture" });

export const fetchDetections = (hass: HomeAssistant, status?: string) =>
  ws<{ detections: Detection[] }>(hass, { type: "ha_soc/detections/list", status }).then(
    (r) => r.detections
  );

export const setDetectionStatus = (hass: HomeAssistant, detectionId: string, status: string) =>
  ws(hass, { type: "ha_soc/detections/set_status", detection_id: detectionId, status });

// One action, one audit record carrying the id list.
export const bulkSetDetectionStatus = (hass: HomeAssistant, detectionIds: string[], status: string) =>
  ws<{ updated: number; missing: string[] }>(hass, {
    type: "ha_soc/detections/bulk_set_status",
    detection_ids: detectionIds,
    status,
  });

// Tunable-threshold table: effective value, secure default, inclusive min/max (null for booleans), input type.
export interface DetectionThresholdParam {
  value: number | boolean;
  default: number | boolean;
  min: number | null;
  max: number | null;
  type: "int" | "float" | "bool";
}

export type DetectionThresholdTable = Record<string, Record<string, DetectionThresholdParam>>;

export const fetchDetectionThresholds = (hass: HomeAssistant) =>
  ws<{ rules: DetectionThresholdTable }>(hass, { type: "ha_soc/detections/thresholds" }).then(
    (r) => r.rules
  );

// Owner-only, audited with a per-field diff server-side.
export const resetDetectionThresholds = (hass: HomeAssistant) =>
  ws<{ rules: DetectionThresholdTable }>(hass, { type: "ha_soc/detections/thresholds_reset" }).then(
    (r) => r.rules
  );

export const fetchVulns = (hass: HomeAssistant) =>
  ws<{ findings: Finding[] }>(hass, { type: "ha_soc/vulns/list" }).then((r) => r.findings);

export const fetchSystemLog = (hass: HomeAssistant) => ws<HaLogEntry[]>(hass, { type: "system_log/list" });

// Mirrors logs.py's async_fault_log_overview(): the faulthandler dump, non-empty only after a fatal crash.
export interface FaultLogOverview {
  exists: boolean;
  content: string | null;
  size_bytes: number;
  modified_at: string | null;
  truncated: boolean;
}

export const fetchFaultLog = (hass: HomeAssistant) =>
  ws<FaultLogOverview>(hass, { type: "ha_soc/logs/fault" });

// Container logs via the Supervisor's journald gateway; available=false on a non-Supervisor install.
export interface ContainerLogTarget {
  id: string; // "core" | "supervisor" | "host" | "addon:<slug>"
  name: string;
}

export interface ContainerLogTargets {
  available: boolean;
  targets: ContainerLogTarget[];
}

export interface ContainerLog {
  available: boolean;
  target: string;
  // 0 is the running boot; -1 the boot before it, and so on.
  boot: number;
  content: string | null;
  truncated: boolean;
  error: string | null;
  fetched_at: string;
}

export interface LogBoots {
  available: boolean;
  boots: number[];
  error: string | null;
}

export const fetchLogTargets = (hass: HomeAssistant) =>
  ws<ContainerLogTargets>(hass, { type: "ha_soc/logs/targets" });

export const fetchLogBoots = (hass: HomeAssistant) =>
  ws<LogBoots>(hass, { type: "ha_soc/logs/boots" });

export const fetchContainerLog = (hass: HomeAssistant, target: string, boot = 0) =>
  ws<ContainerLog>(hass, { type: "ha_soc/logs/container", target, boot });

// Real core command, called directly for the same reason fetchSystemLog is.
export interface EntityRegistryEntry {
  entity_id: string;
  name: string | null;
  original_name: string | null;
  platform: string;
  disabled_by: string | null;
}

export const fetchEntityRegistry = (hass: HomeAssistant) =>
  ws<EntityRegistryEntry[]>(hass, { type: "config/entity_registry/list" });

export const scanVulnsNow = (hass: HomeAssistant) =>
  ws<{ findings: Finding[] }>(hass, { type: "ha_soc/vulns/scan_now" }).then((r) => r.findings);

export const setVulnStatus = (hass: HomeAssistant, findingId: string, status: string, note?: string) =>
  ws(hass, { type: "ha_soc/vulns/set_status", finding_id: findingId, status, note });

// Mirrors scanner.py's coverage record; a domain with no record renders "not scanned", never zero findings.
export interface ScannerDomainCoverage {
  scanned_files: number;
  skipped_oversize: number;
  skipped_over_cap: number;
  parse_failures: number;
  scanned_at: string;
}

// Mirrors IntegrationScanner.listing_payload; coverage is optional so a pre-coverage backend still parses.
export interface ScannerListing {
  findings: Finding[];
  coverage?: Record<string, ScannerDomainCoverage>;
}

export const fetchScannerListing = (hass: HomeAssistant) =>
  ws<ScannerListing>(hass, { type: "ha_soc/scanner/list" });

export const scanIntegrationNow = (hass: HomeAssistant, domain?: string) =>
  ws(hass, { type: "ha_soc/scanner/scan_now", domain });

export const exportFinding = (hass: HomeAssistant, findingId: string) =>
  ws(hass, { type: "ha_soc/scanner/export", finding_id: findingId });

export const setScannerFindingStatus = (hass: HomeAssistant, findingId: string, status: string, note?: string) =>
  ws(hass, { type: "ha_soc/scanner/set_status", finding_id: findingId, status, note });

export const fetchHealth = (hass: HomeAssistant) =>
  ws<{ integrations: Record<string, unknown>[]; misconfig_findings: Finding[] }>(hass, {
    type: "ha_soc/health/list",
  });

export const setMisconfigStatus = (hass: HomeAssistant, findingId: string, status: string, note?: string) =>
  ws(hass, { type: "ha_soc/misconfig/set_status", finding_id: findingId, status, note });

export const fetchDashboardSummary = (hass: HomeAssistant) =>
  ws<DashboardSummary>(hass, { type: "ha_soc/dashboard/summary" });

export const fetchDashboardDevices = (hass: HomeAssistant) =>
  ws<DeviceOverview>(hass, { type: "ha_soc/dashboard/devices" });

export const fetchDashboardIntegrations = (hass: HomeAssistant) =>
  ws<IntegrationOverview>(hass, { type: "ha_soc/dashboard/integrations" });

// Owner-only server-side.
export const fetchEntityReliability = (hass: HomeAssistant) =>
  ws<EntityReliabilityReport>(hass, { type: "ha_soc/entity_reliability/list" });

// Mirrors grc_controls.py's evaluate() and summarize().
export type GrcResult = "pass" | "fail" | "partial" | "not_assessed";

export interface GrcControl {
  id: string;
  title: string;
  soc2: string[];
  rule: string;
  open_findings: number;
  result: GrcResult;
  summary: string;
  evidence: Record<string, unknown>;
}

export interface GrcControlsReport {
  evaluated_at: string;
  summary: Record<GrcResult, number>;
  controls: GrcControl[];
}

export const fetchGrcControls = (hass: HomeAssistant) =>
  ws<GrcControlsReport>(hass, { type: "ha_soc/grc/controls" });

export const fetchAccessInfo = (hass: HomeAssistant) =>
  ws<AccessInfo>(hass, { type: "ha_soc/access/info" });

export const fetchVersion = (hass: HomeAssistant) => ws<VersionInfo>(hass, { type: "ha_soc/version/get" });

export const fetchProbeStatus = (hass: HomeAssistant) =>
  ws<ProbeOverview>(hass, { type: "ha_soc/probe/status" });

export const fetchFirewallStatus = (hass: HomeAssistant) =>
  ws<FirewallStatus>(hass, { type: "ha_soc/firewall/status" });

export const proposeFirewallTest = (hass: HomeAssistant, rules: FirewallRule[], backupAcknowledged: boolean) =>
  ws<FirewallPendingTest>(hass, {
    type: "ha_soc/firewall/test",
    rules,
    backup_acknowledged: backupAcknowledged,
  });

export const confirmFirewallTest = (hass: HomeAssistant, testId: string) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/firewall/confirm", test_id: testId });

export const cancelFirewallTest = (hass: HomeAssistant, testId: string) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/firewall/cancel", test_id: testId });

// Owner-only discard of a pending test after the add-on went silent; the server refuses it while the countdown runs.
export const discardFirewallPending = (hass: HomeAssistant) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/firewall/discard_pending" });

// Owner-only, same reasoning as the firewall status gate: the discovered LAN host/port map is a reconnaissance asset.
export const fetchNetscanStatus = (hass: HomeAssistant) =>
  ws<NetscanStatus>(hass, { type: "ha_soc/netscan/status" });

// Asks the Probe to run an out-of-cycle scan on its next poll; see docs/security.md "Netscan capability".
export const requestNetscanRescan = (hass: HomeAssistant) =>
  ws<{ ok: boolean; requested_at: string }>(hass, { type: "ha_soc/netscan/rescan" });

export const tryNetscanNetwork = (hass: HomeAssistant, network: string) =>
  ws<{ ok: boolean; trial: NetscanTrial }>(hass, { type: "ha_soc/netscan/network_try", network });

// Refused by the server unless the latest trial swept this network.
export const addNetscanNetwork = (hass: HomeAssistant, network: string) =>
  ws<{ ok: boolean; extra_networks: string[] }>(hass, { type: "ha_soc/netscan/network_add", network });

export const removeNetscanNetwork = (hass: HomeAssistant, network: string) =>
  ws<{ ok: boolean; extra_networks: string[] }>(hass, { type: "ha_soc/netscan/network_remove", network });

// Owner-only, paginated: forwarded container logs (logspout-compatible syslog receiver).
// Most recent first; `limit` defaults server-side to 200, capped at 500.
export const fetchSyslogReceiverEntries = (hass: HomeAssistant, limit?: number) =>
  ws<SyslogReceiverEntriesResult>(hass, {
    type: "ha_soc/syslog_receiver/entries",
    ...(limit ? { limit } : {}),
  });

export interface ConnectionTestResult {
  ok: boolean;
  reachable: boolean;
  error: string | null;
}

export const testUnifiNetworkConnection = (hass: HomeAssistant) =>
  ws<ConnectionTestResult>(hass, { type: "ha_soc/unifi_network/test_connection" });

export const testUnifiProtectConnection = (hass: HomeAssistant) =>
  ws<ConnectionTestResult>(hass, { type: "ha_soc/unifi_protect/test_connection" });

export const testPiholeConnection = (hass: HomeAssistant) =>
  ws<ConnectionTestResult>(hass, { type: "ha_soc/pihole/test_connection" });

export const testTechnitiumConnection = (hass: HomeAssistant) =>
  ws<ConnectionTestResult>(hass, { type: "ha_soc/technitium/test_connection" });

export const testYubicloudConnection = (hass: HomeAssistant) =>
  ws<ConnectionTestResult>(hass, { type: "ha_soc/mfa/test_yubicloud" });

// Login and threat origins (geoip.py); see docs/protocol.md. All three are owner-only.
export interface GeoDatabaseStatus {
  enabled: boolean;
  available: boolean;
  month: string | null;
  updated_at: string | null;
  ranges: number;
  attribution: string;
  attribution_url: string;
}

export interface GeoLayer {
  // address_days: distinct address (and user) per day; events: one per UniFi threat.
  unit: "address_days" | "events";
  countries: { country: string; count: number }[];
  unlocated: number;
  local: number;
  total: number;
}

export interface GeoSummary {
  days: number;
  since: string;
  lookup_enabled: boolean;
  database: GeoDatabaseStatus;
  // True when an audit query reached its limit, so older records in the window are missing.
  truncated: boolean;
  layers: { logins_ok: GeoLayer; logins_failed: GeoLayer; threats: GeoLayer };
}

export const fetchGeoStatus = (hass: HomeAssistant) =>
  ws<GeoDatabaseStatus>(hass, { type: "ha_soc/geo/status" });

export const updateGeoDatabase = (hass: HomeAssistant) =>
  ws<GeoDatabaseStatus>(hass, { type: "ha_soc/geo/update_database" });

export const fetchGeoSummary = (hass: HomeAssistant, days: 30 | 90) =>
  ws<GeoSummary>(hass, { type: "ha_soc/geo/summary", days });

export interface ProbeRestartResult {
  ok: boolean;
  reason?: string;
  error?: string;
}

// Owner-only: restarts the HA SOC Probe add-on via Supervisor. A real,
// disruptive action — the button click itself is the confirmation.
export const restartProbe = (hass: HomeAssistant) =>
  ws<ProbeRestartResult>(hass, { type: "ha_soc/probe/restart" });

// Read-only, owner-gated: candidate LAN hosts for Pi-hole/Technitium from the
// most recent stored netscan result. Never errors; empty lists when netscan
// has not run or is disabled.
export interface DiscoveredCandidate {
  ip: string;
  confidence: "high" | "low";
}

export interface DiscoverCandidatesResult {
  pihole: DiscoveredCandidate[];
  technitium: DiscoveredCandidate[];
}

export const discoverContainerCandidates = (hass: HomeAssistant) =>
  ws<DiscoverCandidatesResult>(hass, { type: "ha_soc/containers/discover_candidates" });

export const fetchIntegrationSecurity = (hass: HomeAssistant) =>
  ws<IntegrationSecurityOverview>(hass, { type: "ha_soc/integration_security/list" });

// Mirrors github_provenance.py's refresh summary; see docs/protocol.md for the reason and count fields.
export const refreshIntegrationSecurity = (hass: HomeAssistant) =>
  ws<{
    ok: boolean;
    reason?: string;
    refreshed?: number;
    skipped?: number;
    cache_fresh?: number;
    invalid_slugs?: number;
  }>(hass, {
    type: "ha_soc/integration_security/refresh",
  });

export const fetchContainerResources = (hass: HomeAssistant) =>
  ws<ContainerResourceOverview>(hass, { type: "ha_soc/containers/resources" });

export const fetchWatchdogStatus = (hass: HomeAssistant) =>
  ws<WatchdogStatus>(hass, { type: "ha_soc/watchdog/status" });

export const setWatchdog = (hass: HomeAssistant, changes: WatchdogSetPayload) =>
  ws<WatchdogStatus>(hass, { type: "ha_soc/watchdog/set", ...changes });

export const fetchInventory = (hass: HomeAssistant) =>
  ws<InventoryOverview>(hass, { type: "ha_soc/inventory/list" });

export const setInventoryVerdict = (hass: HomeAssistant, deviceId: string, verdict: InventoryVerdict) =>
  ws(hass, { type: "ha_soc/inventory/set_verdict", device_id: deviceId, verdict });

export const setInventoryLabel = (hass: HomeAssistant, deviceId: string, label: string | null) =>
  ws(hass, { type: "ha_soc/inventory/set_label", device_id: deviceId, label });

// Audited as a privileged read on the server.
export const exportInventory = (hass: HomeAssistant, format: "csv" | "json") =>
  ws<{ format: string; devices: number; content: string }>(hass, { type: "ha_soc/inventory/export", format });

export const setInventoryWatch = (hass: HomeAssistant, deviceId: string, watched: boolean) =>
  ws(hass, { type: "ha_soc/inventory/set_watch", device_id: deviceId, watched });

export const fetchPeripherals = (hass: HomeAssistant) =>
  ws<PeripheralOverview>(hass, { type: "ha_soc/peripherals/list" });

export const setPeripheralIgnored = (hass: HomeAssistant, key: string, ignored: boolean, rawName: string) =>
  ws(hass, { type: "ha_soc/peripherals/set_ignored", key, ignored, raw_name: rawName });

export const findEntityRemapReferences = (hass: HomeAssistant, entityId: string) =>
  ws<EntityRemapReport>(hass, { type: "ha_soc/entity_remap/find_references", entity_id: entityId });

// backup_acknowledged is vol.Required server-side.
export const applyEntityRemap = (
  hass: HomeAssistant,
  oldEntityId: string,
  newEntityId: string,
  backupAcknowledged: boolean
) =>
  ws<EntityRemapApplyResult>(hass, {
    type: "ha_soc/entity_remap/apply",
    old_entity_id: oldEntityId,
    new_entity_id: newEntityId,
    backup_acknowledged: backupAcknowledged,
  });

export const fetchEntityReferenceScan = (hass: HomeAssistant) =>
  ws<EntityReferenceScan>(hass, { type: "ha_soc/entity_remap/broken_references" });

export const fetchBrokenEntityReferences = (hass: HomeAssistant) =>
  fetchEntityReferenceScan(hass).then((r) => r.broken);

// Owner-only server-side, like apply; every key is vol.Required.
export const rewriteEntryReference = (
  hass: HomeAssistant,
  entryId: string,
  path: (string | number)[],
  oldEntityId: string,
  newEntityId: string,
  backupAcknowledged: boolean
) =>
  ws<EntryReferenceRewriteResult>(hass, {
    type: "ha_soc/entity_remap/rewrite_entry_reference",
    entry_id: entryId,
    path: path,
    old_entity_id: oldEntityId,
    new_entity_id: newEntityId,
    backup_acknowledged: backupAcknowledged,
  });

export const disablePrecheck = (hass: HomeAssistant, entityIds: string[]) =>
  ws<DisablePrecheckResult>(hass, { type: "ha_soc/entity_remap/disable_precheck", entity_ids: entityIds });

export const fetchSecurityHealth = (hass: HomeAssistant) =>
  ws<SecurityOverview>(hass, { type: "ha_soc/security_health/list" });

export const fetchNetworkOverview = (hass: HomeAssistant) =>
  ws<NetworkOverview>(hass, { type: "ha_soc/network/overview" });

export const fetchNetworkSecurityOverview = (hass: HomeAssistant) =>
  ws<NetworkSecurityOverview>(hass, { type: "ha_soc/network_security/overview" });

// planned, ignored, or null to clear; "applied" is written only by the apply path.
export const setSuggestionDecision = (hass: HomeAssistant, findingId: string, status: "planned" | "ignored" | null) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/network_security/suggestion_set", finding_id: findingId, status });

// Owner-only; the server re-derives the finding from a fresh controller snapshot before acting.
export const applySuggestion = (hass: HomeAssistant, findingId: string) =>
  ws<{ ok: boolean; result: Record<string, unknown> }>(hass, {
    type: "ha_soc/network_security/suggestion_apply",
    finding_id: findingId,
  });

// --- UniFi history (the background monitor's store; owner-only) ---

export type UniFiThreatSeverity = "high" | "medium" | "low" | "unknown";

export interface UniFiThreatIgnoreRule {
  cidr: string;
  match: "src" | "dst" | "either";
  severities: UniFiThreatSeverity[];
}

export interface UniFiThreatEndpoint {
  ip: string | null;
  port: number | null;
  mac: string | null;
  country: string | null;
}

export interface UniFiThreatRow {
  id: string;
  ts: number; // epoch ms
  severity: UniFiThreatSeverity;
  action: "alert" | "block" | "unknown";
  signature: string | null;
  signature_id: number | null;
  category: string | null;
  src: UniFiThreatEndpoint;
  dst: UniFiThreatEndpoint;
  proto: string | null;
  service: string | null;
  interface: string | null;
  source: "v2" | "ssh";
  ignored?: boolean;
}

export interface UniFiMonitorPoll {
  at: number;
  clients_ok?: boolean;
  clients_error?: string | null;
  threats_source?: "v2" | "ssh" | null;
  threats_degraded?: boolean;
  threats_truncated?: boolean;
  clients_complete?: boolean;
  threats_error?: string | null;
  threats_new?: number;
  client_events?: number;
}

export interface UniFiHistorySummary {
  enabled: boolean;
  threats_24h: number;
  threats_by_severity_24h: Record<string, number>;
  threats_by_action_24h: Record<string, number>;
  top_sources_24h: { ip: string; count: number }[];
  client_events_24h: Record<"connected" | "disconnected" | "roamed" | "moved", number>;
  clients_tracked: number;
  clients_connected: number;
  threats_stored: number;
  client_events_stored: number;
  oldest_threat_ts: number | null;
  last_poll: UniFiMonitorPoll | null;
}

export interface UniFiClientEvent {
  ts: number; // epoch ms
  mac: string;
  kind: "connected" | "disconnected" | "roamed" | "moved";
  name?: string | null;
  ssid?: string | null;
  from_name?: string | null;
  to_name?: string | null;
  away_s?: number | null;
  duration_s?: number | null;
}

export interface UniFiThreatQuery {
  since_ms?: number;
  severity?: UniFiThreatSeverity;
  action?: "alert" | "block";
  address?: string;
  include_ignored?: boolean;
  limit?: number;
}

export const fetchUniFiHistorySummary = (hass: HomeAssistant) =>
  ws<UniFiHistorySummary>(hass, { type: "ha_soc/unifi_history/summary" });

export const fetchUniFiThreats = (hass: HomeAssistant, query: UniFiThreatQuery = {}) =>
  ws<{ threats: UniFiThreatRow[] }>(hass, { type: "ha_soc/unifi_history/threats", ...query });

export const fetchUniFiClientHistory = (hass: HomeAssistant, mac: string, limit = 200) =>
  ws<{ mac: string; client: Record<string, unknown> | null; events: UniFiClientEvent[] }>(hass, {
    type: "ha_soc/unifi_history/client",
    mac,
    limit,
  });

// --- UniFi containment (owner-only; apply and release also need write-back) ---

export type ContainmentPreset = "quarantine" | "no_internet" | "lan_only" | "internet_only";

export interface ContainmentPlanPart {
  role: string;
  zone_pair?: [string, string];
  body: Record<string, unknown>;
}

export interface ContainmentPlan {
  mac: string;
  preset: ContainmentPreset;
  client: { name: string | null; ip: string; network: string | null; network_id: string | null };
  zones: { client: { id: string; name: string | null }; external: { id: string; name: string | null } | null };
  policies: ContainmentPlanPart[];
  acl_rules: ContainmentPlanPart[];
  limits: string[];
  marker: string;
  undo: string;
  write_enabled: boolean;
}

export interface ContainmentObject {
  id: string;
  name?: string | null;
  enabled?: boolean | null;
  action?: string | null;
  role?: string;
}

export interface ContainmentEntry {
  mac: string;
  preset: ContainmentPreset;
  policies: ContainmentObject[];
  acl_rules: ContainmentObject[];
  issues: string[];
  healthy: boolean;
  client: { name: string | null; ip: string | null } | null;
}

export interface ContainmentList {
  available: boolean;
  error: string | null;
  containments: ContainmentEntry[];
  write_enabled: boolean;
}

// The dry run: reads only, returns the exact request bodies apply would send.
export const planContainment = (hass: HomeAssistant, mac: string, preset: ContainmentPreset) =>
  ws<ContainmentPlan>(hass, { type: "ha_soc/unifi_containment/plan", mac, preset });

// Plans again server-side from a fresh read, then writes; rolls back on any failure.
export const applyContainment = (hass: HomeAssistant, mac: string, preset: ContainmentPreset) =>
  ws<{ mac: string; preset: ContainmentPreset; policies: ContainmentObject[]; acl_rules: ContainmentObject[]; reordered: string[][]; limits: string[] }>(
    hass,
    { type: "ha_soc/unifi_containment/apply", mac, preset },
  );

export const releaseContainment = (hass: HomeAssistant, mac: string) =>
  ws<{ mac: string; deleted: ContainmentObject[]; remaining: ContainmentObject[]; errors: string[] }>(hass, {
    type: "ha_soc/unifi_containment/release",
    mac,
  });

export const fetchContainments = (hass: HomeAssistant) =>
  ws<ContainmentList>(hass, { type: "ha_soc/unifi_containment/list" });

// The calling user's own "Customize" layout for one view, never another user's.
export const fetchLayout = (hass: HomeAssistant, viewId: string) =>
  ws<LayoutState>(hass, { type: "ha_soc/layout/get", view_id: viewId });

export const saveLayout = (hass: HomeAssistant, viewId: string, layout: LayoutState) =>
  ws<LayoutState>(hass, {
    type: "ha_soc/layout/set",
    view_id: viewId,
    order: layout.order,
    hidden: layout.hidden,
  });

export const fetchSettings = (hass: HomeAssistant) =>
  ws<HaSocSettings>(hass, { type: "ha_soc/settings/get" });

export const updateSettings = (hass: HomeAssistant, changes: Partial<HaSocSettings>) =>
  ws<HaSocSettings>(hass, { type: "ha_soc/settings/set", ...changes });

export const subscribeTopic = (
  hass: HomeAssistant,
  topic: string,
  callback: () => void
): Promise<() => Promise<void>> =>
  hass.connection.subscribeMessage<Record<string, unknown>>(() => callback(), {
    type: "ha_soc/subscribe",
    topic,
  });

// --- Dashboard Files -------------------------------------------------------

export interface DashboardFile {
  // Relative to <config>/dashboards, always posix-separated.
  path: string;
  size: number;
  modified: number;
  too_large: boolean;
}

export interface DashboardFileListing {
  // False when the owner has not turned the editor on; files is then empty.
  enabled: boolean;
  root: string;
  root_exists: boolean;
  truncated: boolean;
  max_bytes: number;
  files: DashboardFile[];
}

export interface DashboardFileContent {
  path: string;
  content: string;
  // The digest a later write must present back; never recompute it from the draft.
  sha256: string;
}

export interface YamlDiagnostic {
  message: string;
  line: number | null;
  column: number | null;
}

export interface YamlVerdict {
  valid: boolean;
  errors: YamlDiagnostic[];
  warnings: YamlDiagnostic[];
  // Set by the client only: true while the rendered verdict came from the browser parse.
  stale?: boolean;
}

export interface DashboardWriteResult {
  path: string;
  sha256: string;
  previous_sha256: string;
  backup: string;
  warnings: YamlDiagnostic[];
  bytes: number;
}

export const listDashboardFiles = (hass: HomeAssistant) =>
  ws<DashboardFileListing>(hass, { type: "ha_soc/dashboards/list" });

export const readDashboardFile = (hass: HomeAssistant, path: string) =>
  ws<DashboardFileContent>(hass, { type: "ha_soc/dashboards/read", path });

export const validateDashboardFile = (hass: HomeAssistant, content: string, path?: string) =>
  ws<YamlVerdict>(hass, { type: "ha_soc/dashboards/validate", content, path });

// expectedSha256 must be the digest that came back from the read, so a file
// changed by anything else since then is refused instead of overwritten.
export const writeDashboardFile = (
  hass: HomeAssistant,
  path: string,
  content: string,
  expectedSha256: string,
  reason: string
) =>
  ws<DashboardWriteResult>(hass, {
    type: "ha_soc/dashboards/write",
    path,
    content,
    expected_sha256: expectedSha256,
    reason,
  });


// --- Access policy (ha_soc/access.yaml) -------------------------------------

export interface AccessPolicyAction {
  action: "create_user" | "update_user" | "write_auth_providers";
  user?: string;
  group?: string;
  // Field name to [current, new].
  changes?: Record<string, [string | boolean, string | boolean]>;
  path?: string;
  addresses?: string[];
}

export interface AccessPolicyKiosk {
  name: string;
  user: string;
  user_id: string | null;
  sign_in: "trusted_address" | "password";
  address: string | null;
  has_password: boolean;
}

export interface AccessPolicyState {
  path: string;
  exists: boolean;
  content: string | null;
  sha256: string | null;
  template: string;
  errors: string[];
  warnings: string[];
  actions: AccessPolicyAction[];
  kiosks: AccessPolicyKiosk[];
  provider: {
    path: string;
    include: string;
    status: "not_needed" | "pending_apply" | "not_included" | "restart_required" | "active";
  };
  // Identifies exactly the reviewed changes; null when the file has errors.
  review_id: string | null;
}

export const fetchAccessPolicy = (hass: HomeAssistant) =>
  ws<AccessPolicyState>(hass, { type: "ha_soc/access/get" });

export const saveAccessPolicy = (hass: HomeAssistant, content: string, expectedSha256: string | null) =>
  ws<AccessPolicyState>(hass, {
    type: "ha_soc/access/save",
    content,
    expected_sha256: expectedSha256,
  });

export const applyAccessPolicy = (hass: HomeAssistant, reviewId: string) =>
  ws<AccessPolicyState>(hass, { type: "ha_soc/access/apply", review_id: reviewId });

export const issueKioskPassword = (hass: HomeAssistant, kiosk: string) =>
  ws<{ username: string; password: string }>(hass, { type: "ha_soc/access/issue_password", kiosk });

export interface KioskDeviceCandidate {
  id: string;
  name: string;
  address: string;
  mac: string | null;
  wired: boolean | null;
  vlan: number | string | null;
  last_seen: string | null;
  notes: string[];
  // The kiosk already using this address, if any.
  kiosk: string | null;
}

export interface KioskAccountCandidate {
  id: string;
  name: string;
  is_active: boolean;
  local_only: boolean;
  kiosk: string | null;
  // Why this account cannot be a kiosk account; null when it can.
  reason: string | null;
}

export const fetchKioskCandidates = (hass: HomeAssistant) =>
  ws<{ devices: KioskDeviceCandidate[]; accounts: KioskAccountCandidate[] }>(hass, {
    type: "ha_soc/access/candidates",
  });

export const setKiosk = (
  hass: HomeAssistant,
  kiosk: { name: string; user: string; sign_in: string; address: string | null },
  expectedSha256: string | null
) =>
  ws<AccessPolicyState>(hass, {
    type: "ha_soc/access/set_kiosk",
    name: kiosk.name,
    user: kiosk.user,
    sign_in: kiosk.sign_in,
    address: kiosk.address,
    expected_sha256: expectedSha256,
  });

export const removeKiosk = (hass: HomeAssistant, name: string, expectedSha256: string | null) =>
  ws<AccessPolicyState>(hass, { type: "ha_soc/access/remove_kiosk", name, expected_sha256: expectedSha256 });

// --- Action queue ------------------------------------------------------------

export interface ActionItem {
  id: string;
  source: string;
  severity: "critical" | "high" | "medium" | "low" | "info";
  title: string;
  count: number;
  why: string;
  action: string;
  // The console tab that owns this work; null when it is handled in the queue or in Home Assistant.
  tab: string | null;
  ha_path?: string;
  newest: string | null;
  detection_ids?: string[];
}

export const fetchActionQueue = (hass: HomeAssistant) =>
  ws<{ items: ActionItem[] }>(hass, { type: "ha_soc/actions/list" });

// --- UniFi configuration ledger (CM-6) -------------------------------------

export interface LedgerRow {
  // Stable within its section: a policy or network id, a device MAC.
  id: string;
  name?: string | null;
  [key: string]: unknown;
}

export interface LedgerFieldChange {
  field: string;
  from: unknown;
  to: unknown;
}

export interface LedgerSectionDrift {
  added: LedgerRow[];
  removed: LedgerRow[];
  changed: { id: string; name: string | null; changes: LedgerFieldChange[] }[];
  // A reorder changes which rule wins with no row changing at all.
  ordering_changed: boolean;
  count: number;
}

export interface LedgerDrift {
  total: number;
  sections: Record<string, LedgerSectionDrift>;
  baseline_digest: string | null;
  current_digest: string | null;
}

export interface LedgerSnapshot {
  taken_at: string;
  application_version: string | null;
  site_id: string | null;
  digest: string;
  section_digests: Record<string, string>;
  sections: Record<string, LedgerRow[]>;
}

export interface LedgerBaseline {
  accepted_at: string;
  accepted_by: string;
  digest: string;
  snapshot: LedgerSnapshot;
}

export interface LedgerHistoryEntry {
  at: string;
  digest: string;
  baseline_digest: string | null;
  total: number;
  sections: Record<string, number>;
}

export interface UnifiLedgerState {
  // False when the controller could not be read completely; no drift is
  // claimed either way, because a failed fetch looks like a mass deletion.
  available: boolean;
  error: string | null;
  application_version: string | null;
  baseline: LedgerBaseline | null;
  current: LedgerSnapshot | null;
  drift: LedgerDrift | null;
  history: LedgerHistoryEntry[];
  findings?: NetworkSecurityFinding[];
}

export const fetchUnifiLedger = (hass: HomeAssistant) =>
  ws<UnifiLedgerState>(hass, { type: "ha_soc/unifi_ledger/get" });

// Owner-only. The digest must be the one the panel displayed, so a change
// made between the render and the click is refused rather than blessed.
export const acceptUnifiBaseline = (hass: HomeAssistant, digest: string) =>
  ws<{ baseline: LedgerBaseline }>(hass, { type: "ha_soc/unifi_ledger/accept", digest });

export const fetchNetworkReferences = (hass: HomeAssistant, networkId: string) =>
  ws<{ available: boolean; error: string | null; network_id: string; references: unknown[] }>(
    hass,
    { type: "ha_soc/unifi/network_references", network_id: networkId }
  );


// --- Device SSH collection -------------------------------------------------

export interface SshCommand {
  id: string;
  argv: string;
  description: string;
  // False until the command's output has been seen on real hardware here; an
  // unverified command that fails reports "unknown", never "fail".
  verified: boolean;
}

// Mirrors unifi_ap_log.py. One client's join attempts as the access point
// recorded them. "ever_succeeded" and "failures" are separate facts: a client
// that got on once and failed later is not one that never got on.
export interface ApLogClient {
  mac: string;
  vap: string | null;
  attempts: number;
  failures: number;
  ever_succeeded: boolean;
  last_outcome: string | null;
  last_stage: string | null;
  last_reason: string | null;
  last_reason_code: number | null;
  auth_failures: number;
  wpa_auth_failures: number;
  worst_rssi: number | null;
  last_rssi: number | null;
  last_seen_at: number | null;
}

export interface ApLogAnalysis {
  kind?: "ap_log";
  lines: number;
  events: Record<string, unknown>[];
  clients: ApLogClient[];
  hostapd_station_lines: number;
  // False means this log cannot answer the question. It is NOT "every client
  // is fine": an unadopted access point produces exactly this.
  wireless_activity: boolean;
  controller_unreachable: boolean;
  inform_failures: number;
}

// The gateway's Threat Management posture, from the six /run/ips/config files
// (unifi_ips.py). A file that did not come back is false in `parsed`, and the
// lists derived from it are then empty because they are unknown, not because
// there is nothing in them.
export interface IpsPosture {
  kind: "ips_config";
  parsed: {
    config: boolean;
    daemon: boolean;
    reputation: boolean;
    homenet: boolean;
    interfaces: boolean;
    threshold: boolean;
  };
  mode: "prevent" | "detect" | "off" | "unknown";
  drop_categories: string[];
  alert_categories: string[];
  drop_signature_ids: string[];
  block_time_seconds: number | null;
  logging_threat_event: boolean | null;
  ssl_inspection: boolean | null;
  suricata_version: number | null;
  exempt_sources: string[];
  exempt_destinations: string[];
  exempt_networks: string[];
  suppressed_networks: string[];
  suppressed_signatures: { gen_id: number; sig_id: number; networks: string[] }[];
  home_networks: string[];
  interfaces: { interface: string; bpf_filter: string | null }[];
}

export interface IpsBlockEndpoint {
  kind: string | null;
  address: string | null;
  mac: string | null;
  name: string | null;
}

export interface IpsBlockRow {
  id: string;
  key: string;
  kind: "threat" | "firewall" | "other";
  time: string | null;
  severity: string | null;
  source: IpsBlockEndpoint;
  destination: IpsBlockEndpoint;
  policy: string | null;
  last_24h: boolean;
}

// The controller's *_BLOCKED* alert rows. The Suricata signature behind a
// threat block is not persisted on the gateway, so no row carries one.
export interface IpsBlockLog {
  kind: "ips_block_log";
  rows: IpsBlockRow[];
  unparsed: number;
  by_key: Record<string, number>;
  threat_blocks_24h: number;
  firewall_blocks_24h: number;
  sources_24h: string[];
}

export type SshAnalysis = ApLogAnalysis | IpsPosture | IpsBlockLog;

// The posture the last ips_config read left behind, so the findings can use
// it between runs; null until the gateway has been read once.
export interface StoredIpsPosture {
  host: string;
  collected_at: string;
  posture: IpsPosture;
}

export interface SshCommandResult extends SshCommand {
  state: "pass" | "fail" | "unknown";
  exit_status: number | null;
  stdout: string;
  stderr: string;
  bytes: number;
  // null means the command has no parser, not that a parser found nothing.
  analysis: SshAnalysis | null;
}

export interface SshPinnedHostKey {
  fingerprint: string;
  pinned_at: string;
}

export interface SshStatus {
  enabled: boolean;
  username: string | null;
  // The half to paste into the controller's SSH Keys panel. The private half
  // never leaves the secret store.
  public_key: string | null;
  has_keypair: boolean;
  commands: SshCommand[];
  host_keys: Record<string, SshPinnedHostKey>;
}

export interface SshRunResult {
  host: string;
  username: string;
  host_key_fingerprint: string | null;
  host_key_pinned_now: boolean;
  results: SshCommandResult[];
  ran_at: string;
}

export const fetchSshStatus = (hass: HomeAssistant) =>
  ws<SshStatus>(hass, { type: "ha_soc/ssh/status" });

export const generateSshKey = (hass: HomeAssistant) =>
  ws<{ public_key: string }>(hass, { type: "ha_soc/ssh/generate_key" });

export const clearSshKey = (hass: HomeAssistant) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/ssh/clear_key" });

export const forgetSshHostKey = (hass: HomeAssistant, host: string) =>
  ws<{ forgotten: boolean }>(hass, { type: "ha_soc/ssh/forget_host_key", host });

// command_ids must come from the catalog; the server refuses anything else.
export const runSshCommands = (hass: HomeAssistant, host: string, commandIds: string[]) =>
  ws<SshRunResult>(hass, { type: "ha_soc/ssh/run", host, command_ids: commandIds });

// --- Terminal app -----------------------------------------------------------
// Mirrors terminal.py. Bytes ride as base64 in both directions.

export interface TerminalTarget {
  id: string;
  label: string;
  available: boolean;
}

export interface TerminalStatus {
  supervisor: boolean;
  installed: boolean;
  running: boolean;
  paired: boolean;
  version: string | null;
  hostname: string | null;
  // null when the app's options could not be read; false when recording is off.
  recording: boolean | null;
  targets: TerminalTarget[];
  sessions_open: number;
  max_sessions: number;
  max_session_seconds: number;
  sessions: { session_id: string; user_id: string; target: string; started: string; bytes_in: number; bytes_out: number }[];
}

export interface TerminalOpenResult {
  session_id: string;
  target: string;
  host: string;
  started: string;
  recorded: boolean;
  max_session_seconds: number;
}

export type TerminalEvent =
  | { kind: "opened"; session_id: string; target: string; host: string; started: string; recorded: boolean; max_session_seconds: number }
  | { kind: "output"; data: string }
  | { kind: "title"; title: string }
  | { kind: "closed"; reason: string; duration_seconds: number };

export const fetchTerminalStatus = (hass: HomeAssistant) =>
  ws<TerminalStatus>(hass, { type: "ha_soc/terminal/status" });

/**
 * Opens a session. The subscribe helper discards the command's result, so the
 * server repeats the session facts as the first event ("opened"); this
 * resolves on that event and hands every later one to `onEvent`.
 */
export const openTerminal = (
  hass: HomeAssistant,
  target: string,
  cols: number,
  rows: number,
  onEvent: (ev: TerminalEvent) => void
): Promise<{ result: TerminalOpenResult; unsubscribe: () => Promise<void> }> =>
  new Promise((resolve, reject) => {
    let unsubscribe: (() => Promise<void>) | null = null;
    let settled = false;
    const timer = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      void unsubscribe?.();
      reject(new Error("The Terminal app did not answer in time."));
    }, 15000);
    hass.connection
      .subscribeMessage<TerminalEvent>(
        (ev) => {
          if (ev.kind === "opened") {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            const { kind: _kind, ...result } = ev;
            resolve({ result, unsubscribe: unsubscribe ?? (async () => undefined) });
            return;
          }
          onEvent(ev);
        },
        { type: "ha_soc/terminal/open", target, cols, rows }
      )
      .then((unsub) => {
        unsubscribe = unsub;
      })
      .catch((err) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        reject(err);
      });
  });

export const sendTerminalInput = (hass: HomeAssistant, sessionId: string, dataB64: string) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/terminal/input", session_id: sessionId, data: dataB64 });

export const resizeTerminal = (hass: HomeAssistant, sessionId: string, cols: number, rows: number) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/terminal/resize", session_id: sessionId, cols, rows });

export const closeTerminal = (hass: HomeAssistant, sessionId: string) =>
  ws<{ closed: boolean }>(hass, { type: "ha_soc/terminal/close", session_id: sessionId });

export const controlTerminalApp = (hass: HomeAssistant, action: "start" | "restart") =>
  ws<{ ok: boolean; reason?: string; error?: string }>(hass, { type: "ha_soc/terminal/app_control", action });

export const forgetTerminalPairing = (hass: HomeAssistant) =>
  ws<{ ok: boolean }>(hass, { type: "ha_soc/terminal/forget_pairing" });

export interface TerminalRunResult {
  id: string;
  stdout: string;
  exit_code: number;
  duration_seconds: number;
  truncated: boolean;
}

export const runTerminalCommand = (hass: HomeAssistant, command: string, timeoutSeconds: number) =>
  ws<TerminalRunResult>(hass, { type: "ha_soc/terminal/run", command, timeout_seconds: timeoutSeconds });

export interface TerminalTranscript {
  session_id: string;
  text: string;
  sha256: string;
  bytes: number;
}

export const fetchTerminalTranscript = (hass: HomeAssistant, sessionId: string) =>
  ws<TerminalTranscript>(hass, { type: "ha_soc/terminal/transcript", session_id: sessionId });

export type TerminalExportKind =
  | "copy_screen"
  | "copy_all"
  | "copy_last"
  | "download_screen"
  | "download_all"
  | "download_transcript"
  | "copy_run"
  | "download_run"
  | "copy_logs"
  | "download_logs"
  | "copy_forensics"
  | "download_forensics";

export const sendTerminalExportEvent = (
  hass: HomeAssistant,
  kind: TerminalExportKind,
  lines: number,
  bytes: number,
  sha256: string,
  sessionId?: string
) =>
  ws<{ ok: boolean }>(hass, {
    type: "ha_soc/terminal/export_event",
    kind,
    ...(sessionId ? { session_id: sessionId } : {}),
    lines,
    bytes,
    sha256,
  });


// --- HACS / Marketplace force refresh and update ------------------------------
// Mirrors hacs_updates.py. Reads are panel-tier; refresh_all, update_all and
// enable_update_entities are owner-only server-side regardless of the access
// setting. On core 2026.12+ the backend reads the built-in Marketplace, which
// replaced HACS; status.label says which one is in use.

export interface HacsRepositoryRow {
  id: string;
  full_name: string;
  // The GitHub owner (data.full_name split on "/"), lowercased, always
  // present, unlike authors below which is manifest codeowners and often empty.
  owner: string;
  category: string;
  installed_version: string | null;
  available_version: string | null;
  pending_update: boolean;
  entity_id: string | null;
  entity_state: string | null;
  // The Marketplace migration kept HACS update entities disabled; a disabled
  // entity has no state, so an install through it would silently do nothing.
  entity_disabled: boolean;
  entity_available: boolean;
  // Why Install skips this row (no entity, disabled, not loaded, unavailable).
  blocked_reason: string | null;
  in_progress: boolean;
  authors: string[];
  // ISO 8601 release/update timestamp, or null when HACS hasn't populated one.
  last_updated: string | null;
}

export interface HacsOwnerSummary {
  owner: string;
  count: number;
  pending: number;
}

export interface HacsStatus {
  available: boolean;
  // Why HACS could not be read: not installed, disabled, or not shaped as expected.
  reason: string | null;
  // "Marketplace" when core's built-in Marketplace is loaded, else "HACS".
  label: string;
  repositories: HacsRepositoryRow[];
  pending: number;
  disabled_entities: number;
  last_refresh: string | null;
  last_update: string | null;
  // Persisted owner filter (server-side, owner-only to change).
  owner_filter: string[];
  owners: HacsOwnerSummary[];
  refresh_in_progress: boolean;
  refresh_total: number;
  refresh_done: number;
  refresh_failed: number;
  refresh_started_at: string | null;
  update_in_progress: boolean;
  update_total: number;
  update_done: number;
  // full_name of the repository being installed now.
  update_current: string | null;
}

export interface HacsRefreshResult {
  refreshed: string[];
  failed: { full_name: string; error: string }[];
  pending_after: string[];
  at: string | null;
  selected: number;
  owners: string[];
}

export interface HacsUpdateResult {
  // Only installs whose installed version actually changed; an install that
  // returned without changing it is reported under failed.
  installed: { full_name: string; category: string; from: string | null; to: string | null; entity_id: string }[];
  skipped: { full_name: string; reason: string }[];
  failed: { full_name: string; error: string }[];
  at: string;
  restart_needed: boolean;
}

export const fetchHacsStatus = (hass: HomeAssistant) =>
  ws<HacsStatus>(hass, { type: "ha_soc/hacs/status" });

export const hacsRefreshAll = (
  hass: HomeAssistant,
  options?: { owners?: string[]; repositoryIds?: string[] }
) =>
  ws<HacsRefreshResult>(hass, {
    type: "ha_soc/hacs/refresh_all",
    ...(options?.owners ? { owners: options.owners } : {}),
    ...(options?.repositoryIds ? { repository_ids: options.repositoryIds } : {}),
  });

export const hacsUpdateAll = (
  hass: HomeAssistant,
  options?: { owners?: string[]; repositoryIds?: string[] }
) =>
  ws<HacsUpdateResult>(hass, {
    type: "ha_soc/hacs/update_all",
    ...(options?.owners ? { owners: options.owners } : {}),
    ...(options?.repositoryIds ? { repository_ids: options.repositoryIds } : {}),
  });

export const hacsSetOwners = (hass: HomeAssistant, owners: string[]) =>
  ws<HacsStatus>(hass, { type: "ha_soc/hacs/set_owners", owners });

export interface HacsEnableResult {
  enabled: string[];
  count: number;
  // Core reloads the Marketplace this long after the registry write; the
  // entities have no state until then.
  reload_after_seconds: number;
}

export const hacsEnableUpdateEntities = (hass: HomeAssistant, repositoryIds?: string[]) =>
  ws<HacsEnableResult>(hass, {
    type: "ha_soc/hacs/enable_update_entities",
    ...(repositoryIds ? { repository_ids: repositoryIds } : {}),
  });
