"""Offline access record parser, cursor, and read isolation qualification."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType("custom_components")
package.__path__ = [str(ROOT / "custom_components")]
sys.modules.setdefault("custom_components", package)
pkg = types.ModuleType("custom_components.tapo_local")
pkg.__path__ = [str(ROOT / "custom_components" / "tapo_local")]
sys.modules.setdefault("custom_components.tapo_local", pkg)
access = importlib.import_module("custom_components.tapo_local.lock_access")
backend = importlib.import_module("custom_components.tapo_local.dlklap_backend")

T = 1705262400


def record(t=T, method="fingerprint", user="Test User", **kwargs):
    return {"timestamp": t, "event_type": "unlock", "method": method, "user": user, **kwargs}


class Parsing(unittest.TestCase):
    def test_all_supported_dlklap_models_are_eligible(self):
        self.assertEqual(access.MODELS, frozenset(("DL100", "DL105", "DL110", "DL130", "DLW10")))

    def test_dl100_keypad_and_manual_history(self):
        data = access.normalize({}, {"lock": {"log_list": [
            record(T + 1, method="keypad", user="Test User", result="success"),
            {"timestamp": T, "event_type": "lock", "method": "manual"},
        ]}}, {"lock": {"total_count": 2}})
        self.assertEqual(data["last_unlock"]["method"], "keypad")
        self.assertEqual(data["last_result"], "success")
        self.assertEqual(data["records"][1]["method"], "manual")
        self.assertEqual(data["total"], 2)

    def test_nested_fixture_and_fingerprint(self):
        data = access.normalize({}, {"lock": {"log_list": [
            record(), record(T - 1, method="app"), record()
        ]}}, {"lock": {"total_count": 150}})
        self.assertTrue(data["history_supported"])
        self.assertEqual(len(data["records"]), 2)
        self.assertEqual(data["total"], 150)
        self.assertEqual(data["last_unlock"]["method"], "fingerprint")
        self.assertEqual(data["last_unlock"]["user"], "Test User")
        self.assertIsNone(data["last_result"])

    def test_failed_fingerprint_is_not_unlock(self):
        data = access.normalize({}, {"log_list": [
            record(T + 1, result="denied"), record(T, method="app")
        ]}, {})
        self.assertEqual(data["last_unlock"]["method"], "app")
        self.assertEqual(data["records"][0]["event_type"], "access_failed")
        self.assertEqual(data["last_result"], "failed")

    def test_status_no_invented_timestamp_or_method(self):
        self.assertFalse(access.normalize({"last_onoff_time": T}, {}, {})["supported"])
        data = access.normalize({"last_unlock_time": T, "last_unlock_method": "fingerprint"}, {}, {})
        self.assertEqual(data["last_unlock"]["timestamp"], T)
        self.assertEqual(data["records"], [])
        self.assertFalse(data["history_supported"])

    def test_malformed_and_sensitive_values(self):
        data = access.normalize({}, {"log_list": [
            record(True), record("1705262400"), record(T, user="123456"),
            record(T + 1, user={"pin": "1234"}, method="not_known")
        ]}, {"total_count": True})
        self.assertEqual(len(data["records"]), 2)
        self.assertIsNone(data["total"])
        self.assertIsNone(data["records"][0]["user"])
        self.assertIsNone(data["records"][0]["method"])
        self.assertIsNone(data["records"][1]["user"])

    def test_limit_and_order(self):
        data = access.normalize({}, {"log_list": [record(T + i) for i in range(50)]}, {})
        self.assertEqual(len(data["records"]), access.MAX_RECORDS)
        self.assertEqual(data["records"][0]["timestamp"], T + 49)

    def test_cursor_initial_history_and_duplicate_suppression(self):
        cursor = access.EventCursor()
        first = access.normalize({}, {"log_list": [record()]}, {})["records"]
        second = access.normalize({}, {"log_list": [record(T+1), record()]}, {})["records"]
        self.assertEqual(cursor.advance(first), [])
        self.assertEqual(len(cursor.advance(second)), 1)
        self.assertEqual(cursor.advance(second), [])
        self.assertEqual(cursor.advance(first), [])


    def test_first_record_after_empty_history(self):
        cursor = access.EventCursor()
        self.assertEqual(cursor.advance([]), [])
        new = access.normalize({}, {"log_list": [record(T)]}, {})["records"]
        self.assertEqual(cursor.advance(new), new)
        self.assertEqual(cursor.advance(new), [])

    def test_unrecognized_nonempty_history_not_supported(self):
        data = access.normalize({}, {"log_list": [{"unknown_field": 1}]}, {})
        self.assertFalse(data["history_supported"])
        self.assertFalse(data["supported"])
        self.assertTrue(access.normalize({}, {"log_list": []}, {})["history_supported"])


class Reader(unittest.IsolatedAsyncioTestCase):
    async def test_signed_allowlisted_methods(self):
        device = object.__new__(backend.DLKLAPLocalDevice)
        device._request = AsyncMock(return_value={})
        await device.async_read_access("getLockLogs")
        device._request.assert_awaited_once_with(
            "getLockLogs", {"lock": {}}, require_signature=True, allow_renewal=False
        )
        with self.assertRaises(backend.DLKLAPLocalError):
            await device.async_read_access("setLockStatus")

    async def test_rejected_history_isolated_and_retry_bounded(self):
        device = types.SimpleNamespace(async_read_access=AsyncMock(side_effect=[
            {}, backend.DLKLAPLocalError("unsupported"), backend.DLKLAPLocalError("unsupported")
        ]))
        reader = access.LockAccessReader()
        self.assertFalse((await reader.async_update(device))["supported"])
        self.assertEqual(device.async_read_access.await_count, 3)
        await reader.async_update(device)
        self.assertEqual(device.async_read_access.await_count, 3)
        self.assertEqual(reader.diagnostics["getLockLogs"], "device_rejected")

    async def test_transport_failure_stops_optional_reads(self):
        device = types.SimpleNamespace(async_read_access=AsyncMock(
            side_effect=backend.DLKLAPConnectionError("offline")
        ))
        reader = access.LockAccessReader()
        self.assertFalse((await reader.async_update(device))["supported"])
        self.assertEqual(device.async_read_access.await_count, 1)

    async def test_records_from_candidate_response(self):
        device = types.SimpleNamespace(async_read_access=AsyncMock(side_effect=[
            {}, {"lock": {"log_list": [record()]}}, {"lock": {"total_count": 1}}
        ]))
        reader = access.LockAccessReader()
        result = await reader.async_update(device)
        self.assertTrue(result["supported"])
        self.assertEqual(result["records"][0]["method"], "fingerprint")
        self.assertEqual(result["total"], 1)
