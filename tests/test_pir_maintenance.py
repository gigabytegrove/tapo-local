"""Exercise PIR maintenance with real python-kasa protocol types and simulated I/O."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from kasa import DeviceConfig, Module
from kasa.exceptions import KasaException
from kasa.protocols.iotprotocol import IotProtocol
from kasa.transports.xortransport import XorTransport

ROOT = Path(__file__).resolve().parents[1]
for name, folder in (
    ("custom_components", ROOT / "custom_components"),
    ("custom_components.tapo_local", ROOT / "custom_components/tapo_local"),
):
    package = ModuleType(name)
    package.__path__ = [str(folder)]
    sys.modules.setdefault(name, package)
backend = importlib.import_module("custom_components.tapo_local.kasa_backend")

MAC = "B0:A7:B9:1B:78:D0"


class PirMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = backend.KasaLocalDevice("192.0.2.10")
        self.motion = SimpleNamespace(
            inactivity_timeout=60000, set_inactivity_timeout=AsyncMock(),
            set_enabled=AsyncMock(),
        )
        self.protocol = IotProtocol(transport=XorTransport(
            config=DeviceConfig(host="192.0.2.10")
        ))
        self.protocol.close = AsyncMock()
        self.feature = SimpleNamespace(value=True)
        self.device = SimpleNamespace(
            protocol=self.protocol, mac=MAC, modules={Module.IotMotion: self.motion},
            features={"pir_enabled": self.feature}, sys_info={"model": "KS200M"},
            update=AsyncMock(), reboot=AsyncMock(),
        )
        self.backend._device = self.device

    async def test_timeout_and_validation(self):
        self.assertTrue(self.backend.supports_pir_maintenance)
        self.assertEqual(self.backend.pir_inactivity_timeout, 60000)
        await self.backend.set_pir_inactivity_timeout(30000, MAC)
        self.motion.set_inactivity_timeout.assert_awaited_once_with(30000)
        for bad in (True, 4999, 1800001, 60000.5):
            with self.assertRaises(backend.TPLinkLocalBackendError):
                await self.backend.set_pir_inactivity_timeout(bad, MAC)
        self.assertEqual(self.motion.set_inactivity_timeout.await_count, 1)

    async def test_enabled_restart_rearms_once(self):
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await self.backend.safe_pir_restart(MAC)
        self.device.reboot.assert_awaited_once_with(delay=1)
        self.assertEqual(
            [call.args for call in self.motion.set_enabled.await_args_list],
            [(False,), (True,)],
        )
        self.assertEqual(self.device.update.await_count, 3)

    async def test_disabled_restart_preserves_disabled(self):
        self.feature.value = False
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await self.backend.safe_pir_restart(MAC)
        self.device.reboot.assert_awaited_once()
        self.motion.set_enabled.assert_not_awaited()

    async def test_unknown_pir_state_refuses_restart(self):
        self.feature.value = None
        with self.assertRaises(backend.TPLinkLocalBackendError):
            await self.backend.safe_pir_restart(MAC)
        self.device.reboot.assert_not_awaited()

    async def test_wrong_device_before_restart_never_writes(self):
        with self.assertRaises(backend.TPLinkLocalBackendError):
            await self.backend.safe_pir_restart("AA:BB:CC:DD:EE:FF")
        self.device.reboot.assert_not_awaited()

    async def test_wrong_device_after_restart_never_rearms(self):
        async def update():
            if self.device.update.await_count > 1:
                self.device.mac = "AA:BB:CC:DD:EE:FF"
        self.device.update.side_effect = update
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaises(backend.TPLinkLocalBackendError):
                await self.backend.safe_pir_restart(MAC)
        self.device.reboot.assert_awaited_once()
        self.motion.set_enabled.assert_not_awaited()

    async def test_restart_failure_never_replays(self):
        self.device.reboot.side_effect = KasaException("offline")
        with self.assertRaises(backend.TPLinkLocalBackendError):
            await self.backend.safe_pir_restart(MAC)
        self.device.reboot.assert_awaited_once()
        self.motion.set_enabled.assert_not_awaited()

    async def test_restart_waits_through_transient_failure(self):
        self.device.update.side_effect = [None, KasaException("booting"), None, None]
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await self.backend.safe_pir_restart(MAC)
        self.assertEqual(self.device.update.await_count, 4)

    async def test_rearm_failure_reports_error(self):
        self.motion.set_enabled.side_effect = [None, KasaException("offline")]
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(backend.TPLinkLocalBackendError, "restore PIR manually"):
                await self.backend.safe_pir_restart(MAC)

    async def test_recycling_is_opt_in_preserves_cached_device(self):
        await self.backend.get_state()
        self.protocol.close.assert_not_awaited()
        self.backend.close_connection_after_poll = True
        async def close():
            self.assertTrue(self.protocol._query_lock.locked())
        self.protocol.close.side_effect = close
        result = await self.backend.get_state()
        self.protocol.close.assert_awaited_once()
        self.assertIs(self.backend._device, self.device)
        self.assertTrue(result["features"]["pir_enabled"])

    async def test_recycling_ignores_non_pir_and_non_xor(self):
        self.backend.close_connection_after_poll = True
        self.device.modules = {}
        await self.backend.get_state()
        self.protocol.close.assert_not_awaited()
        self.device.modules = {Module.IotMotion: self.motion}
        self.device.protocol = SimpleNamespace(close=AsyncMock())
        await self.backend.get_state()
        self.device.protocol.close.assert_not_awaited()

    async def test_failed_close_preserves_successful_poll(self):
        self.backend.close_connection_after_poll = True
        self.protocol.close.side_effect = OSError("closed")
        self.assertTrue((await self.backend.get_state())["features"]["pir_enabled"])

    async def test_poll_does_not_interleave_with_restart(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def reboot(**kwargs):
            entered.set()
            await release.wait()
        self.device.reboot.side_effect = reboot
        original_sleep = asyncio.sleep
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            restart = asyncio.create_task(self.backend.safe_pir_restart(MAC))
            await entered.wait()
            poll = asyncio.create_task(self.backend.get_state())
            await original_sleep(0)
            self.assertFalse(poll.done())
            self.assertEqual(self.device.update.await_count, 1)
            release.set()
            await asyncio.gather(restart, poll)
        self.assertEqual(self.device.update.await_count, 4)
