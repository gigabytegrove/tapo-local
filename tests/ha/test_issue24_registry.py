"""Regression coverage for HS300 registry identity."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from hs300_simulator import MAC

from test_klap_transport_migration import (
    DOMAIN,
    HASH,
    assert_moved,
    customized_running_strip,
    entity_ids,
    klap_neighbour,
)


def registry_entries(hass, entry):
    return er.async_entries_for_config_entry(
        er.async_get(hass), entry.entry_id
    )


def parent_device(hass, entry):
    registry = dr.async_get(hass)
    lookup = getattr(registry, "async_get_device_by_identifier", None)
    if lookup is not None:
        parent = lookup(
            (DOMAIN, entry.unique_id),
            entry.entry_id,
        )
    else:
        parent = registry.async_get_device(
            identifiers={(DOMAIN, entry.unique_id)}
        )
    assert parent is not None
    return parent


def parent_entities(hass, entry):
    parent = parent_device(hass, entry)
    return {
        item.unique_id: item.entity_id
        for item in registry_entries(hass, entry)
        if item.device_id == parent.id
    }


def assert_child_links(hass, entry):
    registry = dr.async_get(hass)
    parent = parent_device(hass, entry)

    children = [
        device
        for device in dr.async_entries_for_config_entry(
            registry, entry.entry_id
        )
        if device.id != parent.id
    ]

    assert len(children) == 6

    for child in children:
        assert child.via_device_id == parent.id
        assert any(
            domain == DOMAIN
            and identifier.startswith(f"{MAC}:")
            for domain, identifier in child.identifiers
        )


async def test_parent_registry_identity_survives_klap(
    hass, strip
):
    klap_neighbour(hass, HASH)

    entry, before = await customized_running_strip(
        hass, strip
    )

    registry = er.async_get(hass)
    parent_before = parent_entities(hass, entry)

    assert parent_before
    assert_child_links(hass, entry)

    original_parent_id = parent_device(hass, entry).id

    original = next(
        item
        for item in registry_entries(hass, entry)
        if item.unique_id in parent_before
        and item.domain == "sensor"
    )

    original_unique_id = original.unique_id

    registry.async_update_entity(
        original.entity_id,
        new_entity_id="sensor.issue24_original_parent",
        name="Original aggregate sensor",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    before = entity_ids(hass, entry)
    parent_before = parent_entities(hass, entry)

    await strip.stop_xor()

    for _ in range(3):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert_moved(hass, entry, before)

    assert parent_device(hass, entry).id == original_parent_id
    assert parent_entities(hass, entry) == parent_before

    assert_child_links(hass, entry)

    preserved = registry.async_get(
        "sensor.issue24_original_parent"
    )

    assert preserved is not None
    assert preserved.unique_id == original_unique_id
    assert preserved.name == "Original aggregate sensor"
    assert preserved.disabled_by == (
        er.RegistryEntryDisabler.USER
    )

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert_moved(hass, entry, before)
    assert parent_entities(hass, entry) == parent_before
    assert_child_links(hass, entry)


async def test_parent_and_child_keys_do_not_overlap(
    hass, strip
):
    entry, _ = await customized_running_strip(
        hass, strip
    )

    parent = parent_device(hass, entry)
    parents = []
    children = []

    for item in registry_entries(hass, entry):
        if item.device_id == parent.id:
            parents.append(item)
        else:
            children.append(item)

    assert parents
    assert children

    for item in parents:
        assert item.unique_id.startswith(f"{MAC}_")
        assert not item.unique_id.startswith(
            f"{MAC}_child_"
        )

    for item in children:
        assert item.unique_id.startswith(
            f"{MAC}_child_"
        )

    assert_child_links(hass, entry)
