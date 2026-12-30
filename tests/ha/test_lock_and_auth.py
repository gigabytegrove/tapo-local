"""Lock storage, reauthentication and energy metadata in a real Home Assistant."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.light import LightEntityFeature
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.tapo_local import dlklap_auth, dlklap_backend, light, sensor
from custom_components.tapo_local.coordinator import TPLinkLocalCoordinator
from custom_components.tapo_local.kasa_backend import TPLinkLocalAuthenticationError
from custom_components.tapo_local.lock_session_store import SAVE_INTERVAL_SECONDS

DOMAIN = "tapo_local"
LOGIN = {"username": "owner@example.com", "password": "new-password"}


def session(seq=100, seed=b"L"):
    return {
        "local_seed": base64.b64encode(seed * 16).decode(),
        "remote_seed": base64.b64encode(b"R" * 16).decode(),
        "lmk": base64.b64encode(b"M" * 32).decode(),
        "seq": seq,
        "cookie": "TP_SESSIONID=test",
    }


class Lock:
    """A signing lock that can also reject its session."""

    rejecting = False
    identity = {}

    def post(self, device, _body, _seq):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        if self.rejecting:
            return 403, b""
        current = device._session
        seq = current.seq.to_bytes(4, "big")
        payload = {"result": {"responses": [
            {"error_code": 0, "result": {"lock_status": 0, "battery": 80, **self.identity}}
        ]}}
        enc = Cipher(
            algorithms.AES(current.lsk), modes.CBC(current.ivb + seq)
        ).encryptor()
        body = enc.update(
            dlklap_backend._pad(json.dumps(payload).encode())
        ) + enc.finalize()
        return 200, dlklap_backend._sha256(current.ldk, seq, body) + body


@pytest.fixture
def lock():
    fake = Lock()
    with patch.object(
        dlklap_backend.DLKLAPLocalDevice, "_post_sync",
        lambda device, body, seq: fake.post(device, body, seq),
    ):
        yield fake


@pytest.fixture
async def entry(hass, lock):
    item = MockConfigEntry(
        domain=DOMAIN, version=4, title="Front door", unique_id="lock-device-id",
        data={
            "host": "192.0.2.10", "model": "DL100", "transport": "dlklap",
            "device_type": "SMART.TAPOLOCK", "session": session(),
            "cloud_username": "owner@example.com", "cloud_password": "old-password",
            "terminal_uuid": "UUID", "dl100_device_id": "lock-device-id",
        },
    )
    item.add_to_hass(hass)
    assert await hass.config_entries.async_setup(item.entry_id)
    await hass.async_block_till_done()
    return item


def saved(hass_storage, entry):
    return hass_storage[f"{DOMAIN}.dl100_session.{entry.entry_id}"]["data"]


async def test_polls_do_not_write_until_the_interval_or_unload(
    hass, hass_storage, entry
):
    coordinator = entry.runtime_data
    store = coordinator.session_store._store
    with patch.object(store, "async_save", wraps=store.async_save) as save:
        for _ in range(20):
            await coordinator.async_refresh()
        assert save.await_count == 0
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=SAVE_INTERVAL_SECONDS + 1)
        )
        await hass.async_block_till_done()
        assert save.await_count == 1
    await coordinator.async_refresh()
    seq = coordinator.device.export_session()["seq"]
    assert saved(hass_storage, entry)["session"]["seq"] < seq
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert saved(hass_storage, entry)["session"]["seq"] == seq
    assert saved(hass_storage, entry)["response_signatures_verified"] is True


async def test_unload_does_not_overwrite_a_newer_session(hass, hass_storage, entry):
    coordinator = entry.runtime_data
    fresh = {**saved(hass_storage, entry), "session": session(5, b"N")}
    await coordinator.session_store._store.async_save(fresh)
    await coordinator.async_refresh()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert saved(hass_storage, entry)["session"] == session(5, b"N")


async def test_removing_the_lock_deletes_saved_credentials(hass, hass_storage, entry):
    assert saved(hass_storage, entry)["cloud_password"] == "old-password"
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.dl100_session.{entry.entry_id}" not in hass_storage


async def test_refused_password_prompts_once_and_can_be_fixed(
    hass, hass_storage, entry, lock
):
    lock.rejecting = True
    refused = dlklap_auth.DLKLAPProvisioningError(
        "login failed", stage="cloud_login", code=-20601
    )
    with patch.object(dlklap_auth, "_cloud_login", side_effect=refused) as login:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        for _ in range(10):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
            await hass.async_block_till_done()
        assert login.call_count == 1
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == ["reconfigure_dl100_credentials"]

    lock.rejecting = False
    renewed = {
        "session": session(1, b"N"), "terminal_uuid": "UUID",
        "device_id": "lock-device-id",
    }
    with patch.object(dlklap_auth, "establish_session", return_value=renewed):
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], LOGIN
        )
        await hass.async_block_till_done()
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.last_update_success
    assert saved(hass_storage, entry)["cloud_password"] == "new-password"
    assert saved(hass_storage, entry)["session"]["local_seed"] == (
        renewed["session"]["local_seed"]
    )


async def test_plug_prompts_only_after_repeated_refusals(hass):
    item = MockConfigEntry(
        domain=DOMAIN, version=4, unique_id="AA:BB:CC:DD:EE:01",
        data={"host": "192.0.2.20", "model": "P110", "transport": "smart"},
    )
    item.add_to_hass(hass)
    device = SimpleNamespace(
        get_state=AsyncMock(side_effect=TPLinkLocalAuthenticationError("refused")),
        has_pir=False,
    )
    coordinator = TPLinkLocalCoordinator(hass, item, device)
    coordinator._last_good_data = {"sysinfo": {}}
    for expected in (0, 0, 1):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert len(flows) == expected


@pytest.mark.parametrize(("feature_id", "unit", "device_class", "state_class"), [
    ("current_consumption", "W", SensorDeviceClass.POWER, SensorStateClass.MEASUREMENT),
    ("consumption_today", "kWh", SensorDeviceClass.ENERGY,
     SensorStateClass.TOTAL_INCREASING),
    ("consumption_total", "kWh", SensorDeviceClass.ENERGY,
     SensorStateClass.TOTAL_INCREASING),
    ("voltage", "V", SensorDeviceClass.VOLTAGE, SensorStateClass.MEASUREMENT),
])
def test_energy_metadata(feature_id, unit, device_class, state_class):
    from kasa import Feature

    feature = SimpleNamespace(
        name=feature_id, unit=unit, icon=None, category=Feature.Category.Primary
    )
    device = SimpleNamespace(
        get_feature=lambda _: feature, feature_value=lambda _: 1.5
    )
    coordinator = SimpleNamespace(
        device=device, entry=SimpleNamespace(unique_id="plug")
    )
    entity = sensor.TPLinkFeatureSensor(coordinator, feature_id)
    assert entity.device_class is device_class
    assert entity.state_class is state_class


def test_lights_accept_transitions():
    entity = light.TPLinkKasaLight(
        SimpleNamespace(entry=SimpleNamespace(unique_id="bulb"))
    )
    assert entity.supported_features == LightEntityFeature.TRANSITION


async def test_lock_history_options_and_cached_health(hass, entry):
    import voluptuous as vol
    from custom_components.tapo_local.diagnostics import async_get_config_entry_diagnostics

    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"]
    for interval in (10, 120, 3600):
        assert schema({"poll_interval": 30, "lock_history_interval": interval})["lock_history_interval"] == interval
    for interval in (9, 3601):
        with pytest.raises(vol.Invalid):
            schema({"poll_interval": 30, "lock_history_interval": interval})
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["lock_history_interval_seconds"] == 120
    assert data["connection_health"]["outcome"] == "success"


async def test_lock_dhcp_hint_does_not_replace_address(hass, entry):
    hass.config_entries.async_update_entry(entry, data={**entry.data, "mac": "A0:B1:C2:D3:E4:F5"})
    packet = SimpleNamespace(ip="192.168.20.99", hostname="lock", macaddress="a0b1c2d3e4f5")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "dhcp"}, data=packet
    )
    assert result["reason"] == "lock_recovery_hint_saved"
    assert entry.data["host"] == "192.0.2.10"
    assert entry.runtime_data._address_recovery._recent_hint() == "192.168.20.99"


async def test_missing_lock_session_recovers_at_verified_dhcp_address(hass, hass_storage, lock):
    from custom_components.tapo_local.lock_recovery import note_address_hint
    old_host, new_host = "192.168.20.10", "192.168.20.99"
    lock.identity = {"device_id": "lock-device-id", "model": "DL100", "mac": "A0:B1:C2:D3:E4:F5"}
    item = MockConfigEntry(
        domain=DOMAIN, version=4, title="Relocated lock", unique_id="lock-device-id",
        data={"host": old_host, "model": "DL100", "transport": "dlklap",
              "device_type": "SMART.TAPOLOCK", "cloud_username": "owner@example.com",
              "cloud_password": "test-password", "dl100_device_id": "lock-device-id"},
    )
    item.add_to_hass(hass)
    assert note_address_hint(hass, item, new_host)
    provisioned = {"session": session(10), "terminal_uuid": "fixture-terminal", "device_id": "lock-device-id"}
    with patch.object(dlklap_auth, "establish_session", return_value=provisioned) as renew:
        assert await hass.config_entries.async_setup(item.entry_id)
        await hass.async_block_till_done()
    assert renew.call_count == 1
    assert renew.call_args.args[0] == new_host
    assert item.data["host"] == new_host
    assert item.unique_id == "lock-device-id"
    assert saved(hass_storage, item)["terminal_uuid"] == "fixture-terminal"
    assert saved(hass_storage, item)["response_signatures_verified"] is True


async def test_owner_inventory_mac_is_registered_only_for_exact_signed_lock(hass, lock):
    lock.identity = {"device_id": "lock-device-id", "model": "DL100"}
    item = MockConfigEntry(
        domain=DOMAIN, version=4, title="Owner MAC lock", unique_id="lock-device-id",
        data={"host": "192.168.20.10", "model": "DL100", "transport": "dlklap",
              "device_type": "SMART.TAPOLOCK", "session": session(),
              "cloud_username": "owner@example.com", "cloud_password": "test-password",
              "dl100_device_id": "lock-device-id"},
    )
    item.add_to_hass(hass)
    records = [{"device_id": "another-lock", "model": "DL100", "mac": "aabbccddeeff"},
               {"device_id": "lock-device-id", "model": "DL100", "mac": "a0b1c2d3e4f5"}]
    with patch.object(dlklap_auth, "list_owned_dlklap_devices", return_value=records) as lookup:
        assert await hass.config_entries.async_setup(item.entry_id)
        await hass.async_block_till_done()
        assert lookup.call_count == 1
    assert item.data["mac"] == "a0:b1:c2:d3:e4:f5"


async def test_native_lock_access_device_trigger(hass, entry):
    from homeassistant.helpers import device_registry as dr
    from custom_components.tapo_local.device_trigger import ACCESS_EVENT, async_get_triggers, async_attach_trigger
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.unique_id)})
    triggers = await async_get_triggers(hass, device.id)
    assert {item["type"] for item in triggers} == {"lock", "unlock", "alarm", "access", "access_failed"}
    config = next(item for item in triggers if item["type"] == "access_failed")
    calls = []
    async def action(variables, context=None):
        calls.append(variables["trigger"]["event"].data)
    unsubscribe = await async_attach_trigger(hass, config, action, {
        "trigger_data": {"id": "0", "idx": "0", "alias": None},
        "variables": {},
    })
    try:
        hass.bus.async_fire(ACCESS_EVENT, {"device_id": "unrelated", "event_type": "access_failed"})
        hass.bus.async_fire(ACCESS_EVENT, {"device_id": device.id, "event_type": "unlock"})
        hass.bus.async_fire(ACCESS_EVENT, {"device_id": device.id, "event_type": "access_failed"})
        await hass.async_block_till_done()
        assert calls == [{"device_id": device.id, "event_type": "access_failed"}]
    finally:
        unsubscribe()
