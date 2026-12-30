"""Pure preference safety and failure backoff regression tests."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
from types import SimpleNamespace, ModuleType
import unittest

ROOT = Path(__file__).resolve().parents[1]
for name, path in (("custom_components", ROOT / "custom_components"),
                   ("custom_components.tapo_local", ROOT / "custom_components/tapo_local")):
    module = ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules.setdefault(name, module)

prefs = importlib.import_module("custom_components.tapo_local.preferences")
polling = importlib.import_module("custom_components.tapo_local.polling")


def entry(entry_id, options, model="DL100", transport="dlklap"):
    return SimpleNamespace(entry_id=entry_id, options=options,
                           data={"model": model, "transport": transport, "device_type": "lock"})


class PreferencesTest(unittest.TestCase):
    def test_polling_presets_override_custom_and_enforce_floor(self):
        for key, seconds in (("responsive", 10), ("balanced", 30), ("battery_saver", 120), ("custom", 75)):
            self.assertEqual(prefs.preset_interval(key, 75), seconds)
        for mode, value in (("custom", 9), ("unknown", 10), ("custom", True)):
            with self.assertRaises(ValueError):
                prefs.preset_interval(mode, value)

    def test_reset_keeps_private_and_unknown_settings(self):
        item = entry("one", {"poll_interval": 90, "lock_history_interval": 20,
                            "auto_recovery": False, "recovery_network": "192.168.1.0/24",
                            "failure_backoff": True, "camera_credentials_revision": 2,
                            "calibration": {"example": True}})
        self.assertEqual(prefs.reset_preferences(item), {
            "camera_credentials_revision": 2, "calibration": {"example": True}
        })

    def test_copy_does_not_copy_identity_credentials_or_network(self):
        source = entry("one", {"poll_interval": 5, "lock_history_interval": 200,
                               "password": "secret", "recovery_network": "192.168.1.0/24"})
        target = entry("two", {"password": "target-secret", "auto_recovery": False})
        self.assertEqual(prefs.copy_preferences(source, target), {
            "poll_interval": 10, "lock_history_interval": 200, "password": "target-secret",
            "auto_recovery": False,
        })
        self.assertFalse(prefs.compatible_entries(source, entry("three", {}, "DL110")))
        with self.assertRaises(ValueError):
            prefs.copy_preferences(source, source)

    def test_backoff_bounded(self):
        self.assertEqual([polling.failure_quiet_period(10, n) for n in range(7)],
                         [10, 20, 40, 80, 160, 300, 300])
        self.assertEqual(polling.failure_quiet_period(300, 1000000), 300)


class LocalizationTest(unittest.TestCase):
    def test_translations_match_all_source_keys_and_placeholders(self):
        import json
        import re
        directory = ROOT / "custom_components/tapo_local"
        def flatten(node, prefix=""):
            result = {}
            for key, value in node.items():
                path = prefix + key
                if isinstance(value, dict):
                    result.update(flatten(value, path + "."))
                else:
                    result[path] = value
            return result
        source = flatten(json.loads((directory / "strings.json").read_text()))
        for locale in ("en", "es"):
            translated = flatten(json.loads((directory / "translations" / f"{locale}.json").read_text()))
            self.assertEqual(set(source), set(translated))
            for key in source:
                self.assertTrue(translated[key])
                self.assertEqual(sorted(re.findall(r"\{[^}]+\}", source[key])),
                                 sorted(re.findall(r"\{[^}]+\}", translated[key])), key)


class TroubleshootingTraceTest(unittest.TestCase):
    def test_opt_in_bounded_and_expires(self):
        from unittest.mock import patch
        health_module = importlib.import_module("custom_components.tapo_local.connection_health")
        health = health_module.ConnectionHealth()
        with patch.object(health_module, "monotonic", return_value=100):
            health.record(99, "success")
            self.assertEqual(health.snapshot()["troubleshooting_trace"], [])
            health.start_trace()
            for _ in range(140):
                health.record(99, "error")
            trace = health.snapshot()["troubleshooting_trace"]
            self.assertEqual(len(trace), 128)
            self.assertEqual(set(trace[0]), {"timestamp", "outcome", "duration_ms"})
        with patch.object(health_module, "monotonic", return_value=1000):
            self.assertEqual(health.snapshot()["troubleshooting_trace"], [])
            health.record(999, "success")
            self.assertEqual(health.snapshot()["troubleshooting_trace"], [])
