# Security

Trust boundaries, enforced versus cosmetic controls, secret handling, redaction rules, audit chain integrity reasoning, and the false-positive and evasion notes for detections and scanner rules. The threat table itself lives in `THREAT-MODEL.md`; this document holds the mechanism reasoning behind its rows.

## Trust boundaries and gating

### WebSocket tiers

Every `ha_soc/*` command is gated by `@require_soc_access` (admin, plus HA SOC's own `access_level` setting), regardless of the panel being registered `require_admin=True`; panel visibility is cosmetic, so the real gate is the websocket layer. A security-posture tool is itself a high-value target, so it defaults to owner-only. The one exception is `ha_soc/access/info` (and `ha_soc/version/get`), which stay on plain `require_admin` so an admin locked out by `access_level` can still ask why, instead of every command silently returning unauthorized.

`ha_soc/hacs/refresh_all`, `ha_soc/hacs/update_all` and `ha_soc/hacs/enable_update_entities` are `@require_owner`: the first spends GitHub API calls against the rate-limit budget, the second installs code into this process, and the third is what lets an install run at all. `ha_soc/hacs/set_owners` is owner-only and audited as `hacs_set_owners`. `ha_soc/hacs/status` is a read at the panel tier. Both writes are audited with their outcome lists.

Above that baseline sit two owner-only tiers. `@require_owner` refuses a non-owner admin even under `owner_and_admins` (D-4, D-5, D-23):

| Command group | Why owner-only | Enforced or cosmetic |
| --- | --- | --- |
| `settings/get`, `settings/set`, `detections/thresholds_reset` | They hold the security-sensitive controls, including the access level and API credentials; the reset rewrites the same stored setting. | Enforced, verified by test_access_control.py |
| Every firewall command, status included (D-4) | A firewall change can end with the platform unreachable, and reading the ruleset maps the attack surface, so no account but the owner may even look (see `THREAT-MODEL.md`, "Firewall control access gating"). | Enforced |
| `watchdog/set` | Enforcement controls: a bad threshold auto-restarts add-ons and a hard cap changes host containers. | Enforced |
| `entity_remap/apply`, `entity_remap/rewrite_entry_reference`, `permissions/sidebar/push` (D-23) | They rewrite configuration (the second, another integration's stored configuration) or per-user policy, the same takeover surface D-4 closes. Finding references, the broken-reference sweep and the disable pre-check are read-only and stay open to admins. | Enforced, verified by test_access_control.py and test_entity_remap_integration_refs.py |
| `network/overview`, `unifi_ledger/get` (security review 2026-12), `network_security/overview`, `unifi/network_references` (UniFi review 2026-12-07) | The overview lists every UniFi client and device with hostname, address and MAC; the ledger carries the gateway's firewall policies, zones and ACL rules. That is the map of the house netscan status and `inventory/*` already keep from non-owners, read from the controller instead of the Probe. The Network Security overview returns the same policies and ACL rules plus each client's name, address and MAC, and the references read says which rules and SSIDs use a network, so both sit in the same tier; before 2026-12-07 a non-owner admin was refused the first two but received the same map from the Network Security tab. A non-owner admin's panel shows an "Owner only" card for the Network and Network Security tabs. | Enforced, verified by test_security_review_fixes.py |
| `unifi_history/summary`, `unifi_history/threats`, `unifi_history/client` (UniFi monitor, 2026-12-07) | The history names clients by MAC, address and the access point they used over time, and threat rows carry the addresses on both ends; the same map of the house as `network/overview`, kept for weeks. | Enforced, verified by test_unifi_monitor.py |
| `unifi_containment/plan`, `/apply`, `/release`, `/list` (2026-12-07) | Apply and release create and delete gateway firewall policies and switch ACL rules; the plan and the list name the client, its address and its network. Apply and release also require write-back to be enabled with its own key. | Enforced, verified by test_unifi_containment.py |

The second tier is conditional, applied inside the handlers via `_async_target_is_admin`: `users/update`, `users/deactivate`, `users/delete`, `users/revoke_token`, and `users/revoke_all_sessions` become owner-only whenever the target is an admin-group user (the owner or a `GROUP_ID_ADMIN` member), resolved server-side from `hass.auth`. An admin who can cut off other admins through HA SOC can take the platform over; a non-owner admin keeps those commands for non-admin targets, so the admins tier still means routine user management. `users/update` is included because the general endpoint must not demote, deactivate, or rewrite the owner or another administrator. `users/create` and `users/update` are also owner-only whenever the request would put a user into the admin group (`group_ids` containing `GROUP_ID_ADMIN`), so a non-owner administrator cannot create or promote another administrator. The check never trusts anything the client sent beyond the user id, and it looks at group membership rather than `User.is_admin`, because `is_admin` is False for a deactivated admin-group user, exactly the account this gate still protects. An unknown id returns False so the command's own not-found handling answers, disclosing nothing beyond the id's absence (D-23 option (a)). `ws_users_update` also refuses `is_active: False` for the owner even when the owner asks, because core's dedicated deactivate path protects the owner but `async_update_user` accepts `is_active` directly.

Home Assistant's native Configure dialog is a weaker door than the panel: core gates it with a generic admin check and never tells the flow which user is driving it, so it cannot enforce the owner-only rule. Editing the access level or credentials through it was a real authorization bypass, which is why the options flow edits no access level or credential of the panel. Its one exception is the optional Observe push (URL, host name, interval, enabled and a write-only `wpi_` ingest key), which the design places in the Configure dialog. The flow resolves the acting user from the HTTP request that carries it and refuses a non-owner administrator (`owner_required`) unless the access level is "owners and admins"; the audit record names that user, and a URL change requires the ingest key to be typed again (docs/decisions.md, "Observe push"). Older builds also mirrored every settings save, secrets included, into `entry.options`, which lands in `.storage/core.config_entries`, a world-readable file; nothing reads that mirror any more, setup scrubs a legacy copy to `{}` once (logging key names only), and `HaSocOptionsFlow` always creates the entry with `data={}` so a save through the dialog can never repopulate it (SEC-2).

### Device SSH collection

This is the widest capability in the integration, so it is fenced at four independent points. It is `@require_owner` throughout, a tier above every other UniFi command. It requires `ssh_collection_enabled`, which is off by default and owner-only to change. It requires a keypair the owner generated and installed by hand. And it can only run commands from a compile-time allowlist, reached by id: the websocket schema accepts no command text at all, so there is no injection surface to escape from.

The private key lives in the private secret store, is listed in `SECRET_SETTING_KEYS` so every settings representation masks it, and has no setter: `ha_soc/settings/set`'s schema is strict and declares no field for it, so the only way it can be written is by generating a new pair. Replacing or clearing it locks HA SOC out of every device until the controller re-pushes, which is the correct failure direction and is stated in the panel.

Host-key pinning is trust on first use with a hard refusal on change. A changed key is audited under its own category (`ssh_host_key_changed`, CEF severity 7) and the connection is abandoned; nothing re-pins automatically. Without that rule, key authentication would still prevent credential capture but not prevent something on the management network answering for a device and feeding the collector false configuration, which is the failure this feature would otherwise introduce.

Output never enters durable storage, with one bounded exception: the parsed Threat Management posture from `ips_config` (category names, CIDR lists, interface names, booleans) is kept under `unifi_ssh.ips_posture` so the IDS coverage findings survive between runs; the raw text is not kept. The IPS daemon config carries a `token`, which is why `token` joined the redaction key set; the posture parser never copies it. Output is redacted for credential-shaped assignments in both shapes the devices produce, `key=value` configuration lines and JSON `"key": "value"` pairs (the JSON rule was added with the association commands, whose output is JSON: without it a wireless passphrase in `mca-dump` would have reached the panel unmasked), capped, returned to the calling owner session, and dropped. `ssh_device_command` records the host, account, host-key fingerprint and the per-command outcome map only.

What the credential actually is, stated plainly because the fences above can read as stronger than they are: the key the controller distributes is an **ordinary shell login** on every adopted device. The device enforces no restriction on it. There is no `command=` or `restrict` option to attach, because the controller owns the `authorized_keys` entry and the Integration API exposes no key-management route at v10.4.57, so HA SOC cannot narrow it from this side. "Read-only, and only these files" is therefore this module's own restraint, enforced by the allowlist in HA SOC's code and by nothing on the device.

Two consequences follow, and neither is hypothetical. Anyone who can edit this repository can read any file on every adopted device by adding one allowlist entry, since `cat` and `tail` are already in it and will read whatever path they are given. And anyone who can read the private key out of the secret store has a shell on the estate, with no further step.

`READABLE_PATHS` is the guard for the first: every file the allowlist may read is enumerated, and `_assert_reads_are_allowlisted` refuses at import when any entry names an absolute path outside that set, whichever tool does the reading. A careless addition fails in CI rather than on a live estate, and widening the set is a deliberate edit with a reason attached. It is a guard against mistake and drift, not against a determined author of this code; nothing in-process can be. The second consequence is bounded only by the secret store and the owner-only gate, which is why the key is worth rotating in the controller if the Home Assistant host is ever suspect.

What this does not do: it does not configure, restart, adopt, or power-cycle anything, and it holds no capability to. The two device actions the Network API defines (`RESTART`, port `POWER_CYCLE`) are not wired to anything in this release.

### UniFi configuration ledger

Read-only against the controller: the ledger fetches, projects and compares, and the only thing it writes is HA SOC's own store. Accepting a baseline is `@require_owner`, in the same tier as the firewall commands, because the baseline is what every later drift report is measured against and an admin who can silently re-accept it can make a change disappear.

The refusal to compare a partial fetch is a security property, not a robustness one. A drift report that turned a failed ACL fetch into "every rule deleted" would either be dismissed as noise or acted on, and both outcomes are worse than reporting that the configuration could not be read.

Snapshots are stored in HA SOC's own store and go through the same `_NEVER_STORE` key filter, so a future projection that reached a credential-shaped field would drop it rather than persist it. Both audit categories, `unifi_config_drift` and `unifi_baseline_accepted`, flush immediately and carry digests rather than configuration bodies.

### Dashboard file editing

`dashboard_files.py` is the only part of HA SOC that writes a file the operator names, so it is fenced three ways. The allowlist is one directory, `<config>/dashboards`; the operations are read and overwrite, never create, rename, or delete; and the feature is off until the owner sets `dashboard_edit_enabled`. With it off the server refuses every read and write whatever the access level, so the panel hiding the tab is a convenience and not the control. With it on, the access level decides as usual: owner only, or owner and administrators.

Containment does not rest on string checks. `_check_relative` rejects the obvious spellings and gives a readable reason, but the decisive test is that `os.path.realpath` of the resolved candidate still sits under `os.path.realpath` of the root, which a symlink pointing out of the folder cannot pass. The listing applies the same test and omits what fails it, so the list never names a file the other commands would refuse. A file larger than 1 MiB is refused rather than read.

The write is a compare-and-swap against the content digest returned by the read, recomputed server-side from the file as it now stands, so a change made by anyone else between the read and the write is a `conflict` rather than a silent overwrite. The previous text is copied under `.storage/ha_soc_dashboards/` (kept 30 days, mode 0600) before the replacement, which lands atomically with the original file mode preserved.

Both outcomes are audited and flushed immediately: `dashboard_file_write` carries the path, the operator's reason, both digests, the byte count, and the backup path; `dashboard_file_denied` carries the command, the path exactly as sent, and the refusal code. The refusal code is stored as `refusal` because `code` is one of the redacted key names.

What this does not do: it validates YAML syntax, not dashboard semantics, and it never resolves `!include` or `!secret`. A file can therefore be saved that parses and still does not render, which is the same failure a text editor on the host allows and is why the write is backed up rather than blocked.

### Access file

Every `ha_soc/access/*` command is `@require_owner`, whatever the access level, because the file decides which accounts are active and which addresses sign in without a password.

| Property | Enforced by |
| --- | --- |
| A changed file has no effect until the owner applies it | Nothing reads the file except the four owner-only commands. |
| Only the reviewed changes are applied | `review_id`, recomputed at apply time. |
| The file cannot change the owner or grant administrator rights | The plan refuses both. An administrator can be moved to a lower group. |
| A kiosk account is local-only and not an administrator | The plan refuses a kiosk that would end up otherwise. |
| One kiosk, one exact address, one account | The schema refuses networks, host names, public and loopback addresses, and Supervisor's own `172.30.32.0/24`. Trusted proxies are refused because core never signs them in. |
| A kiosk password is never stored or logged in clear text | It is generated on the server, returned once to the owner, and stored by core as a bcrypt hash. The audit record names the account only. Validation messages never repeat a value from the file. |

What this does not protect against:

- **Address takeover.** Address sign-in trusts the source address and nothing else. A device on the same network segment that takes the kiosk's address gets the kiosk account without a password. Use a DHCP reservation, and put kiosks on a network that other devices cannot join.
- **App addresses.** Apps get `172.30.33.x` addresses from Docker. HA SOC has no evidence that an app keeps its address across restarts, and another app that receives it gets the kiosk account. The review warns about such an address; use a password for the kiosk app.
- **A stolen kiosk password.** The kiosk app stores it in its options. The account is local-only, so the password does not work from the internet.
- **Write access to the configuration directory.** Whoever can write there can edit `configuration.yaml` or `ha_soc/auth_providers.yaml` directly and does not need this feature. The review step stops a changed `access.yaml` only.
- **Changes made elsewhere.** An account promoted to administrator after the apply keeps its trusted address until the next apply. The `trusted_networks_permissive` health check reports that case as HIGH.

The access audit categories are `access_policy_write` (both digests) and `access_policy_applied` (the actions done and the reason for stopping early, if any). Both are flushed immediately.

### Cosmetic controls

Everything in permissions.py is cosmetic. Setting a view's `visible` list, flipping `require_admin` / `show_in_sidebar`, or pushing `hiddenPanels` only changes what a user's own frontend renders. None of it is enforced by the backend: any authenticated user can call `lovelace/config` for any dashboard `url_path` and get its full configuration; there is no permission check on that command in core, and nothing in the module changes that. The only real enforcement lever for "should this user reach X" is the admin / non-admin split on the account, handled in users.py. `permissions/sidebar/push` is still an admin acting on another user, so it is audited with the target and the full hidden set. `require_admin=True` on the panel hides it from non-admin sidebars; it never protects data.

#### What can and cannot be changed, and why

| Control in the Permissions Matrix | Changeable from HA SOC | Why | Effect |
| --- | --- | --- | --- |
| A view's `visible` on a storage dashboard | Yes | HA SOC saves the config through core's own dashboard object, the same save the dashboard editor uses. | Cosmetic: hides the view in that user's frontend only. |
| A view's `visible` on a YAML dashboard | No | Core refuses every save on a YAML dashboard ("Not supported"). Set `visible:` in the YAML file. | Cosmetic. |
| A view with no `path` | No | A position is not a stable address: it shifts when views are reordered, so a stored policy would land on another view. Give the view a URL path first. | Cosmetic. |
| `require_admin`, `show_in_sidebar` on a storage dashboard | Yes, through core's `lovelace/dashboards/update` (admin) | The dashboard item belongs to core's dashboards collection, which only core's own command can update. | `require_admin` hides the panel from non-admins; it never protects the config. `show_in_sidebar` is purely visual. |
| `require_admin`, `show_in_sidebar` on a YAML dashboard | No | They come from the `dashboards:` entry in configuration.yaml. | As above. |
| `require_admin`, `show_in_sidebar` on the legacy built-in default | No | It has no collection item. Core 2026.x migrates it to a `lovelace` storage dashboard, which can be changed. | As above. |
| Per-user hidden sidebar panels (`sidebar/push`, owner-only) | Yes | Written to the user's own frontend storage. | Cosmetic: the user can unhide them. |
| Group policy (what an admin or a user may do) | No | The admin, user and read-only policies are constants in core (`auth/permissions/system_policies.py`), and `auth_store.py` reassigns them to the three system groups on every load, so even an edited storage file does not change them. Core has no command that edits a group. | The admin / non-admin split on the account (Users & Access) is the only enforced lever. |

In the frontend, owner flags and disabled buttons are cosmetic and only prevent dead clicks; the server resolves the target and enforces regardless. The tab gate fails closed: a rejected `ha_soc/access/info` call is treated as denied, `_isOwner` in every view defaults to false and stays false when the lookup fails, and the Settings tab is never rendered for a non-owner. Core commands (`system_log/list`, container logs) are called directly because core already admin-gates them and the panel gates all tab content first.

### User management guards

`async_update_user` refuses to deactivate the owner as defense in depth for callers outside websocket_api. `async_delete_user` guards the owner and self-deletion, because core's `async_remove_user` does not block removing the owner, which would leave the instance with no owner at all. `async_set_password` mirrors core's `admin_change_password`: owner-only, and the check must not be weakened. A password reset revokes the target's interactive sessions by default; whoever held the old password must be signed out or the reset changes nothing for an attacker with a live session; long-lived tokens are spared, and opting out is explicit via `revoke_sessions: false` (work item 4.12). The in-panel password field is a real masked input, never a plain-text browser dialog.

### Multi-factor sign-in

Home Assistant owns the second factor: `TotpAuthModule` keeps the secrets, the enrollment flow, the translations and the storage, and core's login flow asks for a code only because the user is enrolled there. `mfa_guard.py` wraps that live module's `async_validate` and adds three things: a sign-in method, code reuse protection and a lockout. It registers no MFA module of its own. Custom integrations load after the login page is already being served, so a module HA SOC registered would be missing for a while at every start, and core signs an account in with its password alone when none of its modules are registered.

The login page has one code box. The method (`mfa_method`) decides what it must contain:

| Method | Input | Account without a YubiKey |
| --- | --- | --- |
| `totp_only` (default) | 6 digits | 6 digits |
| `touch_only` | a touch code | 6 digits |
| `either` | 6 digits, or a touch code | 6 digits |
| `both` | 6 digits followed by a touch code | 6 digits |

Every part that is entered must be valid: a right 6-digit code with another person's key is refused under every method. An account with no key keeps using 6 digits so that changing the method locks nobody out, and the MFA policy reports it as missing MFA under `touch_only` and `both`.

Hardening (`mfa_hardening`) applies to every method:

| | `off` (default) | `partial` | `enforced` |
| --- | --- | --- | --- |
| 6-digit code used again within 120 seconds | accepted | accepted, reported | refused, reported |
| 5 wrong codes in a row, counted across login attempts | nothing | reported | code entry locked for 5 minutes, doubling to 60, reported |

- Core accepts a code for about 90 seconds, so the reuse window of 120 seconds covers its whole life. A code counts as used only when the sign-in succeeded. Input is NFKC-normalized first, because core compares codes that way and a full-width copy of a used code would otherwise pass.
- Attempts made during a lockout are refused without being counted, so they do not extend it. A refused reuse is not counted as a wrong code. A successful sign-in resets the count and the doubling.
- Used codes, counts and lockouts are kept in memory only. Reloading the integration keeps them, restarting Home Assistant clears them. No code is ever logged or stored.
- If the guard itself raises an error, core's check of the 6-digit part decides. The guard can fail back to core's behavior, never to less than it.

Limits, all by design or outside HA SOC's reach:

- Until HA SOC has loaded after a restart, and whenever it is disabled, removed or failed, the 6-digit code alone is accepted, whatever the method. `both` is therefore weaker for a short time at each restart. The sign-in never falls back to the password alone.
- The login page belongs to core. It shows "invalid code" for a refused reuse and during a lockout, with no reason.
- Under `enforced`, someone who knows a user's password can keep that user's code entry locked. Sessions that are already signed in keep working, and an owner's Reset MFA or a restart clears the lockout. The lockout is reported as high severity because reaching the code step proves the password was right.
- Core lets any signed-in session turn off or replace its own authenticator app without asking for the password. HA SOC reports a removal (`mfa_removed`) but cannot see that a secret was replaced.
- Only the authenticator app module is guarded. If `configuration.yaml` also loads core's `notify` MFA module, a user enrolled in it can choose it at sign-in, and no YubiKey, reuse check or lockout applies there. Do not load it on an instance that relies on `touch_only` or `both`.
- The second factor protects interactive sign-ins. Long-lived access tokens and `trusted_networks` sign-ins do not pass through it.

`ha_soc/users/reset_mfa` is owner-only. It disables every MFA module the account has, removes its YubiKeys, clears its lockout, and by default revokes its interactive sessions, because a lost phone may hold one. Long-lived tokens are kept, as after a password reset. Until the user enrolls again, the password alone signs them in. Enrolling your own account from the panel uses core's `auth/setup_mfa` command, and the QR code is shown as an `<img>`, so markup in it cannot run.

### Touch codes

A YubiKey touch types a 44-character one-time code whose first 12 characters are the key's fixed public ID. `yubico_otp.py` sends it to YubiCloud (`api.yubico.com`) for validation. The request carries the client ID, a random nonce, the code and a signature: no user name, no 6-digit code, nothing about the installation beyond its public address. An "OK" reply counts only if its signature, code and nonce all match the request.

| Result | When | Effect |
| --- | --- | --- |
| valid | a verified `OK` | the touch part passes |
| invalid | `BAD_OTP`, a replayed code, or an `OK` that fails verification | refused, counted as a wrong code |
| unavailable | timeout (5 seconds), network or HTTP error, any other status, rejected or missing credentials | not counted as a wrong code |

When YubiCloud is unavailable:

- `both`: a right 6-digit code alone is accepted.
- `either`: a touch alone is refused; the user can enter 6 digits instead.
- `touch_only`: the touch is refused, and that account may use its 6-digit code for the next 10 minutes.

Each sign-in accepted this way raises the high-severity detection `mfa_touch_unavailable`. The trade is deliberate: someone who already has the password and a current 6-digit code, and who can also block Home Assistant's route to YubiCloud, gets past the key. The alternative is an internet outage locking the owner out of their own house.

The stored record of a key is its public ID, label, owner, and added and last-used times, none of which can produce a code. A key belongs to one account, and adding one requires a live touch that YubiCloud accepts, so a public ID alone cannot be registered. Users with panel access manage their own keys; only the owner manages anyone else's. The API key lives in the secret store like every other credential. Settings refuses a method that needs touch codes until the saved credentials have been tested.

### MFA policy

`mfa_policy.mfa_state` gives one answer per account, and Repairs, risk scoring, the dashboard, the Users table and enforcement all use it. The first matching row applies:

| State | When |
| --- | --- |
| `enrolled` | MFA is on, and the account has a YubiKey if the method is `touch_only` or `both` |
| `not_assessable` | every credential comes from a non-homeassistant provider (D-18) |
| `missing` | the owner |
| `exempt` or `missing` | the per-account override, `exempt` or `required` |
| `exempt` | the account is deactivated and `mfa_exempt_deactivated` is on (the default) |
| `exempt` | a local-only account that is not an administrator, and `mfa_exempt_local_only` is on |
| `out_of_scope` | not an administrator, and `mfa_policy_scope` is `admins` (the default) |
| `missing` | everything else |

An override exists only for a local-only or deactivated account and counts only while that holds, so an exemption lapses by itself when the account gains remote access or is reactivated. The local-only switch does not cover administrators; exempting one takes an explicit override. A missing `mfa_assessable` field counts as assessable, because failing open would widen the exemption to every stale record.

The owner is reported when MFA is missing but never deactivated: core refuses to deactivate the owner (`async_deactivate_user` raises `ValueError`), and locking out the one account that manages the install would be a self-inflicted outage. Deactivated accounts are never acted on either. The grace period starts again for everyone when the policy changes to `auto_deactivate`, the scope widens to all users, or the method starts to require a key, so no account is deactivated over time that passed under a looser policy.

### Entity attributes

Entity states and attributes have no per-user ACL in core; any authenticated user, including a non-admin local-only account, can read them, while every `ha_soc/*` command is gated. So `PostureScoreSensor` exposes the grade only: the per-term breakdown maps exactly where the install is weakest and stays behind `ha_soc/risk/posture` (work item 3.10, D-19 option (a)). `UserRiskSensor` exposes `band`, not `factors`, because a factor list can include another user's MFA status, token count and age, and flagged behavior; `band` is coarse enough to automate on without disclosing why.

### Terminal app

A free shell, fenced at five points. It executes only in the app's own container, which maps the configuration directory and nothing else and carries no network client tool (TERMINAL-DESIGN.md). It opens only through `ha_soc/terminal/*`, which carry the panel's tier (`require_soc_access`); the app has no ingress and no port on the host. ttyd requires HTTP basic auth with a credential the app generated and handed Core through `ha_soc.pair_terminal`, so another app on the Supervisor network cannot open a shell there; the pairing service trusts only the Supervisor caller and pins the first secret (`terminal_secret` in the secret store, masked everywhere like the rest). One session per user, three per install (held under simultaneous requests), eight hours maximum, and the browser going away ends the session. Every open and close is audited with byte counts, flushed immediately; the transcript itself stays in the app's `/data/sessions` with its hash in the app's index. Residuals: a transcript captures a bare secret typed at a prompt; the app's own idle timeout is a courtesy; the transcript hash is not yet ingested into the audit chain.

The app's SFTP service (off by default, and unreachable until the owner maps a host port) is sshd with no shell: key authentication only, every login forced into `internal-sftp` inside a chroot of the configuration directory, no forwarding, no TTY, root login by key because the directory is root-owned. Its capability grant is `setuid`, `setgid`, `sys_chroot`, `fowner` and `kill`, with no `dac_override`. Accepted keys and refusals are in the app log with fingerprints; they are not yet audit records (backlog). The keys that may log in are an app option, readable by any administrator who can open the app's configuration, which is the same population that can open the app's log.

#### Terminal app capabilities and multicast, reviewed for Supervisor 2026.12

Reviewed on 2026-12-07 from the source, against two Supervisor changes on the developer blog: apps lose `NET_RAW`, `MKNOD`, `AUDIT_WRITE` and `SETFCAP` by default (post of 2026-11-06; new installations from Supervisor 2026.12, every installation no later than Supervisor 2027.05), and the multicast plugin is deprecated (post of 2026-11-17). Result: no change to `ha_soc_terminal/config.yaml`, which lists no `privileged` capability and does not set `host_network`. The Probe had the same review on 2026-12-03 (decisions.md, "Probe and firewall").

| Capability | Needed | Evidence |
| --- | --- | --- |
| `NET_RAW` | no | ttyd, the `busybox httpd` listener on 7682 and sshd on 2222 are TCP listeners, and the pairing call is curl over TCP. `apparmor.txt` allows `network inet tcp`, `inet6 tcp`, `inet udp`, `inet6 udp` and `unix` only, so no raw or packet socket can be opened under the profile whatever the bounding set holds. |
| `MKNOD` | no | Nothing in the run scripts creates a device node, and the app declares no devices. |
| `AUDIT_WRITE` | not expected | sshd is the only candidate the post names ("`sshd` and PAM built with libaudit"). The image installs Alpine's `openssh-server`, which aports 3.24-stable `main/openssh/APKBUILD` (commit 1d539b5) builds with `--without-pam` and with no `--with-audit` option or audit library among its build dependencies; the PAM build is the separate `openssh-server-pam` package, which the image does not install. `apparmor.txt` grants `setuid`, `setgid`, `sys_chroot`, `fowner` and `kill` and no `audit_write`, so while the profile is enforced sshd already runs without that capability. |
| `SETFCAP` | no | Every package is installed when the image is built; the shell cannot install one at run time, because the profile gives `/etc/**` read only and `/usr/lib/**` and `/lib/**` read and map only. |

Multicast: the app neither discovers nor announces anything. It has no `host_network`, it is reached through the HA SOC panel over the Supervisor network and, when the owner maps it, on the SFTP port, and it reaches Core and the Supervisor by name through the DNS plugin, which the post says does not depend on the multicast plugin.

Not verified: the app has not run with the reduced set. The AppArmor argument covers `AUDIT_WRITE` only while the profile is loaded, and SFTP on the live install is itself still an open item in TERMINAL-DESIGN.md. The device test is in operations.md, "Terminal app reduced capability test". If SFTP fails there because sshd cannot write an audit record, the fix is `AUDIT_WRITE` in `privileged` and, because the profile denies it as well, `capability audit_write,` in `apparmor.txt`; neither is added in advance, because the post asks for a capability only when something actually fails.

### Probe callbacks

The Supervisor system-user context is the primary gate on every inbound Probe service call; the shared secret is defense in depth. A call whose context user is missing or is any account other than the Supervisor user is rejected before its payload is looked at, audited as `probe_auth_rejected`, and surfaced as a HIGH detection; a None Supervisor id at call time means the user genuinely does not exist and nothing may pass. This covers a forged call from another user's session and a context-less call from an automation. On rejection nothing is processed, not even `open_ports`: an unauthenticated caller must never be the one that pins the probe secret. Rejections are logged at WARNING at most once per caller per 10 minutes so a polling forger cannot flood the log; the audit record is written every time. The firewall poll handler returns an empty answer rather than an error, so a forger learns nothing about pending work. On Core and Container installs the services are not registered at all.

`async_verify_or_pin_secret`: the add-on generates a random secret once, persists it in `/data`, and sends it on every call. Core pins the first non-empty secret it sees on a call that already passed the context check, then requires an exact match, so the first-caller-pins race the old trust-on-first-use design had is closed to anything that cannot call through the proxy. A missing secret is always a rejection; the old branch that accepted "nothing pinned and nothing presented" is gone because it let any local caller through until the real add-on's first report. An add-on too old to send a secret is rejected until updated, and the owner-only pairing reset is the recovery. The comparison uses `hmac.compare_digest` so a forger cannot learn the pin byte by byte through timing. The pin lives in the private secret store under `PROBE_PAIRING_SECRET_KEY`, fetched at use time (SEC-1).

### Netscan capability

Netscan is local-subnet host/port discovery: a bounded TCP-connect sweep of
the Probe's own IPv4 subnet(s) against an owner-configured port list, unioned
with whatever the host kernel's own ARP table (`/proc/net/arp`) already
knows. This is the intentional replacement for the idea of bundling `nmap`,
`scapy`, or an Angry IP Scanner binary into the Probe: everything it uses is
a plain unprivileged TCP-connect socket and a read of a `/proc` file the
kernel already populates, so it needs no `NET_RAW`, no raw ICMP, and no new
entry in the add-on's `privileged:` list beyond what firewall control
already requires. A successful connect gets one best-effort banner read;
TLS-typical ports (443, 8443, 993, 995, 465, 636, 8883, 9443) get one
additional TLS handshake to read the peer certificate, verification
disabled on purpose because a self-signed certificate on a LAN device is
the expected, common case, not a finding. The Probe reports the certificate
as a SHA-256 fingerprint and, until the integration holds that fingerprint,
its DER bytes; the integration parses the DER in the executor with
`cryptography`, on input bounded to 8,192 bytes, and any parser failure
becomes "certificate unreadable" (`netscan.py` `parse_certificate`). The
certificate is chosen by the LAN device, so its subject and issuer are
length-bounded, shown as text, and used in no access decision. Both reuse the same TCP
connection's data path, nothing separate is opened for banners versus
certificates. A small, explicitly non-exhaustive curated regex table
(`SERVICE_SIGNATURES`) turns a banner into a best-effort service guess, and
a static, explicitly non-exhaustive OUI prefix table turns a discovered MAC
into a best-effort vendor label; neither is ever treated as identity or fed
into any access decision.

Netscan is off by default and owner-controlled through the same
`ha_soc/settings/set` path SNMP already uses (`netscan_enabled`,
`netscan_port_list`, `netscan_max_concurrency`), delivered to the Probe on
its own poll service (`poll_netscan_config`, the same generation-tagged
shape as `poll_snmp_config`) rather than the add-on's own `config.yaml`
options, so a change takes effect without a Probe restart. Results are
ingested through the existing `ingest_probe_result` service, validated by
`NETSCAN_HOST_SCHEMA` before they ever reach the store, the same
single-ingest-endpoint shape `open_ports`, `firewall_*`, and `snmp_status`
already use. Reading the last result (`ha_soc/netscan/status`) is
`@require_owner`, the same tier and the same reasoning as firewall status:
a discovered host/port/service/vendor map for the whole LAN is itself a
reconnaissance asset, so no account but the owner may even look, regardless
of `access_level`.

### Network inventory

The inventory (`inventory.py`) turns netscan cycles and the UniFi controller's
client list into one record per device. What it does and does not establish:

- **Enforced:** every inventory command is owner-only, checked server-side per
  command. The Store file is private. Detections name a device by its
  inventory id and carry no MAC, address, name, port or fingerprint.
- **Advisory:** the verdict. "Acknowledged" records that the owner recognized
  a MAC address once. It authenticates nothing. A device that presents an
  acknowledged MAC is treated as the acknowledged device.
- **Weak by design:** `network_identity_shift` catches a cloned MAC only when
  the clone shows different ports together with a different certificate, or
  answers while the original is also answering. A careful clone is not seen.
- **False positives to expect:** a device given a second address, a router
  that answers ARP for other hosts, a service restarted on a new port, a
  self-signed certificate regenerated well before its expiry.
- **Evasion to expect:** a new device that joins during the learning window
  is recorded as baseline and raises nothing; a certificate swapped for one
  with the same subject and issuer within 30 days of the old one's expiry is
  recorded as a renewal; a port outside the configured scan list is never
  looked at.
- **Names are text the device chose, except two.** The owner's label and
  the Home Assistant registry name are set by the owner. The controller
  name may be either. A DHCP hostname, a router tracker's hostname and a
  certificate's common name are announced by the device. All are bounded
  to 128 characters, shown with their source, and used for display only;
  the precedence puts the owner's names first so an announced name cannot
  replace one.
- **Sources are trusted equally.** A compromised Probe or controller can add
  or withhold devices. Each record lists which source reported it.

### Network events and sensors

The inventory is owner-only, but an event on the bus and an entity state are
not: any automation, any user who can open Developer Tools, and any
integration in the same process can read them. What HA SOC puts there is
therefore chosen for that audience.

- **Sensors** carry four counts and no attributes (decision D-19).
- **Events are off by default.** When on, an event names the device by its
  inventory id and by the owner's label, if one is set. The id means nothing
  without the inventory. The label is text the owner wrote, so the owner
  decides what it gives away.
- **MAC and IP address are in the event only with a second switch**, which
  the owner turns on knowingly; the panel says who can read an event.
- Subscribing to these event types over the WebSocket API needs an admin
  connection, because they are not in Core's allowlist
  (`websocket_api/commands.py`, `handle_subscribe_events`). An automation
  trigger has no such check, which is why the default payload is minimal.

### Routed networks

The owner can have the Probe sweep up to 8 further private networks. This
widens what the scan touches, so it is bounded in three places:

- **Enforced in the Probe:** only RFC 1918 networks from /22 to /30, never a
  container network of the host, at most 8, under the existing 4,096 host cap.
  A poll response that asks for anything else is ignored for that entry.
- **Enforced in the integration:** the same address rule, owner-only commands,
  and no way to add a network that has not first been swept once as a trial.
  The trial's hosts are shown to the owner and are neither stored nor
  recorded as devices.
- **Audited:** each trial, addition and removal, with the network.
- **Weak identity:** a host behind a router has no MAC here, so its record is
  keyed by address and labelled "address-keyed, weak identity". Whatever
  holds the address is that record. A watched or acknowledged address-keyed
  device says less than a MAC-keyed one.
- **What it sends there:** TCP connection attempts to each address on the
  configured ports every cycle, from the Home Assistant host's address. A
  firewall or intrusion detection system on the far network may log or block
  this as a port scan.

OS fingerprinting and UDP scanning are explicitly out of scope, both for the
same underlying reason. Real OS fingerprinting (TCP/IP stack quirks, TTL and
window-size heuristics) needs a raw socket to see packet-level detail this
capability deliberately does not have access to, so it would require the
exact `NET_RAW` grant this design set out to avoid. UDP is connectionless,
so "is this port open" cannot be answered by a connect attempt the way TCP
answers it: a real UDP probe needs either a raw socket to see ICMP
port-unreachable replies (the same missing privilege) or protocol-specific
payloads per port, and even then a silently-dropped probe produces a false
"open," a reliability trade this feature does not take on.

### Syslog receiver capability

The syslog receiver is the opposite direction from the exporter documented
in `CEF-SCHEMA.md`: instead of HA SOC sending its own hash-chained audit
records off-box, it becomes a target something else on the LAN can point at.
The primary compatibility target is the "logspout" HA add-on
(github.com/bertbaron/hassio-addons/logspout), which forwards every Docker
container's stdout/stderr on the host to a configured
`syslog+udp://<host>:<port>` target, one line per log message, with a
`hostname` field defaulting to `homeassistant`. Example logspout
configuration pointed at HA SOC:

```yaml
routes:
  - syslog+udp://<ha-host>:5514  # syslog_receiver_port (default 5514)
```

**UDP only this phase.** TCP and TLS receive support is explicitly out of
scope for this revision: logspout's simplest and most commonly used
configuration is UDP, and a listening TCP/TLS server is a materially larger
attack surface (connection lifecycle, framing, certificate handling) than a
stateless datagram listener bound to an owner-configured port. This is a
documented follow-up, not an oversight.

Parsing is best-effort, not RFC-compliant: the Probe's listener
(`ha_soc_probe_syslog_receiver`, `usr/lib/ha_soc/syslog_receiver.py`)
recognizes RFC 3164 (BSD syslog) and RFC 5424 headers well enough to extract
PRI (facility/severity), timestamp (RFC 3164 has no year or zone, so both are
inferred from the receipt time; the receipt time is used when the header's own
timestamp cannot be parsed or is in the future), hostname, and app-name/tag. A line
whose header matches neither pattern is never dropped: the whole line is
kept as the message with a `raw` fallback shape, so a malformed or
unexpected line is still visible in the panel rather than silently lost.
The same parser logic exists twice, once in the Core-side
`custom_components/ha_soc/syslog_receiver.py` (imported and unit-tested by
the WSL test harness) and once duplicated in the Probe's
`usr/lib/ha_soc/syslog_receiver.py`, because the Probe container has no
access to the Core add-on's Python package; the two are kept in sync by
hand and this duplication is a known maintenance cost.

The listener binds as root, because the owner may choose a port below 1024,
and becomes `nobody` before the first datagram is parsed: it binds the
socket itself, drops privileges, and only then hands the socket to asyncio,
whose reader would otherwise be registered before the endpoint call returns.
Datagrams that arrive in between wait in the kernel buffer. A later change of port or a re-enable needs root again,
so the process exits cleanly instead and s6 starts it afresh. Datagrams are
cut to `DATAGRAM_MAX` (8 KiB) before decoding, and the structured-data walk
is linear in the line, so no single datagram costs more than a short one.

Each sender address has a token bucket (`SOURCE_RATE_PER_SECOND`, burst
`SOURCE_BURST`, at most `SOURCES_MAX` addresses tracked), so one chatty or
hostile host cannot push every other sender's entries out of the buffer
before Core drains it. Entries refused by the bucket or pushed out of the
full buffer are counted and reported to Core as `dropped` in the receiver
status. Each entry carries `source_ip`, the address the datagram came from,
beside the `hostname` the sender claims. Both fields are only sent when the
integration's poll response lists them in `accepts`, so an older integration
whose schema rejects unknown keys keeps working. Residual: UDP source
addresses can be forged on the LAN, so a host that forges many addresses
still gets many buckets. A source allowlist for the receiver is backlog.

Beyond that, flood protection mirrors netscan's precedent (payload-shape
bounding): the Probe buffers received entries in a bounded in-memory
deque (`BUFFER_MAX`, drop-oldest on overflow) between "received over UDP"
and its next periodic batch POST to Core, since Core is only pushed to every
`BATCH_INTERVAL_SECONDS`, not continuously; `INGEST_SERVICE_SCHEMA`'s
`syslog_entries` field then caps the batch size per ingest call
(`SYSLOG_RECEIVER_MAX_BATCH`) and every entry's field lengths
(`SYSLOG_RECEIVER_MESSAGE_MAX`, `SYSLOG_RECEIVER_FIELD_MAX`) before anything
reaches the store. Core-side storage is a bounded ring buffer
(`syslog_receiver_entries`, stored in its own Store file `ha_soc.syslog_ring`,
most recent `SYSLOG_RECEIVER_MAX_ENTRIES` kept, oldest dropped first), deliberately not the audit.py hash-chain machinery,
which exists for tamper-evident security records at security-audit
retention timescales, not arbitrary container noise; there is no
rotation-to-disk or long-term persistence in this phase.

Off by default, owner-controlled through the same `ha_soc/settings/set`
path SNMP and netscan already use (`syslog_receiver_enabled`,
`syslog_receiver_port`), delivered to the Probe on its own poll service
(`poll_syslog_receiver_config`, the same generation-tagged shape as
`poll_snmp_config`/`poll_netscan_config`). Reading buffered entries
(`ha_soc/syslog_receiver/entries`) is `@require_owner`, the same tier and
reasoning as netscan status and firewall status: forwarded container logs
from every add-on on the host are a broad information-disclosure surface
(secrets, paths, or internal hostnames can land in a container's stdout),
so no account but the owner may read them, regardless of `access_level`.

### External audit ingest

`ha_soc.ingest_audit` reuses the Probe's two gates: the Supervisor user's context
on the call, and a per-source secret pinned on first use. Both are enforced. What
the chain check adds is integrity of the delivered history, not authenticity of
its content: a source that lies consistently from its first record produces a
valid chain. What it defeats is editing, truncating, or reordering a source's
log after the fact, because HA SOC holds the head it last accepted and every
break, gap, or rewrite is recorded in HA SOC's own chain and raised as a HIGH
detection. Trust-on-first-use means the first caller for a source name owns
that name until the secret store entry is cleared; the source slug is
validated, and the record schema caps sizes so a hostile caller cannot fill
the audit directory faster than the retention sweep.

### The add-on treats Core as hostile

The integration validates every firewall field at its WebSocket layer, but the add-on revalidates every field before any iptables argument is built, because the threat model for a NET_ADMIN process includes the case where Core itself is compromised. Each check (`valid_action`, `valid_proto`, `valid_family`, `valid_port`, `valid_window`, `valid_source_for_family`, `validate_ruleset`) is a strict allowlist; a failure refuses the whole test before the chain is touched. The window bounds exist so a compromised Core cannot park unconfirmed rules on the host for a day. The source check is a shape allowlist (only the characters an address plus prefix length can contain, bounded in length, with the family consistency Core's schema also derives), keeping shell and iptables metacharacters out; iptables is the final judge of the address, and a rule it rejects fails loudly (work item 2.5). Core-side, `_valid_source` validates a real IP or CIDR so a typo cannot sail through to the add-on, where a malformed `-s` argument would silently fail and leave the operator believing a restrictive rule is live.

A delivered test id becomes file names under `/data`, so the same slug allowlist Core's uuid hex ids satisfy (`^[a-z0-9][a-z0-9_-]{0,63}$`) keeps path syntax out; no report is possible for an id the add-on refuses. The same regex guards add-on slugs before any Docker URL is built, and it is enforced at both ends: the WS schema restricts `override.slug` and `hard_limit.slug`, the handler requires the slug to name an installed add-on, and the Probe re-checks locally, so a compromised Core cannot steer the Docker client at an arbitrary container (work item 2.2). Every slug loop is a quoted `while IFS= read -r` over jq output, never an unquoted `for $(...)`, because an unquoted loop word-splits whatever a compromised Core put in the JSON. The pure helpers in `resource_limits.sh` validate the complete delivered and persisted documents before any Docker URL or body is constructed, because the firewall process holds the Docker socket.

Why NET_ADMIN, and why it is contained: a real CAP_NET_ADMIN is the only way a container can run iptables against the host's tables, Protection Mode or not. Every rule lives in the dedicated `HA_SOC_RULES` chain plus exactly one jump at position 1 of INPUT (`iptables -I` with no index), ahead of Docker's rules and anything the host had, because a deny that sits below an accept is not a deny; if the jump sat after a broad accept, every deny would be cosmetic while the panel claimed enforcement (work item 2.4). Reverts never use a whole-table restore, which would roll back Docker's rules too; the unquoted `${line}` expansion in `replay_chain_backup` (SC2086 disabled) is deliberate because the line is iptables' own `-S` output for a rule this script wrote, and none of its arguments contain whitespace. A failed backup refuses the test outright, because a test whose revert path cannot be guaranteed must never be applied.

Declaring `docker_api` sets the Supervisor rating to 1 unconditionally, a deliberate documented choice: one companion carries every host capability the SOC needs. With Protection Mode on the socket is not mounted and every cap application reports `denied`; applying caps requires disabling Protection Mode on this add-on, a root-equivalent grant the panel spells out first. Process attribution for listening sockets is deliberately not requested (`host_pid`). The live install records `signed: false`, accurate for a locally built add-on; the base-image digest pin is the compensating supply-chain control.

The shared probe secret is created by whichever service starts first under `umask 077` with `noclobber`, so racing services cannot end up with two values; every service also `chmod 600`s a pre-existing file because the first live verification run found it at 0644. The port scanner's root block does only secret creation and `bashio::config`, then re-execs as `nobody`; the secret file stays root-owned at 0600 and its value is handed down in an exported variable, the same channel `SUPERVISOR_TOKEN` travels in. The re-exec goes through `bashio "$0"` rather than `"$0"` because the shebang's `with-contenv` half re-reads `/run/s6/container_environment/*`, whose readability as `nobody` is not a verified fact, and the current environment already carries everything. If `s6-setuidgid` is missing the scan runs as root with a logged warning rather than crash-looping.

SNMP hardening: a daemon-specific `ha_soc_snmp` account (no home, no shell) keeps the `nobody` scanner from reading Net-SNMP's mode-0600 localized USM key database; configuration arrives only from the owner-only settings service and represents only SNMPv3 USM AuthPriv; disabling is credential retirement (snmpd stopped, runtime config and USM database deleted); the listen address must be assigned in the shared namespace and never 0.0.0.0 or `::`, and Core rejects IPv6 link-local and zone-scoped addresses; plaintext passphrases exist only in the mode-0660 `root:ha_soc_snmp` createUser file during snmpd's initialization window, and that file is deleted if snmpd fails to start; snmpd starts with an empty environment, so the privilege-dropped daemon does not hold the add-on's Supervisor token; snmpset and tempio are absent. The Probe's AppArmor profile grants `kill` so the root supervisor can stop the privilege-dropped snmpd, and `chown` so it can hand the persistent store snmpd rewrites back to `root:ha_soc_snmp` before every start, rewrite and delete; it grants neither `dac_override`, `dac_read_search` nor `fowner` (docs/SNMPV3.md, "Agent and wire facts"). The safe-token constraint on usernames and passphrases keeps values unambiguous in snmpd.conf and prevents injection at the Probe boundary; dormant credentials are never transmitted merely because the Probe is polling.

### CI

Read-only workflow tokens, SHA-pinned actions, and the App-token split in prepare-release.yml are the controls against a compromised step or a moved tag. Bandit runs at `-ll` with B104 (binding to all interfaces) skipped because it flags the intentionally all-interface probe listener; the add-on firewall and the authenticated request boundary are that listener's controls. The compliance evidence pack retains code-scanning counts by severity only, never alert paths, descriptions, or source excerpts. The Probe image is scanned with Grype at every push and HIGH/CRITICAL findings block the PR.

## Secret handling

### What the secret store buys

The secret store is not protection against a hostile integration: integrations are modules in one Python process with no isolation, so in-process code can still reach the object through runtime data and call `async_get()`. What the design buys: fewer copies (one file and one in-memory dict, not settings, not `entry.options`, not every settings snapshot that gets logged, diagnosed, or sent over the wire); no shared-object exposure (the settings dict is handed around freely, the secret store object never is, its repr prints only key names, values are reachable one key at a time through an explicit await, and no method returns all values at once); and a stronger file mode (`private=True`, 0o600, `atomic_writes=True`, matching core's auth store, so other uids cannot read it where the general file is world-readable). `ALLOWED_SECRET_KEYS` is enforced on every get and set so a future credential cannot drift into the store without first being added to `SECRET_SETTING_KEYS` and therefore to every masking and redaction path.

`async_migrate_legacy_secrets` logs only the count of moved values, never names or values; it `pop()`s rather than `get()`s so no None placeholder is left in settings; the legacy `firewall.addon_secret` key is removed outright; and the old store is rewritten with `async_save_now()`, not on the debounce timer, because until that save lands the plaintext copies are still on disk in the world-readable file.

The general Store is also `private=True, atomic_writes=True`: findings, per-user baselines, and firewall history are sensitive even with the secrets moved out, so the file is written 0o600 via temp file and rename (work item 1.1, D-8 option (a)).

### Fetch at use (SEC-3)

`ws_settings_set` routes secret values to the secret store; they never enter the settings dict. In the audit record every changed key is named but secret values are replaced with the placeholder before the record is built, so no raw secret enters the audit path; `_redact_secrets_deep` stays behind that as defense in depth. `_masked_settings` defensively pops any secret key from the settings copy so a stray value could never reach the wire.

The NVD key is fetched immediately before each HTTP request inside `_async_query_nvd` and dropped with that frame; no parameter, attribute, or global carries it between requests, and `_async_correlate_cves` asks only for presence because pacing depends only on whether a key exists. The GitHub token is fetched per repo inside `_fetch_repo_signals` and dropped; `async_refresh_github_signals` and integration_security.py check presence only. The UniFi keys are fetched into a short-lived `_Conn` whose repr masks the key (the generated dataclass repr would print it into any log line), used for one snapshot, and dropped; nothing long-lived holds a key. Pi-hole's `_Conn` is the same shape, carries the sid in a custom header so it never lands in a proxy access log, and logs out after every snapshot. unifi_core.py copies an explicit whitelist of fields per snapshot instead of copying `.raw` and redacting, so `x_passphrase`, `x_authkey`, serials, tokens, and the rest of the `x_*` family cannot leak into a panel payload; `_snapshot_wlans` copies only id, name, and enabled.

`INTEGRATION_LOCATOR_KEYS` are the only keys peripherals matching reads out of another integration's config entry (SEC-4), and the only keys Entity ReMap's template-mention fallback reads. Peripherals matching and Entity ReMap's fallback need to know where a device or entity lives, never its credentials; stringifying whole entries would sweep passwords into a search haystack, the exact pattern the scanner flags elsewhere. `iter_locator_strings` in peripherals.py is the single reading point: nested dicts are descended only under a locator key with the allowlist applied again at every level, non-string scalars are skipped, and nothing read is persisted beyond the entry id, domain, and title. A device path or entity id that appears only inside a stored password does not produce a match, and that is correct.

Entity ReMap's reference walk (`integration_refs.entry_entity_references`, decision of 2026-12-06) reads further, because a key allowlist could not see where integrations actually keep entity_ids (keymaster's door sensor sits under `sensorname`). It keeps the property SEC-4 exists for. Nothing under a credential-shaped key is read at all (`is_credential_key`), at any depth. Of what is read, only values that parse as an entity_id under core's `valid_entity_id` are ever returned, so a password, token or PIN cannot reach a result even if it were stored under an innocent key, unless the secret itself is literally of the form `domain.object_id`; the sweep additionally requires a known entity domain, and the tests carry such a secret-shaped value to prove it never surfaces. Nothing is logged, and nothing is persisted except the one value a per-location rewrite changes. The per-location rewrite (`async_rewrite_entry_reference`) is owner-only, refuses any location the walker did not itself report for the old id (so a credential key, a dict-key position or a modeled helper field cannot be written through it), and its backup is a record of the changed value only, never a snapshot of the entry. Alarmo's storage is read field by field from an explicit list; its `users` (the arm and disarm codes) and `config` are never read, and HA SOC never writes that file.

Diagnostics never include secrets, only whether each is configured; since SEC-1 the values do not pass through the module at all. `_PRIVATE_SETTING_KEYS` (`unifi_network_host`, `unifi_protect_host`, `observe_url`, `observe_host_name`) are not credentials but identify the installation, so they are redacted to a presence flag too. The `addon_paired` flag asks the secret store for presence only.

Entity ReMap backups are written 0o600 in a 0o700 directory (re-chmodding a wider existing one), because the previous config of a dashboard or helper is operator data; the `os.sep` strip on the backup stem is defense in depth. The hardcoded-credential scanner rule stores the assignment target plus a masked value (`token = "[redacted, 40 chars]"`), because if the match is real the literal is a live credential that would otherwise travel into the store, every WebSocket listing, and the GHSA export text (work plan item 1.3). The GHSA export is copy-to-clipboard only, never a submission channel; the confirmation names the stored snippet and the target integration because the copied text is the one thing in the view designed to leave the instance.

### Data disclosure

The CVE correlation pass sends device manufacturer and model strings from the device registry to NIST's NVD over HTTPS, together with the optional API key. Nothing else from the device registry leaves the instance. The pass is on by default, disclosed in the Settings tab, and switched off by `nvd_lookups_enabled` (D-12, work plan item 4.9).

The Login and threat origins lookup downloads DB-IP's public IP-to-Country Lite file from `download.db-ip.com` over HTTPS, and only when the owner has turned on `geo_lookup_enabled` and presses Download in Settings. The request carries no household address and no record data, only Home Assistant's standard User-Agent from the instance's public address; every lookup runs locally against the packed table in `<config>/ha_soc/` (mode 0600). The summary that uses it is owner-only and returns country codes and counts, never an address, and no country is stored on a detection, audit record, event or syslog line (geoip.py).

## Redaction rules

Redaction runs inside `AuditLog.async_log` itself, one chokepoint every record passes through, never per call site, so no path can forget it. Every detail payload passes through `_redact_service_data` (credential-shaped keys, deep) and `_redact_secrets_deep` (HA SOC's own secret setting keys). `_handle_call_service` performs no redaction of its own (work item 1.6).

- `_is_secret_key` also masks credential-like key names by pattern, on the key split into words at underscores, dashes, spaces and camelCase: any word `password`, `passwd`, `passphrase`, `passcode`, `pwd`, `secret`, `credential(s)`, `psk`, `authorization` or `bearer` (`wifi_password`, `client_secret`); a joined name containing `apikey`, `privatekey`, `secretkey`, `accesskey` and similar (`api-key`, `apiKey`, `private_key`, `usercode`); the words `otp`, `totp`, `hotp`, `cookie`; `token` or `auth` anywhere unless the key ends in a metadata word (`token_value`, `auth_header`, but `token_id`, `auth_type`); a last word of `session`, `token`, `pass`, `pin`, `key`, or ending in `code` (`bearer_token`, `pin_code`, `access_code`). Outcome-style names such as `status_code`, `error_code` and `country_code`, and names such as `token_id`, `code_slot`, `key_type` and `pin_count`, stay visible. The same redacted records feed the syslog export, so nothing credential-like reaches either sink.
- A key in `_REDACTED_SERVICE_DATA_KEYS` (`password`, `token`, `code`, `api_key`, `apikey`, `secret`, `pin`, `passphrase`, `access_token`, `refresh_token`, `client_secret`, `authorization`, `probe_secret`) is masked wherever it appears, any depth, inside lists too, matched case-insensitively on the exact key name; substring matching would eat harmless keys like `token_id` that the panel displays.
- `message` and `title` are masked for the `notify`, `tts`, and `persistent_notification` domains, and only for service-call records: a config-entry record for the same domain carries a title that is the entry's display name. What a notification said is personal, not operational; only that one was sent is recorded.
- `payload` is masked for `mqtt.publish`, because an MQTT payload carries whatever the automation put in it.
- Values are replaced unconditionally, even empty ones, so the log never reveals whether a field was filled in.
- `probe_secret` is in the list because the pairing secret rides in the `service_data` of every Probe service call, which the `call_service` event delivers straight into audit.py; without it the chain would archive the credential on every poll.
- `_redact_secrets_deep` masks any value under a `SECRET_SETTING_KEYS` key, however deeply nested (settings changes log under `detail["changes"][<key>]`), so `nvd_api_key` or `github_token` can never reach the append-only files verbatim. This is the shared enforcement point the red-team review asked for.

`SECRET_SETTING_KEYS` values are never logged verbatim and never returned raw to the frontend; every future credential-shaped setting must be added there. `REDACTED_PLACEHOLDER` is the literal "[redacted]".

## Audit chain integrity

The chain is tamper evidence, not tamper proofing. `async_verify_chain` proves the on-disk chain is internally consistent from the retention anchor forward: every surviving record's hash matches `prev_hash` plus its content, starting from the anchor when old day files expired or from the first record when nothing has. It cannot prove the files were never touched: anything with the same filesystem access (an SSH or Terminal add-on, Samba, the File Editor add-on, root on the host) can rewrite `chain_head.json`, the anchor, and every hash to match. Real integrity guarantees require exporting the chain off the box as it is written; the 0o600/0o700 modes match core's auth store but cannot protect against a same-uid attacker.

Verification reads the anchor, reset marker, and checkpoint from disk rather than memory, because it must judge what an attacker could have edited. The walk starts from whichever discontinuity is further along: the retention anchor (records legitimately expired) or the reset marker (records lost to a wipe). Both carry the seq and hash the surviving chain continues from; an anchored start can end in `ok`, a reset start never can while the marker exists. `last_seq` begins at the start point so expiry, possibly of every file, is not read as truncation. No surviving record may sit at or before the start point: the anchor asserts everything through its seq expired and the reset marker asserts everything through its seq was lost, so such a record is resurrected data or a forged marker. The first surviving record must be the start point's direct successor. A contradiction is reported under the contradicted marker's name (`anchor_inconsistent` or `chain_reset`).

Completeness, not just consistency: the walk can reach a clean end even if the newest records were deleted, because nothing on disk points forward to an unwritten record. The last record seen is cross-checked against the separately stored checkpoint; if the checkpoint is ahead, the tail was truncated since the last flush, the cheapest way to hide one's own recent actions (`tail_truncated`). This still cannot catch an attacker who rewrites both the log and `chain_head.json` (that needs an off-box anchor), but it closes the plain-truncation gap. A malformed anchor reads as absent, so verification starts at genesis and fails loudly if records really expired; a malformed reset marker likewise reads as absent and fails at the walk.

Trade-off of the head rebuild: before the rebuild existed, hash-consistent records appended past `chain_head.json` made verification fail because the final `prev_hash` differed from the head hash. Now, after a restart, such records are absorbed into the head when the head loaded cleanly and the records continue exactly from it, and the only trace is an `audit_head_rebuilt` event (CEF severity 5) that records the old and new seq. This is needed so a crash between the fsynced append and the head write does not reuse sequence numbers. It means an attacker with write access who appends correctly chained records is detected only through that event, which is consistent with the limit stated above that same-access attackers can rewrite the chain.

Wipe and rollback detection: after every successful flush the head is mirrored into the general store (`audit_head`), a separate file an attacker would have to falsify consistently. Only a successful flush advances the mirror. At startup an on-disk head that is absent or behind the mirror means the directory was wiped, replaced, or rolled back. The response is threefold: an `audit_chain_reset` record carrying both heads is written as the first record of the continued chain with the mirror's hash as its `prev_hash`, numbered `mirror_seq + 1`, so the discontinuity is itself chained; a Repairs issue is raised so a human sees it; and `chain_head.json` keeps a persistent reset marker. An on-disk head ahead of the mirror is normal: the mirror's save is debounced, so a crash can lose its last update while the head was written synchronously. While the marker exists, `async_verify_chain` reports `chain_reset` both when the store mirror is ahead of the on-disk head (wiped and not yet restarted) and while the head file carries the marker; the continued chain is still re-verified record by record, but `ok` would falsely claim an unbroken history, so until the marker ages out the honest answer is "reset, then clean" (work item 1.5). The Repairs issue is ERROR, not CRITICAL, because the chain has been continued and new records are being written; it means "evidence was destroyed and you must know", it is not fixable because nothing restores deleted records, and the operator's action is to investigate who could reach `.storage/`.

Failed-login flood: `login_fail` records come from http.ban warnings, which
an unauthenticated client can produce at will. Each is written as its own
record up to 30 per source address and 300 in total per minute; past that
they are counted, and when the minute ends one chained `login_fail_suppressed`
record gives the count, the number of distinct addresses and the ten
busiest. The per-address limit is well above any brute-force threshold, so
the detection rules still see every pattern they look for. Without the
limit, a flood could write without bound and the size cap would push older
records, possibly the evidence of an earlier compromise, out of the log.

Size-cap eviction: `audit_max_bytes` can remove day files that are younger
than `audit_retention_days`. Retention then moves the anchor forward and
verification still reports `ok`, so the loss would otherwise be silent. Any
such removal writes a chained `audit_retention_cap_evicted` record (files,
bytes, oldest and newest day, the cap and the retention period), and the
`audit_cap_eviction` detection raises it as HIGH, one per day.

File modes: the directory is 0o700 and every file in it is opened through `os.open` with 0o600, so no other uid can read the log; `makedirs`' mode is subject to umask and ignored for an existing directory, so the explicit chmod is what guarantees 0o700, and a plain `open()` would create files at the umask's 0o644. Files a pre-1.1 build left wider are tightened once at startup (work item 1.1).

## Boundary-widening checks

health.py watches for configuration that widens who can read HA SOC's private files or blinds its own capture (SEC-7, plus work item 1.7's ban-logger check): on-disk modes of `secrets.yaml` and `.storage`, add-ons known to map the config directory, backups stored without protection, a Samba share without authentication, and the `http.ban` logger being silenced. Every value those checks read is a file mode, a boolean, or an option key name, never a secret value; 0o077 masks exactly the group and other bits that let another uid reach a file, and the `# ha-soc-allow: storage_file_access` markers on those checks state exactly what is read. With X-Forwarded-For trusted from too many hosts, any of them can spoof a client IP and bans, trusted_networks, and every IP-based detection judge the wrong address, so a `trusted_proxies` network broader than /24 or /64 is flagged (work plan item 4.2). Trusted-networks mappings to an admin, the owner, or the admin group grant passwordless, MFA-free privileged login to anyone on that network. `_path_exists` in config_hygiene is `isfile()` only inside the www directory, with both sides realpath'd first, because a resource URL is attacker-influenceable and `/local/../../secrets.yaml` would otherwise be stat'd outside www. `_SERVICE_REF_OPAQUE_KEYS` (`data`, `data_template`, `variables`) are payload subtrees, so an `action:` key inside a notify payload is never treated as a service reference (work plan item 4.6). The add-on slug in an `addon:<slug>` log target is interpolated into a Supervisor URL, so only a slug the Supervisor reports installed is accepted. `safeHref` in the Network view is a client-side scheme gate for every external href: camera and thumbnail links are built from controller-supplied host strings, so a hostile controller could hand back a `javascript:` or `data:` URL; only http(s) reaches an anchor, and a value not parseable as an absolute URL is refused (work plan item 4.12).

The unused-install checks read the widest set of local sources of any hygiene check, and each read is bounded. The custom_components/ scan lists directory names and tests for a manifest; it opens no integration source. The dashboard-resource check opens only files under `www/` or `www/community/` after realpath-anchoring both sides (the same rail as `_path_exists`), refuses anything above 8 MB, and reads them for two regex patterns; the file content never enters a finding, only the element names. The YAML dashboard scan is off by default because it reads dashboard files from the configuration directory through core's loader, which resolves `!include` and `!secret`; the walker copies only `type` string values out of the loaded tree, so a secret referenced by a dashboard never reaches the store, the log, or the panel. Turning the scan on is the owner's explicit acceptance of that read, and the Settings text says so. HACS runtime data is read through `getattr` with defaults and any exception degrades to could_not_evaluate, so a HACS release that renames an attribute produces silence, not a false "unused" finding.

UniFi suggestion write-back is the second control in the project that changes something outside Home Assistant (the host firewall being the first) and is gated the same way: off by default, enabled only by the owner, and executed only through owner-only commands (`ws_network_security_suggestion_apply` and the four `unifi_containment/*` commands), each audit-logged whether it succeeds or fails. It authenticates with a separate write-scoped key (`unifi_network_write_api_key`) fetched at use and dropped; the read key never signs a write, so the threat model's assumption that controller keys are read-only holds for every path except this one, which the owner chose to open. The suggestion remediations are "disable this policy" and "disable this ACL rule": both are reversible in the controller UI, both are named in the confirmation with the undo path, and neither creates or reorders anything. The disable is a full-object PUT of the rule as HA SOC just read it, and the Integration API offers no version check, so an edit made to the same rule in the UniFi UI between that read and the write is overwritten; the confirmation says so. The target id is interpolated into a URL path and is accepted only as a plain token. `validate_write_config` refuses to enable write-back without the host and the write key, and `write_enabled` in the overview discloses only the flag, never whether a key is stored.

Client containment (`unifi_containment.py`, 2026-12-07) is the one write path that creates, reorders and deletes. It creates firewall policies matching one client's MAC (and, for quarantine, a switch ACL rule), moves them to the front of their zone pair's user-defined order, and on release deletes them. Its limits: every object it makes carries `[HA SOC containment] preset=<preset> mac=<mac>` in its description, and release and the containment list act only on objects with that marker, so a policy the owner made by hand is never touched; the console's own objects are the record of what is contained, so there is no second copy in HA SOC to drift. The plan is a dry run with the read key and writes nothing; apply plans again from a fresh read with the write key, so a stale plan is never what is applied. It refuses the gateway's own address, UniFi devices, this Home Assistant server's own addresses, a client the console does not list, and a client already contained, and it refuses to plan at all when the policy or ACL list comes back truncated, since then it cannot see what it already made. A failure part way through deletes what the attempt created, ACL rules first, and stops at an ACL rule that will not delete so the gateway blocks stay with it; the error and the audit entry name every object created and every object left in place. Reordering rewrites the user-defined order of the affected zone pairs, so a reorder the owner makes in the UniFi UI between HA SOC's read and its write is overwritten, as with the disable. The request bodies follow the 10.4.57 spec; that the console accepts them and the ordering call as written is unverified until tried on a live console (docs/UNIFI-LOCAL-API-CONTRACT.md, "Unverified").

## Detection false positives

Each rule's dominant false-positive shape, so an analyst knows how to sanity-check the alert:

- `mfa_lockout`, `mfa_code_reused`: a phone whose clock is wrong produces a run of wrong codes, and a password manager that fills the code for a second tab reuses one.
- `mfa_removed`: a user who moves to a new phone turns the authenticator app off and on again; an MFA reset by the owner is in the audit log as `mfa_reset`.
- `mfa_touch_unavailable`: an internet outage, or YubiCloud credentials that were revoked.
- `brute_force_ip`: a household's shared NAT or a busy guest network racks up failed logins from unrelated people, not one attacker.
- `success_after_failures`: the owner mistypes their password a few times, then logs in fine; `require_new_token` removes the noisiest sub-case, a background refresh that shared an IP with someone else's failures (D-9, work item 3.8).
- `new_ip_login`: carrier CGNAT or a VPN hands out a different prefix every session; such a user is flagged for the first `baseline_days_required` days on each prefix, the recorded secure-default trade, because amnesty would also cover an attacker's first login (D-9). Private and unparseable IPs are excluded, an unparseable address counting as private so garbage is never flagged.
- `off_hours_anomaly`: the owner is travelling or cannot sleep and genuinely operates the house at 3 am.
- `dormant_revival`: a seasonal resident disappears for months.
- `privilege_escalation`: none by design; a legitimate promotion looks identical to an attacker granting themselves admin, so the rule is an audit-trail entry, not proof of compromise.
- `mass_entity_burst`: a human tapping through many tiles by hand.
- `token_minting_anomaly`: setting up several devices in one sitting.
- `disabled_user_activity`: a forgotten wall tablet or old script retrying against a deactivated account.
- `probe_auth_rejected`: an outdated Probe build predating `probe_secret` is rejected with `no_secret` until updated; noisy but honest, since Core cannot tell it from a forger.
- Security Integrations Health's no-state row: an integration still starting up shows its entities as problems for the first moments after a restart (work plan item 4.5).

## Scanner rules: false positives and evasion

Every rule matches unobfuscated instances only: string-built calls, computed names, and encoded literals are invisible by design, and the Scanner tab says so (work plan item 4.8). Rules 7 through 10 only see what is statically visible in one file's AST; `THREAT-MODEL.md`'s "Cross-integration extraction rules" note holds the design rationale, and HA SOC's own code must pass all four with zero open findings without any special-casing of the `ha_soc` domain.

- Rule 2, `shell_injection_risk`: `shell=True` alone is not the signal, since a literal command is not attacker-controlled; the rule fires only alongside an argument built from an f-string, concatenation or %-format, or `.format()`. `os.system` and `os.popen` always hand their argument to a shell, so the interpolation co-condition alone triggers. False negative: a command assembled into a variable before the call.
- Rule 4, `insecure_deserialization`: `yaml.safe_load` never reaches the rule because its name is not `load`.
- Rule 5, `hardcoded_credential`: a name-pattern plus literal-string heuristic with no entropy check, so fixtures, docs examples, and test constants match too, an accepted permanent source of false positives; confidence stays medium forever by design. Two guards: `CONF_*` constants hold a config-schema key name, never a secret, and are excluded by name; an ALL_CAPS constant ending in `_KEY` or `_KEYS` (optionally `_NAME`) whose literal is a multi-word, digit-free lowercase identifier names a storage key (`PROBE_PAIRING_SECRET_KEY = "probe_pairing_secret"` is the shape). `API_KEY = "hunter2secret9"` still fires on its digits. Documented false negative: a digit-free, multi-word, lowercase credential assigned to an ALL_CAPS `*_KEY` name.
- Rule 7 (SEC-5 a), `foreign_config_entry_read`: a `config_entries.async_entries()` or `async_loaded_entries()` call qualifies when it passes no domain (indiscriminate) or a literal domain different from the scanned one (targeted). It fires only when, in the enclosing scope, a variable bound to the entries has its `.data` or `.options` consumed wholesale (f-string, `str()`/`dict()`/`json.dumps()`, logging, iteration, assignment onward beyond one recognized alias), or via a literal key outside `INTEGRATION_LOCATOR_KEYS` for an indiscriminate call, or a credential-shaped key for a targeted call; targeted enumeration fires only on credential-shaped keys because a visible read of one named domain's non-secret fields is how legitimate cross-integration features are built. Exempt: subscript or `.get` with a passing key, membership tests, and passing the mapping to a callable outside the consuming set (`str`, `repr`, `format`, `dict`, `list`, `tuple`, `set`, `sorted`, `iter`, `dumps`, `dump`, `pformat`, logger methods), whose effect is statically unknowable. Bare enumeration for `entry.domain` or `entry.state`, a variable domain, or a non-literal key never fires. False positive: a function that enumerates for domains and legitimately reads a non-locator field of a cooperating entry. Evasion: a domain or key held in a variable, or the mapping passed to a helper in another scope.
- Rule 8 (SEC-5 b), `storage_file_access`: only file-touching calls are inspected (`open`, `Path(...)`, `.read_text`/`.read_bytes`/`.write_text`/`.write_bytes`/`.open`, `os.path.join`, `hass.config.path`). Any literal containing `secrets.yaml` fires unconditionally, since no integration owns a namespace inside it. A literal whose path component is exactly `.storage` fires only when the following component (same literal or next literal argument) is visible and does not start with the scanned domain. False positive: a filename merely containing `secrets.yaml` (`my_secrets.yaml`), or a documented backup or migration helper. Evasion: a path assembled from variables, constants, or f-strings, or a file API outside the inspected set.
- Rule 9 (SEC-5 c), `foreign_hass_data_read`: fires on a subscript of an attribute named `data` whose base ends in `hass` or `_hass`, with a literal key that is a valid domain, is not the scanned domain or a key prefixed with it, and is not a core bootstrap HassKey name in `_CORE_HASS_DATA_KEYS`. A custom domain colliding with one of those names is a documented false negative. Reads and writes both fire. False positive: reading a core component's published slot, or a documented cooperating family. Evasion: a key in a variable or constant (the way most code spells `hass.data[DOMAIN]`), an f-string key, or `.get()`.
- Rule 10 (SEC-5 d), `foreign_storage_key`: fires on calls whose callee is `Store` (bare, dotted, or `Store[...]`) where the key (third positional or `key` keyword) is a literal whose first dotted component is not the scanned domain; `Store(hass, 1, "core.config_entries")` outside core opens another party's private file through the helper that owns its format. False positive: a documented shared namespace, or a brand-prefixed key predating the current domain. Evasion: a `Store` subclass under another name, or a key in a variable, constant, or f-string.
- `_is_own_namespace` treats a name as inside the scanned namespace when it equals the domain or is the domain followed by `.`, `_`, or `-`.
- Acknowledgment: `# ha-soc-allow: <pattern_id> <reason>` on the flagged line or the line above marks a finding acknowledged; it is still produced and stored (never a silent skip) but opens no Repairs issue. It is honored only for the four extraction rules, must name the exact pattern id, and must carry a non-empty reason. It is text-based on purpose so it is greppable where the code is; a comment-shaped string literal on the same line would also satisfy it, acceptable for an advisory mechanism.

Slug hardening for provenance lookups (work plan item 4.10, GH-1): the `owner/repo` slug comes from a third-party manifest's URLs, and yarl normalizes `..` path segments before sending, so an unvalidated slug like `../../user/repos` would redirect the owner's token to an arbitrary API path and cache the response. Every slug is validated against `^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$` with `.` and `..` components rejected outright; the endpoint is a hardcoded constant and the token is a header, never spliced into a URL. A 403 with `X-RateLimit-Remaining: 0` stops the whole refresh so a big install does not burn its quota discovering the limit one repo at a time.

UniFi and Pi-hole client hardening (work plan item 4.11): redirects are never followed (aiohttp strips only Authorization-family headers on cross-origin redirects, not custom ones like `X-API-KEY`), bodies are capped by both declared Content-Length and actual read (8 MB UniFi, 4 MiB Pi-hole), the whole Network overview runs under a 60 s wall-clock budget, pagination is bounded, and `_validate_host` rejects anything beyond a scheme, address, and port, since userinfo in the authority is a classic way to disguise the real target while the key rides along; an invalid host is shown as a configuration error, not "not configured". `_hosts_from_value` never raises on another integration's garbage host field. `_fetch_broadcast_rows` and `_fetch_network_map` swallow only `UniFiError` so a programming error surfaces loudly; the per-broadcast detail request that `_fetch_broadcast_rows` layers on top is independently non-fatal, so one SSID the console will not describe costs that SSID's findings and nothing else.

Integration Security is a provenance score, never a safety score; no surface may say Safe, Verified, or Trusted.

## Unverified

Security-relevant claims carried from code comments that were not re-verified in this pass:

- secrets_store.py:26-29 and store.py:22-25, 342-346: `private=True` / `atomic_writes=True` "matching what core itself uses for the auth store and password hashes" and "the same way core writes its own auth store".
- const.py:264-266: "The add-on's overall Supervisor security rating is 1, set unconditionally by its docker_api grant".
- const.py:293-294 and firewall.py `_derive_rule_family`: "the verified host carries global IPv6 on its LAN and VLAN" (recorded D-21 facts).
- github_provenance.py (original lines 25-30): "yarl normalizes `..` path segments before sending (verified in the work plan's section 6.1)".
- health.py `_check_samba_config_share`: "the official Samba add-on's exact option key names could not be verified against a live Supervisor from this environment, so the check probes the common shapes" (plan section 0, rule 5).
- ha_soc_probe/rootfs/etc/services.d/ha_soc_probe_firewall/run:243-244: "the Supervisor offers no verified hook that runs on add-on uninstall (work plan section 6.2, UNVERIFIED)".
- ha_soc_probe/rootfs/etc/services.d/ha_soc_probe/run:49 and ha_soc_probe_firewall/run:202-203: "the first live verification run found it at 0644", a historical observation.
- ha_soc_probe/config.yaml:42-43: the image-signing citation "docs source at commit 186ad06, docs/apps/security.md and docs/apps/publishing.md".
- unifi.py `async_disable_firewall_policy` and `async_disable_acl_rule`: the full-object `PUT` round trip (GET, strip `id`/`index`/`metadata`, set `enabled` false, PUT, GET) is verified against the 10.4.57 OpenAPI schemas (`Create or update firewall policy`, `ACL rule update`, `Patch firewall policy`) and against fakes, not against a live console.
- ha_soc_probe firewall `probe_capabilities`: that `iptables -m <ext> -h` and `-j <target> -h` exit zero exactly when the userspace extension is present is verified on iptables-legacy in a container, not on the shipped image; the first apply inside the test window is the kernel-side proof.
- ha_soc_probe without `NET_RAW` (Supervisor 2026.12 reduced capability set, decisions.md 2026-12-03): that the `iptables` and `ip6tables` binaries in the shipped Alpine 3.24 image are the nf_tables variant. The recorded live fact (iptables v1.8.11 nf_tables, ha_soc_probe/DOCS.md) predates the current base image digest, and the legacy variant opens a raw socket, which would need `NET_RAW`.
- ha_soc_probe without `NET_RAW`: that Alpine's `snmpd` opens no raw or packet socket for the MIB modules it loads. The run script shows none, but the daemon's own behavior was not traced.
- ha_soc_probe file capabilities: that no binary in the base image carries a file capability such as `cap_net_raw+ep`, which would stop that binary from executing once the capability is outside the bounding set. The Dockerfile sets none; the base image was not inspected with `getcap -r /`.
- ha_soc_probe firewall ICMP type numbers in `FIREWALL_ICMP_TYPES`: taken from the IANA ICMPv4 and ICMPv6 type registries, not verified against a live `ip6tables -p ipv6-icmp -h` listing.
- unused_installs.py `_hacs_installed_repositories`: the HACS repository attributes `data.installed`, `data.category`, `data.domain`, `data.file_name`, and `data.full_name` are read from memory of the HACS source, not from a local clone; every read has a default and the check degrades to could_not_evaluate.
- unused_installs.py `_defined_elements_sync`: that a bundle's `customElements.define` and `window.customCards.push` calls survive minification as literal strings has been checked against hand-written fixtures only, not against the cards installed on a live instance.
- audit.py:1729-1730 and websocket_api.py:739: "a busy install writes on the order of 10 MB of audit records per day"; the open-items report records the same figure but the live measurement is not in this repository.
