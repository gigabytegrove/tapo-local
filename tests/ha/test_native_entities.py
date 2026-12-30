"""Native entity behavior through actual Home Assistant platform classes."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kasa import Feature, Module
from homeassistant.components.climate import HVACMode, HVACAction
from homeassistant.components.light import LightEntityFeature
from homeassistant.components.siren import SirenEntityFeature
from homeassistant.exceptions import HomeAssistantError

from custom_components.tapo_local import climate, light, siren


def feature(value, minimum=0, maximum=100, choices=None, feature_type=Feature.Type.Number):
    return SimpleNamespace(value=value, minimum_value=minimum, maximum_value=maximum,
                           category=Feature.Category.Primary, choices=choices, type=feature_type)


class Target:
    is_child = False

    def __init__(self, features, modules=None):
        self.features = features
        self.modules = modules or {}
        self.children = []
        self.call_module = AsyncMock()
        self.set_light_state = AsyncMock()

    def get_feature(self, key):
        return self.features.get(key)

    def feature_value(self, key):
        item = self.get_feature(key)
        return item.value if item else None

    def get_module(self, key):
        return self.modules.get(key)


def coordinator(target):
    return SimpleNamespace(
        entry=SimpleNamespace(unique_id="fixture"),
        device=target, is_lock=False, async_request_refresh=AsyncMock(),
    )


async def test_native_siren_actions_and_unsupported_tone():
    target = Target({
        "alarm": feature(False), "alarm_sound": feature("Ring", choices=["Ring", "Alarm"]),
        "alarm_volume_level": feature(2, 0, 3), "alarm_duration": feature(30, 1, 600),
    }, {Module.Alarm: object()})
    coord = coordinator(target)
    entities = []
    await siren.async_setup_entry(None, SimpleNamespace(runtime_data=coord), entities.extend)
    assert len(entities) == 1
    entity = entities[0]
    assert entity.unique_id == "fixture_siren"
    assert entity.supported_features & SirenEntityFeature.TONES
    await entity.async_turn_on(tone="Ring", volume_level=0.67, duration=30)
    target.call_module.assert_awaited_once_with(Module.Alarm, "play", sound="Ring", volume=2, duration=30)
    with pytest.raises(HomeAssistantError):
        await entity.async_turn_on(tone="bad")
    with pytest.raises(HomeAssistantError):
        await entity.async_turn_on(duration=601)
    assert target.call_module.await_count == 1
    await entity.async_turn_off()
    target.call_module.assert_awaited_with(Module.Alarm, "stop")
    assert coord.async_request_refresh.await_count == 2


async def test_native_child_climate_limits_and_modes():
    child = Target({
        "target_temperature": feature(21, 5, 30), "temperature": feature(20.5),
        "state": feature(True),
    }, {Module.Thermostat: SimpleNamespace(temperature_unit="celsius", mode=SimpleNamespace(value="heating"))})
    child.is_child = True
    child.entity_key = "child_valve"
    hub = Target({})
    hub.children = [child]
    coord = coordinator(hub)
    entities = []
    await climate.async_setup_entry(None, SimpleNamespace(runtime_data=coord), entities.extend)
    assert len(entities) == 1
    entity = entities[0]
    assert entity.unique_id == "fixture_child_valve_climate"
    assert entity.current_temperature == 20.5
    assert entity.hvac_action == HVACAction.HEATING
    assert entity.min_temp == 5 and entity.max_temp == 30
    await entity.async_set_temperature(temperature=23)
    child.call_module.assert_awaited_once_with(Module.Thermostat, "set_target_temperature", 23)
    with pytest.raises(HomeAssistantError):
        await entity.async_set_temperature(temperature=23.5)
    with pytest.raises(HomeAssistantError):
        await entity.async_set_temperature(temperature=31)
    child.features["state"].value = False
    with pytest.raises(HomeAssistantError):
        await entity.async_set_temperature(temperature=24)
    await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
    child.call_module.assert_awaited_with(Module.Thermostat, "set_target_temperature", 24)
    await entity.async_turn_off()
    child.call_module.assert_awaited_with(Module.Thermostat, "set_state", False)


async def test_native_effects_and_ordinary_light_commands():
    target = Target({}, {Module.LightEffect: SimpleNamespace(effect_list=["Off", "Party"], effect="Party")})
    coord = coordinator(target)
    entity = light.TPLinkKasaLight(coord)
    assert entity.supported_features & LightEntityFeature.EFFECT
    assert entity.effect == "Party"
    await entity.async_turn_on(effect="Party", brightness=128, transition=1)
    target.call_module.assert_awaited_once_with(Module.LightEffect, "set_effect", "Party",
                                               brightness=50, transition=1000)
    with pytest.raises(HomeAssistantError):
        await entity.async_turn_on(effect="Unsupported")
    await entity.async_turn_on(brightness=255)
    target.set_light_state.assert_awaited_once_with(on=True, brightness=100, hue=None,
                                                    saturation=None, color_temp=None, transition=None)


async def test_unsupported_devices_do_not_create_native_entities():
    hub = Target({})
    coord = coordinator(hub)
    entities = []
    for platform in (climate, siren):
        await platform.async_setup_entry(None, SimpleNamespace(runtime_data=coord), entities.extend)
    assert entities == []

async def test_smartcam_alarm_numeric_volume_and_legacy_choices():
    target = Target({"alarm": feature(False), "alarm_volume": feature(5, 0, 10)},
                    {Module.Alarm: object()})
    entity = siren.TPLinkLocalSiren(coordinator(target), target)
    assert entity.supported_features & SirenEntityFeature.VOLUME_SET
    await entity.async_turn_on(volume_level=0.8)
    target.call_module.assert_awaited_once_with(Module.Alarm, "play", volume=8)
    target.features["alarm_volume"] = feature("high", choices=["low", "high"],
                                              feature_type=Feature.Type.Choice)
    assert not entity.supported_features & SirenEntityFeature.VOLUME_SET
    with pytest.raises(HomeAssistantError):
        await entity.async_turn_on(volume_level=0.8)


async def test_generic_feature_controls_reject_invalid_values_before_network():
    from custom_components.tapo_local.kasa_feature_entity import TPLinkKasaFeatureEntity
    from custom_components.tapo_local.number import TPLinkFeatureNumber
    numeric = feature(10, 5, 20)
    numeric.name, numeric.icon, numeric.unit = "Timeout", None, "s"
    choice = feature("low", choices=["low", "high"], feature_type=Feature.Type.Choice)
    choice.name, choice.icon = "Level", None
    target = Target({"timeout": numeric, "level": choice})
    target.set_feature = AsyncMock()
    coord = coordinator(target)
    entity = TPLinkFeatureNumber(coord, "timeout")
    for value in (True, float("nan"), float("inf"), 4, 21):
        with pytest.raises(HomeAssistantError):
            await entity.async_set_native_value(value)
    select = TPLinkKasaFeatureEntity(coord, "level")
    with pytest.raises(HomeAssistantError):
        await select.async_set_feature("unknown")
    target.set_feature.assert_not_called()
    await entity.async_set_native_value(12)
    target.set_feature.assert_awaited_once_with("timeout", 12)
