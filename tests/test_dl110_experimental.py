"""Offline qualification of experimental DL110 discovery and write blocking."""
from __future__ import annotations

import base64
import importlib
import json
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
const = importlib.import_module("custom_components.tapo_local.const")
backend = importlib.import_module("custom_components.tapo_local.dlklap_backend")
scan = importlib.import_module("custom_components.tapo_local.network_scan")
auth = importlib.import_module("custom_components.tapo_local.dlklap_auth")


def session():
    return {
        "local_seed": base64.b64encode(b"L" * 16).decode(),
        "remote_seed": base64.b64encode(b"R" * 16).decode(),
        "lmk": base64.b64encode(b"M" * 32).decode(),
        "seq": 1234,
        "cookie": "TP_SESSIONID=test-session",
    }


def identity(scheme):
    return {
        "device_type": "SMART.TAPOLOCK",
        "device_model": "DL110(US)",
        "device_id": "test-lock",
        "mgt_encrypt_schm": scheme,
    }


def packet(value):
    return bytes([2]) + bytes(15) + json.dumps({"result": value}).encode()


class DiscoveryTests(unittest.TestCase):
    def test_explicit_dlklap_is_accepted(self):
        advertised = identity({"encrypt_type": "DLKLAP", "http_port": 80})
        self.assertTrue(const.is_experimental_dlklap_discovery(advertised))
        self.assertEqual(
            scan._candidate_from_packet(packet(advertised), 20002, "172.20.0.110")["model"],
            "DL110",
        )

    def test_unknown_or_https_transport_is_rejected(self):
        for scheme in (
            None, {}, {"encrypt_type": "AES", "http_port": 443},
            {"encrypt_type": "DLKLAP", "http_port": 443},
            {"encrypt_type": "DLKLAP", "http_port": 80, "is_support_https": True},
        ):
            with self.subTest(scheme=scheme):
                advertised = identity(scheme)
                self.assertFalse(const.is_experimental_dlklap_discovery(advertised))
                self.assertIsNone(scan._candidate_from_packet(packet(advertised), 20002, "172.20.0.110"))

    def test_cloud_owner_list_recognizes_dl110(self):
        payload = json.dumps({"error_code": 0, "result": {"deviceList": [
            {"deviceModel": "DL110(US)", "deviceId": "test-lock", "alias": "Entry"},
        ]}}).encode()
        with patch.object(auth, "_request", return_value=(200, {}, payload)):
            self.assertEqual(auth._owned_dlklap_list("test-token")[0]["model"], "DL110(US)")

    def test_only_bounded_status_values_are_exposed(self):
        for raw, expected in [(0, 0), (4, 4), ("12", 12), ("Locked", "locked"),
                              (None, None), (True, None), (256, None),
                              ("arbitrary device data", None), ({"token": "test"}, None)]:
            with self.subTest(raw=raw):
                self.assertEqual(const.safe_raw_lock_status(raw), expected)


class BackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_physical_commands_rejected_before_transport(self):
        device = backend.DLKLAPLocalDevice("192.0.2.110", session_state=session(), model="DL110(US)")
        with patch.object(device, "_post_sync") as post:
            for state in (True, False):
                with self.assertRaises(backend.DLKLAPLocalError):
                    await device.set_lock(state)
            for method in ("setLockStatus", "multipleRequest", "setLockConfig"):
                with self.assertRaises(backend.DLKLAPLocalError):
                    await device.request(method, {})
            post.assert_not_called()
        self.assertEqual(device.export_session(), session())

    async def test_read_only_status_is_not_reinterpreted(self):
        device = backend.DLKLAPLocalDevice("192.0.2.110", session_state=session(), model="DL110")
        device.request = AsyncMock(side_effect=[{"lock_status": 7}, {"battery": 80, "model": "DL100"}])
        state = await device.get_state()
        self.assertEqual(state["sysinfo"]["lock_status"], 7)
        self.assertTrue(device.read_only)
        with self.assertRaises(backend.DLKLAPLocalError):
            await device.set_lock(True)

    async def test_discovered_unverified_model_latches_guard(self):
        device = backend.DLKLAPLocalDevice("192.0.2.110", session_state=session(), model="DL100")
        device.request = AsyncMock(side_effect=[{"lock_status": 7}, {"model": "DL110(US)"}])
        await device.get_state()
        self.assertTrue(device.read_only)
        with self.assertRaises(backend.DLKLAPLocalError):
            await device.set_lock(False)

    def test_verified_models_keep_control(self):
        for model in ("DL100", "DL130(US)"):
            device = backend.DLKLAPLocalDevice("192.0.2.100", session_state=session(), model=model)
            self.assertFalse(device.read_only)


class CommunityPortTests(unittest.IsolatedAsyncioTestCase):
    def test_dl105_requires_explicit_dlklap(self):
        advertised = identity({
            "encrypt_type": "DLKLAP",
            "http_port": 80,
        })
        advertised["device_model"] = "DL105(US)"

        self.assertTrue(
            const.is_experimental_dlklap_discovery(advertised)
        )

        candidate = scan._candidate_from_packet(
            packet(advertised),
            20002,
            "192.0.2.105",
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["model"], "DL105")

        advertised["mgt_encrypt_schm"] = {
            "encrypt_type": "AES",
            "http_port": 443,
        }

        self.assertFalse(
            const.is_experimental_dlklap_discovery(advertised)
        )

    async def test_dl105_remains_read_only(self):
        device = backend.DLKLAPLocalDevice(
            "192.0.2.105",
            session_state=session(),
            model="DL105(US)",
        )

        self.assertTrue(device.read_only)

        with patch.object(device, "_post_sync") as post:
            for locked in (True, False):
                with self.assertRaises(backend.DLKLAPLocalError):
                    await device.set_lock(locked)

            with self.assertRaises(backend.DLKLAPLocalError):
                await device.request(
                    "setLockStatus",
                    {"lock_status": 0, "sa_user_id": "local_1"},
                )

            post.assert_not_called()

    async def test_running_info_cannot_override_bolt_status(self):
        for model in ("DL105", "DL110"):
            with self.subTest(model=model):
                device = backend.DLKLAPLocalDevice(
                    "192.0.2.110",
                    session_state=session(),
                    model=model,
                )

                device.request = AsyncMock(side_effect=[
                    {"lock_status": 0},
                    {"lock_status": 1, "battery": 85},
                ])

                state = await device.get_state()
                self.assertEqual(state["sysinfo"]["lock_status"], 0)
                self.assertEqual(state["sysinfo"]["battery"], 85)
                self.assertTrue(device.read_only)

    async def test_missing_status_is_not_filled_from_metadata(self):
        device = backend.DLKLAPLocalDevice(
            "192.0.2.110",
            session_state=session(),
            model="DL110",
        )

        device.request = AsyncMock(side_effect=[
            {},
            {"lock_status": 0, "battery": 85},
        ])

        state = await device.get_state()
        self.assertNotIn("lock_status", state["sysinfo"])
        self.assertEqual(state["sysinfo"]["battery"], 85)


if __name__ == "__main__":
    unittest.main()
