"""The http_insecure check on a Home Assistant Cloud remote URL, the Repairs
text of its findings, and reopening of a finding that auto-resolved and then
came back.
"""
from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import Mock, patch

import pytest

import homeassistant.helpers.issue_registry as ir
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.ha_soc.const import DOMAIN
from custom_components.ha_soc.health import IntegrationHealth
from custom_components.ha_soc.store import HaSocData

NO_SSL_ID = "misconfig:http_insecure:no_ssl"
EXTERNAL_URL_ID = "misconfig:http_insecure:external_url"
CLOUD_URL = "https://abcdef0123456789.ui.nabu.casa"


class CloudNotAvailable(HomeAssistantError):
    """Stands in for homeassistant.components.cloud.CloudNotAvailable."""


@pytest.fixture
def remote_ui_urls(hass: HomeAssistant):
    """A loaded cloud integration whose async_remote_ui_urls is a mock.

    The real component is not importable in the test environment (its Alexa
    and camera imports need numpy), so a module with the two names health.py
    uses, as core 2026.12 defines them, takes its place.
    """
    module = ModuleType("homeassistant.components.cloud")
    module.CloudNotAvailable = CloudNotAvailable
    module.async_remote_ui_urls = Mock(return_value=[CLOUD_URL])
    hass.config.components.add("cloud")
    with patch.dict(sys.modules, {"homeassistant.components.cloud": module}):
        yield module.async_remote_ui_urls


@pytest.fixture
async def health(hass: HomeAssistant) -> IntegrationHealth:
    store = HaSocData(hass)
    await store.async_load()
    return IntegrationHealth(hass, store)


async def _http_insecure(health: IntegrationHealth, http_conf: dict | None = None) -> dict[str, dict]:
    health._sweep_yaml_state = "stale"
    with patch(
        "homeassistant.config.async_hass_config_yaml",
        return_value={"http": http_conf or {}},
    ):
        findings = await health._check_http_insecure()
    return {finding["id"]: finding for finding in findings}


def _issue(hass: HomeAssistant, issue_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


async def test_cloud_remote_url_makes_no_ssl_informational(
    hass: HomeAssistant, health: IntegrationHealth, remote_ui_urls: Mock
) -> None:
    hass.config.external_url = CLOUD_URL

    finding = (await _http_insecure(health))[NO_SSL_ID]

    assert finding["severity"] == "info"
    assert "Home Assistant Cloud remote" in finding["summary"]
    assert finding["detail"]["cloud_remote"] is True
    assert _issue(hass, NO_SSL_ID) is None


async def test_cloud_remote_match_ignores_case_and_trailing_slash(
    hass: HomeAssistant, health: IntegrationHealth, remote_ui_urls: Mock
) -> None:
    hass.config.external_url = "https://ABCDEF0123456789.ui.nabu.casa/"
    remote_ui_urls.return_value = ["https://home.example.invalid", CLOUD_URL]

    finding = (await _http_insecure(health))[NO_SSL_ID]

    assert finding["severity"] == "info"


async def test_no_ssl_stays_low_without_the_cloud_integration(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    # A nabu.casa hostname alone proves nothing when cloud is not loaded.
    hass.config.external_url = CLOUD_URL

    finding = (await _http_insecure(health))[NO_SSL_ID]
    assert finding["severity"] == "low"
    assert finding["detail"]["cloud_remote"] is False
    assert _issue(hass, NO_SSL_ID) is not None


async def test_no_ssl_stays_low_when_cloud_is_not_the_explanation(
    hass: HomeAssistant, health: IntegrationHealth, remote_ui_urls: Mock
) -> None:
    hass.config.external_url = CLOUD_URL

    # Cloud is loaded but remote access is off or signed out.
    remote_ui_urls.side_effect = CloudNotAvailable
    finding = (await _http_insecure(health))[NO_SSL_ID]
    assert finding["severity"] == "low"

    # The external URL is some other host than this instance's remote URL.
    remote_ui_urls.side_effect = None
    remote_ui_urls.return_value = ["https://ffffffffffffffff.ui.nabu.casa"]
    finding = (await _http_insecure(health))[NO_SSL_ID]
    assert finding["severity"] == "low"

    # An http:// URL on the remote host is not TLS-protected.
    remote_ui_urls.return_value = [CLOUD_URL]
    hass.config.external_url = CLOUD_URL.replace("https://", "http://")
    finding = (await _http_insecure(health))[NO_SSL_ID]
    assert finding["severity"] == "low"
    assert _issue(hass, NO_SSL_ID) is not None


async def test_http_insecure_repairs_show_the_specific_finding(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    hass.config.external_url = "https://example.invalid"
    finding = (await _http_insecure(health))[NO_SSL_ID]
    issue = _issue(hass, NO_SSL_ID)
    assert issue is not None
    assert issue.translation_key == "misconfig_finding"
    assert issue.translation_placeholders == {
        "title": finding["title"],
        "summary": finding["summary"],
    }
    assert "http://" not in finding["summary"]

    hass.config.external_url = "http://example.invalid"
    finding = (await _http_insecure(health))[EXTERNAL_URL_ID]
    issue = _issue(hass, EXTERNAL_URL_ID)
    assert issue is not None
    assert issue.translation_key == "misconfig_finding"
    assert issue.translation_placeholders == {
        "title": finding["title"],
        "summary": finding["summary"],
    }


async def test_auto_resolved_finding_reopens_on_recurrence(hass: HomeAssistant) -> None:
    store = HaSocData(hass)
    await store.async_load()
    table = store.data["misconfig_findings"]

    store.async_upsert_finding(
        "misconfig_findings", "f1", {"status": "new", "first_seen": "2026-01-01T00:00:00+00:00"}
    )
    store.async_set_finding_status(
        "misconfig_findings", "f1", "resolved", by_user_id=None, note=None, at="2026-01-02T00:00:00+00:00"
    )

    store.async_upsert_finding(
        "misconfig_findings", "f1", {"status": "new", "first_seen": "2026-01-03T00:00:00+00:00"}
    )
    assert table["f1"]["status"] == "new"
    assert table["f1"]["status_by"] is None
    assert table["f1"]["status_at"] is None
    assert table["f1"]["first_seen"] == "2026-01-01T00:00:00+00:00"


@pytest.mark.parametrize("status", ["dismissed", "confirmed", "resolved"])
async def test_analyst_status_survives_recurrence(hass: HomeAssistant, status: str) -> None:
    store = HaSocData(hass)
    await store.async_load()

    store.async_upsert_finding("misconfig_findings", "f1", {"status": "new"})
    store.async_set_finding_status(
        "misconfig_findings", "f1", status, by_user_id="u1", note="seen", at="2026-01-02T00:00:00+00:00"
    )

    store.async_upsert_finding("misconfig_findings", "f1", {"status": "new"})
    stored = store.data["misconfig_findings"]["f1"]
    assert stored["status"] == status
    assert stored["status_by"] == "u1"
    assert stored["status_at"] == "2026-01-02T00:00:00+00:00"
    assert stored["note"] == "seen"


async def test_recurring_misconfig_finding_reopens_in_the_report(
    hass: HomeAssistant, health: IntegrationHealth
) -> None:
    hass.config.external_url = "https://example.invalid"
    await _http_insecure(health)

    hass.config.external_url = None
    assert await _http_insecure(health) == {}
    stored = health._store.data["misconfig_findings"][NO_SSL_ID]
    assert stored["status"] == "resolved"
    assert _issue(hass, NO_SSL_ID) is None

    hass.config.external_url = "https://example.invalid"
    await _http_insecure(health)
    stored = health._store.data["misconfig_findings"][NO_SSL_ID]
    assert stored["status"] == "new"
    assert _issue(hass, NO_SSL_ID) is not None
