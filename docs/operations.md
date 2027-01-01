# Operations

Configuration keys and their consequences, thresholds and defaults, permissions and why they are needed, runtime knobs, and troubleshooting. Supervisor transport quirks (the journald log gateway) stay in `OPERATIONS-NOTES.md`; the watchdog's two-layer summary stays in `RESOURCE-WATCHDOG.md`; SNMP configuration and validation steps stay in `SNMPV3.md`.

## Access and MFA policy

`access_level` (`CONF_ACCESS_LEVEL`) is `owner_only` (the default) or `owner_and_admins`; it decides who may reach the panel and its `ha_soc/*` commands at all. The default is the strictest option because a security-posture tool is itself a high-value target, so it starts locked to the owner and must be deliberately opened up, never the other way around. A non-owner admin passes `require_soc_access` only when the setting is explicitly `owner_and_admins`; if the runtime is not reachable yet, the gate fails closed. `ha_soc/access/info` and `ha_soc/version/get` stay on plain `require_admin` so a locked-out admin can find out why and the version shows on the denied screen. The owner-only tiers above that are in `security.md`.

`mfa_policy` is `audit_only` (default) or `auto_deactivate`; `mfa_grace_period_days` defaults to 14. `mfa_policy_scope` decides whom it covers. An instance that authenticates entirely through an external SSO or header-auth proxy should keep `audit_only`, because `auto_deactivate` has nothing it can honestly judge there (work item 3.11); users whose credentials all come from a non-homeassistant provider are reported "MFA not assessable" and exempted (D-18). The rules are in `security.md`, "MFA policy".

## Multi-factor sign-in

To set it up:

1. Each user enrolls an authenticator app, in Identity > Users & Access for those who can open HA SOC, or in their Home Assistant profile under Security for everyone else.
2. For YubiKeys, get a client ID and API key from Yubico (`upgrade.yubico.com/getapikey`, which asks for a touch of a key), enter both in Settings > Multi-Factor Sign-in, and run Test connection. Home Assistant needs outbound HTTPS to `api.yubico.com`.
3. Add each key in Users & Access. The owner can add keys for accounts that cannot open HA SOC, with the key plugged into the owner's computer.
4. Choose the sign-in method last. Keep a signed-in session open while you try it from another browser.

Start hardening at `partial` to see what would be blocked, then move to `enforced`.

| Problem | What to do |
| --- | --- |
| A user lost a phone or key | Owner: Users & Access > MFA > Reset MFA. The password alone signs them in until they enroll again. |
| A user is locked out of code entry | Wait, or Reset MFA, or restart Home Assistant. The Users table shows the minutes left. |
| The owner cannot sign in with a key | Restart Home Assistant. The 6-digit code alone is accepted until HA SOC has loaded. |
| The owner lost the authenticator app | Nobody else can reset the owner from the panel. With Home Assistant stopped and a backup taken, remove the owner's user ID from `data.users` in `.storage/auth_module.totp`, where core keeps the authenticator app secrets. The password alone then signs the owner in. |
| YubiCloud credentials must be replaced | Set the method to 6-digit code, save the new client ID and API key, test, then set the method back. |
| Codes are always wrong | Check the clock on the phone and on the Home Assistant host. |

## Settings keys

Every setting is edited from the panel's Settings tab; Home Assistant's Configure dialog is informational only. Every control applies immediately, with no separate Save step, because a staged change did not survive the remount on tab switch. Secret fields are write-only from the UI: they come back masked ("[redacted]" when set, "" when unset) with a companion `<key>_set` boolean; sending the placeholder leaves a secret unchanged, an empty string clears it, and an untouched field never fires a change.

| Key | Default | Consequence |
| --- | --- | --- |
| `audit_retention_days` | 90 | Audit day files older than this are deleted (see Audit retention). |
| `audit_max_bytes` | 200 MB | Oldest day files are removed while the total exceeds this. |
| `evidence_retention_days` (`detection_retention_days` on the wire) | 365, range 30 to 3650 | How long resolved detections and resolved or dismissed findings are kept before `async_prune_evidence` prunes them. Open and acknowledged items never expire. Distinct from audit retention. Age is measured from `status_at`, falling back to the record's last activity timestamp for records closed by an older build; a record with no parseable timestamp is kept, because deleting evidence whose age cannot be established would be guessing. The floor of 30 stops an accidental "1" from erasing an incident's evidence trail (work item 3.3, D-6 option (a)). |
| `mfa_policy`, `mfa_grace_period_days` | `audit_only`, 14 | Whether accounts missing MFA are only reported or also deactivated, and after how many days. |
| `mfa_policy_scope` | `admins` | `all_users` adds non-administrators to Repairs, the grace period and deactivation. |
| `mfa_exempt_local_only` | false | Exempts local-only accounts that are not administrators. |
| `mfa_exempt_deactivated` | true | Off reports deactivated accounts without MFA before anyone reactivates them. |
| `mfa_method` | `totp_only` | What a sign-in needs: `totp_only`, `touch_only`, `either` or `both`. The last three need tested YubiCloud credentials. |
| `mfa_hardening` | `off` | `partial` reports code reuse and repeated wrong codes; `enforced` also blocks them. |
| `yubico_client_id`, `yubico_api_key` | unset (the key is a secret) | YubiCloud credentials for touch codes. |
| `nvd_lookups_enabled` | on | Whether device manufacturer and model strings are sent to NIST's NVD. When off, no request is made and only the network-free firmware check runs, with a debug log line. Read at scan time with an on-by-default fallback so it works whether or not the key has been persisted yet (D-12 option (a), work plan item 4.9). |
| `geo_lookup_enabled` | off | Whether the owner may download DB-IP's IP-to-Country Lite file and whether addresses are located for the Login and threat origins section. While off, nothing is downloaded and every lookup returns no country; UniFi's own threat countries still show. The download itself is the Download button in Settings, never automatic. |
| `nvd_api_key` | unset (secret) | Raises the NVD rate limit from about 5 to about 50 requests per 30 s. |
| `github_token` | unset (secret) | Enables GitHub provenance lookups; without it `ha_soc/integration_security/refresh` returns a clear no-op reason and every GitHub signal stays "not collected". Raises GitHub's limit from 60 to 5,000 per hour. |
| `detection_thresholds` | empty | Sparse per-rule overrides `{rule: {param: value}}`, merged per field; effective values are always read through `detections.thresholds()`, so a missing key means secure default, never off. `risk_learning_period_days` (formerly 14) is no longer part of the schema; it was replaced by the two per-rule `learning_days` parameters and a stored value is migrated into both once (work item 3.0, D-9). |
| `dashboard_edit_enabled` | false | Whether the Dashboard Files tab may read and overwrite YAML under `<config>/dashboards`. Off means the four `ha_soc/dashboards/*` commands refuse (`list` answers `enabled: false` with no file names so the panel can explain itself). On means the usual access level applies: owner only, or owner and administrators. Nothing outside that one folder is reachable, and files can only be modified, never created, renamed, or deleted. |
| `scanner_enabled` | true | Governs every scan path: the weekly sweep and the on-install scan. |
| `scanner_network_checks_enabled` | false | Reserved for future network checks; nothing is implemented behind it. |
| `security_sources_enabled` | all enabled | Domain (integration or entity platform) to included in Security Integrations Health; a domain missing from the map is treated as enabled (opt-out, not opt-in), so a future addition to the known set does not silently start dark. |
| `syslog_transport` | disabled | RFC 5424 off-box export; UDP and TCP are explicit compatibility modes and TLS is the recommended destination once certificate work is done. |
| `syslog_format` | `rfc5424_json` | Payload format, independent of transport; CEF and bare JSON are receiver-compatibility choices (see `CEF-SCHEMA.md`). |
| `syslog_port`, `syslog_tls_verify`, `syslog_facility` | 514, True, 16 (local0) | Facility is restricted to 16 through 23 (local0 through local7); the narrow range avoids accidental use of kernel or auth facilities at a shared receiver. |
| `syslog_receiver_enabled`, `syslog_receiver_port` | False, 5514 | Opposite direction of the exporter above: an optional UDP listener in the Probe (`ha_soc_probe_syslog_receiver`) that ingests forwarded logs, compatible with the "logspout" HA add-on. Distinct default port from the exporter's 514 and SNMP's 161 to avoid an owner accidentally pointing logspout at the wrong service. UDP only this phase (see `docs/security.md`); no credentials. Entries are bounded ring-buffer storage in their own file (`SYSLOG_RECEIVER_MAX_ENTRIES`, oldest dropped first), fetched via the owner-gated `ha_soc/syslog_receiver/entries` command and shown in Logs → "Forwarded container logs (logspout)". |
| `unifi_network_host`, `unifi_network_verify_ssl`, `unifi_protect_host`, `unifi_protect_verify_ssl` | unset, True | Direct-to-console connections for the Network tab; the API keys are secrets. An empty host means not configured. `DEFAULT_UNIFI_VERIFY_SSL` is True: a new install checks the console's certificate. A console that uses its self-signed certificate needs the toggle turned off per connection, and an install that predates the change keeps its old unverified setting (see TLS verification below). The host may be a bare host, host:port, or https://host, and userinfo is rejected. The API key is created in the UniFi UI under Settings, Control Plane, Integrations. |
| `pihole_host`, `pihole_verify_ssl`, `pihole_iot_cidr` | unset, True, unset | Pi-hole v6 direct connection for the Network Security tab (http or https, no userinfo, a real hostname; a bare host defaults to https); the app password (Settings, then API, then App password in Pi-hole's UI) is a secret. Both host and password are required before the overview reports configured. `iot_cidr` is the subnet whose DNS the UniFi gateway forwards to Pi-hole; it is used only to check whether Pi-hole has a dedicated client group scoped to it, never to configure DNS. A snapshot exceeding 30 s reports partial data with an explanatory error. A plain `http://` host is not affected by the verify flag. |
| `technitium_host`, `technitium_verify_ssl` | unset, True | Technitium DNS Server direct connection; the API token is a secret. The verify flag follows the same rules as the UniFi and Pi-hole ones. |
| `snmp_enabled`, `snmp_listen_address`, `snmp_port`, `snmp_username` | False, unset, 161, unset | The optional Net-SNMP agent in the Probe. Enabling requires listen address, username, and both passphrases (secrets), which must differ; the listener must be an explicit IP address, never a hostname, wildcard, or multicast address. There is deliberately no v1/v2c mode. |

`STORAGE_SAVE_DELAY` is 15 seconds, debounced; the secret store saves immediately. The forwarded-log ring is not part of that file: it is stored in `.storage/ha_soc.syslog_ring`, saved at most every `SYSLOG_RING_SAVE_DELAY` (300 seconds) and once when the entry stops, so a crash can lose up to five minutes of forwarded log lines. The store is also written when the entry unloads or reloads, so a change made inside the 15 seconds is kept. If that write fails it is logged as "HA SOC could not flush its store while stopping" and the change is lost with the restart. In the Configure dialog a failed write shows the error "The settings could not be written to disk" and changes nothing; check the free space and permissions of the `.storage` folder.

Supervisor calls and flash writes at idle (the figures are from `tests/test_perf_io.py` with 30 add-ons):

| What | Interval | Before |
| --- | --- | --- |
| Container stats from the Supervisor, shared by the watchdog and the Observe push | Every 3 minutes, or the watchdog interval when the watchdog is on and shorter (30 to 3600 seconds) | Every minute, 32 calls a minute |
| `ha_soc/watchdog_history.json` | At most every 10 minutes, and on stop | After every sample, about 11.5 MB an hour |
| Audit retention (lists the audit directory) | At most hourly, on a flush that has records | Every 30 second flush |
| Custom integrations scan for Integration Security and Unused Installs | Re-read only when a directory modification time changes | Every call |
| Integration Security Scanner | Only custom integrations; a file is re-parsed only when its modification time or size changes | Every integration, built-in ones included, fully parsed on every sweep |
| Audit query (Audit tab, detection rules) | Reads the newest records first and stops at the limit; no flush, no retention pass | Read the whole 7 day window and sorted it, 312 MB of memory over 140,000 records |
| Syslog receiver ring (`.storage/ha_soc.syslog_ring`) | At most every 5 minutes, and on stop | Inside the main Store, about 660 KB per save of it |
| Outage times (`.storage/ha_soc.outages`) | At most every 5 minutes and on stop, and only when the set of outages changed | Not kept |

TLS verification. `unifi_network_verify_ssl`, `unifi_protect_verify_ssl`, `pihole_verify_ssl` and `technitium_verify_ssl` default to True. When the store loads, a connection that has a host and no saved flag keeps the unverified behaviour it had (the flag is set to False in memory and is written by the next save), and a saved flag is never changed. While any connection with a host has verification off, one Repairs issue, "Certificate checking is off for a device connection", names those connections. Turn on "Verify TLS certificate" for each in Settings to clear it, or ignore the issue to accept the risk for a device with a self-signed certificate. A connection that fails with a certificate error after the upgrade has a new install's default: turn the toggle off for it, or give the device a certificate the system trusts.

- `network_events_enabled` (default off): fire `ha_soc_network_device_new`, `ha_soc_network_device_down` and `ha_soc_network_device_back` on the Home Assistant event bus. The payload is `device_id` and `label` (null when the owner set none), plus `minutes_away` on "back". "New" fires for a device recorded after the learning window, from the Probe or the UniFi controller; "down" and "back" fire for watched devices only. `network_events_include_addresses` (default off, no effect alone) adds `mac` and `ip`. Both are set in the Network Devices tab.
- Sensors: `sensor.ha_soc_network_devices`, `..._unacknowledged_network_devices`, `..._watched_network_devices`, `..._watched_network_devices_offline`. Counts, no attributes. Ignored devices are in none of them. "Offline" counts watched devices only, because an unwatched device is never judged down.
- Blueprints: `blueprints/automation/ha_soc/network_device_new.yaml` and `network_device_offline.yaml`, imported by URL. Each notifies one device running the Home Assistant app and needs the events turned on. HA SOC does not call a notify service itself.
- Inventory export: `ha_soc/inventory/export` with `format` `csv` or `json`, owner-only, from the Export buttons in the Network Devices tab. One row per device with the columns in `inventory.py` `EXPORT_COLUMNS`. Each export writes a `privileged_read` audit record with the format and the device count, not the content. In CSV, a cell that begins with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading apostrophe, because names and vendors are text a device supplied and the file is opened in a spreadsheet.
- Diagnostics: the download has a `network_inventory` block of counts (`inventory.py` `diagnostics_summary`) and no device row. `netscan_extra_networks` appears as a presence flag.
- `netscan_extra_networks`: further private IPv4 networks the Probe sweeps, at most 8, each /22 to /30. Not set through `ha_soc/settings/set`: the owner-only commands `ha_soc/netscan/network_try`, `network_add` and `network_remove` change it, and `network_add` is refused until a trial of that exact network has completed without the Probe refusing it. A trial lives in memory and is lost on restart. Removing a network keeps the devices already recorded there; they stop being seen and are pruned by the usual retention unless acknowledged or labeled.

## Detection thresholds

"Secure default" means the most sensitive value that does not alert on ordinary same-network activity: it misses the fewest attacks at the cost of more alerts, and the Settings tab says so. Changing a threshold is owner-only, audited as `soc_config_change` with a per-field diff, and reversible in one action via "Reset to secure defaults" (`ha_soc/detections/thresholds_reset`). Ranges are inclusive (work item 3.0, D-9).

| Rule | Parameter | Secure default | Range |
| --- | --- | --- | --- |
| `brute_force_ip` | `failures` | 5 | 3 to 100 |
| `brute_force_ip` | `window_minutes` | 15 | 5 to 120 |
| `success_after_failures` | `failures` | 3 | 2 to 50 |
| `success_after_failures` | `window_minutes` | 30 | 5 to 240 |
| `success_after_failures` | `require_new_token` | on | boolean |
| `success_after_failures` | `derate_shared_ip` | on | boolean |
| `new_ip_login` | `ipv4_prefix` | 24 | 16 to 32 |
| `new_ip_login` | `ipv6_prefix` | 64 | 32 to 128 |
| `new_ip_login` | `baseline_days_required` | 3 | 1 to 30 |
| `new_ip_login` | `prefix_expiry_days` | 90 | 30 to 730 |
| `new_ip_login` | `learning_days` | 7 | 1 to 90 |
| `off_hours_anomaly` | `quiet_start_hour`, `quiet_end_hour` | 23, 6 | 0 to 23 each |
| `off_hours_anomaly` | `burst_threshold` | 5 | 2 to 100 |
| `off_hours_anomaly` | `ratio_threshold` | 0.01 | 0.001 to 0.2 |
| `off_hours_anomaly` | `learning_days` | 7 | 1 to 90 |
| `dormant_revival` | `dormant_days` | 30 | 7 to 365 |
| `dormant_revival` | `min_account_age_days` | 60 | 7 to 365 |
| `mass_entity_burst` | `calls` | 20 | 5 to 500 |
| `mass_entity_burst` | `distinct_entities` | 10 | 2 to 200 |
| `mass_entity_burst` | `window_minutes` | 5 | 1 to 60 |
| `token_minting_anomaly` | `tokens` | 2 | 2 to 20 |
| `token_minting_anomaly` | `window_hours` | 24 | 1 to 168 |
| `disabled_user_activity` | `risk_cap_points` | 40 | 10 to 100 |
| `privilege_escalation` | `risk_cap_points` | 24 | 8 to 100 |
| `network_device_new` | `learning_hours` | 24 | 1 to 168 |
| `network_device_new` | `burst_devices` | 10 | 3 to 100 |
| `network_device_down` | `down_cycles` | 3 | 2 to 24 |
| `network_duplicate_address` | `flips` | 3 | 2 to 10 |
| `network_drop_together` | `min_devices` | 5 | 2 to 100 |
| `network_drop_together` | `percent` | 10 | 1 to 100 |
| `network_steady_restarts` | `drops_per_day` | 5 | 3 to 50 |
| `network_slower_gateway` | `factor` | 3 | 2 to 10 |
| `network_slower_gateway` | `min_ms` | 3 | 1 to 1000 |

Per-rule `learning_days` replaced the old hard-coded 14-day maturity constant (work items 3.0 and 3.5). Lookbacks and query limits are not tunable.

## Audit retention and file modes

`_SEGMENT_MAX_BYTES` (32 MB): a day's file rolls to a new segment past this size, so one very high-volume day cannot grow a file past the size cap before the next UTC rotation, while keeping individual files quick to read and verify. `_FLUSH_INTERVAL` and `_POLL_INTERVAL` are both 30 s; `_DEFAULT_QUERY_LOOKBACK` is 7 days (`async_query` defaults to the last 7 days; `since` and `until` are aware UTC datetimes).

If the audit directory cannot be written (disk full, read-only mount), records stay in memory and the flush is retried on the next timer tick with the same sequence numbers; the log shows `flush to disk failed, N record(s) stay buffered`. No record is dropped while the buffer holds fewer than 20000 records, and the chain has no gap; the traceback is logged at most every 10 minutes. Memory use grows until the disk recovers. Past 20000 buffered records new records are counted and dropped, and one `audit_records_dropped` record states how many once writing works again. That count lives in memory only, so if Home Assistant stops before a flush succeeds, only the error log line remains. Treat the log line as an incident. Audit day files, the chain head, their directory entries and the crash forensics heartbeat and clean-stop files are fsynced, so a power loss cannot leave them empty or half written.

Right after a restart the Supervisor data that Home Assistant caches may not be loaded yet. Container sampling then reports `available: false` with the reason `supervisor_not_ready`, and the Supervisor based health checks skip that sweep and leave their open findings and Repairs issues as they are; both recover on the next pass without any action. The syslog exporter builds its TLS context once per verification mode, so a log line about a slow CA bundle load on the event loop at reconnect should no longer appear. After a clean Home Assistant stop the heartbeat file stops updating, so the next start does not collect a crash bundle.

`login_fail` has a configuration dependency: it works only while the `homeassistant.components.http.ban` logger's effective level stays at WARNING or lower. Raising it through the `logger:` integration stops the record being emitted and silently blinds failed-login auditing; health.py's `audit_ban_logger_silenced` check watches for exactly that, reading `BAN_LOGGER_NAME` from audit.py so the string cannot drift.

Retention (`_sync_apply_retention`): day files older than `audit_retention_days` are deleted, then the oldest files are removed while the total exceeds `audit_max_bytes`. Every unlink removes the front of the chain, so each removed file's tail `(seq, hash)` is captured first and the highest becomes the retention anchor. Only files actually removed count. The last remaining file is never deleted, even if it alone exceeds the cap, because losing the entire log is worse than briefly going over budget. If files were removed but none yielded a parseable tail, any existing anchor is left in place and verification will honestly fail at the new front rather than being papered over. Deletions proceed oldest-first; if a new anchor is somehow behind the old one, the further-along anchor is kept. Once the anchor passes the reset point, the reset marker is cleared and logged at INFO, because the wiped range has aged out; the reset stays discoverable in the store mirror's history and the Repairs issue until dismissed.

The directory is 0o700 and every file (day files, `chain_head.json`, its `.tmp`) is 0o600; files a pre-1.1 build left wider are tightened once at startup with an INFO log (work item 1.1). Sizing note: the live install writes roughly 10 MB of audit records per day, which reaches the 200 MB cap in about three weeks; the Audit tab's per-category breakdown shows which category produces the bulk.

## Store constants and defaults

- `STORAGE_KEY` names the main Store; `AUDIT_STORAGE_SUBDIR` is the audit subdirectory under `.storage/`, never written on the event loop.
- `DEFAULT_HYGIENE_SCAN_YAML_DASHBOARDS` False: the unused-resource check reads YAML-mode dashboard files only when the owner turns this on in Settings; only card `type` values are read and nothing is written.
- `DEFAULT_SCANNER_ENABLED` True, `DEFAULT_SCANNER_NETWORK_CHECKS_ENABLED` False, `DEFAULT_RISK_LEARNING_PERIOD_DAYS` 14 (legacy), `DEFAULT_SNMP_ENABLED` False, `DEFAULT_SNMP_PORT` 161, `DEFAULT_PIHOLE_VERIFY_SSL` False.
- `SECURITY_INTEGRATION_DOMAINS` (kidde_homesafe: Kidde HomeSafe smoke and CO detectors; elkm1: Elk-M1 alarm panel; emporia_vue: Emporia Vue energy monitor; unifiprotect: UniFi Protect cameras and NVR; keymaster: lock code management) and `SECURITY_ENTITY_DOMAINS` (lock, siren, valve) are the known set for the Security Integrations Health card; each is independently toggleable, the list is a default rather than a hard limit, and a domain not in it simply is not offered as a toggle yet.
- `INTEGRATION_SECURITY_CACHE_TTL_HOURS` (24): a repo's GitHub signals are not re-fetched within this window. `GITHUB_API_BASE` is a hardcoded literal.
- `INTEGRATION_TIER_CORE` ships inside Home Assistant and is hassfest-validated; `INTEGRATION_TIER_HACS` is tracked by HACS from a GitHub repo; `INTEGRATION_TIER_CUSTOM` is a hand-copied or unmanaged `custom_components` entry.
- `DEFAULT_FIREWALL_TEST_WINDOW_SECONDS` (45): the window a proposed ruleset stays live before the add-on reverts it if nobody confirms. The user asked for 30 to 60 seconds; 45 is the midpoint, and it is not user-configurable yet.
- `FIREWALL_REPORT_REASON_MAX` (200) bounds the add-on's free-text resolution reason; the add-on truncates to the same length so an honest long reason is cut short rather than rejected.
- `DEFAULT_WATCHDOG_ENABLED` False (opt-in; the watchdog never auto-acts out of the box); `DEFAULT_WATCHDOG_CPU_PERCENT` and `DEFAULT_WATCHDOG_MEMORY_PERCENT` 85; `DEFAULT_WATCHDOG_SUSTAINED_SAMPLES` 3; `DEFAULT_WATCHDOG_INTERVAL_SECONDS` 60; `DEFAULT_WATCHDOG_ACTION` restart (once enabled, a sustained breach restarts the add-on, with a per-container override to alert or stop); `WATCHDOG_MAX_ACTIONS_PER_HOUR` 3, after which a container is downgraded to alert-only because an add-on that re-breaches after every restart is a restart loop.
- `STALE_TOKEN_UNUSED_DAYS` (180, repairs.py) matches Spook's own long-lived-token staleness threshold, a field-tested value rather than this project's invention. `AUDIT_CHAIN_RESET_ISSUE_ID` is one fixed issue id: a second reset before the first was dismissed refreshes the same issue with newer numbers, and the incident-by-incident history lives in the chain itself. The issue renders `disk_seq` as "none" when the head file was gone entirely.

## Watchdog and container resources

`ws_watchdog_set`: a slug about to be stored must name an add-on the Supervisor reports as installed; off Supervisor the request is refused `not_supervisor`, and an unknown slug `addon_not_installed`. Clears are exempt from the installed check so an override or cap left behind by an uninstalled add-on stays removable, and a clear never sends the slug anywhere (the Probe resets removed caps from its own applied list); the slug's shape is still schema-enforced (`ADDON_SLUG_PATTERN`) for clears (work item 2.2). Clearing a hard limit also drops its `hard_limit_state` entry, since stale applied-state would read as "still capped". After any change the sampling timer is re-armed so enabled and interval changes apply immediately. `ws_watchdog_status` returns config plus per-container runtime state (breach counters, last outcome, usage history) plus hard-cap applied state.

`_HISTORY_SAMPLES` (60) is the ring-buffer depth per container, one hour at the default interval, enough to show a leak's growth curve. Per-container overrides set thresholds and an action of alert, restart, or stop; Core and the Supervisor are always alert-only. Hard caps require the Probe's Protection Mode disabled, are re-applied by the Probe on a timer, and report per container as `hard_limit_state`. containers.py flags `high_cpu` and `high_memory` at 85.0 percent and bounds fan-out with `_MAX_ADDONS` (80) and `_CONCURRENCY` (6). Container logs require a Supervisor install.

## Health thresholds and checks

| Constant | Value | Consequence |
| --- | --- | --- |
| `DETAIL_ITEMS_CAP` | 100 | Item lists in a finding's detail are capped so one pathological install cannot bloat the store and WS payload; `total_count` carries the true count (work plan item 4.4). |
| `MIN_TRUSTED_PROXY_V4_PREFIX` / `V6` | 24 / 64 | Any `trusted_proxies` network broader than these is flagged (work plan item 4.2). |
| `COLLECTION_UNAVAILABLE_RATIO_THRESHOLD` | 0.2 | A loaded, non-retrying integration with more than this fraction of entities unavailable or without a value is flagged "collection". Buttons, scenes, events and similar entities that were never used do not count. |
| `ERROR_COUNT_ISSUE_THRESHOLD` | 5 | A loaded integration logging more than this many WARNING+ records in 24 h is flagged "errors". |
| `PROBE_NOT_REPORTING_GRACE` | 30 minutes | How long the Probe can be installed and running without reporting before a Repairs issue; generous because the add-on retries every 30 s to 5 min on a rejected report. |
| `STARTUP_GRACE` | constant | Sweeps do not evaluate until Home Assistant finished starting plus this. The Entity reliability card and page say that the list is not complete until then. |
| `OUTAGE_GRACE` / `BATTERY_OUTAGE_GRACE` | 5 / 60 minutes | How long an entity is unavailable before it counts as an outage. Until then it is listed under Settling. The longer one applies when the device has a battery entity. |
| `NETWORK_MIN_DEVICES` | 3 | An integration with at least this many devices out, and at least half of its devices, gets one "Bridge or network" line instead of one line per device. |
| `INTEGRATION_RETRY_GRACE` | 1 hour | An integration whose setup has been retrying for this long costs the same posture points as a failed one. |

Repairs mirroring maps severity strings explicitly and anything unknown down to WARNING, because bad data must not page anyone as CRITICAL (work plan item 4.4, D-11). INFO findings are never mirrored; inventory checks (`cloud_egress_inventory`, `ssh_addon_inventory`) are upsert-only.

Per-check notes (severity, obvious false positive, could-not-evaluate behavior):

- `http_insecure`: the `no_ssl` LOW finding is quieted to INFO when the http configuration shows a deliberately configured reverse proxy (truthy `use_x_forwarded_for` with a narrow `trusted_proxies` list). False positive of the quieting: a proxy itself reachable over plain HTTP. When the YAML cannot be loaded the LOW finding stands (work plan item 4.2). It is also INFO when `external_url` is an https URL on one of the hosts the cloud integration reports as this instance's remote UI URLs (the `ui.nabu.casa` instance domain or a custom domain on its certificate), because Home Assistant Cloud remote terminates TLS on the instance; a `nabu.casa` hostname with cloud signed out, remote access off, or a different instance's domain stays LOW. Both findings of this check show their own title and summary in Repairs.
- `http_hardening` (cors, ip_ban, login_attempts_threshold, proxy trust): a failed YAML load skips the pass and leaves findings untouched. False positive: an isolated management network where every host on the range is the proxy tier. An unparseable `trusted_proxies` entry is reported as a problem, because an unparseable trust list is not a narrow one.
- `trusted_networks_permissive`: one finding per provider; HIGH when `trusted_users` maps a network to an admin or the owner. False positive: an isolated management VLAN mapped to the owner on purpose. An unreadable `auth_providers` shape skips the pass; a user id that no longer resolves is reported by id.
- `addon_unprotected`: Supervisor-only; HIGH, CRITICAL when the add-on also has `host_network`. False positive: an add-on that manages other add-ons or backups and legitimately needs Protection Mode off; confirm and dismiss it once, the status survives re-scans. Fail closed (work plan item 4.3): a cached info dict missing `protected` or `host_network` yields an INFO could_not_evaluate finding naming the key; `host_network` is consulted only once protection is off. An add-on whose info the Supervisor failed to serve is skipped rather than treated as clean. The Probe itself gets `acknowledged_by_design` only while hard caps are configured (D-20).
- `ssh_addon_inventory`: informational, best-effort. `ssh_addon_exposed`: Supervisor-only, mirrored; a missing `host_network` or `network` key must not read as "not exposed". `probe_addon_not_reporting`: a missing state key is reported, never read as "not running".
- `network_cleartext_service`: one finding per network device and port. Telnet is HIGH, FTP and VNC are MEDIUM. A service is recognized by the Probe's banner guess or, when the service sent no banner, by its registered port (23, 21, 5900); the summary says which. Plain HTTP on 80 or 8080 beside HTTPS on 443 or 8443 is a single INFO row listing the device ids, never mirrored to Repairs. Ignored devices and closed ports are skipped. At most 100 findings per pass. False positive: a different service on a registered port that sent no banner, and an HTTP port that only redirects. Could not evaluate: a port outside the netscan port list is never seen, and 21 and 5900 are not in the default list.
- `network_cert_expiry`: one finding per network device and port. Expired is MEDIUM, 14 days or less is LOW, 30 days or less is INFO. Read from the certificate the Probe last delivered for that port; a certificate that could not be parsed, and a port where TLS is not attempted (anything outside 443, 8443, 993, 995, 465, 636, 8883, 9443), produce nothing. A self-signed certificate is not a finding. False positive: a device that no client checks the certificate of, where the expiry has no effect.
- `network_drop_together` (LOW): at least `min_devices` devices, and at least `percent` of those answering in the cycle before, stopped answering in one netscan cycle. Clears three judged cycles later. Devices with a randomized MAC are not counted. False positive: a group of devices on a timer or a switched outlet. Could not evaluate: needs a Probe that reports presence; a cycle in which nothing answered is skipped, so the Probe's own host going offline is not reported here.
- `network_steady_restarts` (LOW): one device stopped answering `drops_per_day` times in 24 hours, each drop between 2 minutes and 6 hours after the previous one. A drop is the first cycle without an answer after one with an answer, so a single lost scan counts, and an outage shorter than the 300 second cycle is missed. Whether the interval is regular is not tested. False positive: a device that sleeps to save power.
- `network_slower_gateway` (LOW): the median TCP connect time of the gateway over the last 15 minutes is at least `factor` times, and at least `min_ms` milliseconds above, its median over the 6 hours before. Needs 12 samples in the 6 hours and 2 in the 15 minutes. The gateway is the default next hop of the Probe's host. The time is measured in the Probe under a concurrency limit, so a loaded Home Assistant host raises it. Could not evaluate: a gateway that neither accepts nor refuses any port in the scan list gives no time at all.
- `network_nat` (INFO, never mirrored to Repairs): the UniFi gateway's WAN address is private (another router does NAT in front of it) or in 100.64.0.0/10 (the provider does). Only the kind is stored, never the address. Could not evaluate: without a UniFi controller that reports a WAN address there is no finding, which means not known. No outside service is asked for the public address.
- `audit_ban_logger_silenced` (LOW, work item 1.7): see Audit retention. False positive: an operator who deliberately silenced the logger; the finding puts that decision on the record.
- `storage_file_modes` (LOW, SEC-7): `secrets.yaml` readable beyond 0o600 or `.storage` beyond 0o700; the summary carries the exact chmod. A stat that fails for a reason other than absence skips the check; an absent `secrets.yaml` is nothing to check. False positive: a filesystem that cannot represent POSIX bits (a network share, FAT).
- `config_mapping_addon` (MEDIUM, HIGH when also exposed via `host_network` or published ports, SEC-7): recognizes well-known config-mapping add-ons (SSH, Samba, File editor, Studio Code Server, and common forks) by name or slug substring because the cached info exposes no volume map; absence of a finding is not proof nothing maps the directory. False positive: a dashboard named "SSH Monitor". Off Supervisor there is nothing to check; an unpopulated cache skips the pass; a missing key is reported (work plan item 4.3).
- `backup_unprotected` (MEDIUM, SEC-7): an absent `.storage/backup` means backups were never configured and resolves any prior finding; an unreadable file skips the pass. False positive: deliberately unencrypted backups on physically secure media.
- `backup_no_schedule` (LOW): core's automatic backup has recurrence `never`, has custom days with no day selected (core schedules nothing for that), or was never set up. False positive: a system backed up another way, such as a virtual machine snapshot; dismiss the finding.
- `backup_stale` (MEDIUM): the last completed automatic backup is older than the longest gap in the schedule plus 2 days, so 3 days for a daily schedule and 9 for a weekly one. Core records a completed backup only when every selected location accepted it, so one failing location makes this finding appear while copies still reach the others. A first backup that was attempted more than 6 hours ago and never completed also counts. While core's own `automatic_backup_failed` issue is open, the finding stays in the panel and opens no second Repairs issue.
- `backup_local_only` (LOW): every selected location is `hassio.local` or `backup.local`. A network storage location counts as off this system even when it is another disk in the same machine, because the settings do not say where it is.
- `backup_app_uncovered` (LOW, Supervisor only): running apps that the automatic backup leaves out, listed in one finding. It compares the running apps with the selection in the backup settings and does not look into stored backups, so an app saved only in a manual backup is listed. Dismissing the finding also hides apps that become uncovered later.
- The four backup checks above change nothing when they cannot judge the settings: an unreadable store, a recurrence this version does not know, or a last backup dated more than a day in the future. Control CP-9 is then not assessed.
- `samba_unauthenticated` (HIGH, SEC-7): a key named exactly `password` (case-insensitive) with a falsy value, or any boolean key containing `guest` that is true; different key names are could_not_evaluate, and no readable options is an INFO finding naming the key. False positive: a fork that authenticates through host users.
- Reference checks: `unknown_service_references`, `unknown_area_floor_label_references`, `alert_unknown_references` (HIGH), `notify_group_unknown_members`, `person_unknown_trackers`, `lovelace_missing_resources` (informational), `unknown_customize_entities` (informational), `notify_coverage_gaps` (LOW for an untracked source, MEDIUM for one toggled off), `broken_entity_references` (LOW, one aggregated finding for automations, scripts, scenes and helpers), `integration_entity_references` (MEDIUM, one aggregated finding for values in other integrations' config entries) and `storage_entity_references` (per storage source: HIGH when an enabled Alarmo sensor or automation target is dead, with every area that has no resolving enabled sensor named, MEDIUM otherwise, INFO could_not_evaluate when Alarmo is configured but its storage cannot be read). All three come from one scan and count a disabled entity as broken. False positive for the integration check: a config-entry value that looks like an entity_id of a known domain but means something else; dismiss the finding and the status survives later passes.
- Unused-install checks (all informational): `integrations_without_entry` (custom integrations on disk that no entry, YAML block, or loaded dependency brings in), `entries_without_entities_or_devices` (loaded entries owning nothing in either registry; system, hardware, service, and virtual types excluded), `hacs_not_loaded` (HACS downloads with no set-up domain or no resource entry), `unused_dashboard_resources` (resources whose registered custom elements no dashboard references; resources whose bundle cannot be read statically are counted in the summary, never as unused). The last check evaluates only when every dashboard could be read, so with a YAML-mode dashboard present it stays silent until the `hygiene_scan_yaml_dashboards` setting is on.

Security Integrations Health: each entity and integration domain can be toggled off under `security_sources_enabled`; a missing key means enabled.

UniFi suggestion write-back: `unifi_network_write_enabled` (default off) plus the `unifi_network_write_api_key` secret. Enabling it without the controller host and the write key is refused. With it on, the Suggested changes tab under Firewall Policies offers Apply on suggestions that name one policy or ACL rule; Apply disables that object on the controller and records `applied` with the read-back result. Failure reasons: `write_disabled`, `finding_not_current` (the suggestion no longer fires on a fresh snapshot), `no_automatic_remediation`, or the controller's own error text. Plan and Ignore work without write-back and only change HA SOC's store.

## Scanner and provenance knobs

The scanner skips integrations that ship with Home Assistant Core and keeps what it learned about each custom file (modification time, size and rule hits) in memory, so after the first sweep after a start a sweep parses only files that changed. It reads one file per executor job and yields between files. The misconfiguration sweep that runs at startup is a background task: until it finishes, which takes seconds, the misconfiguration findings are those of the previous run and the Observe push reports the backup check as not yet evaluated, instead of setup waiting for them. Skipped scanner files (over 500 KB or beyond the 400-file cap) are logged at warning with counts and the domain's coverage is marked partial; parse failures are logged at debug with the exception class. A domain with no coverage record renders "not scanned". GitHub provenance looks up at most 60 repos per refresh; the overflow is logged at info and reported as `skipped`; invalid slugs are logged at warning (first ten, slug names only) and a renamed repo whose manifest still carries a malformed URL stays "not collected" until fixed; an exhausted rate limit logs at warning and the refresh reports `ok: False, reason: rate_limited`. `hacs_installed` is true when HACS runtime data was readable or `hacs` is in `hass.config.components`; `hacs_source_introspectable` reports whether origins could be read.

## Entity ReMap backups

`REMAP_BACKUP_DIR` is `.storage/ha_soc_remap`. JSON snapshots of storage dashboards and helper entries land there before each rewrite, files 0o600 in a 0o700 directory, and backups older than 30 days are pruned at the start of every apply, so the directory is bounded by use without a timer. YAML files are copied aside as `<file>.ha_soc-<timestamp>.bak` with a millisecond timestamp so two applies in one second cannot collide (work plan item 4.14). These copies are mode 0600, and at the start of every apply those of `automations.yaml`, `scripts.yaml` and `scenes.yaml` older than 30 days are deleted (the age is read from the stamp in the name, not the file's modification time) and any that remain are set to 0600. All backup paths come back in the result's `backups` list. `YAML_TAINT_REASON` ("contains !include or !secret; manual edit required") is the one reason a refused file reports. Comment, anchor, and key-order loss in rewritten YAML is accepted and stated up front, exactly as core's own editor behaves (work plan item 1.9).

A per-location rewrite of another integration's config entry (`ha_soc/entity_remap/rewrite_entry_reference`) writes `<entry_id>-ref-<stamp>.json` to the same directory, mode 0600, holding only `entry_id`, `domain`, `title`, `path`, `location`, `previous_value` and `new_value`; it never snapshots the entry, because another integration's entry can hold credentials. To undo one, reconfigure the integration with `previous_value`; the same command with old and new swapped also works, but only while the previous entity exists and is enabled, which after a rename it usually does not. It is pruned with the other backups.

## Dashboard file backups

`BACKUP_DIR` is `.storage/ha_soc_dashboards`. The pre-write text of every edited file is copied there as `<flattened relative path>-<UTC timestamp>.bak`, mode 0600 in a 0700 directory, and copies older than 30 days are pruned after each successful write, so the directory is bounded by use without a timer. The backup path comes back in the write result and in the `dashboard_file_write` audit record. `MAX_FILE_BYTES` is 1 MiB: a larger file is listed with `too_large: true` and refused on read, so the panel shows it without offering to edit it. `MAX_LISTED_FILES` is 500, and a listing that hits the cap sets `truncated`. A save does not reload the dashboard; use the three-dot menu, Refresh, on that dashboard, exactly as after editing the file on the host.

## UniFi monitor and history

Settings (owner-only, in the UniFi Network card): `unifi_monitor_enabled` (default off), `unifi_monitor_interval` (seconds, 30 to 600, default 60), `unifi_history_retention_days` (7 to 90, default 30) and `unifi_threat_ignore_rules` (up to 50 rules of `{cidr, match: src|dst|either, severities}`; an empty severity list means every severity). The monitor needs the Network host and read key; it does not need write-back. Its timer ticks every 30 seconds and reads the settings each time, so turning it on or off, or changing the interval, applies without a reload; a cycle runs at most once per interval and has a 45 second budget.

Each cycle reads `/clients`, `/devices` and `/wifi/broadcasts` (paginated) and one threat window from the v2 `traffic-flows` route (at most 10 pages of 100 rows), so three to five requests at the default interval. The first cycle reads the last 24 hours of threats and takes the client list as a baseline without events. When the console refuses the threat route, the SSH `ips_block_log` fallback runs at most every five minutes and v2 is retried hourly; it needs Device SSH collection on and the IPS posture run once.

History lives in `.storage/ha_soc.unifi_history` (mode 0600, atomic writes), written at most every five minutes and once at stop. Caps: 10,000 threat rows, 20,000 client events, 5,000 remembered clients, each also pruned by the retention setting hourly. The panel reads it through the owner-only `ha_soc/unifi_history/summary`, `threats` (newest first, at most 500 per call) and `client` commands. `sensor.ha_soc_unifi_threats_24h` counts the last 24 hours without ignored rows and is unavailable while the monitor is off.

Bus events: `ha_soc_unifi_threat` for every row the ignore rules do not match (`id`, `severity`, `action`, `signature`, `signature_id`, `category`, `src_ip`, `dst_ip`, `src_country`, `dst_country`, `source`; `src_mac` and `dst_mac` only with `network_events_include_addresses`), and `ha_soc_unifi_client_connected`, `_disconnected`, `_roamed` and `_moved` for inventory devices marked watched only (`device_id`, `label`, `name`, `ssid`, `wired`, `to`, `from` on a roam or move, `away_s` on connect, `duration_s` on disconnect; `mac` and `ip` only with the same flag). A disconnect is reported after two complete reads without the client; a failed or partial read judges nobody gone. High severity threats are also written to the audit chain as `unifi_threat`. The `unifi_threat.yaml` blueprint notifies a phone at or above a chosen severity.

## UniFi containment

Owner-only, from a client row's Contain button on the Network tab; active containments are listed and released under Network Security. Preview (`ha_soc/unifi_containment/plan`) reads with the read key and writes nothing. Apply and release need `unifi_network_write_enabled` with the write key, are audited as `unifi_containment` (flushed at once) on success and on failure, and name every object created, deleted or left in place. Presets: `no_internet` (and its second name `lan_only`), `internet_only` and `quarantine`; docs/decisions.md, "UniFi containment", gives what each creates and what each does not stop. Every object's description carries `[HA SOC containment] preset=<preset> mac=<mac>`; deleting those objects in the UniFi UI is a valid manual release, and the list then shows nothing. A containment whose objects were disabled or partly deleted in the UniFi UI shows "changed outside HA SOC" until it is released. Failure reasons: `write_disabled`, `not_configured`, `invalid_mac`, `invalid_preset`, `incomplete_read`, `client_not_found`, `client_is_unifi_device`, `client_is_gateway`, `client_is_home_assistant`, `already_contained`, `network_not_found`, `zone_not_found`, `apply_failed` (rolled back; the detail lists anything the rollback could not delete), `not_contained` and `release_incomplete`.

## UniFi configuration ledger

`UNIFI_LEDGER_INTERVAL` is six hours. The ledger records transitions rather than samples, so a slow cadence loses nothing: a change that persists is caught on the next pass, and one that is made and reverted between passes leaves the configuration where the baseline says it should be. State lives under the store's `unifi_ledger` key as `{"baseline": {accepted_at, accepted_by, digest, snapshot} | None, "history": [...]}`; `MAX_HISTORY` is 50 entries and `MAX_REPORTED_CHANGES` caps each section's added, removed and changed lists at 200 so one bulk edit cannot produce an unbounded payload. Accepting a new baseline clears the history, because entries measured against the previous baseline compare to something no longer in force. The panel's Accept control is owner-only and disabled for anyone else; the server enforces it regardless.


## Device SSH collection

`CONNECT_TIMEOUT_SECONDS` is 10 and `COMMAND_TIMEOUT_SECONDS` 15 per command, with the whole run bounded by connect plus per-command budget. `MAX_OUTPUT_BYTES` is 256 KiB per command, truncated with a visible marker. The dependency is declared as the range `asyncssh>=2.24.0,<3`. Core depends on asyncssh itself (`sftp_storage`), so hassfest refuses an exact pin in a custom manifest, and an exact pin that differs from core's would make the requirement install fail at setup; the range lets it follow core. asyncssh 2.24.0 requires `cryptography>=48.0.1`, which core's pin (`cryptography==48.0.1` in 2026.9.1) satisfies. Never pin `cryptography` or `bcrypt` here, and re-check that floor before raising the asyncssh pin.

Setup: turn on Device SSH Collection and set the device SSH username under Settings, generate the keypair in the Network Security tab's Device SSH card, paste the public key into the controller under Device Authentication, SSH Keys, and wait for the devices to show CONNECTED again after provisioning. The first run against a device pins its host key; a later mismatch refuses the connection until the pin is forgotten from the same card.

Commands marked `unverified` in the catalog have not had their output seen on this estate. They are safe to run (every entry is a read), and a non-zero exit from one reports `unknown` rather than `fail`. Once output is captured and a parser written, flip the flag in `ssh_devices.COMMANDS`.

Threat Management: run `ips_config` against the gateway (the device that runs the Network application) from the Device SSH card. A pass stores the parsed posture and the IDS coverage findings appear under Suggestions on the next refresh of the tab; run it again after changing Threat Management, the allowlist, or the networks, because the findings say when the posture was read and do not refresh themselves. On an access point or switch the command reports `unknown` (no `/run/ips`). `ips_block_log` needs the gateway's `mongo` shell and is unverified; it shows the newest 200 blocks and stores nothing.


## Logs

`_MAX_READ_BYTES` is 64 KiB for the fault log; `_MAX_CONTAINER_LOG_BYTES` is 128 KiB and `_LOG_FETCH_TIMEOUT` 30 s. Both views mark `truncated: True` when the tail was cut. The target selector lists core, supervisor, host (full journal), and every installed add-on sorted by name; `ws_logs_targets` lists them and the Logs tab does not offer the selector off Supervisor. `ws_health_list` sorts findings most severe first using `SEVERITY_ORDER`; an unknown severity sorts last rather than raising.

## Firewall operations

Rule fields: action allow, deny (DROP), or reject (REJECT); protocol tcp, udp, or icmp; a ports spec (`443`, `8000:8100`, `80,443`, at most fifteen entries) for tcp and udp or an ICMP type name for icmp; optional source and destination address or CIDR (both must be the same family); optional interface name (from the Probe's reported list, or typed); a log flag (kernel log, five per minute, prefix `HA_SOC:<comment>:`); an optional single-token comment shown in `iptables -S`. The card lists which optional extensions the host lacks (multiport, comment, log, limit, reject, icmp) and disables the matching options; a proposal that still needs one is refused with `unsupported_capabilities: <names>`. The Probe reports `firewall_capabilities` and `interfaces` on its status heartbeat (about every five minutes) and after every apply, so a fresh install shows all options enabled until the first report arrives.

Only one pending test can exist at a time; a second proposal is refused with `test_pending_unreported` until the first resolves or is discarded, and the panel's Test button is disabled with that reason. The card polls `ha_soc/firewall/status` every 2 s while a test is in flight. `ws_firewall_discard_pending` archives a pending test whose report will never arrive; the server refuses it while the countdown runs (`window_not_lapsed`), and the panel offers the button under the same condition (D-5). `ws_firewall_reset_pairing` is the owner-only recovery for the Probe pairing: it clears the pinned secret so the next non-empty one re-pins; use it after the add-on was reinstalled or rotated its secret, or a bad first-boot pin locked out the real add-on. The firewall card and Host Probe both require the add-on to be running. The latest archived test's failure reason (`backup_failed`, or a per-family apply failure) is shown on the card. A revert that finds its chain snapshot missing logs an error and leaves the chain as-is.

## Permissions matrix

Every failure returns `(False, error_reason)` with a stable string (listed in `protocol.md`). When no dashboards storage collection is reachable, `require_admin` and `show_in_sidebar` must be changed manually in Settings > Dashboards.

## Panel bundle

If `frontend/dist/ha-soc-panel.js` is missing, panel registration is skipped with a warning; build `frontend/` first (see frontend/README.md).

The panel is one JavaScript module. `panel.py` registers it with a module URL that ends in `?v=<token>`, where the token is the first sixteen hex characters of the bundle's SHA-256, and serves the file with caching disabled, so every new bundle has a new URL. The same token is passed to the frontend as `panel.config.bundle_token`.

Updating the panel still needs a browser reload, and no server-side action can avoid it: Home Assistant's frontend is a single-page application, and once the old module has defined the `ha-soc-panel` element the browser cannot replace that definition until the page is reloaded. The panel therefore detects the situation itself: it reads the `?v=` token from `import.meta.url` (the URL its own code was loaded from) and compares it with `panel.config.bundle_token`; when they differ it shows a banner with a Reload button above the header. The banner appears after a Core restart on a new release, and after Reconfigure when a new bundle is on disk.

The Configure dialog (Settings, Devices and services, HA SOC, Configure) holds only the Observe push fields. When the access level is `owner_only`, a non-owner administrator who opens it is told that only the owner can change the Observe settings; changing the Observe URL asks for the ingest key again; and the audit log records the user who saved the form. Apart from those fields it holds no settings. Submitting it reloads the config entry, which re-registers the panel with the bundle currently on disk and refreshes the token. That is the tool to use when the bundle changed without a Core restart, for example during frontend development; a HACS update still needs the Core restart for its Python code. Removing and re-adding the integration is never required for a panel update.

Reading the Observe availability. `observe.source.available` is 1 when HA SOC could read a source and 0 when it could not, with the sentence in `observe.source.reason`. A source at 1 with no breaches or issues is quiet, not broken. The `backup` source reads 0 with "the backup store could not be read" when `.storage/backup` exists but is not valid JSON or cannot be opened, and until the first configuration sweep has run after a start; fix the file or wait for the next sweep. `abandoned_log_payloads` in the diagnostics counts log records Observe refused twice; the log line "giving up" names how many. When an integration is removed or recovers, its error series reads 0 once and then stops being sent.

The Observe queue. A reload of HA SOC (saving the Configure dialog, or reloading the integration) keeps the payloads waiting for Observe, as long as the URL and host name are unchanged; changing either, or turning the push off, discards them, and the log says how many. A restart of Home Assistant loses the queue. The diagnostics show `queue_length`, `queue_bytes` against `queue_bytes_limit`, and `compactions`. During a long outage the queue merges its metric payloads to one point per series every five minutes (wider if needed) instead of dropping the oldest, so a rising `compactions` with `dropped_overflow` still 0 is the queue doing its job; `dropped_overflow` above 0 means log payloads alone filled the queue. Log records already queued or accepted are not queued again.

Trusting an Observe server with a private certificate. If the log says the push failed with `ClientConnectorCertificateError`, the server's certificate is not signed by a public authority. Open Configure and paste the PEM certificate of the authority that signed it (or the server's own certificate when it is self-signed) into "Certificate authority (PEM)", or paste its SHA-256 fingerprint into "Certificate fingerprint" (`openssl x509 -in cert.pem -noout -fingerprint -sha256`). Set only one. The certificate must name the address in the Observe URL, because the name is still checked with a pasted CA; with a fingerprint it is not. A certificate that was replaced or renewed needs the new value pasted. A fingerprint that no longer matches shows as `ServerFingerprintMismatch`. Plain `http` to a Tailscale address (100.64.0.0/10) is accepted without any of this.

Reading the Observe values. `observe.ha.container.running` is 1 only while the Supervisor reports the add-on as started, so a stopped add-on reads 0. Container CPU and memory utilisation are ratios from 0 to 1; a CPU reading above one full core is clamped to 1. The error count of an integration is the count for the whole integration, not per device, so three devices of one integration show one number. The totals `observe.ha.repair.issues` and `observe.ha.supervisor.unhealthy_reasons` can be summed; the per-domain and per-reason detail is in `observe.ha.repair.domain_issues` and `observe.ha.supervisor.unhealthy_reason`. If `observe.ha.push.rows_dropped` is above 0 for a kind, that many rows did not fit in the payload (100 per kind, 5,000 points) and the HA SOC log names the kind. A watchdog breach that was open when Home Assistant restarted is closed by the first sample that shows the container back under its limits.

## Terminal app

Install HA SOC Terminal from the repository's app store entry and start it (it does not start on boot). Within a minute its log says "Paired with HA SOC"; until then the panel's Terminal workspace reports the app as not paired. Sessions open from that workspace; the app's own options (`session_recording`, `history_persist`, `idle_timeout_minutes`) are read back into the panel header. To re-pair after the app's data directory was wiped: clear the `terminal_secret` key (HA SOC Settings, or delete it from the private secret store) and restart the app; a pairing with a different secret is refused and audited rather than replacing the pinned one. Limits are constants in terminal.py: `MAX_SESSIONS_PER_USER` 1, `MAX_SESSIONS_TOTAL` 3, `MAX_SESSION_SECONDS` 28800, `MAX_INPUT_BYTES` 64 KiB, `CONNECT_TIMEOUT_SECONDS` 10. The limits hold under simultaneous requests: a second open or run from the same user is refused while the first is still starting. Every one-shot run that reached the app is audited as `terminal_run` with its `outcome` (a timed-out or unreachable run is recorded too, with no exit code, because the command may have run); credential-looking parts of the command text (`TOKEN=...`, `-pSECRET`, `--password x`, `curl -u user:pass`) are replaced with `[redacted]` in that record. Opening a terminal session, sending input, resizing and running a command are owner-only even when `access_level` is `owner_and_admins`; an administrator who is not the owner is refused with `unauthorized`, while status, closing their own session, transcripts of their own sessions and export events keep the panel tier. The `terminal_run` record carries `sha256` (computed by Core over the exact output bytes), `hash_source: server`, and the app's own `app_sha256` with `hash_matches_app`; a `false` there means the output differs between what the app hashed and what Core received (the app also truncates at 256 KiB, which can split a multi-byte character). `terminal_export` records from the panel's copy and download buttons carry `hash_source: client_asserted`, which is the browser's claim and not something Core verified. `terminal_session_open` records `recorded`, true only when the app confirmed `session_recording` was on. A transcript can be downloaded only by the user who opened the session or the Home Assistant owner; after an HA restart only the owner can fetch transcripts of older sessions.

SFTP: set `sftp_authorized_keys` and `sftp_enabled` in the app's options, map a host port to container port 2222 under the app's Network settings, restart the app, and read the host key fingerprint from its log. If the log says "bad ownership or modes for chroot directory", the configuration directory is not root-owned or is group or world writable, which sshd refuses by design; fix the ownership on the host rather than the config. Client: `sftp -P <host port> root@<home assistant address>`.

### Terminal app reduced capability test

The source review (security.md, "Terminal app capabilities and multicast, reviewed for Supervisor 2026.12") found no use of `NET_RAW`, `MKNOD`, `AUDIT_WRITE` or `SETFCAP`; this procedure is the device-side proof and has not been run yet. The open question is sshd and `AUDIT_WRITE`. It needs Supervisor 2026.09.3 or newer and `ha` CLI 5.1.0 or newer.

1. The feature flags apply to the whole installation: every app whose container is created while they are on, by a restart or an update, gets the reduced set. `app_reduced_capabilities` drops `MKNOD`, `AUDIT_WRITE` and `SETFCAP`; `app_drop_net_raw` drops `NET_RAW`. Turn both on: `ha supervisor options --feature-flag app_drop_net_raw=true --feature-flag app_reduced_capabilities=true`. `ha supervisor info` shows the state of the flags.
2. Set `sftp_enabled` and `sftp_authorized_keys`, map a host port to 2222 as above, and restart HA SOC Terminal. Capabilities are fixed when a container is created, and a restart recreates it.
3. Open a terminal session from the HA SOC panel and run `grep CapBnd /proc/self/status`. The developer blog post gives `00000000000405fb` for an app that requests nothing, which this app does.
4. From another machine, `sftp -P <host port> root@<home assistant address>`, then `ls`, `put` a scratch file, `get` it back and `rm` it. A login that succeeds answers the open question: sshd does not need `AUDIT_WRITE`.
5. Read the app log for the line that records the accepted key and for `Operation not permitted` or an error that names audit, and the host log (`ha host logs`) for AppArmor denials naming `ha_soc_terminal`. Also run one command from the panel's one-shot run, which uses the 7682 listener.
6. Only if the login fails and the log points at the audit record: add `AUDIT_WRITE` to `privileged` in `config.yaml` and `capability audit_write,` to `apparmor.txt`, because the profile denies the capability too, and record the result in decisions.md.
7. To go back, set both flags to `false` and restart the app. A backup restored onto a new installation does not carry the flags and runs with the new defaults.

## Probe add-on

### Privileges and options (config.yaml)

| Key | Value | Consequence |
| --- | --- | --- |
| `host_network` | true | The container shares the host network namespace; this makes `/proc/net/tcp[6]` the host's table and lets the SNMP agent bind a real host address. |
| `homeassistant_api` | true | The services call Core through the Supervisor proxy with `SUPERVISOR_TOKEN`. |
| `privileged: [NET_ADMIN]` | | Required for the firewall feature; a real CAP_NET_ADMIN is the only way a container can run iptables against the host's tables, Protection Mode or not. |
| `docker_api` | true | Exists for the optional resource hard-cap feature. Declaring it sets the Supervisor security rating to 1 unconditionally, a deliberate documented choice (the privilege ledger is in ha_soc_probe/DOCS.md and the README). With Protection Mode on (the default) the socket is not mounted and every cap reports `denied`; applying caps requires disabling Protection Mode on this add-on, a root-equivalent grant the panel spells out first. Users who do not use hard caps lose nothing by leaving Protection Mode on. |
| `options.scan_interval_hours` | 6 (schema `int(1,24)`) | Port-scan period; read once as root through `bashio::config` and passed to the unprivileged loop as `HA_SOC_SCAN_INTERVAL_HOURS`. |
| `init: false`, `startup: services`, `boot: auto` | | s6-overlay services, started with the Supervisor's other services, on boot. |
| no `image:` key | | The add-on is built locally by the Supervisor from the Dockerfile; consequently `signed: false` (see `decisions.md`). |

### Runtime knobs

| Constant | Value | Meaning |
| --- | --- | --- |
| `RETRY_INTERVAL_SECONDS` / `MAX_RETRY_INTERVAL_SECONDS` (scanner) | 30 / 300 | Rejected-report retry doubles each attempt up to the cap and resets after a success. |
| `POLL_INTERVAL_SECONDS` (firewall) | 5 | Poll period for firewall and resource-cap work. |
| `WINDOW_MIN_SECONDS` / `WINDOW_MAX_SECONDS` | 5 / 3600 | Bounds on the confirm window Core may deliver; Core's default is 45 s. |
| `MAX_RULES` | 200 | Rule-count cap, mirroring Core's `RULES_SCHEMA`. |
| `REASON_MAX_CHARS` | 200 | Must equal `FIREWALL_REPORT_REASON_MAX`. |
| `LIMIT_APPLY_EVERY` | 12 (x 5 s, about 60 s) | Resource caps are re-applied on this cadence. |
| `POLL_INTERVAL_SECONDS` (SNMP) | 30 | SNMP config poll period. |

State files under `/data`: `ha_soc_probe_secret` (0600, root-owned); `ha_soc_fw_current_test_id`; `ha_soc_fw_backup_<id>.rules` and `ha_soc_fw_backup6_<id>.rules` (full filter-table dumps for manual recovery only; no code path feeds them to iptables-restore); `ha_soc_fw_chain_<id>.rules` and `ha_soc_fw_chain6_<id>.rules` (the chain snapshots a revert replays); `ha_soc_fw_resolved_<id>`; `ha_soc_resource_limits.json` and `.applied`; `ha_soc_snmp/{config,persistent,generation,state.json}` (mode 700 directories).

### Troubleshooting

- "Holding, HA SOC did not accept the report (HTTP 400)" means the integration's service is not registered yet (not loaded, or Core mid-restart); the add-on retries on its own. Health's `probe_addon_not_reporting` fires only for a setup that never reported at all.
- "s6-setuidgid not found; the port scanner is running as root this session" is degraded-but-running: a degraded scanner that says so beats no scanner.
- "ip6tables is not functional on this host" at firewall startup means the IPv6 halves of rules are skipped and every report carries `firewall_ipv6_supported=false`; the panel marks affected rules partially applied.
- Resource caps reporting `denied` mean the Docker socket is not mounted: enable `docker_api` and disable Protection Mode on the Probe.
- The finish scripts log "stopped cleanly" for exit 0 and "exited with code N; s6 will restart it" otherwise, so a routine update does not read as a crash loop.
- Uninstall: the Supervisor offers no verified hook that runs on uninstall, so removal of the `HA_SOC_RULES` chains and their INPUT jumps is best-effort. A clean uninstall leaves an empty chain and one INPUT jump per family, which is inert; the add-on documentation describes the manual cleanup.
- Bumping the base image: re-resolve with `docker buildx imagetools inspect ghcr.io/home-assistant/base:<tag>` and replace tag and digest together, never the tag alone.
- Detection `probe_auth_rejected` with reason `no_secret` means an outdated Probe build; update it. Reasons are `not_supervisor`, `no_secret`, `bad_secret`, logged at WARNING at most once per caller per 600 s (`_REJECT_WARN_INTERVAL_SECONDS`).

### Reduced capability test

Supervisor 2026.12 stops granting `NET_RAW`, `MKNOD`, `AUDIT_WRITE` and `SETFCAP` to app containers on new installations unless `privileged` lists them, and no later than 2027.05 on all installations. The source audit found no use of them in the Probe (decisions.md, 2026-12-03); this procedure is the device-side proof and has not been run yet. It needs Supervisor 2026.09.3 or newer and `ha` CLI 5.1.0 or newer.

1. Turn both feature flags on: `ha supervisor options --feature-flag app_drop_net_raw=true --feature-flag app_reduced_capabilities=true`. `ha supervisor info` shows the state of the flags.
2. Restart the Probe. Capabilities are fixed when a container is created, and a restart recreates it.
3. Inside the Probe container run `grep CapBnd /proc/self/status`. The developer blog post gives `00000000000405fb` for an app that requests nothing; the Probe adds NET_ADMIN (bit 12), so the expected value is `00000000000415fb`. That figure is computed, not observed.
4. Still inside the container, `iptables -V` and `ip6tables -V` must both report `nf_tables`. A legacy binary opens a raw socket and would fail here.
5. Exercise every service: wait for a port-scan report; propose, apply, confirm and let time out a firewall test that has an IPv4 rule, an IPv6 rule, an icmp rule and a rule with logging; enable SNMP and walk the system, interface and IP trees from another host with SNMPv3; request a netscan rescan with a TLS port in the port list; send one datagram to the syslog receiver; then stop the Probe so the finish scripts run their revert.
6. Read the Probe log for `Operation not permitted` and the host log (`ha host logs`) for AppArmor denials. An error is a starting point: confirm which capability the failing operation needs before adding anything to `privileged`.
7. Check for file capabilities with `getcap -r /` and expect no output. `getcap` is not in the image and has to be installed in the running container for this check; the Alpine package that provides it was not confirmed.
8. To go back, set both flags to `false` and restart the Probe.

If every step passes, the `capability net_raw,` rule in `ha_soc_probe/apparmor.txt` can be removed and the three matching entries in security.md's "Unverified" list closed.

### Verification script

Run `scripts/ha_soc_verify_supervisor.sh` from the Terminal & SSH or Advanced SSH & Web Terminal add-on: `bash ha_soc_verify_supervisor.sh | tee ha_soc_verify_$(date +%Y%m%d).txt`, then paste the whole output into the review thread and review every `FACT` line against work plan section 6.2. Two levels of detail: the Supervisor API level always works via the `ha` CLI; the container level needs the `docker` CLI and is available only when the SSH add-on runs with Protection Mode disabled, exactly the condition the `addon_unprotected` check flags, so re-enable Protection Mode afterwards. Set `PROBE_NAME` if the add-on is installed under a different name; `jq` is optional. The backup section reports only whether a default backup password and per-agent protection are set, never a value.

## CI and release

- requirements-test.txt pins the harness, `pytest-homeassistant` 2026.12.0, which core publishes from its own `packages/pytest-homeassistant` with the version number of the core release and which pins `homeassistant` to that release; requirements-core.txt names the same core. The home-assistant-frontend and aiohasupervisor pins must equal the lines in that core's `package_constraints.txt`, so all of them move in one change; Dependabot groups `homeassistant`, `pytest-homeassistant` and `home-assistant-frontend` for that reason. test.yml fails unless the installed `homeassistant` and `pytest-homeassistant` are 2026.12.0 and Python is 3.14.2 or later, the floor core 2026.12 requires. Never install the community `pytest-homeassistant-custom-component` next to it: it stopped at core 2026.10.4 and supplies overlapping fixtures. pytest.ini carries the settings the harness README asks for, including `-p no:respx`. The suite runs on Linux only (the harness imports `fcntl`); on Windows use a Python 3.14 virtual environment in WSL.
- The hacs/action digest in validate.yml is bumped deliberately when the weekly run starts failing on new HACS requirements; the hassfest digest likewise tracks head of master.
- Bandit runs at `-ll` over `custom_components/ha_soc` with B104 skipped.
- The compliance evidence artifact is retained 90 days on GitHub; `COMPLIANCE_ADMIN_TOKEN` (optional, fine-grained, read-only, Administration-read) makes the immutable-releases setting observable. The "Reject incomplete collection" step fails the run when the pack is partial or records a control deviation, after the artifact is uploaded.
- prepare-release.yml needs `RELEASE_AUTOMATION_CLIENT_ID` (repository variable) and `RELEASE_AUTOMATION_PRIVATE_KEY` (secret); see `automated-calver-release-design.md`.
- `scripts/release.sh` usage: no argument for today's date and next revision; `scripts/release.sh v2026.08.30.2` for an explicit version (the bare form works too); `--skip-tests` skips the pytest gate (not advised). The working tree must be clean; on main the script creates `release/v<version>`; `gh` must be authenticated. The three lockstep fields are manifest.json `version`, ha_soc_probe/config.yaml `version:`, and `SCANNER_VERSION` in the port-scanner run script. The script's final message records the first-time HACS cache clearing step and the private-repo authentication note.

## Unverified

Operational claims carried from code comments that were not re-verified in this pass:

- const.py:128-129: `DEFAULT_UNIFI_VERIFY_SSL` is "the same default Home Assistant's own official UniFi integration uses".
- const.py:336-337: "The user asked for '30-60 seconds'" for the firewall test window.
- const.py:309-310: "the add-on truncates to this same length before sending (head -c in the run script)".
- ha_soc_probe/rootfs/etc/services.d/ha_soc_probe/run (pre-edit line 49): the probe secret "was found at 0644" on the first live verification run, a historical observation behind the chmod.

## View visibility on YAML dashboards

The Permissions matrix writes `visible:` on a view through the dashboard's own
save path. A dashboard configured in YAML mode (`lovelace: dashboards: <url>:
mode: yaml`) refuses every save, so the matrix reports the refusal and restores
the checkbox. Set the key in the dashboard file instead, then choose Refresh on
the dashboard:

```yaml
views:
  - title: Utility Room
    path: utility-room
    visible:
      - user: 0123456789abcdef0123456789abcdef
```

The user id is the one shown on the Users tab. The Dashboard Editor
integration (trooperthorn/ha_int_dashboard_editor) makes the same edit
through Home Assistant's own view editor and commits it back to the file.

## Access file

`<config>/ha_soc/access.yaml` lists kiosks and account settings. The owner adds and removes kiosks under Identity, Users & Access, Kiosks & Access by picking a network device and an account, or edits the file there or with any editor. The pickers rewrite the file, so comments in it are not kept. Nothing changes until the owner applies the listed changes there.

```yaml
version: 1
kiosks:
  - name: Hall panel
    user: Hall Kiosk
    sign_in: trusted_address
    address: 192.168.1.50
  - name: Kitchen tablet
    user: Kitchen Kiosk
    sign_in: password
accounts:
  - user: Guest
    active: true
    local_only: true
    group: read_only
```

| Key | Consequence |
| --- | --- |
| `kiosks[].user` | Account name or id. An account that does not exist is created as local-only in the `users` group. Each kiosk needs its own. |
| `kiosks[].sign_in` | `trusted_address` signs in from `address` without a password. `password` uses a password generated in the panel. |
| `kiosks[].address` | One private address. Required for `trusted_address`, refused for `password`. |
| `accounts[].user` | Account name or id. It must exist, or be a kiosk's account in the same file. |
| `accounts[].active` | `false` deactivates the account and ends all its sessions and tokens. |
| `accounts[].local_only` | `true` refuses the account from outside the local network. |
| `accounts[].group` | `users` or `read_only`. A read-only account cannot control devices. |

A setting that is left out is not changed. Removing an entry does not delete or restore the account; it only stops HA SOC from managing it. Removing a `trusted_address` kiosk ends its passwordless sign-in after the next apply and restart.

### Which sign-in to use

| Kiosk | `sign_in` | Kiosk setting |
| --- | --- | --- |
| Kiosk app on the Home Assistant host | `password` | `auth_method: credentials`, with `ha_username` and `ha_password` |
| Raspberry Pi kiosk | Either; reserve its address in DHCP for `trusted_address` | `auth_method: trusted_networks` or `credentials` |
| Wall tablet or other browser | Either; reserve its address in DHCP for `trusted_address` | None. For `password`, sign in once on the tablet |

### Turning on address sign-in

1. Apply the file. HA SOC writes `ha_soc/auth_providers.yaml`.
2. Add the include to `configuration.yaml`, inside the existing `homeassistant:` section if there is one. If that section already has `auth_providers:`, replace it; the review names the providers and networks that the new file does not contain.

   ```yaml
   homeassistant:
     auth_providers: !include ha_soc/auth_providers.yaml
   ```

3. Check the configuration in Developer Tools, then restart Home Assistant. Later changes to the kiosks also need a restart.

To undo it, remove the `auth_providers:` line and restart. Home Assistant then uses its default, password sign-in only. Keep a signed-in owner session open during the first restart.

If the MFA policy is set to deactivate accounts, a kiosk account without a second factor is deactivated after the grace period unless it is exempt. The review warns about this.
