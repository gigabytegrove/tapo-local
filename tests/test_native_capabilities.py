"""Offline tests for native capability routing and connection health."""
from __future__ import annotations

import asyncio
import importlib
import types
import unittest
from time import monotonic
from unittest.mock import AsyncMock

from kasa import Module
import test_kasa_backend  # register the package without importing HA

backend = importlib.import_module("custom_components.tapo_local.kasa_backend")
health = importlib.import_module("custom_components.tapo_local.connection_health")
identity = importlib.import_module("custom_components.tapo_local.lock_identity")
polling = importlib.import_module("custom_components.tapo_local.polling")
access = importlib.import_module("custom_components.tapo_local.lock_access")


class NativeModuleTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_root_module_call(self):
        action = AsyncMock(return_value={"ok": True})
        parent = backend.KasaLocalDevice("192.0.2.1")
        parent._device = types.SimpleNamespace(modules={Module.Alarm: types.SimpleNamespace(play=action)})
        self.assertEqual(await parent.call_module(Module.Alarm, "play", duration=30, volume=2), {"ok": True})
        action.assert_awaited_once_with(duration=30, volume=2)

    async def test_child_call_shares_parent_lock(self):
        action = AsyncMock()
        child = types.SimpleNamespace(modules={Module.Thermostat: types.SimpleNamespace(set_state=action)})
        parent = backend.KasaLocalDevice("192.0.2.1")
        parent._device = types.SimpleNamespace(children=[child])
        wrapped = parent.children[0]
        async with parent._operation_lock:
            task = asyncio.create_task(wrapped.call_module(Module.Thermostat, "set_state", True))
            await asyncio.sleep(0)
            action.assert_not_awaited()
        await task
        action.assert_awaited_once_with(True)

    async def test_missing_capability_and_failure_no_replay(self):
        parent = backend.KasaLocalDevice("192.0.2.1")
        action = AsyncMock(side_effect=ValueError("private remote error"))
        parent._device = types.SimpleNamespace(modules={Module.Alarm: types.SimpleNamespace(play=action)})
        with self.assertRaises(backend.TPLinkLocalBackendError):
            await parent.call_module(Module.Thermostat, "set_state", False)
        with self.assertRaises(backend.TPLinkLocalBackendError) as ctx:
            await parent.call_module(Module.Alarm, "play")
        self.assertNotIn("private remote error", str(ctx.exception))
        action.assert_awaited_once()


class HealthAndHistoryTests(unittest.TestCase):
    def test_health_counts_stale_and_success(self):
        tracker = health.ConnectionHealth()
        tracker.record(monotonic(), "stale")
        self.assertEqual(tracker.consecutive_failures, 1)
        self.assertIsNone(tracker.last_success)
        tracker.record(monotonic(), "authentication")
        tracker.record(monotonic(), "cancelled")
        self.assertEqual(tracker.consecutive_failures, 2)
        tracker.record(monotonic(), "success")
        self.assertEqual(tracker.consecutive_failures, 0)
        self.assertEqual(tracker.snapshot()["attempts"], 4)
        self.assertEqual(tracker.snapshot()["successes"], 1)
        self.assertIsNotNone(tracker.snapshot()["last_success"])

    def test_lock_history_interval_bounds_and_backoff(self):
        self.assertEqual(polling.normalize_history_interval(1), 10)
        self.assertEqual(polling.normalize_history_interval(5000), 3600)
        self.assertEqual(polling.normalize_history_interval("bad"), 120)
        reader = access.LockAccessReader(30)
        reader._finish({"supported": True}, {})
        self.assertGreater(reader.next_poll - monotonic(), 29)
        reader._finish(None, {})
        self.assertGreater(reader.next_poll - monotonic(), 599)
        reader = access.LockAccessReader(3600)
        reader._finish(None, {})
        self.assertGreater(reader.next_poll - monotonic(), 3599)

    def test_verified_mac_requires_signed_exact_identity(self):
        record = {"model": "DL100", "device_id": "known-lock", "mac": "A0:B1:C2:D3:E4:F5"}
        args = {"expected_id": "known-lock", "expected_model": "DL100", "signatures_verified": True}
        self.assertEqual(identity.signed_state_mac(record, **args), "A0B1C2D3E4F5")
        self.assertIsNone(identity.signed_state_mac(record, **{**args, "signatures_verified":False}))
        self.assertIsNone(identity.signed_state_mac(record, **{**args, "expected_id":"different"}))
        self.assertIsNone(identity.signed_state_mac({**record, "deviceId":"different"}, **args))
        self.assertIsNone(identity.signed_state_mac({**record, "deviceMac":"AB:CD:EF:01:02:03"}, **args))
