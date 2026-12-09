"""Offline qualification for experimental read-only lock calibration."""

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

subpackage = types.ModuleType("custom_components.tapo_local")
subpackage.__path__ = [
    str(ROOT / "custom_components" / "tapo_local")
]
sys.modules.setdefault("custom_components.tapo_local", subpackage)

calibration = importlib.import_module(
    "custom_components.tapo_local.lock_calibration"
)


def fixture_entry():
    device = types.SimpleNamespace(
        host="192.0.2.110",
        model="DL110(US)",
        read_only=True,
        expected_device_id="test-device",
        expected_mac=None,
        get_state=AsyncMock(
            return_value={
                "sysinfo": {
                    "model": "DL110(US)",
                    "lock_status": 0,
                }
            }
        ),
    )

    return types.SimpleNamespace(
        entry_id="test-entry",
        unique_id="test-device",
        data={
            "transport": "dlklap",
            "model": "DL110(US)",
            "host": "192.0.2.110",
            "dl100_device_id": "test-device",
        },
        options={},
        runtime_data=types.SimpleNamespace(device=device),
    )


class CalibrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = fixture_entry()
        self.binding = calibration.identity_binding(self.entry)
        self.assertIsNotNone(self.binding)

    def save(self, samples):
        self.entry.options[
            calibration.CONF_LOCK_CALIBRATION
        ] = calibration.build_calibration(
            self.binding, samples
        )

    def test_confirmed_normal_mapping(self):
        self.save([0, 1, 0])
        self.assertEqual(
            calibration.calibrated_label(self.entry, 0),
            "Locked",
        )
        self.assertEqual(
            calibration.calibrated_label(self.entry, 1),
            "Unlocked",
        )

    def test_confirmed_reversed_mapping(self):
        self.save([1, 0, 1])
        self.assertEqual(
            calibration.calibrated_label(self.entry, 1),
            "Locked",
        )

    def test_reject_invalid_sequences(self):
        for values in (
            [],
            [0, 1],
            [0, 0, 0],
            [0, 1, 1],
            [3, 4, 3],
            [False, True, False],
            [0.0, 1.0, 0.0],
        ):
            with self.subTest(values=values):
                with self.assertRaises(calibration.CalibrationError):
                    calibration.build_calibration(
                        self.binding, values
                    )

    def test_unknown_state_without_calibration(self):
        self.assertIsNone(
            calibration.calibrated_label(self.entry, 0)
        )

    def test_unknown_and_transitional_values(self):
        self.save([0, 1, 0])

        for value in (
            None, True, False, 0.0, 1.0,
            2, 3, 4, 255, -1, "unknown",
        ):
            with self.subTest(value=value):
                self.assertIsNone(
                    calibration.calibrated_label(
                        self.entry, value
                    )
                )

    def test_address_change_preserves_identity_bound_mapping(self):
        self.save([0, 1, 0])
        self.entry.data["host"] = "192.0.2.111"
        self.assertEqual(calibration.calibrated_label(self.entry, 0), "Locked")
        self.assertTrue(calibration.experimental_control_allowed(self.entry, "test-device", "192.0.2.111", "DL110"))
        self.assertFalse(calibration.experimental_control_allowed(self.entry, "test-device", "192.0.2.110", "DL110"))

    def test_identity_change_invalidates_mapping(self):
        self.save([0, 1, 0])
        self.entry.unique_id = "other-device"

        self.assertIsNone(
            calibration.calibrated_label(self.entry, 0)
        )

    def test_verified_model_not_calibrated(self):
        for model in ("DL100", "DL130"):
            self.entry.data["model"] = model
            self.assertIsNone(
                calibration.identity_binding(self.entry)
            )

    def test_dl105_eligible(self):
        self.entry.data["model"] = "DL105(US)"
        self.assertIsNotNone(
            calibration.identity_binding(self.entry)
        )

    async def test_capture_requires_two_consistent_reads(self):
        with patch.object(
            calibration.asyncio, "sleep", new=AsyncMock()
        ):
            result = await calibration.async_capture_status(
                self.entry, self.binding
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            self.entry.runtime_data.device.get_state.await_count,
            2,
        )

    async def test_capture_rejects_changing_state(self):
        self.entry.runtime_data.device.get_state.side_effect = [
            {"sysinfo": {"model": "DL110", "lock_status": 0}},
            {"sysinfo": {"model": "DL110", "lock_status": 1}},
        ]

        with patch.object(
            calibration.asyncio, "sleep", new=AsyncMock()
        ):
            with self.assertRaises(calibration.CalibrationError):
                await calibration.async_capture_status(
                    self.entry, self.binding
                )

    async def test_capture_rejects_wrong_runtime_host(self):
        self.entry.runtime_data.device.host = "192.0.2.112"

        with self.assertRaises(calibration.CalibrationError):
            await calibration.async_capture_status(
                self.entry, self.binding
            )

        self.entry.runtime_data.device.get_state.assert_not_awaited()

    async def test_capture_rejects_writable_runtime(self):
        self.entry.runtime_data.device.read_only = False

        with self.assertRaises(calibration.CalibrationError):
            await calibration.async_capture_status(
                self.entry, self.binding
            )

        self.entry.runtime_data.device.get_state.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
