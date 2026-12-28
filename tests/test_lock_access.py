"""Offline access record parser, cursor, and read isolation qualification."""
from __future__ import annotations

import base64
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
            {}, {}, backend.DLKLAPLocalError("unsupported"), backend.DLKLAPLocalError("unsupported")
        ]))
        reader = access.LockAccessReader()
        self.assertFalse((await reader.async_update(device))["supported"])
        self.assertEqual(device.async_read_access.await_count, 4)
        await reader.async_update(device)
        self.assertEqual(device.async_read_access.await_count, 4)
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
            {}, {}, {"lock": {"log_list": [record()]}}, {"lock": {"total_count": 1}}
        ]))
        reader = access.LockAccessReader()
        result = await reader.async_update(device)
        self.assertTrue(result["supported"])
        self.assertEqual(result["records"][0]["method"], "fingerprint")
        self.assertEqual(result["total"], 1)


def native_record(index=1, timestamp=T, task=1, method=1, **details):
    return {"record_index": index, "timestamp": timestamp, "task_type": task,
            {0: "lock_type", 1: "unlock_type", 2: "alarm_type"}[task]:
                {"type": method, **details}}


class NativeParsing(unittest.TestCase):
    def test_reported_methods_and_labels(self):
        label = lambda text: base64.b64encode(text.encode()).decode()
        records = [native_record(i, T+i, method=m, user_name=label("Test User"),
                                 name=label("Left index")) for i, m in enumerate((1, 3, 5, 7, 10))]
        data = access.normalize_native({"record_list": records})
        self.assertTrue(data["history_supported"])
        self.assertEqual([r["method"] for r in data["records"]],
                         ["alexa", "manual", "keypad", "app", "fingerprint"])
        self.assertEqual(data["last_unlock"]["credential"], "Left index")
        self.assertEqual(data["last_unlock"]["user"], "Test User")
        self.assertIsNone(data["total"])

    def test_alarms_and_unknown_fields(self):
        data = access.normalize_native({"record_list": [
            native_record(4, T+3, task=2, wrong_try_type=99),
            native_record(3, T+2, task=2, wrong_try_type=1),
            native_record(2, T+1, task=0),
            native_record(1, T, method=99, user_name="MTIzNDU2", name="!!!", pin="secret"),
            {"task_type": True, "timestamp": T},
        ]})
        self.assertEqual([r["event_type"] for r in data["records"]],
                         ["alarm", "access_failed", "lock", "unlock"])
        self.assertIsNone(data["last_result"])
        self.assertEqual(data["records"][1]["method"], "keypad")
        self.assertIsNone(data["last_unlock"]["method"])
        self.assertIsNone(data["last_unlock"]["credential"])
        self.assertIsNone(data["last_unlock"]["user"])
        self.assertNotIn("secret", repr(data))

    def test_index_distinguishes_same_second_and_startup_does_not_replay(self):
        cursor = access.EventCursor()
        first = native_record(1)
        second = native_record(2)
        self.assertEqual(cursor.advance(access.normalize_native({"record_list": [first]})["records"]), [])
        records = access.normalize_native({"record_list": [first, second, second]})["records"]
        self.assertEqual(len(records), 2)
        self.assertEqual([r["record_index"] for r in cursor.advance(records)], [2])
        self.assertEqual(cursor.advance(records), [])
        self.assertEqual(access.EventCursor().advance(records), [])

    def test_empty_and_unknown_history(self):
        self.assertTrue(access.normalize_native({"record_list": []})["supported"])
        self.assertFalse(access.normalize_native({"record_list": [{"x": 1}]})["supported"])
        self.assertFalse(access.normalize_native({"record_list": "bad"})["supported"])


class NativeReader(unittest.IsolatedAsyncioTestCase):
    async def test_native_signed_request(self):
        device = object.__new__(backend.DLKLAPLocalDevice)
        device._request = AsyncMock(return_value={})
        await device.async_read_access("getDoorlockRecords")
        device._request.assert_awaited_once_with("getDoorlockRecords",
            {"fetch_type": 7, "user_limit": 0, "sa_user_id": "local_1"},
            require_signature=True, allow_renewal=False)

    async def test_native_guard_rejects_unsafe_request_before_network(self):
        import asyncio
        device = object.__new__(backend.DLKLAPLocalDevice)
        device._request_lock = asyncio.Lock()
        params = {"fetch_type": 7, "user_limit": 0, "sa_user_id": "local_1"}
        for data, signed, renew in ((params, False, False), (params, True, True),
                                    ({**params, "fetch_type": 8}, True, False)):
            with self.assertRaisesRegex(backend.DLKLAPLocalError, "Invalid access history read"):
                await device._request("getDoorlockRecords", data,
                                      require_signature=signed, allow_renewal=renew)

    async def test_native_capability_cache_and_stale_recovery(self):
        device = types.SimpleNamespace(async_read_access=AsyncMock(side_effect=[
            {"record_list": [native_record()]}, backend.DLKLAPSessionError("bad signature"),
            {"record_list": [native_record(2), native_record()]},
        ]))
        reader = access.LockAccessReader()
        result = await reader.async_update(device)
        self.assertTrue(result["fresh"])
        self.assertEqual(reader.source, "native")
        reader.next_poll = 0
        stale = await reader.async_update(device)
        self.assertFalse(stale["fresh"])
        self.assertEqual(stale["records"], result["records"])
        reader.next_poll = 0
        recovered = await reader.async_update(device)
        self.assertTrue(recovered["fresh"])
        self.assertEqual(len(recovered["records"]), 2)
        self.assertEqual([call.args[0] for call in device.async_read_access.await_args_list],
                         ["getDoorlockRecords"] * 3)
