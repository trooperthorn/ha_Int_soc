"""Sensors exposing HA SOC's analysis output as entities so users can
automate on them (e.g. notify when sensor.ha_soc_posture_score drops below
a threshold, or when a specific user's risk sensor goes critical).
"""
from __future__ import annotations

import homeassistant.util.dt as dt_util
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import HaSocConfigEntry
from .const import DOMAIN, SIGNAL_UPDATE


def _device_info() -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, "ha_soc")},
        name="HA SOC",
        manufacturer="HA SOC",
        entry_type=DeviceEntryType.SERVICE,
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: HaSocConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime = entry.runtime_data
    async_add_entities(
        [
            PostureScoreSensor(runtime),
            OpenDetectionsSensor(runtime),
            UsersAtRiskSensor(runtime),
            *(NetworkDeviceCountSensor(runtime, key) for key in NETWORK_COUNT_SENSORS),
            UniFiThreats24hSensor(runtime),
        ]
    )

    added_user_ids: set[str] = set()

    @callback
    def _sync_user_sensors() -> None:
        results = runtime.risk.last_risk_results or {}
        new_entities = [
            UserRiskSensor(runtime, user_id)
            for user_id in results
            if user_id not in added_user_ids
        ]
        if new_entities:
            added_user_ids.update(e.user_id for e in new_entities)
            async_add_entities(new_entities)

    _sync_user_sensors()
    entry.async_on_unload(
        async_dispatcher_connect(hass, f"{SIGNAL_UPDATE}_dashboard", _sync_user_sensors)
    )


class _BaseSocSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime) -> None:
        self._runtime = runtime
        self._attr_device_info = _device_info()
        self._unsub = None

    async def async_added_to_hass(self) -> None:
        self._unsub = async_dispatcher_connect(
            self.hass, f"{SIGNAL_UPDATE}_dashboard", self._handle_update
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        # Nothing here is keyed on the entity_id, so a rename applies in place.
        super().async_entity_id_changed(old_entity_id)

    @callback
    def _handle_update(self, *_args) -> None:
        self.async_write_ha_state()


# count key -> icon. Counts only: the inventory is owner-only and an entity state
# is readable by every user and automation, so no device detail becomes an attribute.
NETWORK_COUNT_SENSORS = {
    "known": "mdi:lan",
    "unacknowledged": "mdi:lan-pending",
    "watched": "mdi:eye",
    "offline": "mdi:lan-disconnect",
}


class NetworkDeviceCountSensor(_BaseSocSensor):
    """One number from the network inventory: known, unacknowledged, watched or offline.

    "offline" counts watched devices that stopped answering; an unwatched device
    is never reported down, so it is not counted there either.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, runtime, key: str) -> None:
        super().__init__(runtime)
        self._key = key
        self._attr_translation_key = f"network_devices_{key}"
        self._attr_unique_id = f"{DOMAIN}_network_devices_{key}"
        self._attr_icon = NETWORK_COUNT_SENSORS[key]

    async def async_added_to_hass(self) -> None:
        self._unsub = async_dispatcher_connect(
            self.hass, f"{SIGNAL_UPDATE}_inventory", self._handle_update
        )

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        # Core only counts the opt-in on this class or a subclass of it, because
        # this class overrides async_added_to_hass itself.
        super().async_entity_id_changed(old_entity_id)

    @property
    def native_value(self) -> int:
        return self._runtime.inventory.counts()[self._key]


class UniFiThreats24hSensor(_BaseSocSensor):
    """Threat events the UniFi monitor stored in the last 24 hours, ignored ones excluded.

    A count only: the rows name clients by address and MAC, and entity state is
    readable by every user and automation. Unavailable while the monitor is off,
    so a zero always means "watched and quiet", never "not looking".
    """

    _attr_translation_key = "unifi_threats_24h"
    _attr_icon = "mdi:shield-alert"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_unique_id = f"{DOMAIN}_unifi_threats_24h"

    async def async_added_to_hass(self) -> None:
        self._unsub = async_dispatcher_connect(
            self.hass, f"{SIGNAL_UPDATE}_unifi_history", self._handle_update
        )

    @property
    def available(self) -> bool:
        return self._runtime.unifi_monitor.enabled

    @property
    def native_value(self) -> int:
        since = int(dt_util.utcnow().timestamp() * 1000) - 86_400_000
        return self._runtime.unifi_history.threats_count_since(since)


class PostureScoreSensor(_BaseSocSensor):
    _attr_translation_key = "posture_score"
    _attr_icon = "mdi:shield-check"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_unique_id = f"{DOMAIN}_posture_score"

    @property
    def native_value(self) -> int | None:
        posture = self._runtime.risk.last_posture_result
        return posture["score"] if posture else None

    @property
    def extra_state_attributes(self) -> dict:
        # Grade only; the per-term breakdown stays behind the access-gated ha_soc/risk/posture command.
        posture = self._runtime.risk.last_posture_result or {}
        return {"grade": posture.get("grade")}


class OpenDetectionsSensor(_BaseSocSensor):
    _attr_translation_key = "open_detections"
    _attr_icon = "mdi:alert-decagram"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_unique_id = f"{DOMAIN}_open_detections"

    @property
    def native_value(self) -> int:
        return len(
            [
                d
                for d in self._runtime.store.data["detections"].values()
                if d.get("status") == "open"
            ]
        )


class UsersAtRiskSensor(_BaseSocSensor):
    _attr_translation_key = "users_at_risk"
    _attr_icon = "mdi:account-alert"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_unique_id = f"{DOMAIN}_users_at_risk"

    @property
    def native_value(self) -> int:
        results = self._runtime.risk.last_risk_results or {}
        return len([r for r in results.values() if r.get("score", 0) >= 60])


class UserRiskSensor(_BaseSocSensor):
    _attr_icon = "mdi:account-lock"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, runtime, user_id: str) -> None:
        super().__init__(runtime)
        self.user_id = user_id
        self._attr_unique_id = f"{DOMAIN}_risk_{user_id}"
        # Name derives from the immutable user id, not the display name.
        self._attr_name = f"Risk {user_id[:8]}"

    @property
    def native_value(self) -> int | None:
        result = (self._runtime.risk.last_risk_results or {}).get(self.user_id)
        return result["score"] if result else None

    @property
    def extra_state_attributes(self) -> dict:
        # band only: entity attributes have no per-user ACL, so factors stay behind require_soc_access.
        result = (self._runtime.risk.last_risk_results or {}).get(self.user_id) or {}
        return {"band": result.get("band")}

    @property
    def available(self) -> bool:
        return self.user_id in (self._runtime.risk.last_risk_results or {})
