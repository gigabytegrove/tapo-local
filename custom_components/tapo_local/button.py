"""Button entities for TP-Link Local."""

from __future__ import annotations

from kasa import Feature

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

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
    """Expose every python-kasa Action feature."""
    coordinator: TPLinkLocalCoordinator = entry.runtime_data
    if coordinator.is_lock:
        async_add_entities([])
        return
    entities = [
        TPLinkFeatureButton(coordinator, feature_id)
        for feature_id, feature in coordinator.device.features.items()
        if feature.type == Feature.Type.Action
    ]
    if coordinator.device.supports_pir_maintenance:
        entities.append(TPLinkSafePirRestartButton(coordinator))
    for child in coordinator.device.children:
        entities.extend(
            TPLinkFeatureButton(coordinator, feature_id, target=child)
            for feature_id, feature in child.features.items()
            if feature.type == Feature.Type.Action
        )
    from .energy_history import EnergyHistoryImportButton, supports_history
    for target in [coordinator.device, *coordinator.device.children]:
        if supports_history(target):
            entities.append(EnergyHistoryImportButton(coordinator, target))
    async_add_entities(entities)


class TPLinkFeatureButton(TPLinkKasaFeatureEntity, ButtonEntity):
    """A python-kasa action exposed as a Home Assistant button."""

    def __init__(
        self,
        coordinator: TPLinkLocalCoordinator,
        feature_id: str,
        *,
        target=None,
    ) -> None:
        super().__init__(coordinator, feature_id, target=target)

    async def async_press(self) -> None:
        await self.async_set_feature(None)


class TPLinkSafePirRestartButton(TPLinkLocalEntity, ButtonEntity):
    """Restart the switch and rearm PIR only if it was enabled."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="pir_safe_restart", name="Safe restart")

    async def async_press(self) -> None:
        try:
            await self.coordinator.device.safe_pir_restart(entry_mac(self.coordinator.entry))
        except TPLinkLocalRuntimeError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self.coordinator.async_request_refresh()
