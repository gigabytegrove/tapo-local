"""Tests of native camera/vacuum, secure account storage and historical statistics."""
from datetime import date, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from kasa import Credentials, Feature, Module, StreamResolution
from kasa.smart.modules.clean import Status
from homeassistant.components.vacuum import VacuumActivity, VacuumEntityFeature
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tapo_local import camera, vacuum
from custom_components.tapo_local.camera_credentials import async_load_camera_credentials, camera_store
from custom_components.tapo_local.energy_history import (daily_totals, statistics_rows, supports_history, EnergyHistoryImportButton)
from custom_components.tapo_local.polling import PollGate


def feature(value=None, choices=None):
    return SimpleNamespace(value=value, choices=choices, category=Feature.Category.Primary)


class Target:
    is_child = False
    children = []

    def __init__(self, features, modules):
        self.features = features
        self.modules = modules
        self.set_feature = AsyncMock()
        self.call_module = AsyncMock()

    def get_module(self, module):
        return self.modules.get(module)

    def get_feature(self, key):
        return self.features.get(key)

    def feature_value(self, key):
        f = self.get_feature(key)
        return f.value if f is not None else None


def coordinator(target):
    return SimpleNamespace(device=target, is_lock=False, last_update_success=True,
                           entry=SimpleNamespace(unique_id="device"),
                           async_request_refresh=AsyncMock())


async def test_vacuum_native_commands_and_capabilities():
    target = Target({
        "vacuum_status": feature(Status.Cleaning), "vacuum_start": feature(),
        "vacuum_pause": feature(), "vacuum_return_home": feature(),
        "battery_level": feature(83), "vacuum_fan_speed": feature("Quiet", ["Quiet", "Max"]),
    }, {Module.Clean: object()})
    coord = coordinator(target)
    entities = []
    await vacuum.async_setup_entry(None, SimpleNamespace(runtime_data=coord), entities.extend)
    entity = entities[0]
    assert entity.unique_id == "device_vacuum"
    assert entity.activity == VacuumActivity.CLEANING
    assert entity.battery_level == 83
    assert entity.supported_features & VacuumEntityFeature.FAN_SPEED
    assert not entity.supported_features & VacuumEntityFeature.LOCATE
    await entity.async_start()
    await entity.async_pause()
    await entity.async_return_to_base()
    await entity.async_set_fan_speed("Max")
    assert target.set_feature.await_count == 4
    target.set_feature.assert_awaited_with("vacuum_fan_speed", "Max")
    with pytest.raises(HomeAssistantError):
        await entity.async_set_fan_speed("Invalid")
    with pytest.raises(HomeAssistantError):
        await entity.async_locate()
    assert target.set_feature.await_count == 4
    target.features["vacuum_status"].value = Status.Mapping
    assert entity.activity is None


async def test_camera_uses_only_separate_account_and_privacy():
    module = SimpleNamespace(is_on=True, stream_rtsp_url=Mock(return_value="rtsp://unit/stream1"))
    target = Target({}, {Module.Camera: module, Module.LensMask: object()})
    coord = coordinator(target)
    creds = Credentials("local-user", "local-password")
    entity = camera.TapoLocalCamera(coord, creds)
    assert entity.supported_features & CameraEntityFeature.STREAM
    assert entity.supported_features & CameraEntityFeature.ON_OFF
    assert await entity.stream_source() == "rtsp://unit/stream1"
    module.stream_rtsp_url.assert_called_once_with(creds, stream_resolution=StreamResolution.HD)
    module.is_on = False
    assert await entity.stream_source() is None
    assert await entity.async_camera_image() is None
    await entity.async_turn_off()
    target.call_module.assert_awaited_once_with(Module.Camera, "set_state", False)


async def test_camera_no_account_does_not_create_stream(hass):
    target = Target({}, {Module.Camera: SimpleNamespace(stream_rtsp_url=Mock())})
    coord = coordinator(target)
    entities = []
    await camera.async_setup_entry(hass, SimpleNamespace(runtime_data=coord, entry_id="fixture"), entities.extend)
    assert not entities
    target.get_module(Module.Camera).stream_rtsp_url.assert_not_called()


async def test_camera_configuration_private_storage_and_removal(hass, hass_storage):
    entry = MockConfigEntry(domain="tapo_local", version=4, unique_id="camera", data={
        "host": "192.0.2.20", "transport": "smart", "device_family": "SMART.IPCAMERA",
    })
    entry.add_to_hass(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert "camera_password" in {str(key) for key in flow["data_schema"].schema}
    with patch.object(hass.config_entries, "async_reload", new=AsyncMock(return_value=True)):
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 10, "camera_username": "local-user", "camera_password": "local-password"
        })
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()
        assert "camera_password" not in entry.options and "camera_username" not in entry.options
        creds = await async_load_camera_credentials(hass, entry.entry_id)
        assert creds.username == "local-user" and creds.password == "local-password"
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 10, "camera_clear_credentials": True
        })
        assert result["type"] == "create_entry"
        assert await async_load_camera_credentials(hass, entry.entry_id) is None


def test_energy_rows_complete_days_and_repeat_import():
    days = daily_totals(2026, 2, {1: 1.25, 2: 0, 3: 4}, date(2026, 2, 3))
    assert days == {"2026-02-01": 1.25, "2026-02-02": 0}
    rows = statistics_rows(days, timezone.utc)
    assert [row["sum"] for row in rows] == [0, 1.25, 1.25]
    assert rows[1]["start"].hour == 23
    assert statistics_rows({**days, **days}, timezone.utc) == rows
    for invalid in (float("nan"), -1, True):
        with pytest.raises(ValueError):
            daily_totals(2026, 2, {1: invalid}, date(2026, 2, 3))


async def test_energy_import_persists_and_uses_same_recorder_statistic(hass, hass_storage):
    from kasa.interfaces.energy import Energy
    target = Target({"current_consumption": feature(4)}, {
        Module.Energy: SimpleNamespace(
            ModuleFeature=Energy.ModuleFeature,
            supports=lambda flag: flag == Energy.ModuleFeature.PERIODIC_STATS,
        )
    })
    target.timezone = timezone.utc
    target.call_module.return_value = {1: 2.5}
    coord = coordinator(target)
    coord.entry.entry_id = "energy-fixture"
    coord.entry.title = "Fixture plug"
    now = [0.0]
    async def sleep(seconds):
        now[0] += seconds
    coord._poll_gate = PollGate(clock=lambda: now[0], sleep=sleep)
    entity = EnergyHistoryImportButton(coord, target)
    entity.hass = hass
    hass.config.components.add("recorder")
    assert supports_history(target)
    with patch("homeassistant.components.recorder.statistics.async_add_external_statistics") as add:
        await entity.async_press()
        first = add.call_args.args
        await entity.async_press()
        second = add.call_args.args
    assert first[1]["statistic_id"] == second[1]["statistic_id"]
    assert first[2] == second[2]
    assert now[0] == 30
    assert target.call_module.await_count == 4
    target.modules.clear()
    assert not supports_history(target)
