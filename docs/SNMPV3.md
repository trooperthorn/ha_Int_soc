# SNMPv3 monitoring export

HA SOC can run a Net-SNMP agent inside the optional Probe add-on. This is a
valid way to feed SolarWinds and other monitoring/observability platforms
because the Probe shares the Home Assistant host's network namespace. It is
not implemented in the Core integration: a Home Assistant integration cannot
bind a host socket or observe host interfaces from its own container.

## Security contract

- Disabled by default.
- SNMPv3 USM AuthPriv only: HMAC-SHA-256 authentication and AES-128 privacy.
- Read-only `rouser`; no `rwuser`, community string, SNMPv1/v2c, or SET access.
- Exact assigned listener IP and explicit port. Core rejects wildcard,
  multicast, IPv6 link-local and zone-scoped addresses, and an address that no
  host interface carries according to Home Assistant's adapter list (reloaded
  once on a miss on core 2026.12 and later). The Probe revalidates before it
  binds and names the check that failed.
- Authentication and privacy passphrases must be different, 20-128 characters,
  and are stored in HA SOC's private atomic secret store. The authenticated
  Probe receives them only for a configuration generation it has not yet
  evaluated. A generation the Probe rejects is fetched again on a backoff
  (30 seconds, doubling to 5 minutes), not on every poll, so a transient cause
  such as an address not yet assigned after boot clears on its own.
- Net-SNMP consumes the temporary `createUser` record (mode 0660, owner
  `root`, group `ha_soc_snmp`) at startup and persists engine-localized keys
  in the Probe's private `/data` volume. The plaintext record is removed again
  if snmpd fails to start. Disabling the service stops snmpd and deletes that
  localized identity. The daemon has a dedicated `ha_soc_snmp` account, so the
  unprivileged port scanner cannot read its key database, and it starts with
  an empty environment, so it does not hold the add-on's Supervisor token.
- The Probe reports its SNMP state on every change and at least every five
  minutes. The panel marks a report older than eleven minutes as stale, and a
  report about an earlier configuration than the saved one as pending, instead
  of presenting either as current.
- The VACM view contains only the system, interface, selected storage/processor,
  and UCD CPU/memory subtrees. Process and installed-software tables are not
  exposed.
- Restrict UDP/161 (or the selected port) to monitoring sources with a VLAN ACL
  or upstream firewall. AuthPriv protects the SNMP payload, but source filtering
  still reduces attack surface and discovery noise.

The protocol basis is SNMPv3 USM ([RFC 3414](https://www.rfc-editor.org/rfc/rfc3414)),
HMAC-SHA-2 for USM ([RFC 7860](https://www.rfc-editor.org/rfc/rfc7860)), and
AES-CFB-128 privacy ([RFC 3826](https://www.rfc-editor.org/rfc/rfc3826)). Net-SNMP's
agent configuration behavior is documented in its
[`snmpd.conf` manual](https://www.net-snmp.org/docs/man/snmpd.conf.html).

## Exposed MIB objects

Table objects require an instance suffix: `.ifIndex` for IF-MIB rows and
`.hrStorageIndex` for HOST-RESOURCES rows. Scalars require `.0`.

| Purpose | Object | OID / calculation |
| --- | --- | --- |
| Interface identity | `ifName`, `ifAlias` | `.1.3.6.1.2.1.31.1.1.1.1.<ifIndex>`, `.18.<ifIndex>` |
| State and speed | `ifAdminStatus`, `ifOperStatus`, `ifHighSpeed` | `.1.3.6.1.2.1.2.2.1.7/.8.<ifIndex>`, `.1.3.6.1.2.1.31.1.1.1.15.<ifIndex>` |
| Errors/discards | `ifInDiscards`, `ifInErrors`, `ifOutDiscards`, `ifOutErrors` | `.1.3.6.1.2.1.2.2.1.13/.14/.19/.20.<ifIndex>` |
| 64-bit input | `ifHCInOctets`, `ifHCInUcastPkts`, `ifHCInMulticastPkts`, `ifHCInBroadcastPkts` | `.1.3.6.1.2.1.31.1.1.1.6/.7/.8/.9.<ifIndex>` |
| 64-bit output | `ifHCOutOctets`, `ifHCOutUcastPkts`, `ifHCOutMulticastPkts`, `ifHCOutBroadcastPkts` | `.1.3.6.1.2.1.31.1.1.1.10/.11/.12/.13.<ifIndex>` |
| Counter reset detection | `ifCounterDiscontinuityTime` | `.1.3.6.1.2.1.31.1.1.1.19.<ifIndex>` |
| Processor | `hrProcessorLoad` | `.1.3.6.1.2.1.25.3.3.1.2.<index>` |
| Memory, KiB | `memTotalReal`, `memAvailReal` | `.1.3.6.1.4.1.2021.4.5.0`, `.1.3.6.1.4.1.2021.4.6.0` |
| CPU raw ticks | `ssCpuRawIdle` | `.1.3.6.1.4.1.2021.11.53.0` |
| Storage row | `hrStorageIndex` through `hrStorageAllocationFailures` | `.1.3.6.1.2.1.25.2.3.1.1` through `.7`, each with `.<hrStorageIndex>` |

The IF-MIB definitions and counter behavior come from
[RFC 2863](https://www.rfc-editor.org/rfc/rfc2863). The HC values are cumulative
`Counter64` objects, not bandwidth. A collector calculates traffic rate from
the delta between polls, rejects a sample when `ifCounterDiscontinuityTime`
changes, and compares the result with `ifHighSpeed` (in units of 1,000,000
bits/second).

The storage calculation is defined by
[HOST-RESOURCES-MIB / RFC 2790](https://www.rfc-editor.org/rfc/rfc2790):

```text
capacity_bytes = hrStorageAllocationUnits * hrStorageSize
used_bytes     = hrStorageAllocationUnits * hrStorageUsed
capacity_GiB   = capacity_bytes / 1024^3
capacity_GB    = capacity_bytes / 1000^3
```

Do not divide `hrStorageSize` by 1024 on its own. Net-SNMP may increase the
allocation-unit size so large filesystems remain representable in the MIB's
32-bit integer. Binary or decimal display is a collector/UI choice after byte
calculation, not an ambiguity in the MIB.

`memTotalReal`, `memAvailReal`, and the `ssCpu*` family are Net-SNMP's UCD-SNMP
enterprise objects, not IETF-standard MIB objects. Net-SNMP marks `ssCpuIdle`
`.1.3.6.1.4.1.2021.11.11.0` deprecated; use `ssCpuRawIdle` deltas or
`hrProcessorLoad`. See the [Net-SNMP UCD object reference](https://www.net-snmp.org/docs/mibs/ucdavis.html).

## Scope boundary

- IF-MIB values describe the Home Assistant host's actual interfaces because
  the Probe uses `host_network: true`.
- Kernel CPU and memory sources are shared with the host, but must still be
  verified on the deployed HAOS/Supervisor version.
- `hrStorageTable` describes filesystems mounted into the Probe container. It
  must not be presented as complete HAOS host-volume inventory. Expanding that
  scope would require another host mount or namespace privilege and is deferred
  until its security benefit justifies that access.
- No custom/private HA SOC MIB is shipped in this phase. Every exposed object is
  from an existing standard or Net-SNMP-provided MIB.

## Configure and validate

In HA SOC **Settings → SNMPv3 Telemetry**, enter the exact Home Assistant IP,
port, security name, and two distinct passphrases, then enable the service.
Use the same security parameters in the monitoring platform.

From a trusted management host with Net-SNMP tools:

```sh
snmpget -v3 -l authPriv -u solarwinds_sem -a SHA-256 -A 'AUTH_PASSPHRASE' \
  -x AES -X 'PRIV_PASSPHRASE' 192.168.30.3 1.3.6.1.2.1.1.3.0

snmpwalk -v3 -l authPriv -u solarwinds_sem -a SHA-256 -A 'AUTH_PASSPHRASE' \
  -x AES -X 'PRIV_PASSPHRASE' 192.168.30.3 1.3.6.1.2.1.31.1.1
```

Negative tests are required before treating deployment as complete:

1. SNMPv1 and SNMPv2c/community queries time out.
2. SNMPv3 `authNoPriv` and `noAuthNoPriv` queries fail.
3. A valid AuthPriv GET succeeds from the management VLAN.
4. The same GET is blocked from an unapproved VLAN by the network ACL.
5. A SET request fails, and a walk outside the documented VACM subtrees is denied.
6. After disabling the feature, UDP/161 no longer appears at the configured IP.
7. After restarting the Probe add-on with the feature enabled, the AuthPriv GET
   from step 3 still succeeds without saving the settings again.

These are live-environment checks; CI can prove configuration generation,
credential masking, script policy, and package/build behavior, but cannot prove
your VLAN ACL or the deployed HAOS namespace view.

## Agent and wire facts

These facts were moved out of `snmp.py` and the Probe's SNMP service script; the security contract above remains the authority on what is allowed.

| Fact | Verified |
| --- | --- |
| `SNMP_USERNAME_PATTERN` allows 1 to 32 characters from letters, digits, dot, dash, and underscore. `SNMP_PASSPHRASE_PATTERN` allows 20 to 128 characters from letters, digits, and `. _ ~ ! @ $ % ^ & * + = : , -`. The safe-token charset keeps values unambiguous in `snmpd.conf` and prevents shell or config-language injection at the Probe boundary. | Verified (code) |
| Twenty characters exceeds Net-SNMP's eight-character protocol minimum. | Verified (Net-SNMP documentation) |
| The authentication protocol is SHA-256 and the privacy protocol AES-128. | Verified (code) |
| The Probe response carries a `generation` token, the sha256 of the canonical JSON of the material, so the Probe can detect configuration changes. An unchanged poll response (same `generation`) contains no credentials; a changed generation carries `listen_address`, `port`, `username`, `auth_passphrase`, and `priv_passphrase`, which must differ from each other and satisfy the shape checks in the script. Steady-state polling returns only `enabled` and `generation`. | Verified (code) |
| Net-SNMP consumes the `createUser <user> SHA-256 "<auth>" AES "<priv>"` directive in `persistent/snmpd.conf` at startup and rewrites the file with engine-localized keys; plaintext passphrases exist only in that mode-0660 `root:ha_soc_snmp` file during the one initialization window, and the supervisor deletes it again if snmpd fails to start. | Verified (Net-SNMP documentation and code) |
| snmpd drops to the `ha_soc_snmp` account after opening the listener (`agentuser` / `agentgroup`); its persistent directory must remain writable by that account so engine boots and time and localized USM keys survive a clean shutdown. snmpd itself chowns the persistent directory to `ha_soc_snmp` at every start, before the privilege drop, and the dropped daemon rewrites `persistent/snmpd.conf` as a `ha_soc_snmp`-owned mode-0600 file. The Probe's root supervisor holds no `dac_override`, `dac_read_search` or `fowner`, so before every start, rewrite and delete it hands the directory back to `root:ha_soc_snmp` 0770 and each file to `root:ha_soc_snmp` 0660 with `chown`. Without that, the next start could not read the localized store (Net-SNMP skips an unreadable configuration file without logging it, so the agent came up with no USM user, a new engine ID and `snmpEngineBoots` 1), and a credential change or disable could not replace or delete it. A symlink, hard link or other non-regular file in the store is removed, never chowned through. Releases through 2026.12.06.3 reclaimed only the directory, and only when the supervisor started, so a restart left the agent without its user, and snmpd then rewrote the store without it. A store with neither a `usmUser` line (Net-SNMP's `usm_save_user` token) nor the `createUser` record is therefore never started from: the supervisor fetches the credentials again and recreates the user, which also repairs an install that update left in that state. | Verified (Net-SNMP source `agent/snmpd.c`, `read_config.c` and `snmplib/snmpusm.c`; reproduced with the earlier script and fixed, in a WSL smoke test whose stand-in snmpd performs the same chown, privilege drop and store rewrite under the profile's capability set; not yet repeated on a live Probe) |
| After its privilege drop snmpd runs as `ha_soc_snmp`, and signalling a process of another uid needs `CAP_KILL`, which the AppArmor profile grants for that reason. The supervisor tests liveness by reading `/proc/<pid>/comm` and the state in `/proc/<pid>/stat`, never with `kill -0`: releases through 2026.12.06.3 read the `EPERM` from `kill -0` as "exited" and then waited on the live daemon forever, so the supervisor stopped polling one second after its first start and never applied a disable, rotation or status report again. | Verified (observed on a live install, one poll per container lifetime; reproduced and fixed in the WSL smoke test; the AppArmor denial itself was not read from the host journal) |
| Net-SNMP's persistent-store checkpoint (`read_config_store`) runs repeatedly while `snmpd` is already running as the dropped `ha_soc_snmp` account, not only once at startup while still root. Unix requires the executable bit on *every* path component to open a file beneath it, so `PERSIST_DIR`'s own 0770 grant is unreachable by that account unless its parent, `STATE_DIR` (`/data/ha_soc_snmp`), also grants the `ha_soc_snmp` group traversal. Releases through 2026.09.16 left `STATE_DIR` at mode 0700 owned `root:root`, so every checkpoint after the privilege drop failed at that traversal step and logged the misleading pair `Failed to create the persistent directory for /data/ha_soc_snmp/persistent/snmpd.conf` / `read_config_store open failure on /data/ha_soc_snmp/persistent/snmpd.conf` on a loop — the message names the full file path, not the directory that actually blocked access, and `PERSIST_DIR` and the file themselves were never the problem. Reproduced and fixed in a disposable Alpine/Net-SNMP 5.9.4 container with no AppArmor confinement applied, which also rules out the profile's capability set as a factor: the failure is pure DAC, present and absent purely as a function of `STATE_DIR`'s permission bits. The script now also chowns `STATE_DIR` to `root:ha_soc_snmp` and sets it 0710 (group execute-only, no read/list) so the dropped account can traverse into it without gaining any broader access. | Verified (reproduced and fixed in a throwaway container; Net-SNMP source, `read_config.c`) |
| The read-only view (`haSocReadOnly`) covers system (`.1.3.6.1.2.1.1`), interfaces (`.2.1.2` and ifXTable `.2.1.31.1.1`), host storage and processor load (`.2.1.25.2`, `.2.1.25.3.3`), and UCD memory and load (`.4.1.2021.4`, `.4.1.2021.11`); `rouser <name> priv` requires AuthPriv. | Verified (code) |
| The listen address must be an address actually assigned in the shared host network namespace, never 0.0.0.0 or `::`. Core rejects hostnames, URLs, wildcard, multicast, IPv6 link-local and zone-scoped addresses, and, when saving, an address missing from Home Assistant's adapter list; when that list cannot be read, the save goes through and the Probe's own check decides. The Probe revalidates against `ip -o addr show` and reports which check failed. | Verified (code and unit tests; the adapter-list check was not exercised against a live host) |
| The Probe's SNMP config poll period is 30 seconds. | Verified (code) |
| Kernel CPU and memory sources are shared with the host on the deployed HAOS or Supervisor version. | Unverified (see Scope boundary) |
