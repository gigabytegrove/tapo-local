"""Native Home Assistant climate entities for supported local thermostats."""
from __future__ import annotations

import math

from kasa import Module
from homeassistant.components.climate import (
    ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError

from .errors import TPLinkLocalRuntimeError
from .kasa_feature_entity import TPLinkKasaFeatureEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    if coordinator.is_lock:
        return
    async_add_entities([
        TPLinkLocalThermostat(coordinator, target)
        for target in [coordinator.device, *coordinator.device.children]
        if target.get_module(Module.Thermostat) is not None
        and target.get_feature("target_temperature") is not None
        and target.get_feature("temperature") is not None
        and target.get_feature("state") is not None
    ])


class TPLinkLocalThermostat(TPLinkKasaFeatureEntity, ClimateEntity):
    """Capability-driven heating control for hub-connected radiator valves."""

    _use_feature_icon = False
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )
    _attr_target_temperature_step = 1.0

    def __init__(self, coordinator, target):
        super().__init__(coordinator, "target_temperature", key="climate", name=None, target=target)
        self._attr_entity_category = None
        self._attr_entity_registry_enabled_default = True

    @property
    def _thermostat(self):
        return self.target.get_module(Module.Thermostat)

    @property
    def temperature_unit(self):
        return (UnitOfTemperature.FAHRENHEIT if self._thermostat.temperature_unit == "fahrenheit"
                else UnitOfTemperature.CELSIUS)

    @property
    def current_temperature(self):
        return self.target.feature_value("temperature")

    @property
    def target_temperature(self):
        return self.feature_value

    @property
    def min_temp(self):
        return self.feature.minimum_value

    @property
    def max_temp(self):
        return self.feature.maximum_value

    @property
    def hvac_mode(self):
        state = self.target.feature_value("state")
        if state is None:
            return None
        return HVACMode.HEAT if state else HVACMode.OFF

    @property
    def hvac_action(self):
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self.hvac_mode is None:
            return None
        state = self._thermostat.mode.value
        if state == "heating":
            return HVACAction.HEATING
        if state in ("idle", "hold_on"):
            return HVACAction.IDLE
        if state in ("off", "shutdown"):
            return HVACAction.OFF
        # Calibration and unrecognized valve modes are not claimed as heating.
        return None

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode not in self.hvac_modes:
            raise HomeAssistantError("The thermostat only supports heating and off")
        await self._command("set_state", hvac_mode == HVACMode.HEAT)

    async def async_turn_on(self):
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self):
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs):
        temperature = kwargs.get(ATTR_TEMPERATURE)
        mode = kwargs.get("hvac_mode")
        if mode is not None and mode not in self.hvac_modes:
            raise HomeAssistantError("The thermostat only supports heating and off")
        if temperature is not None:
            if (isinstance(temperature, bool) or not isinstance(temperature, (int, float))
                    or not math.isfinite(temperature) or int(temperature) != temperature
                    or not self.min_temp <= temperature <= self.max_temp):
                raise HomeAssistantError("Enter a whole temperature within the device's range")
            if mode == HVACMode.OFF or (mode is None and self.hvac_mode != HVACMode.HEAT):
                raise HomeAssistantError("Select heating mode before changing the target temperature")
            # python-kasa's target write enables heating. Never silently enable
            # a valve when the requested HVAC mode is off.
            await self._command("set_target_temperature", int(temperature))
        elif mode is not None:
            await self.async_set_hvac_mode(mode)

    async def _command(self, method, *args):
        try:
            await self.target.call_module(Module.Thermostat, method, *args)
        except TPLinkLocalRuntimeError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self.coordinator.async_request_refresh()
