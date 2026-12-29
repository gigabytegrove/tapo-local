"""Native local sirens and chimes backed by the python-kasa Alarm interface."""
from __future__ import annotations

import math

from kasa import Feature, Module
from homeassistant.components.siren import (
    ATTR_DURATION, ATTR_TONE, ATTR_VOLUME_LEVEL, SirenEntity, SirenEntityFeature,
)
from homeassistant.exceptions import HomeAssistantError

from .errors import TPLinkLocalRuntimeError
from .kasa_feature_entity import TPLinkKasaFeatureEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    if coordinator.is_lock:
        return
    async_add_entities([
        TPLinkLocalSiren(coordinator, target)
        for target in [coordinator.device, *coordinator.device.children]
        if target.get_module(Module.Alarm) is not None
        and target.get_feature("alarm") is not None
    ])


class TPLinkLocalSiren(TPLinkKasaFeatureEntity, SirenEntity):
    """Start and stop a supported hub's native alarm without cloud fallback."""

    _use_feature_icon = False

    def __init__(self, coordinator, target):
        super().__init__(coordinator, "alarm", key="siren", name="Siren", target=target)
        self._attr_entity_category = None
        self._attr_entity_registry_enabled_default = True

    @property
    def supported_features(self):
        flags = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF
        if self.available_tones:
            flags |= SirenEntityFeature.TONES
        if self._volume_feature is not None:
            flags |= SirenEntityFeature.VOLUME_SET
        if self.target.get_feature("alarm_duration") is not None:
            flags |= SirenEntityFeature.DURATION
        return flags

    @property
    def _volume_feature(self):
        for key in ("alarm_volume_level", "alarm_volume"):
            feature = self.target.get_feature(key)
            if feature is not None and feature.type == Feature.Type.Number:
                return feature
        return None

    @property
    def available_tones(self):
        feature = self.target.get_feature("alarm_sound")
        return list(feature.choices or []) if feature is not None else None

    @property
    def is_on(self):
        value = self.feature_value
        return value if isinstance(value, bool) else None

    async def async_turn_on(self, **kwargs):
        params = {}
        if (tone := kwargs.get(ATTR_TONE)) is not None:
            if tone not in (self.available_tones or []):
                raise HomeAssistantError("The device does not support this alarm tone")
            params["sound"] = tone
        if (duration := kwargs.get(ATTR_DURATION)) is not None:
            feature = self.target.get_feature("alarm_duration")
            if (feature is None or isinstance(duration, bool)
                    or not isinstance(duration, (int, float)) or not math.isfinite(duration)
                    or int(duration) != duration
                    or not feature.minimum_value <= duration <= feature.maximum_value):
                raise HomeAssistantError("Alarm duration is outside the device's supported range")
            params["duration"] = int(duration)
        if (volume := kwargs.get(ATTR_VOLUME_LEVEL)) is not None:
            feature = self._volume_feature
            if (feature is None or isinstance(volume, bool)
                    or not isinstance(volume, (int, float)) or not math.isfinite(volume)
                    or not 0 <= volume <= 1):
                raise HomeAssistantError("Alarm volume must be between 0 and 1")
            params["volume"] = round(feature.minimum_value + volume * (
                feature.maximum_value - feature.minimum_value))
        await self._command("play", **params)

    async def async_turn_off(self, **kwargs):
        await self._command("stop")

    async def _command(self, method, **kwargs):
        try:
            await self.target.call_module(Module.Alarm, method, **kwargs)
        except TPLinkLocalRuntimeError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self.coordinator.async_request_refresh()
