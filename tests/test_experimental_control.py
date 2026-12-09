"""Offline experimental DL105/DL110 identity and control tests."""

from __future__ import annotations

import importlib
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_dlklap_backend import backend, _state
from test_lock_calibration import fixture_entry

identity = importlib.import_module(
    "custom_components.tapo_local.lock_identity"
)

calibration = importlib.import_module(
    "custom_components.tapo_local.lock_calibration"
)


class IdentityTests(unittest.TestCase):
    def test_strict_mac_parser(self):
        self.assertEqual(
            identity.normalize_mac("02:11:22:33:44:55"),
            "021122334455",
        )

        for value in (
            None,
            "",
            "00:00:00:00:00:00",
            "FF:FF:FF:FF:FF:FF",
            "01:11:22:33:44:55",
            "invalid",
        ):
            self.assertIsNone(identity.normalize_mac(value))

    def test_exact_id_and_mac(self):
        record = {
            "device_id": "lock-110",
            "model": "DL110",
            "mac": "02:11:22:33:44:55",
        }

        self.assertEqual(
            identity.match_owner_lock(
                [record],
                model="DL110",
                local_id="lock-110",
                local_mac="02:11:22:33:44:55",
            ),
            record,
        )

    def test_unique_mac_fallback(self):
        record = {
            "device_id": "cloud-lock",
            "model": "DL105",
            "mac": "02:11:22:33:44:55",
        }

        self.assertEqual(
            identity.match_owner_lock(
                [record],
                model="DL105",
                local_id="local-discovery-hash",
                local_mac="021122334455",
            ),
            record,
        )

    def test_conflicting_mac_rejected(self):
        record = {
            "device_id": "lock-110",
            "model": "DL110",
            "mac": "02:11:22:33:44:55",
        }

        self.assertIsNone(
            identity.match_owner_lock(
                [record],
                model="DL110",
                local_id="lock-110",
                local_mac="02:11:22:33:44:66",
            )
        )

    def test_ambiguous_match_rejected(self):
        records = [
            {
                "device_id": value,
                "model": "DL110",
                "mac": "02:11:22:33:44:55",
            }
            for value in ("first", "second")
        ]

        self.assertIsNone(
            identity.match_owner_lock(
                records,
                model="DL110",
                local_id=None,
                local_mac="021122334455",
            )
        )

    def test_missing_identity_rejected(self):
        self.assertFalse(
            identity.runtime_identity_matches(
                [{"model": "DL110"}],
                "test-device",
                None,
                require_evidence=True,
            )
        )

    def test_private_storage_migration_preserves_calibration(self):
        entry = fixture_entry()
        entry.data.pop("dl100_device_id")

        binding = calibration.identity_binding(entry)

        self.assertIsNotNone(binding)
        self.assertEqual(binding["device_id"], "test-device")

    def test_calibration_enables_control_without_opt_in(self):
        entry = fixture_entry()
        binding = calibration.identity_binding(entry)

        entry.options[
            calibration.CONF_LOCK_CALIBRATION
        ] = calibration.build_calibration(
            binding,
            [0, 1, 0],
        )

        def allowed():
            return calibration.experimental_control_allowed(
                entry,
                "test-device",
                "192.0.2.110",
                "DL110",
            )

        self.assertTrue(allowed())

        for old_value in (False, True):
            entry.options[calibration.CONF_EXPERIMENTAL_CONTROL] = old_value
            self.assertTrue(allowed())

        entry.options[
            calibration.CONF_LOCK_CALIBRATION
        ] = calibration.build_calibration(
            binding,
            [1, 0, 1],
        )

        self.assertFalse(allowed())


class ControlTests(unittest.IsolatedAsyncioTestCase):
    def make_device(self, model="DL110", enabled=True):
        device = backend.DLKLAPLocalDevice(
            "192.0.2.110",
            session_state=_state(),
            model=model,
            session_refresher=AsyncMock(
                return_value=_state(9000)
            ),
        )

        device.configure_experimental_identity(
            expected_id="test-device",
            expected_mac="02:11:22:33:44:55",
            control_gate=lambda: enabled,
        )

        return device

    def transport(
        self,
        device,
        *,
        starting=1,
        fail_write=False,
        change=True,
        wrong_id=False,
        bad_signature=False,
        wrong_mac=False,
        missing_identity=False,
        bad_identity_signature=False,
        expire_first_read=False,
        omit_dl105_identity=False,
    ):
        calls = []
        current = starting

        def post(body, seq):
            nonlocal current

            decoded = device._session.decrypt(body)
            request = decoded["params"]["requests"][0]
            method = request["method"]

            calls.append(method)
            if expire_first_read and len(calls) == 1:
                return 403, b""

            if method == "setLockStatus":
                if fail_write:
                    return 403, b""

                if change:
                    current = request["params"]["lock_status"]

                result = {}

            elif method == "getLockStatus":
                result = {
                    "lock_status": current,
                }

            elif method == "getDeviceRunningInfo":
                if device.model == "DL110" or omit_dl105_identity:
                    result = {
                        "lock_status": current,
                        "battery_percentage": 85,
                        "at_low_battery": False,
                        "door_status": 0,
                    }
                else:
                    result = {
                        "model": device.model,
                        "device_id": (
                            "wrong-device" if wrong_id
                            else "test-device"
                        ),
                    }

            elif method == "get_device_info":
                result = {"model": device.model}
                if not missing_identity:
                    result.update({
                        "device_id": "wrong-device" if wrong_id else "test-device",
                        "mac": "02-11-22-33-44-66" if wrong_mac else "02-11-22-33-44-55",
                    })

            else:
                raise AssertionError(method)

            response = json.dumps({
                "result": {
                    "responses": [{
                        "error_code": 0,
                        "result": result,
                    }],
                },
            }).encode()

            seq_bytes = seq.to_bytes(4, "big")
            iv = device._session.ivb + seq_bytes

            encryptor = backend.Cipher(
                backend.algorithms.AES(device._session.lsk),
                backend.modes.CBC(iv),
            ).encryptor()

            ciphertext = (
                encryptor.update(backend._pad(response))
                + encryptor.finalize()
            )

            signature = backend._sha256(
                device._session.ldk,
                seq_bytes,
                ciphertext,
            )

            if bad_signature or (bad_identity_signature and method == "get_device_info"):
                signature = b"X" * 32

            return 200, signature + ciphertext

        device._post_sync = post
        return calls

    async def test_both_models_can_test_lock_and_unlock(self):
        for model in ("DL105", "DL110"):
            for locked in (True, False):
                with self.subTest(model=model, locked=locked):
                    device = self.make_device(model)
                    calls = self.transport(
                        device,
                        starting=1 if locked else 0,
                    )

                    with patch.object(
                        backend.asyncio,
                        "sleep",
                        new=AsyncMock(),
                    ):
                        await device.set_lock(locked)

                    self.assertEqual(
                        calls.count("setLockStatus"), 1
                    )
                    if model == "DL110":
                        self.assertEqual(calls, [
                            "getLockStatus", "getDeviceRunningInfo", "get_device_info",
                            "setLockStatus",
                            "getLockStatus",
                        ])
                    else:
                        self.assertNotIn("get_device_info", calls)
                    device._session_refresher.assert_not_awaited()
                    self.assertEqual(
                        device.experimental_last_result,
                        "verified",
                    )

    async def test_uncompleted_calibration_disables_control(self):
        device = self.make_device(enabled=False)
        device._post_sync = Mock()

        with self.assertRaises(backend.DLKLAPLocalError):
            await device.set_lock(True)

        device._post_sync.assert_not_called()

    async def test_generic_write_remains_blocked(self):
        device = self.make_device()
        device._post_sync = Mock()

        with self.assertRaises(backend.DLKLAPLocalError):
            await device.request(
                "setLockStatus",
                {
                    "lock_status": 0,
                    "sa_user_id": "local_1",
                },
            )

        device._post_sync.assert_not_called()

    async def test_wrong_identity_blocks_command(self):
        device = self.make_device()
        calls = self.transport(device, wrong_id=True)

        with self.assertRaises(backend.DLKLAPLocalError):
            await device.set_lock(True)

        self.assertNotIn("setLockStatus", calls)

    async def test_dl110_identity_read_failures_block_command(self):
        for failure in ("wrong_mac", "missing_identity", "bad_identity_signature"):
            with self.subTest(failure=failure):
                device = self.make_device()
                calls = self.transport(device, **{failure: True})
                with self.assertRaises(backend.DLKLAPLocalError):
                    await device.set_lock(True)
                self.assertIn("get_device_info", calls)
                self.assertNotIn("setLockStatus", calls)
                self.assertEqual(device.experimental_last_result, "preflight_failed")
                device._session_refresher.assert_not_awaited()

    async def test_invalid_signature_blocks_command(self):
        device = self.make_device()
        calls = self.transport(device, bad_signature=True)

        with self.assertRaises(backend.DLKLAPLocalError):
            await device.set_lock(True)

        self.assertNotIn("setLockStatus", calls)

    async def test_write_403_never_replays_or_renews(self):
        device = self.make_device()
        calls = self.transport(device, fail_write=True)

        with self.assertRaises(backend.DLKLAPLocalError):
            await device.set_lock(True)

        self.assertEqual(calls.count("setLockStatus"), 1)
        device._session_refresher.assert_not_awaited()

        self.assertEqual(
            device.experimental_last_result,
            "outcome_unknown",
        )

    async def test_unchanged_state_is_not_success(self):
        device = self.make_device()
        calls = self.transport(device, change=False)

        with patch.object(
            backend.asyncio,
            "sleep",
            new=AsyncMock(),
        ):
            with self.assertRaises(backend.DLKLAPLocalError):
                await device.set_lock(True)

        self.assertEqual(calls.count("setLockStatus"), 1)

    async def test_unknown_initial_status_does_not_block_calibrated_command(self):
        device = self.make_device()
        calls = self.transport(device, starting=3)
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await device.set_lock(True)
        self.assertEqual(calls.count("setLockStatus"), 1)
        self.assertEqual(device.experimental_last_result, "verified")

    async def test_expired_session_renews_before_single_command(self):
        for model in ("DL105", "DL110"):
            with self.subTest(model=model):
                device = self.make_device(model)
                calls = self.transport(device, expire_first_read=True)
                with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
                    await device.set_lock(True)
                self.assertEqual(calls.count("setLockStatus"), 1)
                device._session_refresher.assert_awaited_once()
                self.assertEqual(device.experimental_last_result, "verified")

    async def test_dl105_falls_back_to_device_info_when_status_lacks_identity(self):
        device = self.make_device("DL105")
        calls = self.transport(device, omit_dl105_identity=True)
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await device.set_lock(True)
        self.assertIn("get_device_info", calls)
        self.assertEqual(calls.count("setLockStatus"), 1)

    async def test_already_in_position_sends_no_command(self):
        device = self.make_device()
        calls = self.transport(device, starting=0)

        await device.set_lock(True)

        self.assertNotIn("setLockStatus", calls)

        self.assertEqual(
            device.experimental_last_result,
            "already_in_position",
        )


if __name__ == "__main__":
    unittest.main()
