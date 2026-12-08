"""supervisor_api.passthrough: core 2026.12's helper first, the old key as fallback.

The harness runs core 2026.12.0, which has the helper and no longer has
``hassio.const.DATA_COMPONENT``. The helper is patched onto the handler module to
stand in for the newer core; for the older one it is removed and the old key is
put back on the const module, so both branches run here whatever core the
harness ships.
"""
from __future__ import annotations

from homeassistant.components.hassio import const as hassio_const, handler as hassio_handler
from homeassistant.util.hass_dict import HassKey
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
    # Core 2026.10.0 defines it as HassKey(DOMAIN), DOMAIN being "hassio" (hassio/const.py).
    data_component = HassKey("hassio")
    monkeypatch.setattr(hassio_const, "DATA_COMPONENT", data_component, raising=False)
    monkeypatch.delattr(hassio_handler, "get_supervisor_passthrough_client", raising=False)
    client = object()
    hass.data[data_component] = client

    assert supervisor_api.passthrough(hass) is client
