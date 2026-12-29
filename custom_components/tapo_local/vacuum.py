"""Native vacuum control via the initialized python-kasa Clean module."""
from kasa import Module
from kasa.smart.modules.clean import Status
from homeassistant.components.vacuum import StateVacuumEntity, VacuumActivity, VacuumEntityFeature
from homeassistant.exceptions import HomeAssistantError

from .errors import TPLinkLocalRuntimeError
from .kasa_feature_entity import TPLinkKasaFeatureEntity

_STATUS = {
    Status.Idle: VacuumActivity.IDLE, Status.Cleaning: VacuumActivity.CLEANING,
    Status.GoingHome: VacuumActivity.RETURNING, Status.Charging: VacuumActivity.DOCKED,
    Status.Charged: VacuumActivity.DOCKED, Status.Paused: VacuumActivity.PAUSED,
    Status.Undocked: VacuumActivity.IDLE, Status.Error: VacuumActivity.ERROR,
}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    if coordinator.is_lock:
        return
    async_add_entities([
        TapoVacuum(coordinator, target)
        for target in [coordinator.device, *coordinator.device.children]
        if target.get_module(Module.Clean) is not None
        and target.get_feature("vacuum_status") is not None
    ])


class TapoVacuum(TPLinkKasaFeatureEntity, StateVacuumEntity):
    """Keep generic controls and expose the standard vacuum service interface."""
    _use_feature_icon = False

    def __init__(self, coordinator, target):
        super().__init__(coordinator, "vacuum_status", key="vacuum", name=None, target=target)
        self._attr_entity_category = None

    @property
    def supported_features(self):
        flags = VacuumEntityFeature.STATE
        for key, flag in (
            ("vacuum_start", VacuumEntityFeature.START),
            ("vacuum_pause", VacuumEntityFeature.PAUSE),
            ("vacuum_return_home", VacuumEntityFeature.RETURN_HOME),
            ("vacuum_fan_speed", VacuumEntityFeature.FAN_SPEED),
            ("battery_level", getattr(VacuumEntityFeature, "BATTERY", 0)),
            ("locate", VacuumEntityFeature.LOCATE),
        ):
            if self.target.get_feature(key) is not None:
                flags |= flag
        return flags

    @property
    def activity(self):
        # Mapping and unknown vendor states have no exact HA equivalent.
        return _STATUS.get(self.feature_value)

    @property
    def battery_level(self):
        value = self.target.feature_value("battery_level")
        return value if type(value) is int and 0 <= value <= 100 else None

    @property
    def fan_speed_list(self):
        feature = self.target.get_feature("vacuum_fan_speed")
        return list(feature.choices or []) if feature else []

    @property
    def fan_speed(self):
        return self.target.feature_value("vacuum_fan_speed")

    async def _action(self, key, value=None):
        if self.target.get_feature(key) is None:
            raise HomeAssistantError("This operation is not supported by the vacuum")
        try:
            await self.target.set_feature(key, value)
        except TPLinkLocalRuntimeError as exc:
            raise HomeAssistantError("Local vacuum command failed") from exc
        await self.coordinator.async_request_refresh()

    async def async_start(self):
        await self._action("vacuum_start")

    async def async_pause(self):
        await self._action("vacuum_pause")

    async def async_return_to_base(self):
        await self._action("vacuum_return_home")

    async def async_locate(self, **kwargs):
        await self._action("locate")

    async def async_set_fan_speed(self, fan_speed, **kwargs):
        if fan_speed not in self.fan_speed_list:
            raise HomeAssistantError("Unsupported vacuum fan speed")
        await self._action("vacuum_fan_speed", fan_speed)
