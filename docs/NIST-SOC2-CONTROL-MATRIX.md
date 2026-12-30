# NIST SP 800-53 and SOC 2 Support Matrix

This is an engineering crosswalk, not a certification, attestation, or claim of
complete implementation. NIST describes SP 800-53 as a flexible organizational
control catalog, and SP 800-53A supplies customizable assessment procedures.
SOC 2 evaluates the controls of an in-scope service organization; software can
produce evidence but cannot replace governance, people, policy, or an auditor.

References: [NIST SP 800-53 Release 5.2.0](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final),
[NIST SP 800-53A Release 5.2.0](https://csrc.nist.gov/pubs/sp/800/53/a/r5/final),
[NIST SSDF 1.1](https://csrc.nist.gov/pubs/sp/800/218/final), and the
[AICPA Trust Services Criteria](https://www.aicpa-cima.com/resources/download/2017-trust-services-criteria-with-revised-points-of-focus-2022).

| Capability/evidence | NIST control support | SOC 2 criteria support | State and remaining work |
|---|---|---|---|
| Owner/admin authorization, least privilege, token/session actions | AC-2, AC-3, AC-5, AC-6, IA-2, IA-5 | CC6.1-CC6.3 | Implemented; org must review access and MFA evidence periodically |
| Multi-factor sign-in: authenticator app with optional YubiKey touch, code reuse refusal, lockout, per-account MFA state and optional deactivation (mfa_guard.py, mfa_policy.py) | AC-7, IA-2(1), IA-2(2), IA-2(8), IA-5 | CC6.1, CC6.6 | Implemented, hardening off by default. Enrollment cannot be forced, only reported or answered with deactivation; the checks beyond the 6-digit code apply only while HA SOC is running. Record the chosen method, hardening level and exemptions as evidence |
| Hash-chained audit with actor/category/time, retention and local-first flush | AU-2-AU-6, AU-8, AU-9, AU-11, AU-12 | CC2.2, CC4.1, CC7.2-CC7.4 | Implemented; protect backups and test restoration/chain verification |
| Selectable RFC 5424 JSON, RFC 5424 CEF 0, or bare JSON SIEM export over TLS/TCP/UDP; queue/drop/format status | AU-3-AU-6, AU-9, AU-12; SC-8, SC-23 | CC6.6, CC7.2-CC7.4 | Implemented, disabled by default; configure receiver/connector alerts, validate normalized fields, and prefer verified TLS |
| Optional Net-SNMP telemetry with SNMPv3 AuthPriv, exact-address binding, private credentials, read-only restricted VACM, and negative protocol tests | AC-3, AC-6, CA-7, CM-7, IA-5, SC-8, SI-4 | CC6.1, CC6.6, CC7.1-CC7.2 | Implemented, disabled by default; live HAOS namespace, manager ACL, authPriv-only, and SET-denial tests remain deployment evidence |
| Integration/device/security health, CVE and detection views | CA-7, RA-3, RA-5, SI-2, SI-4 | CC3.2, CC4.1, CC7.1 | Partial; define owners, SLAs, triage and closure evidence |
| Device SSH collection: owner-only, allowlisted reads, pinned host keys, output never persisted (ssh_devices.py) | AC-6, CM-8, IA-5, SC-8, SC-23 | CC6.1, CC6.6 | Key-based authentication with a controller-distributed key; no password stored; trust-on-first-use host-key pinning with hard refusal on change |
| Network device inventory from Probe netscan cycles and UniFi clients, with new-device, port, certificate and identity-shift detections (inventory.py) | CM-8, CM-8(3), SI-4 | CC6.1, CC7.1, CC7.2 | Partial. Automated detection of unrecognized devices on the Probe's own subnets and on networks the controller reports; owner verdict audited as `inventory_verdict_changed`. Identity is a MAC address, which the device chooses, so this is inventory and anomaly evidence, not device authentication (IA-3 is not supported). Not run against a live install; presence, export and diagnostics redaction are not built |
| UniFi configuration baseline and drift detection (config_ledger.py) | CM-2, CM-6, CM-8 | CC7.1, CC8.1 | Owner-accepted baseline, per-section drift, six-hourly observation audited as `unifi_config_drift`; read-only against the controller, and a partial fetch is refused rather than compared |
| Config change audit, safe defaults, versioned store | CM-2, CM-3, CM-5, CM-6, CM-8 | CC8.1 | Protected main branch has strict checks and checks-only auto-merge; monthly repository evidence captures observable policy and CI state; deployment records remain operational evidence |
| API limits, redirect refusal, validation, secret redaction | SC-7, SC-8, SC-23, SI-10, SI-11 | CC6.6, CC6.7, CC7.1 | Implemented at app boundary; verified TLS migration remains |
| Tests, CodeQL, dependency/static scans, pinned CI actions, disclosure policy | SA-11, SI-2, SI-7, SR-3, SR-4, SR-5, SR-6 | CC8.1, CC9.1, CC9.2 | Automated; strict merge gates, immutable future releases, SHA-256 assets, SPDX SBOM, build provenance, and monthly attested repository evidence are implemented; human risk acceptance remains organizational |
| Threat model and incident-oriented detections | RA-3, IR-4-IR-6, IR-8 | CC3.2, CC7.3-CC7.5 | Documented; org must exercise and retain incident evidence |
| Backup/recovery and operational availability findings | CP-2, CP-4, CP-9, CP-10, SI-13 | A1.1-A1.3, CC7.4 | Advisory/partial; perform restore and failover tests |

## Automated control checks

Compliance > Controls in the panel (`ha_soc/grc/controls`) runs these checks
on demand. Each one reads state HA SOC already keeps and returns pass, fail,
partial or not assessed with the evidence it used. A pass supports one part of
a control. It is not an assessment of the whole control. The table is rendered
from `custom_components/ha_soc/grc_controls.py`, and a test fails when it
falls out of step.

<!-- grc-catalog:start -->
| Control | Title | SOC 2 | Automated check |
|---|---|---|---|
| IA-2(1) | Multi-factor authentication for privileged accounts | CC6.1 | Fails if any active owner or administrator has no MFA; partial if one cannot be assessed |
| AC-2(3) | Disable inactive accounts | CC6.2 | Fails if an active non-owner account has not signed in for 90 days |
| IA-5 | Authenticator management (long-lived token age) | CC6.1 | Fails if any account holds a long-lived access token 365 days old or older |
| AU-9 | Protection of audit information | CC7.2 | Fails unless the local audit hash chain verifies end to end |
| AU-9(2) | Store audit records on a separate system | CC7.2, CC6.6 | Fails with Syslog export off; partial over UDP, TCP or unverified TLS |
| CM-6 | Configuration settings baseline (UniFi) | CC7.1, CC8.1 | Fails with no accepted UniFi baseline or any drift; not assessed if the controller cannot be read |
| CP-9 | System backup | A1.2 | Fails with no automatic backup scheduled or one overdue; partial if unencrypted, kept only on this host, or missing a running app |
| RA-5 | Vulnerability remediation within SLA | CC7.1 | Fails if a critical finding is open over 15 days or a high one over 30 |
<!-- grc-catalog:end -->

## Priority path to meet and exceed the targets

1. Finish verified TLS for HA, every controller, and Syslog; segment management
   networks and deny cleartext after validation. Restrict the optional SNMP
   listener to approved monitoring sources even though its payload is AuthPriv.
2. Maintain the protected checks-only merge gate, pinned workflow actions,
   immutable releases, SHA-256 assets, SPDX SBOM, provenance, and monthly
   evidence collection; investigate any partial-pack workflow failure.
3. Define control owners, system boundary/data classification, risk register,
   access-review cadence, vulnerability/patch SLAs, incident response, backup
   recovery objectives, vendor review, and exception expiry.
4. Extend the automated repository evidence with a signed runtime pack:
   user/MFA/access state, audit-chain
   verification, detections/findings and disposition, retention/export status,
   backup/restore test, CI/release attestations, and exception register.
5. Run quarterly control tests using SP 800-53A examine/interview/test methods;
   track samples, deviations, remediation, retest, approver, and expiry.
6. Commission an independent penetration test after deploying a staging copy
   and again after material trust-boundary changes. A clean scan never proves
   that no security issue exists.
