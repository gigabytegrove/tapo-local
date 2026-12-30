"""TPAP config entry, real authenticated backend, and private authorization."""
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tapo_local import config_flow
from custom_components.tapo_local import kasa_backend
import test_tpap_transport as wire_fixture


@pytest.mark.parametrize(("pake", "passcode_type"), [(2, "userpw"), (0, "default_userpw"), (3, "shared_token")])
async def test_tpap_entry_has_only_private_authorization(hass, hass_storage, pake, passcode_type):
    wire = wire_fixture.WireTests()
    await wire.asyncSetUp()
    wire.smart_mode = True
    wire.pake = [pake]
    wire.passcode_type = passcode_type
    if pake != 2:
        wire.extra_crypt = None
    host = "127.0.0.1"
    packet = {
        "device_type": "SMART.TAPOPLUG", "device_model": "P110",
        "device_id": "fixture-tpap-id", "mac": "AA-BB-CC-DD-EE-FF",
        "tpap": {"tls": 0, "port": wire.port, "pake": [pake], "dac": 0},
    }
    original_probe = kasa_backend.KasaLocalDevice.async_probe

    async def probe(device):
        if device.encryption_type != "TPAP":
            raise kasa_backend.TPLinkLocalBackendError("fixture: no legacy transport")
        return await original_probe(device)

    try:
        with patch.object(config_flow, "async_targeted_tdp_discovery", AsyncMock(return_value=packet)), \
             patch.object(kasa_backend.KasaLocalDevice, "async_probe", probe):
            result = await hass.config_entries.flow.async_init(
                "tapo_local", context={"source": "user"}, data={"host": host}
            )
            assert result["step_id"] == "smart_credentials"
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"username": "owner@example.invalid", "password": "test-password", "tpap_passcode_type": passcode_type}
            )
            assert result["type"] == FlowResultType.CREATE_ENTRY
            await hass.async_block_till_done()
        entry = hass.config_entries.async_entries("tapo_local")[0]
        assert entry.state is ConfigEntryState.LOADED
        assert entry.data["encryption_type"] == "TPAP"
        assert "credentials_hash" not in entry.data
        assert "test-password" not in str(entry.data)
        assert "tpap_passcode_type" not in entry.data
        assert hass_storage[f"tapo_local.kasa_credentials.{entry.entry_id}"]["data"]["credentials_hash"].startswith("tpap:")
        assert not any(key.startswith("tapo_local.tpap_pending.") for key in hass_storage)
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await wire.runner.cleanup()


async def test_existing_smart_entry_reauthorizes_to_tpap_without_replacement(hass, hass_storage):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.tapo_local.transport_migration import TransportCheck

    wire = wire_fixture.WireTests()
    await wire.asyncSetUp()
    wire.smart_mode = True
    host = "127.0.0.1"
    item = MockConfigEntry(
        domain="tapo_local", version=4, title="Existing plug", unique_id="fixture-tpap-id",
        data={"host": host, "model": "P110", "device_type": "Plug", "transport": "smart",
              "device_family": "SMART.TAPOPLUG", "encryption_type": "KLAP", "mac": "aa:bb:cc:dd:ee:ff"},
    )
    item.add_to_hass(hass)
    old_id = item.entry_id
    check = TransportCheck("supported", {
        "device_family": "SMART.TAPOPLUG", "encryption_type": "TPAP",
        "https": False, "http_port": wire.port, "login_version": None,
    })
    try:
        with patch.object(config_flow, "async_check_transport", AsyncMock(return_value=check)):
            result = await hass.config_entries.flow.async_init(
                "tapo_local", context={"source": "reauth", "entry_id": old_id}, data=item.data,
            )
            assert result["step_id"] == "update_transport"
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"username": "owner@example.invalid", "password": "test-password"},
            )
            assert result["reason"] == "connection_updated"
            await hass.async_block_till_done()
        assert item.entry_id == old_id
        assert item.unique_id == "fixture-tpap-id"
        assert item.state is ConfigEntryState.LOADED
        assert item.data["encryption_type"] == "TPAP"
        assert len(hass.config_entries.async_entries("tapo_local")) == 1
        assert hass_storage[f"tapo_local.kasa_credentials.{old_id}"]["data"]["credentials_hash"].startswith("tpap:")
        await hass.config_entries.async_unload(old_id)
    finally:
        await wire.runner.cleanup()
