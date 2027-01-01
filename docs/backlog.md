# Backlog

Open items moved out of code comments, dated when they were recorded. Larger sprint planning lives in `HA-SOC-Sprint-Next-Open-Items.md`; this file holds the small, code-adjacent items (VERIFY markers and deferred decisions) so no TODO survives in source.

## Verification against live systems

- 2026-09-22 Off-box journal shipping (crash-forensics report section 3(a)): the only capture that survives a kernel panic or a host that never comes back at all, since a panic leaves nothing this integration (or anything else running IN the failed boot) can read afterward. Ship the host journal continuously to a box that is not the one that might go down — a small poller against `/api/hassio/host/logs/follow`, or the `addon-promtail`/`ha-addon-syslog` app pattern (Promtail covers host, Supervisor, Core and every app, and pairs with `ha_app_grafana`, already in this fleet). `syslog_export.py`'s RFC 5424/CEF framing, octet counting and bounded queue are the right transport shape to extend with a second source; not started.
- 2026-09-22 ha_app_kiosk Chromium SIGILL: `traps: chromium ... trap invalid opcode` at a constant code offset, 19 times in 3.5 hours on the 2026-09-22 event, most likely the unpinned Alpine edge Chromium base in `wayland-kiosk/Dockerfile`. It produces roughly 200 coredump events a day, which rotates the host journal fast enough to threaten evidence for a real crash-forensics event; pin the Chromium version or try `--disable-gpu`/`--use-gl=swiftshader` and confirm the offset stops recurring. Not started; tracked here rather than in this integration because the fix belongs in ha_app_kiosk.
- 2026-09-22 crash_forensics.py's identifier resolution, the `boots/-1` line-count cap behaviour, and whether `hass.data[DATA_COMPONENT].send_command` is the only way to reach `/host/logs/...` text (versus a raw aiohttp session) are all unverified against a live Supervisor; see docs/CRASH-FORENSICS.md's Unverified section.
- 2026-12-14 Probe pairing loss is silent and has no panel recovery. On the live install every Probe poll (syslog receiver, SNMP, netscan, firewall) was rejected with `reason=bad_secret` from 2026-12-12 to 2026-12-14, so the syslog receiver never bound UDP 5514 while Settings still showed it "listening" from a two-day-old status. What changed the secret is unknown. `ha_soc/firewall/reset_pairing` fixed it, but no panel control sends it, although `docs/operations.md` describes it as an owner action. Wanted: a Reset pairing button on the Host Probe card, a Repairs issue when `bad_secret` rejections persist past `PROBE_NOT_REPORTING_GRACE`, and a stale marker on `syslog_receiver_status` when `reported_at` is old. Not started.
- 2026-12-26 .grype.yaml: remove the curl ignores once Alpine 3.24 ships curl 8.24.0 or newer (alpine/aports merge request 113968); re-check with `curl https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/APKINDEX.tar.gz | tar -xzO APKINDEX | grep -A1 '^P:curl$'`.
- 2026-12-30 .grype.yaml: remove the busybox CVE-2026-157324 ignores once Alpine 3.24 ships a busybox newer than 1.37.0-r35 that `https://secdb.alpinelinux.org/v3.24/main.json` lists as fixing it. Review sooner if the Terminal's httpd ever serves a path without the paired credential, or if a CGI script starts making outbound requests.
- 2026-12-30 .grype.yaml: remove the libcrypto3 and libssl3 CVE-2026-120664 ignores once Alpine 3.24 ships OpenSSL 3.5.11 or newer; re-check with `curl https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/APKINDEX.tar.gz | tar -xzO APKINDEX | grep -A1 '^P:libcrypto3$'`.
- 2026-09-22 hacs_updates.py owner filter and bounded-concurrent refresh: verify wall-clock time on the real 133-repository install (this was built and unit-tested against a fake HACS; the concurrency win is only proven against HACS's own documented `@concurrent(concurrenttasks=10)` limit, not measured live) and confirm the owner chips and live progress line render correctly against the real panel before relying on them for the next multi-minute refresh.
- 2026-09-03 unifi_core.py `network_snapshot`: verify the `network_table` row id key (`_id`) and the numeric VLAN id key (`vlan`) against a live controller.
- 2026-09-03 unifi.py `_resolve_site_id`: verify the site identifier key; the Integration API uses `id`, legacy `name` and `_id`.
- 2026-09-03 unifi.py `_ipv6_of`: verify the IPv6 field name and shape (`ipv6Addresses` list versus a single string).
- 2026-09-03 unifi.py `_bandwidth_of`: verify byte-counter field names, which differ across surfaces.
- 2026-09-03 unifi.py `_client_ssid`: verify the client-to-broadcast reference key.
- 2026-09-03 unifi.py `_normalize_client`: verify the VLAN field (first-class on some firmwares, nested under `access` on others, otherwise derivable from the network).
- 2026-09-03 unifi.py `_normalize_device`: verify the `firmwareUpdatable` field name and nesting.
- 2026-09-03 unifi.py `_derive_wan`: verify the exact WAN-port or uplink shape on the Integration API device object, the single most uncertain mapping in the file.
- 2026-09-03 unifi.py `_normalize_camera`: verify `isRecording` (boolean versus `recordingSettings.mode`) and the channels shape (name and/or width and height per channel).
- 2026-09-03 unifi.py `correlate_server_ports_with_rules`: confirm whether the Integration API's network list exposes per-network IP subnets, which would allow network-scoped rules to be classified as covered or uncovered.
- 2026-09-03 health.py `_check_samba_config_share`: verify the official Samba add-on's exact option key names against a live Supervisor (plan section 0, rule 5); the check probes the common shapes only.
- 2026-09-03 pihole.py: the `blocking` field may be a boolean on some builds instead of the documented string; confirm against a live instance.

- 2026-09-08 config_ledger.py `_device_rows`: confirm whether a UniFi device's API `id` survives an unadopt and re-adopt. One unadopt and re-adopt on a device that does not matter answers it. The MAC-first key is correct either way, so this only decides whether the id could be used as a secondary check.
- 2026-09-08 UniFi diagnostics scope: confirm the installed controller's `applicationVersion` (now surfaced in the Network Security tab from `GET /info`). The endpoint coverage this integration relies on was read from the v10.4.57 OpenAPI artifacts; a different generation changes the path set.
- 2026-09-08 UniFi diagnostics scope: confirm where the UniFi Network application actually runs. If it is not on the gateway, the IoT-to-Gateway allow rules point at the wrong destination and every device moved to IoT fails provisioning the same way.

- 2026-09-10 ssh_devices.COMMANDS: the access-point tools differ by device generation, observed directly on this estate. U7 Pro `/bin` carries `wifi_list`, `stainfo`, `stamgr -> stainfo` and `ubus`; UDB Pro `/sbin` carries `wstalist -> ubntbox`, `mca-dump -> mca.sh`, `mca-sta`, `amstainfo`, `wpa_cli` and `hostapd -> wpad`. Neither list is the whole device: `tail` and `whoami` are absent from the U7 Pro's `/bin` yet both run there, so every "absent" claim below is scoped to the directory that was listed. The allowlist is overlapping on purpose; an absent tool reports `unknown`.
- 2026-09-10 `/var/log/messages` exists on both generations and `syslog_tail` is verified against both. On an access point serving clients it carries the record no controller API has: UniFi's station tracker (`stahtd`) emits one `STA_ASSOC_TRACKER` JSON object per attempt, with `event_type` (association, success, soft failure, failure), `auth_failures` and `wpa_auth_failures`, `auth_rssi` and `avg_rssi`, per-stage deltas (`auth_delta`, `assoc_delta`, `wpa_auth_delta`, `ip_delta`), `ip_assign_type`, `dns_resp_seen`, and the 802.11 `disassoc_reason` / `deauth_reason`. Parsing those lines into per-client attempts is the next piece of work and would give the Wi-Fi join view its missing half. Note the two logs are not alike: an unadopted device's log is all `ace_reporter.reporter_fail()` and carries no wireless events at all, so a parser must not read "no attempts" as "no failures".
- 2026-09-10 still unverified: `board_info`, `system_cfg`, `mgmt_cfg`, `mca_info`, `stainfo`, `wstalist`, `mca_dump`. `_truncate` keeps the first `MAX_OUTPUT_BYTES`, which is the wrong half for a log; `syslog_tail` is bounded at 200 lines so it does not bite today, but a future log-shaped command would want tail-truncation instead.
- 2026-09-10 `ips_block_log`: run it once from the Device SSH card against the gateway and confirm the projected JSON lines parse (`JSON.stringify` inside the gateway's legacy `mongo` shell has not been exercised; `Number(d.time)` on a NumberLong and `String(d._id)` on an ObjectId are the two conversions to check). Flip `verified` and add the captured shape to the contract doc.
- 2026-09-10 Threat Management: confirm in the UniFi UI (Settings, Security) that the address exemptions `ips_config` reported are deliberate. The Home Assistant server's own address was on the allowlist on the verified gateway, which silences every signature for it in both directions; if it was added to quiet false positives, record that under decisions.md.
- 2026-09-09 Device SSH: confirm which UniFi device types in this estate honor controller-pushed SSH keys, and whether the key survives a device reboot. Ubiquiti's documentation says support varies by device architecture and firmware, and help.ui.com is not fetchable from this environment, so this was not verified against a primary artifact.

## Deferred work

- 2026-09-08 UniFi diagnostics sibling integration: not created. Port profiles and effective native/tagged VLAN, device Network Override, the inform URL a device holds, STUN 3478 state, Mesh Parent, association tables, spectrum occupancy and DHCP leases have no route in the Network API at v10.4.57 (checked against the saved OpenAPI: `Port overview` carries connector, idx, maxSpeedMbps, poe, speedMbps, state only; `Adopted device details` carries no override or inform field; `Device uplink interface overview` carries deviceId only; `Wireless radio overview` carries the device's own channel, width, band and standard). All of it depends on read-only SSH whose command output has not been verified against real hardware, and the sibling's name is unconfirmed.
- 2026-12-12 NTP client and sync source: a chrony emitter (`chronyc -c clients` and `chronyc -c tracking`, diffed per interval) sending RFC 5424 events to the Probe syslog receiver, with new NTP client addresses matched against the network inventory and stratum or offset changes raised as findings. Depends on the `ha_app_chrony` fork; see `reports/ntp-daemon-comparison-2026-12-12.md`. Not started.
- 2026-12-12 NTP redirect enforcement belongs on the UniFi gateway, not the Probe or the HA host: the host is not the router for the 192.168 networks, so a nat rule there sees only traffic already addressed to it. The Probe firewall also writes only the filter `INPUT` chain `HA_SOC_RULES`. A read-only HA SOC check that the UniFi destination NAT rule for UDP 123 exists and is enabled would be the useful follow-up; the UniFi Network API contract (`UNIFI-LOCAL-API-CONTRACT.md`) has no NAT endpoint today.
- 2026-09-11 SFTP logins into the audit chain: sshd logs "Accepted publickey for root from <ip> ... <fingerprint>" and refusals to the app log; a reader of that log (the Logs tab's Supervisor gateway, or the external audit ingest from inside the app) could turn them into `terminal_sftp_login` records. Not started.
- 2026-09-11 Terminal transcript hash into the audit chain: the app writes `{id, started, ended, bytes, sha256}` to `/data/sessions/index.jsonl` at session end; wiring it through `ha_soc.ingest_audit` (per-source secret, hash-chained) would put the transcript hash beside the `terminal_session_close` record. The app would need to keep its own chain head; not started.
- 2026-09-11 Terminal `core` and `addon` targets: need `docker_api` on the app (rating 1) and Protection Mode off, plus ttyd `-a` URL arguments to the wrapper (unverified); a privilege decision on its own.
- 2026-09-11 Terminal palette override in Settings: the theme follows HA's variables; a manual palette is not built.
- 2026-09-12 Terminal bundled font: the font picker offers only families installed on the viewing machine. Shipping JetBrains Mono (OFL) as a woff2 inside the panel bundle would make every browser render the same glyphs; about 100 KB per weight on a 700 KB bundle. Not done.
- 2026-09-10 Syslog receiver for the console's threat events: the gateway persists no Suricata signature detail anywhere readable (UNIFI-LOCAL-API-CONTRACT.md, "Where alerts go"), and `unifi-core` holds `syslog_sender_settings`, so remote syslog from the console is the only path to the full record. Needs a receiver (HA SOC exports syslog today and receives none), a check in the UI of which event classes and formats the console forwards on this release, and a decision on whether the receiver lives in the Probe add-on. Not started.
- 2026-09-10 Cross-boundary detection rules: once the block log is verified, correlate its sources with the audit chain's `login_fail` addresses (an edge attacker that still reached the login form) and the reverse (a brute-force source the gateway never blocked). Depends on the block log being read on a schedule rather than by hand, which it is not yet.
- 2026-09-08 Pre-flight validator rules 1 and 2 (uplink native VLAN changed without a matching Network Override; infrastructure device on an Edge-mode port profile): blocked on the same SSH collection. Rule 3 is blocked instead on a policy evaluation engine and per-network subnets; see decisions.md.
- 2026-09-03 health.py `_async_finalize_check`: the WS dismiss handler in websocket_api.py does not yet delete the Repairs issue directly; until it does, the sweep-side delete is what clears a dismissed finding's issue, at most one sweep interval later.
- 2026-09-03 config_hygiene.py `_trigger_entity_ids`: device triggers are out of scope because `entity_id` exposure is not reliable across targeted core versions; revisit when the minimum core version guarantees it.
- 2026-09-03 CI minimum-version job (test.yml): decision D-16 chose "test only the pinned latest harness" as a safe default until a minimum-version job is decided; that decision is still open (work plan section 7).
- 2026-09-03 Signed pre-built Probe image: recorded on 2026-08-30 as not implemented; moving to Cosign-signed pre-built images via the official builder actions and an `image:` key remains an option if the locally built mode is ever abandoned (work item 2.5).

No TODO or FIXME comments remained in the integration, frontend, probe, scripts, workflow, or test sources as of 2026-09-03.

- 2026-09-22 Terminal mobile key bar: a row of Ctrl, Esc, Tab, arrow and
  pipe/redirect keys above the on-screen keyboard for phones and tablets,
  where those keys are hard or impossible to reach. Not started.
- 2026-09-22 Terminal phase 4 and the one-shot `busybox httpd` listener
  (run mode, transcript download) are now built end to end (backend,
  frontend, CI list updates; see `docs/TERMINAL-DESIGN.md`), but none of it
  has run against a real Supervisor or a built image in this pass:
  - `busybox httpd` on this base image compiling with the `httpd` applet
    (a `security.yml` assertion was added; not run).
  - The `/cgi-bin/run` and `/cgi-bin/transcript` scripts against a live
    app: basic auth enforcement, a run's recorded index line, a
    transcript's `X-Sha256` against what `async_transcript` recomputes.
  - OSC 133 marks against a live shell: `A` and `C` firing once per
    prompt/command, and "Copy last output" bounding the right rows after a
    multi-line or screen-scrolling command.
  - The `/config` root symlink attempt in the start script (expected to
    hit the same AppArmor denial the 2026-09-10 note already recorded and
    fall through to `$HA_CONFIG`, not re-verified against a built image).
  - `supervisor-api`, `corelog`, `suplog`, `hostlog` and `applog` assume
    `ha core logs`, `ha supervisor logs`, `ha host logs` and `ha apps logs
    <slug>` subcommands exist with those exact names, based on the one
    example DOCS.md already documented; not run against a real Supervisor
    CLI.

## Network inventory (2026-11-23)

Left open when the ten phases of `NETWORK-INVENTORY-DESIGN.md` were built.

- Panel text is not translatable. Measured 2026-11-23: the panel source has
  34 TypeScript files, 16 of them views, and no call to `hass.localize`;
  `translations/en.json` holds 83 strings, all for the config flow, options,
  entities, Repairs issues and services. Every string the panel shows,
  including all inventory text, is English in the TypeScript. Translating
  the panel is its own project and was not started.
- Unexpected DHCP server probe (`network_rogue_dhcp`): waits on the owner's
  decision, open decision 3 in the design.
- Integration-side vendor table from the IEEE registry: waits on a download
  and a size decision.
- mDNS names: no verified way to read core's zeroconf cache without sending
  queries.
- Suggested merge and reset inventory (phase 1), a device detail page, a
  control for the netscan port list and concurrency, and a posture score
  term for network detections (open decision 1).
- A finding when the record cap is reached, and one when the Probe and the
  UniFi controller disagree about a device.
- Not verified on a real install: everything. The list per phase is under
  each "What phase N built" heading in the design.
- From the Vedetta comparison, outside this feature: an OpenSSF Scorecard
  workflow. Signed Probe images are already listed above as deferred.

## Workflow review against the live install (2026-12-30)

Found while reading the live install (2026.12.27.1) through the WebSocket API. The grouped priority queue and the kiosk pickers shipped with this review; the rest is open.

- Detections of one condition are stored once per occurrence: 13 open `audit_cap_eviction` rows and 23 `brute_force_ip` rows for one address. Raise `recurrence_count` on the open row instead of adding a row.
- A detection title can show a raw user id (`mass_entity_burst`); resolve it to the account name when the detection is written.
- A brute-force detection whose address belongs to a kiosk or a known inventory device should say so and link to the device; on the live install the address was a kiosk tablet.
- Tabs do not accept a filter from a link, apart from the Network clients table. The queue opens the right tab but not the right rows; add a filter to `ha-soc-navigate` for the scanner, Network Devices and Entity Reliability tabs.
- Network Security findings (38 broad firewall policies on the live install, none with a decision) are not in the priority queue because they need a live UniFi read. Cache the last findings in the store so the queue can count them.
- Findings have no bulk status change. 28 medium code findings of a few patterns each need one click and one note per row.
- 34 of 64 inventory devices were unreviewed and none acknowledged; offer "acknowledge all on this network" after the learning period.
- The audit log is 92 percent `service_call` records by size, which is what evicts the rest. Offer a per-category retention or a sampling choice in Settings, and say so in the eviction detection.
- A configured connector that cannot be reached (Technitium on the live install) shows only on its own tab; add it to the queue.
- Kiosks: a kiosk made before the pickers can have a duplicate account (`kitchen-kiosk` next to `Kitchen Kiosk`). Offer to move a kiosk to another account and to deactivate the leftover one.
- Kiosks: UniFi's fixed-IP flag is not read. Read it where the API offers it, so the address warning is a fact and not advice.
- Manifest: `categories` and `connectivity` are missing (hassfest warns, the HACS action warns), and the README has no Marketplace exclude markers.
- Entities: three sensor classes implement `async_added_to_hass` without `async_entity_id_changed`; the fallback ends in 2027.11.
- `supervisor_api.py` still mentions `hassio.const.DATA_COMPONENT`; confirm the import is only the fallback path.
