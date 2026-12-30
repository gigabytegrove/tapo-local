"""Sensor entities for TP-Link Local."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from enum import Enum
from typing import Any

from kasa import Feature

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_ENCRYPTION_TYPE, CONF_TRANSPORT, TRANSPORT_XOR, is_experimental_lock_model, lock_base_model, safe_raw_lock_status
from .lock_calibration import calibrated_label
from .lock_access import as_datetime, DOORBELL_RING, MODELS
from .coordinator import TPLinkLocalCoordinator
from .entity import TPLinkLocalEntity
from .kasa_feature_entity import MANUAL_FEATURE_IDS, TPLinkKasaFeatureEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors for the selected local backend."""
    coordinator: TPLinkLocalCoordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        TPLinkPollDiagnostic(coordinator, "outcome", "Connection status"),
        TPLinkPollDiagnostic(coordinator, "last_success", "Last successful poll"),
        TPLinkPollDiagnostic(coordinator, "last_duration_ms", "Poll duration"),
        TPLinkPollDiagnostic(coordinator, "consecutive_failures", "Consecutive failed polls"),
    ]

    entities.append(TPLinkConnectionProtocolSensor(coordinator))
    if coordinator.is_lock:
        entities.append(TPLinkPollDiagnostic(coordinator, "last_recovery_result", "Last address recovery"))
        entities.append(TPLinkDLKLAPBatterySensor(coordinator))
        if coordinator.device.read_only:
            entities.append(TPLinkExperimentalRawStatusSensor(coordinator))
            if is_experimental_lock_model(entry.data.get("model")):
                entities.append(TPLinkCalibratedStatusSensor(coordinator))
        if coordinator.sysinfo.get("rssi") is not None:
            entities.append(TPLinkDLKLAPRssiSensor(coordinator))
        if lock_base_model(entry.data.get("model")) in MODELS:
            for key, name in (
                ("last_unlock_method", "Last unlock method"),
                ("last_unlock_user", "Last unlocked by"),
                ("last_unlock_time", "Last unlock time"),
                ("last_unlock_credential", "Last unlock credential"),
                ("last_lock_time", "Last lock time"),
                ("last_lock_activity", "Last lock activity"),
                ("last_access_result", "Last access result"),
                ("last_alarm", "Last alarm"),
                ("access_history", "Recent access records"),
            ):
                entities.append(TPLinkLockAccessSensor(coordinator, key, name))
            if (lock_base_model(entry.data.get("model")) == "DL105"
                    or coordinator.lock_access.get("last_doorbell_ring")):
                entities.append(TPLinkLockAccessSensor(
                    coordinator, "last_doorbell_ring", "Last doorbell ring"))
        async_add_entities(entities)
        return

    if coordinator.device.get_feature("rssi"):
        entities.append(TPLinkRssiSensor(coordinator))

    if "on_time" in coordinator.sysinfo:
        entities.append(TPLinkOnTimeSensor(coordinator))

    if coordinator.device.get_feature("pir_adc_value"):
        entities.append(TPLinkPirAdcSensor(coordinator))
    if coordinator.device.get_feature("pir_percent"):
        entities.append(TPLinkPirPercentSensor(coordinator))

    for feature_id, feature in coordinator.device.features.items():
        if feature_id in MANUAL_FEATURE_IDS or feature.type != Feature.Type.Sensor:
            continue
        value = coordinator.device.feature_value(feature_id)
        if isinstance(value, bool):
            continue
        entities.append(TPLinkFeatureSensor(coordinator, feature_id))

    for child in coordinator.device.children:
        for feature_id, feature in child.features.items():
            if feature.type != Feature.Type.Sensor:
                continue
            value = child.feature_value(feature_id)
            if isinstance(value, bool):
                continue
            entities.append(
                TPLinkFeatureSensor(coordinator, feature_id, target=child)
            )

    async_add_entities(entities)


# Lets Home Assistant use these readings in the Energy dashboard.
ENERGY_FEATURES: dict[str, tuple[SensorDeviceClass, SensorStateClass]] = {
    "current_consumption": (SensorDeviceClass.POWER, SensorStateClass.MEASUREMENT),
    "voltage": (SensorDeviceClass.VOLTAGE, SensorStateClass.MEASUREMENT),
    "current": (SensorDeviceClass.CURRENT, SensorStateClass.MEASUREMENT),
    "consumption_today": (
        SensorDeviceClass.ENERGY, SensorStateClass.TOTAL_INCREASING
    ),
    "consumption_this_month": (
        SensorDeviceClass.ENERGY, SensorStateClass.TOTAL_INCREASING
    ),
    "consumption_total": (
        SensorDeviceClass.ENERGY, SensorStateClass.TOTAL_INCREASING
    ),
}


class TPLinkPollDiagnostic(TPLinkLocalEntity, SensorEntity):
    """Expose cached connection health even when ordinary entities are offline."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, metric, name):
        super().__init__(coordinator, key=f"poll_{metric}", name=None)
        self._attr_translation_key = f"poll_{metric}"
        self.metric = metric
        if metric == "last_success":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif metric == "last_duration_ms":
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        if self.metric == "last_recovery_result":
            return getattr(self.coordinator, "last_recovery_result", "not_attempted")
        return getattr(self.coordinator.connection_health, self.metric)


class TPLinkConnectionProtocolSensor(TPLinkLocalEntity, SensorEntity):
    """Expose the selected transport from configuration, without any network read."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    _attr_translation_key = "connection_protocol"

    def __init__(self, coordinator):
        super().__init__(coordinator, key="connection_protocol", name=None)

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        data = self.coordinator.entry.data
        return str(data.get(CONF_ENCRYPTION_TYPE) or data.get(CONF_TRANSPORT, TRANSPORT_XOR)).upper()


class TPLinkDLKLAPBatterySensor(TPLinkLocalEntity, SensorEntity):
    """DLKLAP lock battery level."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="battery", name="Battery")

    @property
    def native_value(self):
        info = self.coordinator.sysinfo
        for key in ("battery_percentage", "battery_percent", "battery"):
            value = info.get(key)
            if value is not None:
                return value
        return None


class TPLinkDLKLAPRssiSensor(TPLinkLocalEntity, SensorEntity):
    """DLKLAP lock Wi-Fi RSSI when supplied by the lock."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="rssi", name="Wi-Fi signal")

    @property
    def native_value(self):
        return self.coordinator.sysinfo.get("rssi")


class TPLinkRssiSensor(TPLinkKasaFeatureEntity, SensorEntity):
    """Wi-Fi RSSI from python-kasa."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, "rssi", key="rssi", name="Wi-Fi signal")

    @property
    def native_value(self):
        return self.feature_value


class TPLinkOnTimeSensor(TPLinkLocalEntity, SensorEntity):
    """Current relay on-time from the raw device sysinfo."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="on_time", name="On time")

    @property
    def native_value(self):
        return self.coordinator.sysinfo.get("on_time")


class TPLinkPirAdcSensor(TPLinkKasaFeatureEntity, SensorEntity):
    """Raw PIR ADC value."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, "pir_adc_value", key="pir_adc", name="PIR ADC")

    @property
    def native_value(self):
        return self.feature_value


class TPLinkPirPercentSensor(TPLinkKasaFeatureEntity, SensorEntity):
    """Calculated PIR signal percentage."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, "pir_percent", key="pir_percent", name="PIR signal")

    @property
    def native_value(self):
        value = self.feature_value
        return round(float(value), 2) if value is not None else None


class TPLinkFeatureSensor(TPLinkKasaFeatureEntity, SensorEntity):
    """Any additional read-only scalar feature provided by python-kasa."""

    def __init__(
        self,
        coordinator: TPLinkLocalCoordinator,
        feature_id: str,
        *,
        target=None,
    ) -> None:
        super().__init__(coordinator, feature_id, target=target)
        feature = self.feature
        if feature is None:
            return

        unit = feature.unit
        if isinstance(unit, Enum):
            unit = unit.value
        if unit is not None:
            self._attr_native_unit_of_measurement = str(unit)

        value = self.feature_value
        if feature_id == "battery_level":
            self._attr_device_class = SensorDeviceClass.BATTERY
            self._attr_native_unit_of_measurement = PERCENTAGE
        elif feature_id == "temperature":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
        elif feature_id == "humidity":
            self._attr_device_class = SensorDeviceClass.HUMIDITY
            self._attr_native_unit_of_measurement = PERCENTAGE
        elif isinstance(value, datetime):
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif isinstance(value, timedelta):
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_native_unit_of_measurement = UnitOfTime.SECONDS

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            self._attr_state_class = SensorStateClass.MEASUREMENT

        if feature_id in ENERGY_FEATURES:
            self._attr_device_class, self._attr_state_class = ENERGY_FEATURES[
                feature_id
            ]

    @property
    def native_value(self) -> Any:
        value = self.feature_value
        if isinstance(value, Enum):
            return value.value if isinstance(value.value, (str, int, float, bool)) else value.name
        if isinstance(value, timedelta):
            return value.total_seconds()
        if isinstance(value, (str, int, float, date, datetime)) or value is None:
            return value
        return str(value)


class TPLinkExperimentalRawStatusSensor(TPLinkLocalEntity, SensorEntity):
    """Uninterpreted bolt-state code for community qualification."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="raw_lock_status", name="Raw lock status")

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.lock_status_is_fresh
        )

    @property
    def native_value(self):
        if not self.available:
            return None
        return safe_raw_lock_status(self.coordinator.sysinfo.get("lock_status"))


class TPLinkCalibratedStatusSensor(TPLinkLocalEntity, SensorEntity):
    """Read-only physical position inferred from owner-confirmed observations."""

    _attr_icon = "mdi:lock"

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="lock_status", name="Lock status")

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.lock_status_is_fresh
            and self.coordinator.device.read_only
        )

    @property
    def native_value(self) -> str | None:
        if not self.available:
            return None

        entry = self.coordinator.entry

        if lock_base_model(self.coordinator.model) != lock_base_model(
            entry.data.get("model")
        ):
            return None

        return calibrated_label(
            entry,
            self.coordinator.sysinfo.get("lock_status"),
        )



class TPLinkLockAccessSensor(TPLinkLocalEntity, SensorEntity):
    """Device-reported access metadata; unknown is never a fabricated value."""

    def __init__(self, coordinator: TPLinkLocalCoordinator, key: str, name: str) -> None:
        super().__init__(coordinator, key=key, name=name)
        self.key = key
        if key in ("last_unlock_time", "last_lock_time", "last_doorbell_ring"):
            self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def available(self) -> bool:
        return (super().available and self.coordinator.lock_status_is_fresh
                and self.coordinator.lock_access.get("fresh", True)
                and self.native_value is not None)

    @property
    def native_value(self):
        data = self.coordinator.lock_access
        unlock = data.get("last_unlock") or {}
        if self.key == "access_history":
            return len(data["records"]) if data.get("history_supported") else None
        if self.key == "last_access_result":
            return data.get("last_result")
        if self.key == "last_alarm":
            return (data.get("last_alarm") or {}).get("description")
        if self.key == "last_doorbell_ring":
            return as_datetime((data.get("last_doorbell_ring") or {}).get("timestamp"))
        if self.key == "last_unlock_time":
            return as_datetime(unlock.get("timestamp"))
        if self.key == "last_lock_time":
            return as_datetime(next((r["timestamp"] for r in data.get("records", []) if r["event_type"] == "lock"), None))
        if self.key == "last_lock_activity":
            return next((r["event_type"] for r in data.get("records", [])
                         if r["event_type"] != DOORBELL_RING), None)
        if self.key == "last_unlock_credential":
            return unlock.get("credential")
        return unlock.get("method" if self.key == "last_unlock_method" else "user")

    @property
    def extra_state_attributes(self):
        data = self.coordinator.lock_access
        if self.key == "last_unlock_user":
            return {"credential": (data.get("last_unlock") or {}).get("credential")}
        if self.key == "last_alarm":
            alarm = data.get("last_alarm")
            if not alarm:
                return None
            return {
                "timestamp": as_datetime(alarm["timestamp"]).isoformat(),
                "record_index": alarm.get("record_index"),
                "event_type": alarm["event_type"],
                "method": alarm.get("method"),
                "result": alarm.get("result"),
                "alarm_type": alarm.get("alarm_type"),
                "wrong_try_type": alarm.get("wrong_try_type"),
            }
        if self.key != "access_history":
            return None
        if not data.get("history_supported"):
            return None
        return {"total_count": data.get("total"), "records": [
            {**record, "timestamp": as_datetime(record["timestamp"]).isoformat()}
            for record in data["records"]
        ]}
