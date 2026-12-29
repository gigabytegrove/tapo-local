"""Offline access record parser, cursor, and read isolation qualification."""
from __future__ import annotations

import ast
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
        self.assertEqual(data["last_result"], "failed")
        self.assertEqual(data["last_alarm"]["description"], "Unrecognized lock alarm")
        self.assertIsNone(data["last_alarm"]["method"])
        self.assertEqual(data["records"][1]["method"], "keypad")
        self.assertIsNone(data["last_unlock"]["method"])
        self.assertIsNone(data["last_unlock"]["credential"])
        self.assertIsNone(data["last_unlock"]["user"])
        self.assertNotIn("secret", repr(data))

    def test_failed_fingerprint_and_keypad_alarm_details(self):
        data = access.normalize_native({"record_list": [
            native_record(4, T+3, task=1, method=3),
            native_record(3, T+2, task=2, method=9, wrong_try_type=0,
                          user_name="VGVzdA==", name="MTIzNA==", pin="secret"),
            native_record(2, T+1, task=2, method=9, wrong_try_type=1),
            native_record(1, T, task=1, method=1),
        ]})
        alarm = data["last_alarm"]
        self.assertEqual(alarm["description"], "Failed fingerprint attempt")
        self.assertEqual(alarm["wrong_try_type"], 0)
        self.assertEqual(alarm["alarm_type"], 9)
        self.assertEqual(alarm["method"], "fingerprint")
        self.assertEqual(alarm["result"], "failed")
        self.assertEqual(alarm["event_type"], "access_failed")
        self.assertIsNone(alarm["user"])
        self.assertIsNone(alarm["credential"])
        self.assertNotIn("secret", repr(data))
        self.assertEqual(data["last_unlock"]["record_index"], 4)
        self.assertEqual(data["last_result"], "success")
        self.assertEqual(data["records"][2]["description"], "Too many failed keypad-code attempts")
        self.assertEqual(data["records"][2]["event_type"], "access_failed")

    def test_alarm_codes_reject_boolean_malformed_and_unknown(self):
        for code in (True, False, "0", -1, 2**64, 89, None, {"code": 0}):
            with self.subTest(code=code):
                data = access.normalize_native({"record_list": [
                    native_record(task=2, method=True, wrong_try_type=code),
                ]})
                alarm = data["last_alarm"]
                self.assertEqual(alarm["event_type"], "alarm")
                self.assertIsNone(alarm["result"])
                self.assertIsNone(alarm["method"])
                self.assertIsNone(alarm["alarm_type"])
                self.assertEqual(alarm["description"], "Unrecognized lock alarm")

    def test_last_alarm_survives_recent_history_display_limit(self):
        data = access.normalize_native({"record_list": [
            native_record(1, T, task=2, wrong_try_type=0),
            *[native_record(i+2, T+i+1) for i in range(access.MAX_RECORDS)],
        ]})
        self.assertEqual(len(data["records"]), access.MAX_RECORDS)
        self.assertEqual(data["last_alarm"]["record_index"], 1)
        self.assertTrue(all(r["event_type"] == "unlock" for r in data["records"]))

    def test_legacy_history_without_alarm_metadata_remains_compatible(self):
        data = access.normalize({}, {"log_list": [record()]}, {})
        self.assertTrue(data["history_supported"])
        self.assertIsNone(data.get("last_alarm"))
        self.assertEqual(data["last_unlock"]["method"], "fingerprint")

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


class DoorbellParsing(unittest.TestCase):
    @staticmethod
    def ring(index=2, timestamp=T + 1, task=3, label="doorbell_press"):
        # Synthetic explicit label, NOT a claim that task 3 means ring on DL105.
        return {"record_index": index, "timestamp": timestamp, "task_type": task,
                "event_type": label, "user_name": "sensitive", "pin": "4321"}

    def test_explicit_ring_is_not_unlock_alarm_or_access_result(self):
        data = access.normalize_native({"record_list": [
            self.ring(), native_record(1, T, method=3),
        ]})
        ring = data["last_doorbell_ring"]
        self.assertEqual(ring["event_type"], "doorbell_ring")
        self.assertEqual(ring["record_index"], 2)
        self.assertEqual(ring["timestamp"], T + 1)
        self.assertIsNone(ring["user"])
        self.assertIsNone(ring["credential"])
        self.assertIsNone(ring["result"])
        self.assertEqual(data["last_unlock"]["record_index"], 1)
        self.assertEqual(data["last_result"], "success")
        self.assertIsNone(data["last_alarm"])
        self.assertNotIn("sensitive", repr(data))
        self.assertNotIn("4321", repr(data))

    def test_unknown_codes_and_contradictory_records_never_ring(self):
        for item in (
            {"timestamp": T, "task_type": 3, "doorbell_type": {"type": 0}},
            {"timestamp": T, "task_type": 2, "alarm_type": {"type": 3}},
            self.ring(task=1), self.ring(task=2), self.ring(task=True),
            self.ring(timestamp=False), self.ring(label="doorbell"),
        ):
            with self.subTest(item=item):
                self.assertIsNone(access.normalize_native({"record_list": [item]})["last_doorbell_ring"])

    def test_legacy_explicit_ring_keeps_access_result(self):
        data = access.normalize({}, {"log_list": [
            {"timestamp": T+1, "event_type": "doorbell_pressed", "result": "failed",
             "user": "Test User"},
            record(T, result="success"),
        ]}, {})
        self.assertEqual(data["last_doorbell_ring"]["event_type"], "doorbell_ring")
        self.assertIsNone(data["last_doorbell_ring"]["result"])
        self.assertIsNone(data["last_doorbell_ring"]["user"])
        self.assertEqual(data["last_result"], "success")
        self.assertEqual(data["last_unlock"]["timestamp"], T)

    def test_last_ring_survives_recent_history_limit(self):
        data = access.normalize_native({"record_list": [
            self.ring(1, T),
            *[native_record(i+2, T+i+1) for i in range(access.MAX_RECORDS)],
        ]})
        self.assertEqual(len(data["records"]), access.MAX_RECORDS)
        self.assertEqual(data["last_doorbell_ring"]["timestamp"], T)

    def test_summary_keeps_only_bounded_enum_values(self):
        raw = {"record_list": [
            {"record_index": 123456789, "timestamp": T, "task_type": 3,
             "ring_type": {"type": 42, "secret": "private-value"},
             "alarm_type": {"type": 8, "wrong_try_type": True},
             "device_id": "private-id", "event_type": "private-label",
             "name": "private-name", "pin": "4321"},
            self.ring(2, T+1),
            {"timestamp": T, "task_type": False, "ring_type": "private-ring"},
        ]}
        summary = access.native_record_summary(raw)
        self.assertEqual(summary["records_returned"], 3)
        self.assertEqual(summary["newest_record_types"][0]["recognized_event"], "doorbell_ring")
        unknown = next(group for group in summary["record_groups"] if group["ring_type"] == 42)
        self.assertIsNone(unknown["recognized_event"])
        self.assertEqual(unknown["task_type"], 3)
        self.assertEqual(unknown["alarm_type"], 8)
        self.assertIsNone(unknown["wrong_try_type"])
        self.assertNotIn("private", repr(summary))
        self.assertNotIn("4321", repr(summary))
        self.assertNotIn(str(T), repr(summary))
        self.assertNotIn("123456789", repr(summary))
        self.assertEqual(access.native_record_summary({}), {"record_list_present": False})
        bounded = access.native_record_summary({"record_list": [
            {"task_type": i} for i in range(access.MAX_SCAN + 10)]})
        self.assertEqual(bounded["records_scanned"], access.MAX_SCAN)
        self.assertEqual(len(bounded["record_groups"]), 32)
        self.assertEqual(len(bounded["newest_record_types"]), 8)
        self.assertTrue(bounded["scan_truncated"])
        self.assertTrue(bounded["groups_truncated"])


class DoorbellProbe(unittest.IsolatedAsyncioTestCase):
    async def test_extended_request_is_signed_bounded_and_dl105_only(self):
        device = object.__new__(backend.DLKLAPLocalDevice)
        device.model = "DL105(US)"
        device._request = AsyncMock(return_value={})
        await device.async_probe_extended_access()
        device._request.assert_awaited_once_with("getDoorlockRecords",
            {"fetch_type": 15, "user_limit": 0, "sa_user_id": "local_1"},
            require_signature=True, allow_renewal=False)
        device.model = "DL100"
        with self.assertRaises(backend.DLKLAPLocalError):
            await device.async_probe_extended_access()
        self.assertEqual(device._request.await_count, 1)

    async def test_extended_guard_rejects_all_nonapproved_variants(self):
        import asyncio
        device = object.__new__(backend.DLKLAPLocalDevice)
        device._request_lock = asyncio.Lock()
        params = {"fetch_type": 15, "user_limit": 0, "sa_user_id": "local_1"}
        for model, data, signed, renew in (
            ("DL100", params, True, False),
            ("DL105", params, False, False),
            ("DL105", params, True, True),
            ("DL105", {**params, "fetch_type": 15.0}, True, False),
            ("DL105", {**params, "fetch_type": 8}, True, False),
            ("DL105", {**params, "user_limit": 1}, True, False),
        ):
            device.model = model
            with self.assertRaisesRegex(backend.DLKLAPLocalError, "Invalid access history read"):
                await device._request("getDoorlockRecords", data,
                                      require_signature=signed, allow_renewal=renew)

    async def test_probe_never_overwrites_operational_history(self):
        device = types.SimpleNamespace(
            async_read_access=AsyncMock(return_value={"record_list": [native_record()]}),
            async_probe_extended_access=AsyncMock(side_effect=[
                {"record_list": [DoorbellParsing.ring()]},
                backend.DLKLAPLocalError("sensitive device error"),
                backend.DLKLAPSessionError("sensitive signature error"),
            ]),
        )
        reader = access.LockAccessReader()
        snapshot = await reader.async_update(device)
        self.assertEqual(device.async_probe_extended_access.await_count, 0)
        first = await reader.async_probe_doorbell(device)
        self.assertEqual(first["normal_fetch_type"], 7)
        self.assertEqual(first["candidate_fetch_type"], 15)
        self.assertEqual(first["normal"]["records_returned"], 1)
        self.assertEqual(first["candidate"]["record_groups"][0]["recognized_event"], "doorbell_ring")
        self.assertIs(reader.snapshot, snapshot)
        self.assertIsNone(snapshot["last_doorbell_ring"])
        self.assertEqual((await reader.async_probe_doorbell(device))["candidate_status"], "device_rejected")
        failure = await reader.async_probe_doorbell(device)
        self.assertEqual(failure["candidate_status"], "transport_or_signature_failure")
        self.assertNotIn("sensitive", repr(failure))
        self.assertIs(reader.snapshot, snapshot)


class AlarmEntityContracts(unittest.TestCase):
    """Execute the production entity classes with lightweight HA base stubs."""

    def setUp(self):
        class Base:
            available = True

            def __init__(self, coordinator, **kwargs):
                self.coordinator = coordinator

            def _handle_coordinator_update(self):
                pass

        class Sensor:
            pass

        class Event:
            def _trigger_event(self, kind, attributes):
                self.events.append((kind, attributes))

            def async_write_ha_state(self):
                pass

        self.namespace = {
            "TPLinkLocalEntity": Base, "SensorEntity": Sensor, "EventEntity": Event,
            "TPLinkLocalCoordinator": object,
            "SensorDeviceClass": types.SimpleNamespace(TIMESTAMP="timestamp"),
            "EventCursor": access.EventCursor, "EVENT_TYPES": access.EVENT_TYPES,
            "DOORBELL_RING": access.DOORBELL_RING,
            "as_datetime": access.as_datetime, "callback": lambda func: func,
        }
        for module, name in (("sensor", "TPLinkLockAccessSensor"),
                             ("event", "TPLinkLockAccessEvent")):
            path = ROOT / "custom_components" / "tapo_local" / f"{module}.py"
            parsed = ast.parse(path.read_text())
            cls = next(node for node in parsed.body if isinstance(node, ast.ClassDef)
                       and node.name == name)
            exec(compile(ast.Module(body=[cls], type_ignores=[]), str(path), "exec"),
                 self.namespace)
        self.coordinator = types.SimpleNamespace(
            lock_status_is_fresh=True,
            lock_access=access.normalize_native({"record_list": [native_record()]}),
        )

    def test_sensor_state_attributes_and_stale_availability(self):
        sensor = self.namespace["TPLinkLockAccessSensor"](self.coordinator, "last_alarm", "Last alarm")
        self.assertIsNone(sensor.native_value)
        self.assertFalse(sensor.available)
        self.coordinator.lock_access = access.normalize_native({"record_list": [
            native_record(2, T+1, task=2, method=9, wrong_try_type=0),
        ]})
        self.assertTrue(sensor.available)
        self.assertEqual(sensor.native_value, "Failed fingerprint attempt")
        self.assertEqual(sensor.extra_state_attributes["wrong_try_type"], 0)
        self.assertEqual(sensor.extra_state_attributes["alarm_type"], 9)
        self.assertEqual(sensor.extra_state_attributes["timestamp"], access.as_datetime(T+1).isoformat())
        history = self.namespace["TPLinkLockAccessSensor"](self.coordinator, "access_history", "History")
        self.assertEqual(history.extra_state_attributes["records"][0]["description"], sensor.native_value)
        self.coordinator.lock_access["fresh"] = False
        self.assertFalse(sensor.available)

    def test_event_emits_failure_once_with_alarm_details(self):
        event = self.namespace["TPLinkLockAccessEvent"](self.coordinator)
        event.events = []
        event._handle_coordinator_update()
        self.assertEqual(event.events, [])
        self.coordinator.lock_access = access.normalize_native({"record_list": [
            native_record(2, T+1, task=2, method=9, wrong_try_type=0), native_record(),
        ]})
        event._handle_coordinator_update()
        event._handle_coordinator_update()
        self.assertEqual(len(event.events), 1)
        kind, attrs = event.events[0]
        self.assertEqual(kind, "access_failed")
        self.assertEqual(attrs["wrong_try_type"], 0)
        self.assertEqual(attrs["method"], "fingerprint")
        self.assertEqual(attrs["description"], "Failed fingerprint attempt")


    def test_doorbell_timestamp_and_event_delivery(self):
        event = self.namespace["TPLinkLockAccessEvent"](self.coordinator)
        event.events = []
        sensor = self.namespace["TPLinkLockAccessSensor"](
            self.coordinator, "last_doorbell_ring", "Last doorbell ring")
        self.assertEqual(sensor._attr_device_class, "timestamp")
        self.assertFalse(sensor.available)
        self.coordinator.lock_access = access.normalize_native({"record_list": [
            dl105_ring(3, T+1), dl105_ring(2, T+1), native_record(),
        ]}, model="DL105(US)")
        event._handle_coordinator_update()
        event._handle_coordinator_update()
        self.assertEqual([kind for kind, _ in event.events], ["doorbell_ring", "doorbell_ring"])
        self.assertEqual([attrs["record_index"] for _, attrs in event.events], [2, 3])
        self.assertIsNone(event.events[0][1]["user"])
        self.assertEqual(sensor.native_value, access.as_datetime(T+1))
        self.assertTrue(sensor.available)
        self.coordinator.lock_access["fresh"] = False
        self.assertFalse(sensor.available)

    def test_existing_ring_history_is_not_replayed_on_startup(self):
        self.coordinator.lock_access = access.normalize_native({"record_list": [
            dl105_ring(2, T+1), native_record(),
        ]}, model="DL105(US)")
        event = self.namespace["TPLinkLockAccessEvent"](self.coordinator)
        event.events = []
        event._handle_coordinator_update()
        self.assertEqual(event.events, [])


# Issue #31: five actual DL105 ring shapes, with synthetic timestamps and
# record indices preserving ordering, including the same-second pair.
# No raw diagnostic export, personal labels, addresses, or times are stored.
def dl105_ring(index, timestamp):
    return {"record_index": index, "timestamp": timestamp,
            "task_type": 3, "fetch_type": 4}


class DL105NumericDoorbell(unittest.IsolatedAsyncioTestCase):
    async def test_normal_poll_recognizes_all_five_and_keeps_other_history(self):
        rings = [dl105_ring(i, T + offset)
                 for i, offset in ((12, 1), (13, 2), (18, 3), (23, 4), (24, 4))]
        records = [{"record_index": 10, "timestamp": T, "task_type": 2,
                    "fetch_type": 1, "alarm_type": {"type": 0, "wrong_try_type": 1}},
                   {**native_record(11, T, task=1), "fetch_type": 6},
                   {**native_record(25, T+5, task=0), "fetch_type": 6}, *rings]
        device = types.SimpleNamespace(
            model="DL105(US)",
            async_read_access=AsyncMock(return_value={"record_list": records}),
            async_probe_extended_access=AsyncMock(),
        )
        reader = access.LockAccessReader()
        data = await reader.async_update(device)
        self.assertTrue(data["fresh"])
        self.assertEqual([r["record_index"] for r in data["records"]
                          if r["event_type"] == "doorbell_ring"], [24, 23, 18, 13, 12])
        self.assertEqual(data["last_doorbell_ring"]["record_index"], 24)
        self.assertEqual(data["last_unlock"]["record_index"], 11)
        self.assertEqual(data["last_result"], "success")
        self.assertEqual(data["last_alarm"]["event_type"], "access_failed")
        self.assertIsNone(data["last_doorbell_ring"]["result"])
        self.assertIsNone(data["last_doorbell_ring"]["credential"])
        device.async_read_access.assert_awaited_once_with("getDoorlockRecords")
        device.async_probe_extended_access.assert_not_awaited()
        group = next(g for g in reader.native_summary["record_groups"] if g["task_type"] == 3)
        self.assertEqual((group["fetch_type"], group["recognized_event"], group["count"]),
                         (4, "doorbell_ring", 5))

    def test_exact_integer_pair_and_model_only(self):
        for model, task, fetch in (
            ("DL100", 3, 4), (None, 3, 4), ("DL105", 3, 7),
            ("DL105", 3, None), ("DL105", 3, "4"), ("DL105", 3, 4.0),
            ("DL105", 3.0, 4), ("DL105", True, 4), ("DL105", 3, True),
            ("DL105", 0, 4), ("DL105", 1, 4), ("DL105", 2, 4),
        ):
            with self.subTest(model=model, task=task, fetch=fetch):
                result = access.normalize_native({"record_list": [
                    {**dl105_ring(1, T), "task_type": task, "fetch_type": fetch}
                ]}, model=model)
                self.assertIsNone(result["last_doorbell_ring"])
        self.assertIsNone(access.native_record_summary({"record_list": [
            {**dl105_ring(1, T), "fetch_type": "secret"}
        ]}, model="DL105")["record_groups"][0]["fetch_type"])

    def test_same_second_rings_deduplicate_without_replaying_startup(self):
        cursor = access.EventCursor()
        first, second, third = (dl105_ring(i, T) for i in (1, 2, 3))
        def normalized(*items):
            return access.normalize_native({"record_list": list(items)}, model="DL105")["records"]
        self.assertEqual(cursor.advance(normalized(first)), [])
        self.assertEqual([r["record_index"] for r in cursor.advance(
            normalized(first, second, third, third))], [2, 3])
        self.assertEqual(cursor.advance(normalized(first, second, third)), [])
