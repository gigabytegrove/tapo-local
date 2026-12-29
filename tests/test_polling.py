"""Test the hard minimum and per-device state-poll scheduling."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
for name, directory in (
    ("custom_components", ROOT / "custom_components"),
    ("custom_components.tapo_local", ROOT / "custom_components/tapo_local"),
):
    package = types.ModuleType(name)
    package.__path__ = [str(directory)]
    sys.modules.setdefault(name, package)

polling = importlib.import_module("custom_components.tapo_local.polling")
const = importlib.import_module("custom_components.tapo_local.const")


class VirtualClock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def time(self):
        return self.now

    async def sleep(self, delay):
        self.waits.append(delay)
        self.now += delay
        await asyncio.sleep(0)


class PollIntervalTests(unittest.TestCase):
    def test_defaults_and_minimum(self):
        self.assertEqual(const.MIN_POLL_INTERVAL, 10)
        self.assertEqual(const.DEFAULT_POLL_INTERVAL, 10)
        self.assertEqual(const.DEFAULT_LOCK_POLL_INTERVAL, 30)

    def test_existing_short_intervals_are_clamped(self):
        for value in (0, 2, 5, 9, -5, "5"):
            self.assertEqual(polling.normalize_poll_interval(value, 30), 10)

    def test_valid_configured_values_are_preserved(self):
        for value in (10, 11, 30, 60, 300):
            self.assertEqual(polling.normalize_poll_interval(value, 10), value)
            self.assertEqual(polling.validate_poll_interval(value), value)

    def test_invalid_values_cannot_be_saved(self):
        for value in (None, True, 0, 2, 9, 9.99, 10.2, 301, "bad", float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                polling.validate_poll_interval(value)

    def test_invalid_historical_values_get_safe_defaults(self):
        for value in (None, True, "bad", float("inf")):
            self.assertEqual(polling.normalize_poll_interval(value, 30), 30)
        self.assertEqual(polling.normalize_poll_interval(400, 10), 300)


class PollGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = VirtualClock()
        self.gate = polling.PollGate(clock=self.clock.time, sleep=self.clock.sleep)

    async def test_first_poll_immediate_then_at_least_ten_seconds(self):
        async with self.gate.slot():
            self.assertEqual(self.clock.now, 0)
        async with self.gate.slot():
            self.assertEqual(self.clock.now, 10)
        self.assertEqual(self.clock.waits, [10])

    async def test_concurrent_refreshes_are_serialized(self):
        starts = []
        async def poll():
            async with self.gate.slot():
                starts.append(self.clock.now)
                await asyncio.sleep(0)
        await asyncio.gather(*(poll() for _ in range(4)))
        self.assertEqual(starts, [0, 10, 20, 30])

    async def test_slow_poll_still_has_full_quiet_period(self):
        async with self.gate.slot():
            self.clock.now += 4
        async with self.gate.slot():
            self.assertEqual(self.clock.now, 14)

    async def test_failure_does_not_bypass_limit(self):
        with self.assertRaises(OSError):
            async with self.gate.slot():
                raise OSError("device offline")
        async with self.gate.slot():
            self.assertEqual(self.clock.now, 10)

    async def test_cancelled_poll_does_not_bypass_limit(self):
        with self.assertRaises(asyncio.CancelledError):
            async with self.gate.slot():
                raise asyncio.CancelledError()
        async with self.gate.slot():
            self.assertEqual(self.clock.now, 10)

    async def test_longer_elapsed_interval_does_not_add_unnecessary_delay(self):
        async with self.gate.slot():
            pass
        self.clock.now = 30
        async with self.gate.slot():
            self.assertEqual(self.clock.now, 30)
        self.assertEqual(self.clock.waits, [])

    async def test_different_devices_do_not_block_each_other(self):
        other = polling.PollGate(clock=self.clock.time, sleep=self.clock.sleep)
        async with self.gate.slot():
            async with other.slot():
                self.assertEqual(self.clock.now, 0)
        self.assertEqual(self.clock.waits, [])
