"""One ranked list of the open work across HA SOC, grouped so each line is one decision.

Built only from what the store and the trackers already hold; it makes no
network request. Design notes are in docs/design.md.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from .const import FAILING_ENTRY_STATES, OPEN_FINDING_STATUSES, SEVERITY_ORDER

_RETRYING = "setup_retry"

# Per detection rule: what it means, then the next step.
_DETECTION_GUIDANCE: dict[str, tuple[str, str]] = {
    "brute_force_ip": (
        "One address failed to sign in many times in a short window.",
        "Check whether the address is one of your own devices with a stale password. If it is "
        "not, block it at the firewall, then resolve.",
    ),
    "success_after_failures": (
        "A sign-in succeeded right after several failures from the same address.",
        "Confirm with the account's owner that the sign-in was theirs. If not, change the "
        "password and revoke the account's sessions in Users & Access.",
    ),
    "new_ip_login": (
        "An account signed in from a network it has not used before.",
        "Confirm the person was away from their usual network. If they were not, change the "
        "password and revoke the account's sessions in Users & Access.",
    ),
    "off_hours_anomaly": (
        "An account was active in the quiet hours far more than it normally is.",
        "Check the Audit Log for what the account did, and adjust the quiet hours in Settings "
        "if this is normal for the household.",
    ),
    "dormant_revival": (
        "An account unused for a long time signed in again.",
        "Confirm the account is still needed. Deactivate it in Users & Access if it is not.",
    ),
    "privilege_escalation": (
        "An account gained administrator rights.",
        "Confirm you made this change. If not, remove the rights and review the Audit Log.",
    ),
    "mass_entity_burst": (
        "One account called services on many entities within a few minutes.",
        "Check the Audit Log for the calls. A scene or script explains it; an unknown source "
        "does not.",
    ),
    "token_minting_anomaly": (
        "Several long-lived tokens were created for one account in a short time.",
        "Review the account's tokens in Users & Access and revoke any you do not recognise.",
    ),
    "disabled_user_activity": (
        "A deactivated account was used.",
        "Revoke the account's sessions and tokens in Users & Access.",
    ),
    "audit_cap_eviction": (
        "The audit log reached its size limit and dropped records before the retention "
        "period ended.",
        "Raise the audit size limit or shorten retention in Settings, then resolve. Service "
        "calls usually take most of the space.",
    ),
    "external_audit_chain_break": (
        "An external audit source sent records that do not continue its previous chain.",
        "Check that source for a restart or reset before trusting its records.",
    ),
    "probe_auth_rejected": (
        "The Probe app refused HA SOC's credentials.",
        "Pair the Probe again in Settings.",
    ),
    "mfa_removed": (
        "Multi-factor sign-in was removed from an account.",
        "Confirm with the account's owner, and enrol it again in Users & Access.",
    ),
    "network_device_new": (
        "A device joined the network that the inventory had not seen before.",
        "Identify it in Network Devices, then acknowledge it or contain it.",
    ),
    "network_device_burst": (
        "Many new devices appeared on the network at once.",
        "Review them in Network Devices. A new access point or a guest visit explains it.",
    ),
    "network_port_opened": (
        "A watched device started listening on a new port.",
        "Check the device in Network Devices and confirm the service is expected.",
    ),
    "network_cert_changed": (
        "A watched device presented a different certificate.",
        "Confirm the device was updated or its certificate renewed.",
    ),
    "network_identity_shift": (
        "A device's name or address pattern changed in a way that suggests another device.",
        "Compare the device's history in Network Devices.",
    ),
    "network_device_down": (
        "A watched device stopped answering.",
        "Check its power and network link.",
    ),
    "network_duplicate_address": (
        "Two devices keep swapping one address.",
        "Give one of them a different fixed address in UniFi.",
    ),
}
_DEFAULT_GUIDANCE = (
    "A detection rule matched.",
    "Review the entries, then acknowledge or resolve them.",
)

_OUTAGE_GUIDANCE: dict[str, tuple[str, str]] = {
    "network": (
        "Every device of this integration went unavailable together, which points at the "
        "integration or its service, not at the devices.",
        "Check that the service or app behind it is running, then reload the integration.",
    ),
    "device": (
        "Every entity of these devices is unavailable.",
        "Check each device's power and network link.",
    ),
    "partial_device": (
        "Some entities of these devices are unavailable while others still report.",
        "Open Entity Reliability to see which. An entity for a feature the device no longer "
        "offers can be disabled.",
    ),
    "leftover": (
        "These entities belong to devices that no longer exist.",
        "Remove them in Entity Reliability.",
    ),
}


def _rank(severity: str) -> int:
    return SEVERITY_ORDER.index(severity) if severity in SEVERITY_ORDER else len(SEVERITY_ORDER)


def _worst(severities: list[str]) -> str:
    return min(severities, key=_rank) if severities else "info"


def _detection_items(detections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for detection in detections:
        if detection.get("status") == "open":
            groups[str(detection.get("rule_id"))].append(detection)
    items = []
    for rule_id, rows in groups.items():
        why, action = _DETECTION_GUIDANCE.get(rule_id, _DEFAULT_GUIDANCE)
        newest = max(rows, key=lambda row: str(row.get("last_seen") or ""))
        items.append(
            {
                "id": f"detection:{rule_id}",
                "source": "detections",
                "severity": _worst([str(row.get("severity")) for row in rows]),
                "title": newest.get("title") or rule_id.replace("_", " ").capitalize(),
                "count": len(rows),
                "why": why,
                "action": action,
                "tab": "network_devices" if rule_id.startswith("network_") else None,
                "newest": newest.get("last_seen"),
                "detection_ids": [row["id"] for row in rows if row.get("id")],
            }
        )
    return items


def _finding_items(
    findings: list[dict[str, Any]], *, source: str, noun: str, why: str, action: str
) -> list[dict[str, Any]]:
    """One line per severity, so a critical finding is never hidden behind low ones."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for finding in findings:
        if finding.get("status") in OPEN_FINDING_STATUSES:
            groups[str(finding.get("severity"))].append(finding)
    items = []
    for severity, rows in groups.items():
        first = rows[0].get("title") or rows[0].get("summary")
        title = str(first) if len(rows) == 1 and first else f"{len(rows)} {severity} {noun}"
        items.append(
            {
                "id": f"{source}:{severity}",
                "source": source,
                "severity": severity,
                "title": title,
                "count": len(rows),
                "why": why,
                "action": action,
                "tab": "scanner",
                "newest": max(str(row.get("last_seen") or "") for row in rows) or None,
            }
        )
    return items


def _integration_items(health: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = []
    for row in health:
        state = row.get("state")
        if row.get("disabled_by") or (state not in FAILING_ENTRY_STATES and state != _RETRYING):
            continue
        retrying = state == _RETRYING
        title = row.get("title") or row.get("domain")
        items.append(
            {
                "id": f"integration:{row.get('entry_id')}",
                "source": "integrations",
                "severity": "medium" if retrying else "high",
                "title": f"{title} {'keeps retrying its setup' if retrying else 'failed to set up'}",
                "count": 1,
                "why": row.get("reason")
                or "Home Assistant could not start this integration, so its entities are not "
                "updating.",
                "action": "Open the integration in Home Assistant, read its error, and reload "
                "it once the cause is fixed.",
                "tab": None,
                "ha_path": f"/config/integrations/integration/{row.get('domain')}",
                "newest": row.get("updated_at"),
            }
        )
    return items


def _outage_items(outages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One line per integration-wide outage; device outages share one line per kind."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for outage in outages:
        kind = str(outage.get("kind"))
        key = f"{kind}:{outage.get('key')}" if kind == "network" else kind
        groups[key].append(outage)
    items = []
    for key, rows in groups.items():
        kind = str(rows[0].get("kind"))
        why, action = _OUTAGE_GUIDANCE.get(kind, _OUTAGE_GUIDANCE["device"])
        count = sum(int(row.get("entity_count") or 0) for row in rows)
        names = sorted({str(row.get("title")) for row in rows})
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        items.append(
            {
                "id": f"outage:{key}",
                "source": "outages",
                "severity": "medium" if kind == "network" else "low",
                "title": f"{shown}: {count} unavailable {'entity' if count == 1 else 'entities'}",
                "count": count,
                "why": why,
                "action": action,
                "tab": "entity_reliability",
                "newest": min((str(row.get("since") or "") for row in rows), default="") or None,
            }
        )
    return items


def build_action_queue(
    *,
    detections: list[dict[str, Any]],
    vuln_findings: list[dict[str, Any]],
    scanner_findings: list[dict[str, Any]],
    misconfig_findings: list[dict[str, Any]],
    integration_health: list[dict[str, Any]],
    outages: list[dict[str, Any]],
    unacknowledged_devices: int,
    access_pending: str | None,
) -> list[dict[str, Any]]:
    """The open work, most severe first, then the larger group first."""
    items = _detection_items(detections)
    items += _finding_items(
        vuln_findings,
        source="vulnerabilities",
        noun="device vulnerabilities",
        why="A device's firmware or software version matches a published vulnerability.",
        action="Update the device. If the match is wrong or the risk is accepted, dismiss it "
        "with a note in the Vulnerability Scanner.",
    )
    items += _finding_items(
        scanner_findings,
        source="scanner",
        noun="integration code findings",
        why="Code in an installed custom integration matches a risky pattern.",
        action="Read the snippet in the Vulnerability Scanner. Confirm it, or dismiss it with "
        "a note if the use is safe.",
    )
    items += _finding_items(
        misconfig_findings,
        source="configuration",
        noun="configuration findings",
        why="A Home Assistant setting is weaker than the recommended one.",
        action="Each finding in the Vulnerability Scanner says what to change.",
    )
    items += _integration_items(integration_health)
    items += _outage_items(outages)
    if unacknowledged_devices:
        items.append(
            {
                "id": "inventory:unacknowledged",
                "source": "network_devices",
                "severity": "low",
                "title": f"{unacknowledged_devices} network "
                f"{'device has' if unacknowledged_devices == 1 else 'devices have'} not been "
                "reviewed",
                "count": unacknowledged_devices,
                "why": "New-device alerts are only useful once the devices already on the "
                "network are marked as yours.",
                "action": "Acknowledge the devices you recognise in Network Devices.",
                "tab": "network_devices",
                "newest": None,
            }
        )
    if access_pending:
        items.append(
            {
                "id": "access:pending",
                "source": "access",
                "severity": "medium",
                "title": access_pending,
                "count": 1,
                "why": "The kiosk list and Home Assistant's accounts or sign-in settings do "
                "not match yet.",
                "action": "Finish the step shown under Kiosks & Access in Users & Access.",
                "tab": "users",
                "newest": None,
            }
        )
    items.sort(key=lambda item: (_rank(item["severity"]), -item["count"], item["id"]))
    return items
