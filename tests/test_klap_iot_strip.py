"""An HS300 that offers only KLAP must keep its outlets and identity (#24)."""

from __future__ import annotations

import base64
import importlib
import unittest

import test_kasa_backend  # noqa: F401 - registers the package without Home Assistant
from hs300_simulator import (
    HOST, MAC, PASSWORD, USERNAME, SimulatedHS300, auth_hash,
)

backend = importlib.import_module("custom_components.tapo_local.kasa_backend")
discovery = importlib.import_module("custom_components.tapo_local.discovery")


class KlapStripTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.strip = SimulatedHS300()
        await self.strip.start_klap()
        self.addAsyncCleanup(self.strip.close)

    def device(self, **credentials):
        connection = discovery.smart_connection_from_discovery(self.strip.discovery())
        return backend.KasaLocalDevice(HOST, **connection, **credentials)

    async def test_same_identity_and_outlets_as_legacy_xor(self):
        await self.strip.start_xor()
        legacy = await backend.KasaLocalDevice(HOST).async_probe()
        klap = await self.device(username=USERNAME, password=PASSWORD).async_probe()
        for key in ("model", "device_id", "mac", "device_type"):
            self.assertEqual(klap[key], legacy[key])
        self.assertEqual(klap["mac"], MAC)
        self.assertEqual(klap["device_type"], "Strip")
        self.assertEqual(len(klap["children"]), 6)
        self.assertEqual(klap["children"], legacy["children"])
        self.assertIn("current_consumption", klap["children"][0]["features"])

    async def test_individual_outlet_control_with_stored_hash(self):
        device = self.device(credentials_hash=base64.b64encode(auth_hash()).decode())
        await device.async_connect()
        self.addAsyncCleanup(device.async_disconnect)
        await device.children[2].set_feature("state", True)
        self.assertEqual(self.strip.relays, [0, 0, 1, 0, 0, 0])
        await device.get_state()
        self.assertEqual(
            [child.feature_value("state") for child in device.children],
            [False, False, True, False, False, False],
        )

    async def test_wrong_password_is_an_authentication_error(self):
        with self.assertRaises(backend.TPLinkLocalAuthenticationError):
            await self.device(username=USERNAME, password="wrong").async_probe()


class DiscoveryClassificationTests(unittest.TestCase):
    def result(self, family="IOT.SMARTPLUGSWITCH", encryption="KLAP"):
        strip = SimulatedHS300()
        strip.family, strip.encryption = family, encryption
        return discovery.classify_discovery(strip.discovery())

    def test_family_and_transport_errors_are_distinct(self):
        self.assertEqual(self.result(), "supported")
        self.assertEqual(self.result(family="SMART.UNKNOWN"), "unsupported_device")
        self.assertEqual(self.result(encryption="XOR"), "unsupported_transport")

    def test_klap_supported_device_families(self):
        for family in (
            "IOT.SMARTPLUGSWITCH",
            "SMART.KASAPLUG",
            "SMART.KASASWITCH",
            "SMART.TAPOPLUG",
            "SMART.TAPOBULB",
            "SMART.TAPOSWITCH",
            "SMART.KASAHUB",
            "SMART.TAPOHUB",
            "SMART.TAPOCHIME",
        ):
            with self.subTest(family=family):
                self.assertEqual(
                    self.result(family=family, encryption="KLAP"),
                    "supported",
                )

    def test_tpap_is_selected_only_for_supported_mode(self):
        self.assertEqual(self.result(family="SMART.TAPOPLUG", encryption="TPAP"), "supported")
        self.assertEqual(self.result(family="IOT.SMARTPLUGSWITCH", encryption="TPAP"), "unsupported_tpap")
        packet = {"device_type": "SMART.TAPOPLUG", "tpap": {"tls": 0, "port": 80, "pake": [2], "dac": 0}}
        self.assertEqual(discovery.classify_discovery(packet), "supported")
        for modes in ([0], [3], [0, 2], [0, 2, 3]):
            packet["tpap"]["pake"] = modes
            self.assertEqual(discovery.classify_discovery(packet), "supported")
        packet["tpap"]["pake"] = [True, 2]
        self.assertEqual(discovery.classify_discovery(packet), "unsupported_tpap")
        packet["tpap"]["pake"] = [2]
        packet["tpap"]["dac"] = 1
        self.assertEqual(discovery.classify_discovery(packet), "unsupported_tpap")

    def test_iot_family_never_uses_smart_aes(self):
        self.assertEqual(self.result(encryption="AES"), "unsupported_transport")
        self.assertEqual(
            self.result(family="SMART.KASAPLUG", encryption="AES"), "supported"
        )


if __name__ == "__main__":
    unittest.main()
