"""Verify the user-facing 0.9.0 preferences and bulk onboarding."""
from unittest.mock import AsyncMock, patch

from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.config_entries import ConfigEntryDisabler
from pytest_homeassistant_custom_component.common import MockConfigEntry
from test_klap_transport_migration import DOMAIN, legacy_entry, setup
from custom_components.tapo_local.config_flow import TPLinkLocalConfigFlow


async def test_presets_copy_reset_visibility_and_maintenance(hass, strip):
    await strip.start_xor()
    entry = legacy_entry(hass)
    await setup(hass, entry)
    source = MockConfigEntry(
        domain=DOMAIN, version=4, unique_id="copy-source", title="Matching source",
        disabled_by=ConfigEntryDisabler.USER,
        data={**entry.data, "host": "192.0.2.50"},
        options={"poll_interval": 75, "password": "not-to-be-copied"},
    )
    source.add_to_hass(hass)
    registry = er.async_get(hass)
    items = er.async_entries_for_config_entry(registry, entry.entry_id)
    optional = [item for item in items if item.entity_category and item.hidden_by is None]
    assert optional
    selected = optional[0]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert "advanced" in {str(key) for key in flow["data_schema"].schema}
    with patch.object(hass.config_entries, "async_reload", new=AsyncMock(return_value=True)):
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 45, "polling_preset": "battery_saver",
            "visible_optional_entities": [item.entity_id for item in optional if item != selected],
            "advanced": {"failure_backoff": True},
        })
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()
        assert entry.options["poll_interval"] == 120
        assert entry.options["failure_backoff"] is True
        assert registry.async_get(selected.entity_id).hidden_by == er.RegistryEntryHider.USER
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 10, "copy_preferences_from": source.entry_id,
        })
        assert result["type"] == "create_entry"
        assert entry.options["poll_interval"] == 75
        assert "password" not in entry.options
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 10, "reset_preferences": True,
        })
        assert result["type"] == "create_entry"
        assert "poll_interval" not in entry.options
        assert registry.async_get(selected.entity_id).hidden_by == er.RegistryEntryHider.USER
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch.object(entry.runtime_data, "async_test_connection", new=AsyncMock(return_value=True)) as test:
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 10, "maintenance_action": "test_connection",
        })
        assert result["reason"] == "maintenance_success"
        test.assert_awaited_once()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch.object(entry.runtime_data, "async_test_connection", new=AsyncMock()) as test:
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {
            "poll_interval": 10, "maintenance_action": "start_trace",
        })
        assert result["reason"] == "trace_started"
        test.assert_not_awaited()
        assert entry.runtime_data.connection_health._trace_active()


async def test_bulk_account_only_reused_for_matching_advertised_and_actual_smart_transport(hass):
    flow = TPLinkLocalConfigFlow()
    flow.hass = hass
    flow._batch_hosts = ["192.0.2.10", "192.0.2.11", "192.0.2.12"]
    flow._discovered = {host: {
        "host": host, "alias": "Device", "model": "Fixture", "transport": transport,
    } for host, transport in zip(flow._batch_hosts, ("KLAP", "TPAP", "DLKLAP"))}
    flow.async_update_progress = lambda _: None
    manager = hass.config_entries.flow
    progress = []
    async def start(*args, **kwargs):
        host = kwargs["data"]["host"]
        step = "dl100_credentials" if host.endswith("12") else "smart_credentials"
        progress.append({"flow_id": host, "context": {"batch_account_password": host.endswith("10")}})
        return {"type": "form", "step_id": step, "flow_id": host}
    with (patch.object(manager, "async_init", side_effect=start) as init,
          patch.object(manager, "async_progress_by_handler", side_effect=lambda *args: progress),
          patch.object(manager, "async_configure", new=AsyncMock(return_value={"type": "create_entry"})) as configure):
        counts = await flow._async_run_batch("owner", "secret")
    assert init.call_count == 3
    configure.assert_awaited_once_with("192.0.2.10", {"username": "owner", "password": "secret"})
    assert counts == {"added": 1, "pending": 2, "skipped": 0}


async def test_persistent_connection_issue_clears(hass, strip):
    await strip.start_xor()
    entry = legacy_entry(hass)
    await setup(hass, entry)
    coordinator = entry.runtime_data
    identifier = f"connection_{entry.entry_id}"
    coordinator.connection_health.consecutive_failures = 5
    coordinator._update_connection_issue("unreachable")
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, identifier) is not None
    coordinator._update_connection_issue("success")
    assert registry.async_get_issue(DOMAIN, identifier) is None


async def test_real_bulk_discovery_legacy_entry(hass, strip):
    """Run the actual discovery-to-entry path, including progress and summary."""
    from hs300_simulator import HOST, MAC
    from custom_components.tapo_local import config_flow
    await strip.start_xor()
    manager = hass.config_entries.flow
    async def scan(_hass, _target, *, progress_callback):
        progress_callback(1.0)
        return [{"host": HOST, "alias": "Office strip", "model": "HS300",
                 "device_type": "Strip", "device_id": MAC, "transport": "XOR"}]
    with patch.object(config_flow, "async_scan_selected_networks", side_effect=scan):
        initial = await manager.async_init(DOMAIN, context={"source": "user"})
        progress = await manager.async_configure(initial["flow_id"], {"host": ""})
        await hass.async_block_till_done()
        result = await manager.async_configure(progress["flow_id"])
        if result["type"] == "progress_done":
            result = await manager.async_configure(progress["flow_id"])
        assert result["step_id"] == "discovered"
        result = await manager.async_configure(result["flow_id"], {"batch_hosts": [HOST]})
        assert result["step_id"] == "batch_credentials"
        progress = await manager.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
        result = await manager.async_configure(progress["flow_id"])
        if result["type"] == "progress_done":
            result = await manager.async_configure(progress["flow_id"])
        assert result["reason"] == "batch_complete"
        assert result["description_placeholders"]["added"] == "1"
        entries = hass.config_entries.async_entries(DOMAIN)
        assert len(entries) == 1 and entries[0].data["host"] == HOST
