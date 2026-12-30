"""Helpers for exposing python-kasa Feature objects as Home Assistant entities."""

from __future__ import annotations

from enum import Enum
from math import isfinite
from typing import Any

from kasa import Feature

from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .coordinator import TPLinkLocalCoordinator
from .entity import TPLinkLocalEntity
from .device_registry_compat import parent_device_link


MANUAL_FEATURE_IDS = {
    "state",
    "led",
    "pir_enabled",
    "pir_range",
    "pir_triggered",
    "pir_adc_value",
    "pir_percent",
    "rssi",
    "brightness",
    "color_temperature",
    "hsv",
}


def feature_category(feature: Feature) -> EntityCategory | None:
    """Map python-kasa's category hints to Home Assistant."""
    if feature.category == Feature.Category.Config:
        return EntityCategory.CONFIG
    if feature.category in (Feature.Category.Info, Feature.Category.Debug):
        return EntityCategory.DIAGNOSTIC
    return None


def feature_display_value(value: Any) -> Any:
    """Convert python-kasa values to Home Assistant friendly scalars."""
    if isinstance(value, Enum):
        return value.value if isinstance(value.value, (str, int, float, bool)) else value.name
    return value


class TPLinkKasaFeatureEntity(TPLinkLocalEntity):
    """Base entity backed directly by one python-kasa Feature."""

    _use_feature_icon = True

    def __init__(
        self,
        coordinator: TPLinkLocalCoordinator,
        feature_id: str,
        *,
        key: str | None = None,
        name: str | None | object = ...,
        target: Any | None = None,
    ) -> None:
        self.target = target or coordinator.device
        feature = self.target.get_feature(feature_id)
        if feature is None:
            raise ValueError(f"Missing python-kasa feature: {feature_id}")

        resolved_name = feature.name if name is ... else name
        resolved_key = key or f"kasa_{feature_id}"
        target_key = getattr(self.target, "entity_key", None)
        if getattr(self.target, "is_child", False) and target_key:
            resolved_key = f"{target_key}_{resolved_key}"

        super().__init__(
            coordinator,
            key=resolved_key,
            name=resolved_name,
        )
        self.feature_id = feature_id
        if self._use_feature_icon:
            self._attr_icon = feature.icon
        self._attr_entity_category = feature_category(feature)
        if feature.category == Feature.Category.Debug:
            self._attr_entity_registry_enabled_default = False

    @property
    def feature(self) -> Feature | None:
        """Return the live python-kasa feature object."""
        return self.target.get_feature(self.feature_id)

    @property
    def feature_value(self) -> Any:
        """Return the latest cached feature value."""
        return self.target.feature_value(self.feature_id)

    @property
    def device_info(self) -> DeviceInfo:
        """Represent child outlets as child Home Assistant devices."""
        if not getattr(self.target, "is_child", False):
            return super().device_info

        parent_id = str(self.coordinator.entry.unique_id)
        child_id = str(self.target.device_id)
        registry = dr.async_get(self.coordinator.hass)
        lookup = getattr(registry, "async_get_device_by_identifier", None)
        if lookup is not None:
            parent = lookup(
                (DOMAIN, parent_id),
                self.coordinator.entry.entry_id,
            )
        else:
            parent = registry.async_get_device(
                identifiers={(DOMAIN, parent_id)}
            )
        if parent is None:
            parent = registry.async_get_or_create(
                config_entry_id=self.coordinator.entry.entry_id,
                **super().device_info,
            )
        return DeviceInfo(
            identifiers={(DOMAIN, f"{parent_id}:{child_id}")},
            name=self.target.alias,
            manufacturer="TP-Link",
            model=self.target.model,
            **parent_device_link(registry, (DOMAIN, parent_id), parent.id),
        )

    async def async_set_feature(self, value: Any = None) -> None:
        """Write a feature and refresh the coordinator."""
        feature = self.feature
        if feature is None:
            raise HomeAssistantError("This device no longer reports that capability")
        if feature.type == Feature.Type.Number and (
            type(value) not in (int, float) or not feature.minimum_value <= value <= feature.maximum_value
            or not isfinite(value)
        ):
            raise HomeAssistantError("Value is outside the device-reported numeric limits")
        if feature.type == Feature.Type.Choice and value not in (feature.choices or []):
            raise HomeAssistantError("Choose one of the device-reported options")
        if feature.type == Feature.Type.Switch and type(value) is not bool:
            raise HomeAssistantError("Switch state must be on or off")
        if feature.type == Feature.Type.Action and value is not None:
            raise HomeAssistantError("This device action takes no value")
        if feature.type not in (Feature.Type.Number, Feature.Type.Choice, Feature.Type.Switch, Feature.Type.Action):
            raise HomeAssistantError("This device capability is read-only")
        await self.target.set_feature(self.feature_id, value)
        await self.coordinator.async_request_refresh()
