# Threat Model

## Scope and assets

Assets are Home Assistant accounts/tokens, HA SOC configuration and secrets,
UniFi/Pi-hole API keys and telemetry, Protect metadata, the host/probe Docker
boundary, audit-chain evidence, and availability of automations/security
monitoring. Trust boundaries are: browser to HA WebSocket; HA core/shared
integration process; HA to local controller APIs; HA to probe/Docker; HA to
NVD/GitHub; HA to YubiCloud when touch codes are used; and HA to the SIEM.

## Principal threats and controls

| Threat | Impact | Implemented controls | Residual action |
|---|---|---|---|
| Non-owner admin changes an owner/admin target | privilege loss/takeover | server-side target classification; owner-only gates; owner deactivation refusal | retain regression tests and owner MFA |
| Stolen password, or a password and an intercepted 6-digit code | account takeover | core's authenticator app; optional YubiKey touch, code reuse refusal and lockout; HIGH detection on repeated wrong codes; removal of a factor detected | require a key for administrators; avoid core's `notify` MFA module, which the guard does not cover |
| YubiCloud unreachable or blocked by an attacker on the network path | sign-in with the password and 6-digit code alone | signed and verified replies; HIGH detection for each such sign-in | accepted: availability was chosen over strictness (see `decisions.md`) |
| HA SOC not loaded, failed or removed | YubiKey, reuse and lockout checks absent | core still requires the 6-digit code; never password alone | keep HA SOC's setup errors visible; restart windows remain |
| Deliberate wrong codes by someone who knows the password | that user's code entry stays locked under `enforced` | existing sessions unaffected; attempts during a lockout do not extend it; owner reset; HIGH detection | change the password |
| API key exfiltration by redirect/log/error | controller compromise | secret store, redaction, masked representation, redirects disabled, bounded errors | verified TLS and key rotation |
| Undocumented/private UniFi calls drift | false data or unexpected mutation | versioned read-only Local API contract tests | re-verify on controller upgrade |
| A tool's forwarded audit history is edited, truncated, or forged | evidence loss for a panel programming session | Supervisor-context caller, per-source pinned secret, per-source chain head, break/gap/rewrite recorded in HA SOC's chain and raised as a HIGH detection | review the source's own log against HA SOC's copy; rotate the source secret |
| Malicious probe resource JSON reaches shell/Docker | command/option injection or host DoS | strict jq schema/slug/ranges, last-known-good state, canonical Docker JSON | isolate add-on, review Docker privilege |
| Audit deletion, rollback, queue exhaustion, or SIEM outage | evidence loss | hash chain, mirrored head, Repairs issue, local-first flush, bounded queue, retry/status/gap detection | SIEM alerts, retention, evidence export, capacity test |
| HTTP/plaintext Syslog or unverified certificates | interception/tampering | visible findings/warnings; no forced migration | complete certificate plan and segmentation |
| Malicious integration in shared HA process | secret/data theft | advisory static scanner and provenance findings | allowlist/review code; isolate high-risk workloads |
| Dependency or CI compromise | shipped vulnerable code | lockfile, pinned Actions, CodeQL, npm audit, Bandit, ShellCheck, Dependabot, owner review | enable vulnerability alerts; add signed releases/SBOM/provenance |
| A LAN device sets its own MAC, hostname, banner and certificate | misleading inventory, stored-text injection | every such string length-bounded at ingest and rendered as text; certificate DER bounded to 8,192 bytes and parsed in the executor with failures mapped to unreadable; none used in an access decision | none planned |
| A device clones an acknowledged device's MAC | the clone inherits the owner's verdict and raises no new-device detection | `network_identity_shift` when ports and certificate change together or the MAC answers at two addresses; port and certificate change detections | weak by design: a clone that matches ports and never overlaps the original is not seen. 802.1X is the real control and is out of scope |
| Alert flooding by MAC rotation | detection table filled, real alert buried | `network_device_burst` collapses new devices past the hourly threshold; 4,096 record cap that evicts only records the owner never touched | the cap being reached is recorded (`cap_reached_at`) and shown in the tab, but raises no finding yet |
| Compromised Probe or UniFi controller fabricates or hides devices | false inventory, missed device | Probe reports authenticated by Supervisor context and pinned secret; the two sources are shown per device, so a device only one of them reports is visible as such | no cross-check raises a finding when the sources disagree |
| Inventory read by a non-owner | a map of the house: devices, addresses, names, open ports | private Store file `ha_soc.inventory`; every `ha_soc/inventory/*` command owner-only server-side; detections carry the device id only; sensors are counts with no attributes; bus events off by default and without addresses unless a second switch is on; diagnostics carry counts only; export is owner-only and audited as a privileged read | an exported file is outside HA SOC's control once downloaded |
| A changed access file, or a device that takes a kiosk's address | account changes, passwordless sign-in as the kiosk account | owner-only review and apply bound to a digest; owner and administrator rights out of reach; one exact private address per local-only, non-administrator account | DHCP reservation and a separate kiosk network; password sign-in for the kiosk app |
| Availability attack or response amplification | HA/SIEM degradation | time/body/fan-out/queue bounds, cancellation-safe lifecycle, rate-conscious polling | load/failure drills and monitoring |

## Mechanism notes

### Cross-integration extraction rules (work plan item SEC-5)

Home Assistant has no process isolation between integrations: any
integration can enumerate every config entry, open any file the Core
process can read, and reach into any other integration's `hass.data`. The
static scanner's extraction rules (`scanner.py`) flag the patterns that
boundary-lessness enables, feeding the "Malicious integration in shared HA
process" row above.

All four rules only see what is statically visible in one file's AST. A
target held in a variable, a constant imported from another module, an
f-string, or a subclass wrapper is invisible to them, and each rule's
docstring names that evasion avenue. They honor a scoped, visible
acknowledgment marker (`scanner.py::_apply_allow_marker`) so a deliberate,
documented cross-integration read can be recorded as acknowledged in the
findings table instead of ringing as an open alarm forever. HA SOC's own
code must pass all four rules with zero open findings (SEC-4/SEC-5), and
nothing in the rules special-cases the `ha_soc` domain string: the rules'
precise definitions are what its legitimate reads pass through.

### Unused-install checks as a data source

The unused-install checks (unused_installs.py) add three local reads: directory names under custom_components/, the first 8 MB of each dashboard resource file under www/ (regex only, realpath-anchored), and, only when the owner enables the YAML dashboard scan, YAML-mode dashboard files through core's loader. The last read resolves secrets in memory; the walker keeps only `type` string values. Nothing is written and nothing leaves the instance. Boundary reasoning is in security.md under boundary-widening checks.

### Where the rest of the mechanism reasoning lives

The full reasoning behind every row of the threat table (gating tiers, secret handling, redaction rules, audit chain integrity, the add-on's treatment of Core as hostile, scanner rule evasion notes) is in `security.md`; the two notes here are kept because other documents cite them by this location.

### Firewall control access gating (decision D-4)

`websocket_api.py`'s firewall command handlers read AND write host
`iptables` state via the optional HA SOC Probe add-on's `NET_ADMIN`
capability. See `firewall.py`'s module docstring for the full
test/confirm/revert safety design; every mutating command is audit-logged
since this is the one control in the project that actually changes a host
security setting rather than just reporting on one.

The entire feature is owner-only, status included, regardless of
`access_level`: a firewall change can end with the platform unreachable and
is therefore a takeover primitive, and even the read-only status maps the
attack surface. The panel hides the card from non-owner admins for the same
reason; the server-side gate is what actually enforces it.

### Netscan control access gating

`ws_netscan_status` is owner-only, the same tier and reasoning as firewall
status: netscan is read-only against the network (TCP-connect + the host's
own ARP table only, see security.md's "Netscan capability" section), so it
never risks the platform going unreachable the way a firewall change can,
but the LAN host/port/service/vendor map it produces is itself a
reconnaissance asset, so no account but the owner may even read it. Enabling
netscan and setting its port list/concurrency cap go through the same
owner-only `ha_soc/settings/set` path as every other owner-only setting.

### Network inventory verdicts

"Acknowledged" in the Network Devices tab means the owner recognized this MAC
address once. It does not mean the device is authenticated, and nothing in HA
SOC treats it as an access decision: it only decides which detections a device
can raise. An unacknowledged device raises `network_device_new`; an
acknowledged one raises the change detections instead. A MAC address is chosen
by the device that presents it, so a device that presents an acknowledged MAC
is, to the inventory, that device. See `NETWORK-INVENTORY-DESIGN.md`,
"Threat model additions", and `security.md`, "Network inventory".

### UniFi write-back gating

`ws_network_security_suggestion_apply` writes controller configuration
(disables one Firewall Policy or ACL rule) through a separate write-scoped
API key that exists only when the owner enabled write-back. It is owner-only
regardless of `access_level`, audit-logged on success and failure, re-derives
the finding from a fresh snapshot before acting, and proves the change with a
read-back. The read key is never used for a write. Plan and ignore decisions
are bookkeeping in HA SOC's own store and change nothing on the controller.
Boundary reasoning is in security.md.

### Firewall rule grammar

Every new rule field (ports spec, ICMP type, destination, interface, log,
comment, reject) is allowlisted twice: in Core's schema and again in the
add-on before any iptables argument is built, with the add-on refusing a rule
that needs an extension the host lacks. Comments and log prefixes are single
tokens so the unquoted `-S` replay on revert stays exact. Logging goes to the
host kernel log only, rate-limited, and never leaves the host through HA SOC.

## Assumptions

The HA owner account and host OS/Supervisor are trusted, local DNS/routing are
administratively controlled, controller API keys are scoped read-only where
the platform permits, and clocks are synchronized. Compromise of HA core or
the host defeats most integration-level controls.

Review this model for every new data source, write operation, network listener,
credential, or trust-boundary change and at least annually.
