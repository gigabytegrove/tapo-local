"""Verify polling limits through the live Home Assistant coordinator."""

from datetime import timedelta
from unittest.mock import patch

import pytest
import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from test_klap_transport_migration import DOMAIN, MAC, HOST


async def test_saved_interval_and_manual_refreshes_share_gate(hass, strip, polling_clock):
    await strip.start_xor()
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, title="Office strip", unique_id=MAC,
        data={"host": HOST, "model": "HS300", "device_type": "Strip", "transport": "xor"},
        options={"poll_interval": 2},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data
    assert coordinator.update_interval == timedelta(seconds=2)
    gate = coordinator._poll_gate
    starts = []
    get_state = coordinator.device.get_state

    async def timed_poll():
        starts.append(polling_clock.time())
        return await get_state()

    with patch.object(coordinator.device, "get_state", side_effect=timed_poll):
        await coordinator.async_refresh()
        await coordinator.async_refresh()
        assert len(starts) == 2
        assert starts[1] - starts[0] >= 2

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data._poll_gate is gate
    assert polling_clock.time() - starts[-1] >= 2


async def test_configurable_poll_interval(hass, strip):
    await strip.start_xor()
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, title="Office strip", unique_id=MAC,
        data={"host": HOST, "model": "HS300", "device_type": "Strip", "transport": "xor"},
        options={"poll_interval": 45},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.update_interval == timedelta(seconds=45)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"]
    assert schema({"poll_interval": 2})["poll_interval"] == 2
    assert schema({"poll_interval": 5})["poll_interval"] == 5
    assert schema({"poll_interval": 10})["poll_interval"] == 10
    assert schema({"poll_interval": 300})["poll_interval"] == 300
    with pytest.raises(vol.Invalid):
        schema({"poll_interval": 1})
    with pytest.raises(vol.Invalid):
        schema({"poll_interval": 301})
