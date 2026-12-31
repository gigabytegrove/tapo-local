"""Number entities for TP-Link Local."""

from __future__ import annotations

from enum import Enum

from kasa import Feature

from homeassistant.components.number import NumberEntity
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.exceptions import HomeAssistantError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import PIR_TIMEOUT_MIN_MS, PIR_TIMEOUT_MAX_MS
from .entity import TPLinkLocalEntity
from .errors import TPLinkLocalRuntimeError
from .transport_migration import entry_mac
from .coordinator import TPLinkLocalCoordinator
from .kasa_feature_entity import TPLinkKasaFeatureEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Expose every python-kasa Number feature."""
    coordinator: TPLinkLocalCoordinator = entry.runtime_data
    if coordinator.is_lock:
        async_add_entities([])
        return
    entities = [
        TPLinkFeatureNumber(coordinator, feature_id)
        for feature_id, feature in coordinator.device.features.items()
        if feature.type == Feature.Type.Number and feature_id not in {"brightness", "color_temperature", "fan_speed_level"}
    ]
    if (
        coordinator.device.supports_pir_maintenance
        and coordinator.device.get_feature("pir_cold_time") is None
        and coordinator.device.pir_inactivity_timeout is not None
    ):
        entities.append(TPLinkPirTimeoutNumber(coordinator))
    for child in coordinator.device.children:
        entities.extend(
            TPLinkFeatureNumber(coordinator, feature_id, target=child)
            for feature_id, feature in child.features.items()
            if feature.type == Feature.Type.Number
        )
    async_add_entities(entities)


class TPLinkFeatureNumber(TPLinkKasaFeatureEntity, NumberEntity):
    """A writable numeric python-kasa feature."""

    def __init__(
        self,
        coordinator: TPLinkLocalCoordinator,
        feature_id: str,
        *,
        target=None,
    ) -> None:
        super().__init__(coordinator, feature_id, target=target)
        feature = self.feature
        if feature is not None:
            self._attr_native_min_value = feature.minimum_value
            self._attr_native_max_value = feature.maximum_value
            unit = feature.unit
            if isinstance(unit, Enum):
                unit = unit.value
            if unit is not None:
                self._attr_native_unit_of_measurement = str(unit)

    @property
    def native_value(self) -> float | None:
        value = self.feature_value
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    async def async_set_native_value(self, value: float) -> None:
        await self.async_set_feature(value)


class TPLinkPirTimeoutNumber(TPLinkLocalEntity, NumberEntity):
    """Hardware motion inactivity timeout (not HA motion event duration)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_native_min_value = PIR_TIMEOUT_MIN_MS
    _attr_native_max_value = PIR_TIMEOUT_MAX_MS
    _attr_native_step = 1

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="kasa_pir_cold_time", name="Motion inactivity timeout")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.device.pir_inactivity_timeout

    async def async_set_native_value(self, value: float) -> None:
        if not PIR_TIMEOUT_MIN_MS <= value <= PIR_TIMEOUT_MAX_MS or int(value) != value:
            raise HomeAssistantError("Enter a whole timeout from 5000 to 1800000 ms")
        try:
            await self.coordinator.device.set_pir_inactivity_timeout(
                int(value), entry_mac(self.coordinator.entry)
            )
        except TPLinkLocalRuntimeError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self.coordinator.async_request_refresh()
