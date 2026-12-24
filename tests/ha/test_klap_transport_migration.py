"""End-to-end legacy XOR to KLAP recovery for issue #24."""

from __future__ import annotations

import base64
import json
import types
from unittest.mock import AsyncMock

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from custom_components.tapo_local.kasa_backend import TPLinkLocalBackendError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from hs300_simulator import DEVICE_ID, HOST, MAC, PASSWORD, USERNAME, auth_hash

DOMAIN = "tapo_local"
STORED_MAC = MAC.lower()
LOGIN = {"username": USERNAME, "password": PASSWORD}
HASH = base64.b64encode(auth_hash()).decode()


def legacy_entry(hass, host=HOST):
    """Create an entry exactly as releases before 0.8.3 stored it."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, title="Office strip", unique_id=MAC,
        data={"host": host, "model": "HS300", "device_type": "Strip",
              "transport": "xor"},
    )
    entry.add_to_hass(hass)
    return entry


def klap_neighbour(hass, credentials_hash):
    """Another of the user's devices that already works over KLAP."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, title="KP200", unique_id="smart-device-id",
        disabled_by=config_entries.ConfigEntryDisabler.USER,
        data={"host": "192.0.2.50", "model": "KP200", "device_type": "Strip",
              "transport": "smart", "device_family": "SMART.KASAPLUG",
              "encryption_type": "KLAP", "https": False,
              "credentials_hash": credentials_hash},
    )
    entry.add_to_hass(hass)
    return entry


async def setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def entity_ids(hass, entry):
    return {
        item.unique_id: item.entity_id
        for item in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }


async def prompt_for_credentials(hass, entry):
    """Retry setup as Home Assistant does until it asks the user."""
    await setup(hass, entry)
    for _ in range(2):
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert "KLAP" in entry.reason and "EE72" in entry.reason
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["step_id"] for flow in flows] == ["update_transport"]
    return flows[0]["flow_id"]


async def customized_running_strip(hass, strip):
    await strip.start_xor()
    entry = legacy_entry(hass)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    outlet = f"{MAC}_child_{MAC}_{DEVICE_ID}02_state"
    er.async_get(hass).async_update_entity(
        entity_ids(hass, entry)[outlet], new_entity_id="switch.server_rack"
    )
    return entry, entity_ids(hass, entry)


def assert_moved(hass, entry, before):
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == MAC
    assert entry.data["transport"] == "smart"
    assert entry.data["device_family"] == "IOT.SMARTPLUGSWITCH"
    assert entry.data["mac"] == STORED_MAC
    assert "credentials_hash" not in entry.data
    assert PASSWORD not in json.dumps(dict(entry.data))
    assert entity_ids(hass, entry) == before


async def test_upgrade_stores_and_registers_mac(hass, strip):
    entry, _ = await customized_running_strip(hass, strip)
    assert entry.data["transport"] == "xor"
    assert entry.data["mac"] == STORED_MAC
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    parents = [d for d in devices if (DOMAIN, MAC) in d.identifiers]
    assert (dr.CONNECTION_NETWORK_MAC, STORED_MAC) in parents[0].connections
    assert len(devices) == 7


async def test_running_strip_moves_with_saved_authorization(hass, strip):
    klap_neighbour(hass, HASH)
    entry, before = await customized_running_strip(hass, strip)
    await strip.stop_xor()
    for _ in range(3):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    assert_moved(hass, entry, before)

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.server_rack"}, blocking=True
    )
    assert strip.relays == [0, 0, 1, 0, 0, 0]
    assert not hass.config_entries.flow.async_progress()

    # The private hash survives a restart-style reload.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert_moved(hass, entry, before)


async def test_repair_prompt_keeps_entities(hass, strip):
    klap_neighbour(hass, base64.b64encode(auth_hash(password="other")).decode())
    entry, before = await customized_running_strip(hass, strip)
    await hass.config_entries.async_unload(entry.entry_id)
    await strip.stop_xor()
    flow_id = await prompt_for_credentials(hass, entry)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {**LOGIN, "password": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data["transport"] == "xor"

    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["reason"] == "connection_updated"
    await hass.async_block_till_done()
    assert_moved(hass, entry, before)


@pytest.mark.parametrize("source", ["reconfigure", "user"])
async def test_reconfigure_and_readd_repair_in_place(hass, strip, source):
    entry, before = await customized_running_strip(hass, strip)
    await hass.config_entries.async_unload(entry.entry_id)
    await strip.stop_xor()
    # An open repair prompt must not block the other two routes.
    await prompt_for_credentials(hass, entry)

    context = {"source": source}
    if source == "reconfigure":
        context["entry_id"] = entry.entry_id
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context=context)
    result = await flow.async_configure(result["flow_id"], {"host": HOST})
    assert result["step_id"] == "update_transport", result
    result = await flow.async_configure(result["flow_id"], LOGIN)
    assert result["reason"] == "connection_updated"
    await hass.async_block_till_done()
    assert_moved(hass, entry, before)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert not flow.async_progress()


async def test_readd_at_new_address_updates_existing_entry(hass, strip):
    entry = legacy_entry(hass, "192.0.2.10")
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"host": HOST})
    assert result["step_id"] == "smart_credentials"
    result = await flow.async_configure(result["flow_id"], LOGIN)
    assert result["reason"] == "connection_updated"
    await hass.async_block_till_done()
    assert entry.data["host"] == HOST
    assert entry.data["transport"] == "smart"
    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_new_klap_strip_can_be_added(hass, strip):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"host": HOST})
    result = await flow.async_configure(result["flow_id"], LOGIN)
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert result["result"].unique_id == MAC
    assert result["data"]["mac"] == STORED_MAC
    switches = [key for key in entity_ids(hass, result["result"])
                if key.endswith("_state")]
    assert len(switches) == 6


@pytest.mark.parametrize(
    ("family", "encryption", "error"),
    [("SMART.UNKNOWN", "KLAP", "unsupported_device"),
     ("IOT.SMARTPLUGSWITCH", "XOR", "unsupported_transport")],
)
async def test_add_reports_the_actual_problem(hass, strip, family, encryption, error):
    strip.family, strip.encryption = family, encryption
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"host": HOST})
    assert result["errors"] == {"base": error}


async def test_offline_device_only_retries(hass):
    entry = legacy_entry(hass)
    for _ in range(4):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("legacy_open", [True, False])
async def test_other_device_at_old_address_is_never_adopted(hass, strip, legacy_open):
    klap_neighbour(hass, HASH)
    strip.mac = "02:00:5E:10:CF:BE"
    if legacy_open:
        await strip.start_xor()
    entry = legacy_entry(hass)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "different device" in entry.reason
    assert entry.data["transport"] == "xor"
    assert strip.klap_queries == 0


@pytest.mark.parametrize("legacy_open", [True, False])
async def test_dhcp_address_change_is_followed(hass, strip, legacy_open):
    klap_neighbour(hass, HASH)
    if legacy_open:
        await strip.start_xor()
    entry = legacy_entry(hass, "192.0.2.10")
    packet = types.SimpleNamespace(
        ip=HOST, hostname="hs300", macaddress=MAC.replace(":", "").lower()
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "dhcp"}, data=packet
    )
    assert result["reason"] == "connection_updated"
    await hass.async_block_till_done()
    assert entry.data["host"] == HOST
    assert entry.data["transport"] == ("xor" if legacy_open else "smart")
    assert entry.state is ConfigEntryState.LOADED


async def test_dhcp_change_before_the_next_poll_is_followed(hass, strip):
    await strip.start_xor()
    entry = legacy_entry(hass)
    await setup(hass, entry)
    assert entry.runtime_data.last_update_success
    old = entry.runtime_data.device.host
    packet = types.SimpleNamespace(
        ip="127.0.0.2", hostname="hs300", macaddress=MAC.replace(":", "").lower()
    )

    async def start_flow():
        return await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "dhcp"}, data=packet
        )

    # The old address still answers, so an unproven notice changes nothing.
    assert (await start_flow())["reason"] == "already_configured"
    assert entry.data["host"] == old

    # It moved, and no poll has failed yet: check the old address, then follow.
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "host": "192.0.2.10"}
    )
    coordinator = entry.runtime_data
    coordinator.device.get_state = AsyncMock(side_effect=TPLinkLocalBackendError("gone"))
    packet.ip = HOST
    assert (await start_flow())["reason"] == "connection_updated"
    await hass.async_block_till_done()
    assert entry.data["host"] == HOST
    assert entry.state is ConfigEntryState.LOADED


async def test_dhcp_hint_with_another_device_is_rejected(hass, strip):
    strip.mac = "02:00:5E:10:CF:BE"
    await strip.start_xor()
    entry = legacy_entry(hass, "192.0.2.10")
    packet = types.SimpleNamespace(
        ip=HOST, hostname="hs300", macaddress=MAC.replace(":", "").lower()
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "dhcp"}, data=packet
    )
    assert result["reason"] == "cannot_connect"
    assert entry.data["host"] == "192.0.2.10"


async def test_diagnostics_identify_units_without_leaking(hass, strip):
    from custom_components.tapo_local.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = legacy_entry(hass)
    await setup(hass, entry)
    failed = await async_get_config_entry_diagnostics(hass, entry)
    assert failed["entry"]["mac_ending"] == "EE72"
    assert failed["entry"]["setup_state"] == "setup_retry"

    await strip.start_xor()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    working = json.dumps(
        await async_get_config_entry_diagnostics(hass, entry), default=str
    )
    assert '"mac_ending": "EE72"' in working
    for secret in (MAC, STORED_MAC, DEVICE_ID, "Outlet 1"):
        assert secret not in working
