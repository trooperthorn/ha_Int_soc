"""Regression pins for the supported, versioned UniFi Local APIs."""
from __future__ import annotations

from pathlib import Path

from custom_components.ha_soc import unifi
from custom_components.ha_soc.const import (
    UNIFI_NETWORK_API_PATH,
    UNIFI_PROTECT_API_PATH,
)


def test_local_api_base_paths_match_official_server_templates() -> None:
    assert UNIFI_NETWORK_API_PATH == "/proxy/network/integration/v1"
    assert UNIFI_PROTECT_API_PATH == "/proxy/protect/integration/v1"


def test_network_acl_uses_only_documented_10_4_57_route() -> None:
    assert unifi._ACL_ENDPOINT_SUFFIXES == ("acl-rules",)


def test_protect_7_2_105_has_no_guessed_rest_event_calls() -> None:
    source = Path(unifi.__file__).read_text(encoding="utf-8")
    for undocumented in (
        'f"/events?',
        'f"/detections?',
        'f"/alarms?',
    ):
        assert undocumented not in source
    assert "/subscribe/events" in source


def test_network_device_statistics_uses_documented_route() -> None:
    source = Path(unifi.__file__).read_text(encoding="utf-8")
    assert "/statistics/latest" in source


# The one recorded exception to the documented-API rule (docs/decisions.md,
# "UniFi threat events"): the controller's private v2 API, for one read route,
# from one module. Any other module that reaches for it fails here.
_PRIVATE_MARKERS = ("/v2/api", "UNIFI_NETWORK_V2_PATH", "/api/s/", "cmd/stamgr")


def test_private_controller_api_is_confined_to_the_threat_reader() -> None:
    package = Path(unifi.__file__).parent
    allowed = {"unifi_threats.py", "const.py"}
    offenders = []
    for path in package.glob("*.py"):
        if path.name in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        offenders.extend(f"{path.name}: {m}" for m in _PRIVATE_MARKERS if m in text)
    assert offenders == []


def test_threat_reader_calls_only_traffic_flows_by_post() -> None:
    from custom_components.ha_soc import unifi_threats
    from custom_components.ha_soc.const import UNIFI_NETWORK_V2_PATH

    assert UNIFI_NETWORK_V2_PATH == "/proxy/network/v2/api/site"
    assert unifi_threats.TRAFFIC_FLOWS_ROUTE == "traffic-flows"
    source = Path(unifi_threats.__file__).read_text(encoding="utf-8")
    # Every request the module makes is a POST to the one route.
    assert source.count("await unifi._request(") == 2
    assert source.count('"POST", path') == 2
    for verb in ('"PUT"', '"DELETE"', '"PATCH"'):
        assert verb not in source
