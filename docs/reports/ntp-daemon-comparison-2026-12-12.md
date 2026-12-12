# NTP daemons and forced NTP for the 192.168 networks

Date: 2026-12-12. Scope: read-only research. No code, host, app, or Pi was
changed. Scanner (`check_stale.py`) on ha_Int_soc at commit 12bc1fb: one
`deprecated` finding (`entity-id-change-optin`) and five `review` findings,
none in files this report touches.

Sources read this session:

- The Pi runbook, `Pi-Config/NTP-GPS-Server-Runbook.md`.
- `hassio-addons/app-chrony` at `main` (release v6.1.0), read through the
  GitHub API: `chrony/config.yaml`, `chrony/Dockerfile`,
  `rootfs/etc/chrony/chrony.conf`, `s6-rc.d/init-chrony/run` and
  `s6-rc.d/chrony/run`.
- In this repository, `ha_soc_probe/DOCS.md` and
  `ha_soc_probe/rootfs/usr/lib/ha_soc/syslog_receiver.py`.

chrony, ntpsec, and ntpd-rs behavior below is taken from their upstream
documentation as known to the author. It was not re-checked against the
installed builds, so every such row is marked unverified until the commands in
the last section are run.

## Current topology

| Tier | Host | Daemon | Serves | Source |
| --- | --- | --- | --- | --- |
| Stratum 1 | Raspberry Pi 3B+, GPS HAT, `10.1.23.45/30` | chrony 4.6.1 (Debian Trixie), gpsd SOCK refclocks, PPS preferred | the 10.x network, including the Windows DC | runbook sections 6 and 10 |
| Stratum 2 | Home Assistant host, `hassio-addons/app-chrony` | chrony 4.8-r7 (Alpine, pinned in the app Dockerfile) | the 192.168.x.x networks, as a host on them | owner statement; package from the Dockerfile |

The Home Assistant host is production and house DNS. It is not the router for
the 192.168 networks: a UniFi gateway is (see "Live findings after install").

## Bottom line

Keep chrony on both tiers. The daemon is not what stops sync status and client
logging; the packaging of the Stratum 2 tier is. The stock app exposes none of
chrony's logging and gives no way to add a directive. The smallest change that
meets all three goals (sync status logged, clients logged, every device forced
onto local time) is a trooperthorn fork of the app, `ha_app_chrony`. The fork
would add logging, a client emitter that feeds HA SOC's syslog receiver, and an
opt-in redirect rule that the app owns and removes when it stops.

## What the stock app does today (verified from its source)

- The generated `chrony.conf` holds `allow all`, one `server` or `pool` line
  per configured source with `iburst`, and `initstepslew 10 <sources>`. It
  has no `log`, `logdir`, `driftfile`, `cmdallow`, `clientloglimit`, or
  `rtcsync`.
- The options schema is `log_level`, `set_system_clock`, `mode`, `ntp_pool`,
  and `ntp_server`. No option accepts extra directives.
- chronyd runs as `chronyd -d`, plus `-x` when `set_system_clock` is false.
  `privileged` is `SYS_TIME`.
- The app publishes `123/udp: 123` through Docker port mapping. It does not set
  `host_network`, and chrony's command port (323) is not published.
- `allow all` answers any address that reaches the mapped port. Today that is
  bounded only by what the host's routing and filter rules let through.

Consequences:

- No tracking, measurement, or statistics files are written, so sync history
  exists only as chronyd's startup lines in the app log.
- The per-client table exists in memory if chrony's default client logging is
  on in this build (unverified). It can be read only with `chronyc` inside the
  container, which on HAOS needs Docker access that the default SSH app does
  not have.
- With `set_system_clock: true`, the app disciplines the host clock while HAOS
  `systemd-timesyncd` is also pointed at the Pi (runbook section 10). Two
  daemons may then steer one clock (unverified on the live host).

## Daemon comparison

| Daemon | GPS/PPS refclock | Sync-status logging | Per-client visibility | Metrics export | Package | Status |
| --- | --- | --- | --- | --- | --- | --- |
| chrony | Yes: SOCK, SHM, PPS; in production on the Pi | `log tracking measurements statistics refclocks` to `logdir`; `chronyc tracking`, `sources`, `sourcestats` | `chronyc clients`: per address, NTP and command packet counts, drops, interval, last seen; `serverstats` for totals | None built in; CSV output (`chronyc -c`) is easy to scrape | Debian 4.6.1, Alpine 4.8-r7 | Refclock and packages verified; logging and client columns unverified on these builds |
| ntpsec | Yes, shares maintainers with gpsd | `statistics loopstats peerstats clockstats` files; `ntpq -c rv` | `ntpq -c mrulist`: most-recently-used client list | `ntpviz` reports; Prometheus only through third-party exporters | Debian 1.2.3 | Package verified (runbook); everything else unverified |
| ntpd-rs | Only from 1.7.2; Trixie ships 1.4.0 | Structured logs, observation socket | Aggregate server counters; no per-client list known | Prometheus through `ntp-metrics-exporter` | Debian 1.4.0 | Package and refclock gap verified (runbook); the rest unverified |
| OpenNTPD | No GPS/PPS on Linux | `ntpctl -s all` for peers and status | None | None | Debian, portable release | Unverified |
| systemd-timesyncd | Client only | `timedatectl timesync-status` | Not a server | None | Part of systemd | Client-only status is well known; listed for completeness |

chrony is the only candidate that already has both a refclock in service here
and a built-in per-client table. ntpsec's `mrulist` is the nearest equal. It
would mean replacing a working Stratum 1 setup that the runbook chose over
ntpsec on purpose (refclock marked faulty on brief signal loss). ntpd-rs is
ruled out on Trixie by its refclock gap.

## Options for the 192.168 tier

| Option | Sync status logged | Clients logged | Enforcement | Cost and risk | Status |
| --- | --- | --- | --- | --- | --- |
| A. Fork to `ha_app_chrony` (recommended) | Yes, `log` directive under `/data` | Yes, emitter from `chronyc -c clients` to the app log and syslog | The app installs and removes its own redirect chain | New repository to maintain; the rebase on upstream is small (five files) | Design; nothing built |
| B. Redirect straight to the Pi and retire the HA tier | Yes, on the Pi | Yes, on the Pi | Host DNAT to `10.1.23.45` | The Pi needs `allow` lines for every 192.168 subnet; no local fallback when the Pi or its link is down; all LAN traffic rides the Pi's USB Ethernet | Design |
| C. Keep the stock app, log at netfilter | No | Partly: addresses that hit the redirect, not chrony's view | Host DNAT or REDIRECT | Cannot report stratum or offset; still needs a persistent host rule | Design |

### The fork in detail (option A)

- `host_network: true`. chrony then binds the host's interfaces directly, a
  plain `REDIRECT --to-ports 123` reaches it, and replies leave from the
  address the client asked.
- Reasoned, not observed: a custom nat `PREROUTING` DNAT or REDIRECT ends nat
  traversal for that packet before Docker's `DOCKER` chain DNAT. A redirect
  therefore cannot reliably reach a port-mapped container. This needs
  confirming on the host with `iptables -t nat -S` or `nft list ruleset`.
- chrony.conf additions: `driftfile /data/chrony.drift`, `logdir /data/log`,
  `log tracking measurements statistics`, an explicit `clientloglimit`, and
  `cmdallow 127.0.0.1` with `bindcmdaddress 127.0.0.1` so the emitter can query
  locally.
- An `allow` list option, defaulting to the 192.168 subnets, in place of
  `allow all`.
- An emitter service, a second s6 service in the container, runs on an
  interval (one minute is plenty):
  - it runs `chronyc -c tracking` and `chronyc -c clients`;
  - it compares the client set with the previous run and logs only new
    clients, clients not seen for a configured age, and changes in stratum,
    leap status, or an offset over a threshold;
  - it writes each event to the app log and, when a syslog target is
    configured, as RFC 5424 to the HA SOC Probe receiver.
- An `enforce_interfaces` option, empty by default, needs `NET_ADMIN`. When
  set, the app creates one named nat chain with a single jump from
  `PREROUTING`, and that chain redirects UDP 123 arriving on the listed
  interfaces. The Pi link stays out of the list so the Stratum 2 tier can still
  reach its upstream. The app removes the chain and jump in its finish script.
  Stopping the app is the rollback. App start is the persistence, so the rule
  does not depend on how HAOS persists custom netfilter rules (unverified).
- `set_system_clock` stays available. The operations doc must say that exactly
  one of the app or HAOS NTP disciplines the host clock.
- Security rating cost: `host_network` and `NET_ADMIN` each lower the app's
  rating. The rating math is in the apps reference section 1.10, and a later
  build should record the resulting number.

## Enforcement design

Layer the controls so that each one catches what the others miss:

1. Redirect: UDP 123 from the 192.168 networks goes to the Home Assistant
   host's chrony, whatever destination the device asked for. This catches
   hard-coded IP addresses, the main IoT failure. The rule must live on the
   device that routes those networks, which is the UniFi gateway, as a
   destination NAT rule to `192.168.30.3:123` that excludes the host's own
   address as a source. The app's `enforce_interfaces` option only helps
   when the host itself is the router, which it is not here.
2. DHCP option 42 pointing at the host's address on each network, set on
   whichever service hands out leases (unverified; likely the UniFi gateway).
3. Technitium DNS overrides that resolve `pool.ntp.org`, `*.pool.ntp.org`,
   `time.google.com`, `time.windows.com`, `time.apple.com`, and
   `time.cloudflare.com` to the host. These are cosmetic once the redirect
   exists, but they keep a device's own logs honest.
4. Optional: block TCP 4460 (NTS-KE) outbound from the IoT networks. NTS
   clients then fail closed instead of slipping past the redirect, so test
   them before blocking.

Each of these is a production change. Before applying one, write the rollback
down (disable or delete the UniFi NAT rule; remove the DHCP option; delete the
DNS records), and get the owner's explicit agreement. The boot line is never
touched.

## Live findings after install

Read on 2026-12-12 through the Home Assistant WebSocket API (Supervisor proxy
and the HA SOC container-log command), after `ha_app_chrony` 2026.12.12.2 was
installed. Read-only except where stated.

- The app runs as `dbe02451_chrony` with rating 3, `host_network`, and
  `SYS_TIME` plus `NET_ADMIN`. It selects the Pi within about ten seconds of
  starting, and the emitter reports stratum 2, leap Normal, offset under 1 ms.
- `set_system_clock` had been turned on while HAOS `use_ntp` was also on. It
  was set back to `false` with the owner's agreement, so only HAOS disciplines
  the host clock. The drift file saved during the overlap read -10.6 ppm on the
  next start, against -0.3 ppm before; chronyd re-learns it.
- Host interfaces: `enp89s0` at `192.168.30.3/24`, default gateway
  `192.168.30.1`, and `enp88s0` at `192.168.1.2/24` with no gateway. The host
  has no address on the Pi's `/30` link. The owner confirmed both 192.168
  gateways are a UniFi gateway.
- Consequence: a device's NTP packet to a public server goes to the UniFi
  gateway and never enters the host, so `enforce_interfaces` on the host would
  catch only traffic already addressed to it. It was left empty. Enforcement
  moves to a UniFi destination NAT rule.
- No client had queried the app in the first fifteen minutes, which fits no
  enforcement being in place yet.
- The installed slug differs from the one the Marketplace PR reported
  (`61388add_chrony`). The prefix is derived from the repository URL the
  store was added under; why the two differ is unverified.

## Detection value for HA SOC

- New NTP clients are an inventory signal. A client address not in the
  network inventory is a device HA SOC has not seen by any other route.
- Redirect hits from a device whose own NTP setting points elsewhere show
  hard-coded servers. That is a configuration-hygiene finding, and on an IoT
  network an early tell for firmware that phones home.
- Stratum or offset changes on either tier are availability findings and
  match what the Pi's watchdog already alerts on (runbook section 8).
- `unifi_ap_log.py` already notes that a controller without NTP drifts its
  syslog timestamps by years. Time correctness is an evidence-integrity
  control for every log HA SOC ingests (NIST SP 800-53 AU-8).

These are backlog candidates, recorded in `docs/backlog.md`. None is
scheduled.

## Read-only diagnostics to run first

On the Home Assistant host, from an SSH session that can reach the host
namespace:

```bash
ha apps info a0d7b954_chrony    # slug unverified; confirm with `ha apps list`
ha host info | grep -E 'use_ntp|dt_synchronized'
ip -br addr
ip route
iptables -t nat -S              # or: nft list ruleset
ss -ulpn | grep ':123'
```

Inside the chrony app container, which needs Docker access:

```bash
chronyc tracking
chronyc sources -v
chronyc clients
chronyc serverstats
```

On the Pi:

```bash
chronyc clients
chronyc serverstats
```

What to look for:

- whether `10.1.23.46` is the Home Assistant host;
- which interfaces carry the 192.168 networks;
- whether the host already forwards or filters UDP 123;
- whether `chronyc clients` in the app returns rows, which shows client
  logging is on in that build;
- whether both the app and HAOS NTP report as disciplining the clock.

## Unverified

- Nothing in this report was observed on the live Home Assistant host, the
  chrony app container, or the Pi.
- chrony, ntpsec, ntpd-rs, and OpenNTPD logging and client-visibility
  behavior is from upstream documentation, not from the installed builds.
- The app slug `a0d7b954_chrony`, the DHCP server on the 192.168 networks,
  the HAOS netfilter persistence behavior, and the Docker nat-ordering
  interaction are assumptions until the diagnostics above are run.
- The two-daemon clock conflict depends on the live `set_system_clock` value
  and the HAOS NTP setting.
