"""Renaming an HA SOC entity applies in place (core 2026.11 lifecycle hooks).

Core removes and re-adds an entity of a custom integration on an entity_id change
unless every class of its own that overrides async_added_to_hass or
async_will_remove_from_hass also opts in with async_entity_id_changed. A re-add runs
async_will_remove_from_hass, so counting those calls tells the two paths apart.
"""
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_component import DATA_INSTANCES
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ha_soc.binary_sensor import SuspiciousActivityBinarySensor
from custom_components.ha_soc.const import DOMAIN, SIGNAL_UPDATE
from custom_components.ha_soc.sensor import _BaseSocSensor

# Setting up the entry writes runtime files into the config directory; see conftest.py.
ISOLATED_CONFIG_DIR = True


@pytest.mark.parametrize(
    ("platform", "unique_id", "signal"),
    [
        ("binary_sensor", f"{DOMAIN}_suspicious_activity", f"{SIGNAL_UPDATE}_detections"),
        ("sensor", f"{DOMAIN}_posture_score", f"{SIGNAL_UPDATE}_dashboard"),
        ("sensor", f"{DOMAIN}_network_devices_known", f"{SIGNAL_UPDATE}_inventory"),
    ],
)
async def test_entity_id_change_is_applied_in_place(
    hass: HomeAssistant, platform: str, unique_id: str, signal: str
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="HA SOC")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    old_entity_id = registry.async_get_entity_id(platform, DOMAIN, unique_id)
    assert old_entity_id is not None
    new_entity_id = f"{platform}.renamed_{unique_id}"

    removed = []
    with (
        patch.object(
            SuspiciousActivityBinarySensor,
            "async_will_remove_from_hass",
            autospec=True,
            side_effect=lambda entity: removed.append(entity.entity_id),
        ),
        patch.object(
            _BaseSocSensor,
            "async_will_remove_from_hass",
            autospec=True,
            side_effect=lambda entity: removed.append(entity.entity_id),
        ),
    ):
        registry.async_update_entity(old_entity_id, new_entity_id=new_entity_id)
        await hass.async_block_till_done()

    assert removed == []
    assert hass.states.get(old_entity_id) is None
    assert hass.states.get(new_entity_id) is not None

    # The dispatcher subscription made in async_added_to_hass still drives the entity.
    entity = hass.data[DATA_INSTANCES][platform].get_entity(new_entity_id)
    assert entity is not None
    with patch.object(entity, "async_write_ha_state") as write:
        async_dispatcher_send(hass, signal)
        await hass.async_block_till_done()
    write.assert_called()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
