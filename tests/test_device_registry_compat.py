"""Regression tests for Home Assistant's two parent-device linking APIs."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

MODULE = Path(__file__).resolve().parents[1] / (
    "custom_components/tapo_local/device_registry_compat.py"
)
spec = importlib.util.spec_from_file_location("device_registry_compat", MODULE)
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)

IDENTIFIER = ("tapo_local", "strip-mac")
REGISTRY_ID = "parent-registry-id"


class LegacyRegistry:
    def async_get_or_create(self, *, config_entry_id, via_device=None):
        return via_device


class ModernRegistry:
    def async_get_or_create(self, *, config_entry_id, via_device_id=None, **kwargs):
        if kwargs:
            raise TypeError("Unexpected legacy arguments")
        return via_device_id


class DeviceRegistryCompatibilityTests(unittest.TestCase):
    def test_legacy_registry_accepts_identifier_tuple(self):
        registry = LegacyRegistry()
        link = compat.parent_device_link(registry, IDENTIFIER, REGISTRY_ID)
        self.assertEqual(link, {"via_device": IDENTIFIER})
        self.assertEqual(
            registry.async_get_or_create(config_entry_id="entry", **link), IDENTIFIER
        )

    def test_modern_registry_accepts_only_registry_id(self):
        registry = ModernRegistry()
        link = compat.parent_device_link(registry, IDENTIFIER, REGISTRY_ID)
        self.assertEqual(link, {"via_device_id": REGISTRY_ID})
        self.assertEqual(
            registry.async_get_or_create(config_entry_id="entry", **link), REGISTRY_ID
        )

    def test_modern_registry_wins_when_both_keywords_exist(self):
        class TransitionalRegistry:
            def async_get_or_create(self, *, via_device_id=None, via_device=None):
                return via_device_id, via_device

        registry = TransitionalRegistry()
        link = compat.parent_device_link(registry, IDENTIFIER, REGISTRY_ID)
        self.assertEqual(registry.async_get_or_create(**link), (REGISTRY_ID, None))
