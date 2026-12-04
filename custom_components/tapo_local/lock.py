"""Lock entities for Tapo Local."""

from __future__ import annotations

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import TPLinkLocalCoordinator
from .dl100_backend import DL100LocalDevice, DL100LocalError
from .entity import TPLinkLocalEntity
from .lock_calibration import calibrated_label


async def async_setup_entry(
    hass: HomeAssistant,
    entry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Expose verified locks and explicitly enabled experimental locks."""

    coordinator: TPLinkLocalCoordinator = entry.runtime_data

    if not coordinator.is_lock:
        return

    device = coordinator.device

    if not device.read_only or device.experimental_control_enabled:
        async_add_entities([TPLinkDL100Lock(coordinator)])


class TPLinkDL100Lock(TPLinkLocalEntity, LockEntity):
    """Control a lock using its existing local DLKLAP session."""

    def __init__(self, coordinator: TPLinkLocalCoordinator) -> None:
        super().__init__(coordinator, key="lock", name=None)
        self._attr_icon = "mdi:lock"

    @property
    def available(self) -> bool:
        if not super().available:
            return False

        device = self.coordinator.device

        if device.read_only:
            return (
                device.experimental_control_enabled
                and self.coordinator.lock_status_is_fresh
            )

        return True

    @property
    def is_locked(self) -> bool | None:
        device = self.coordinator.device
        status = self.coordinator.sysinfo.get("lock_status")

        if device.read_only:
            if not self.available:
                return None

            label = calibrated_label(self.coordinator.entry, status)

            if label == "Locked":
                return True

            if label == "Unlocked":
                return False

            return None

        if status == 0:
            return True

        if status == 1:
            return False

        return None

    @property
    def is_jammed(self) -> bool | None:
        if self.coordinator.device.read_only:
            # Jammed-state code meanings still require hardware evidence.
            return None

        status = self.coordinator.sysinfo.get("lock_status")
        return status in (3, 4) if status is not None else None

    @property
    def extra_state_attributes(self):
        if self.coordinator.device.read_only:
            return {
                "experimental": True,
                "production_supported": False,
                "last_test_result": (
                    self.coordinator.device.experimental_last_result
                ),
            }

        return {}

    async def _async_command(self, locked: bool) -> None:
        device = self.coordinator.device
        assert isinstance(device, DL100LocalDevice)

        if device.read_only and not self.available:
            raise HomeAssistantError(
                "Experimental control is unavailable or status is stale"
            )

        try:
            await device.set_lock(locked)
        except DL100LocalError as exc:
            await self.coordinator.async_request_refresh()
            raise HomeAssistantError(str(exc)) from exc

        await self.coordinator.async_request_refresh()

    async def async_lock(self, **kwargs) -> None:
        await self._async_command(True)

    async def async_unlock(self, **kwargs) -> None:
        await self._async_command(False)
