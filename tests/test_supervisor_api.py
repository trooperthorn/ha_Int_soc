"""supervisor_api.passthrough: core 2026.12's helper first, the old key as fallback.

The harness runs core 2026.10.4, where only ``hassio.const.DATA_COMPONENT``
exists. The 2026.12 helper is patched onto the handler module to stand in for
the newer core, and removed to stand in for the older one, so both branches
run here whatever core the harness ships.
"""
from __future__ import annotations

from homeassistant.components.hassio import handler as hassio_handler
from homeassistant.core import HomeAssistant

from custom_components.ha_soc import supervisor_api


async def test_uses_core_helper_when_present(hass: HomeAssistant, monkeypatch) -> None:
    client = object()
    seen: list[HomeAssistant] = []

    def _helper(h: HomeAssistant) -> object:
        seen.append(h)
        return client

    monkeypatch.setattr(
        hassio_handler, "get_supervisor_passthrough_client", _helper, raising=False
    )

    assert supervisor_api.passthrough(hass) is client
    assert seen == [hass]


async def test_falls_back_to_data_component_on_older_cores(
    hass: HomeAssistant, monkeypatch
) -> None:
    from homeassistant.components.hassio.const import DATA_COMPONENT

    monkeypatch.delattr(hassio_handler, "get_supervisor_passthrough_client", raising=False)
    client = object()
    hass.data[DATA_COMPONENT] = client

    assert supervisor_api.passthrough(hass) is client
