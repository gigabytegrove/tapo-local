"""Offline tests for identity-bound automatic lock address recovery."""
from __future__ import annotations

import asyncio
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
recovery = importlib.import_module("custom_components.tapo_local.lock_recovery")
backend = importlib.import_module("custom_components.tapo_local.dlklap_backend")
scan = importlib.import_module("custom_components.tapo_local.network_scan")
access = importlib.import_module("custom_components.tapo_local.lock_access")


def saved_session():
    return {
        "local_seed": base64.b64encode(b"L" * 16).decode(),
        "remote_seed": base64.b64encode(b"R" * 16).decode(),
        "lmk": base64.b64encode(b"M" * 32).decode(),
        "seq": 1234,
        "cookie": "TP_SESSIONID=test-session",
    }


def advertised(host="172.20.0.99", identity="stable-lock-id", model="DL100(US)"):
    return {"host": host, "device_id": identity, "model": model, "device_type": "SMART.TAPOLOCK"}


class CandidateTests(unittest.TestCase):
    def select(self, candidates, occupied=()):
        return recovery.select_candidate(
            candidates, network="172.20.0.0/24", expected_id="stable-lock-id",
            model="DL100", old_host="172.20.0.100", occupied_hosts=set(occupied),
        )

    def test_exact_match_and_duplicate_packet(self):
        self.assertEqual(self.select([advertised(), advertised()]), "172.20.0.99")

    def test_wrong_or_missing_identity_model_or_scope(self):
        for item in (
            advertised(identity=""), advertised(identity="different"),
            advertised(model="DL130"), advertised(host="172.21.0.99"),
            advertised(host="172.20.0.255"), advertised(host="172.20.0.0"),
        ):
            with self.subTest(item=item):
                self.assertIsNone(self.select([item]))

    def test_ambiguous_or_occupied_or_old_address(self):
        self.assertIsNone(self.select([advertised(), advertised(host="172.20.0.98")]))
        self.assertIsNone(self.select([advertised()], ["172.20.0.99"]))
        self.assertIsNone(self.select([advertised(host="172.20.0.100")]))
        self.assertIsNone(self.select([advertised(), advertised(host="172.20.0.100")]))

    def test_ip_fallback_is_not_persistent_identity(self):
        self.assertFalse(recovery.stable_identity("172.20.0.10"))
        self.assertFalse(recovery.stable_identity("2001:db8::1"))
        self.assertFalse(recovery.stable_identity(""))
        self.assertTrue(recovery.stable_identity("stable-lock-id"))

    def test_recovery_network_is_bounded(self):
        self.assertEqual(recovery.validate_recovery_network("172.20.0.99/24"), "172.20.0.0/24")
        self.assertEqual(recovery.validate_recovery_network(""), "")
        for value in ("172.20.0.0/16", "8.8.8.0/24", "255.255.255.255", "172.20.0.99"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                recovery.validate_recovery_network(value)


class BackendTests(unittest.IsolatedAsyncioTestCase):
    def make_device(self, model="DL100"):
        self.saver = AsyncMock()
        self.refresher = AsyncMock()
        return backend.DLKLAPLocalDevice(
            "172.20.0.100", session_state=saved_session(), model=model,
            session_saver=self.saver, session_refresher=self.refresher,
        )

    def post(self, device, body, seq, *, identity="stable-lock-id", signed=True, model_reported=True):
        # Produce an authenticated encrypted fixture with the actual session
        # primitives; no live socket or cloud connection is involved.
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        import json
        self.assertEqual(device.host, "172.20.0.99")
        self.assertIsNone(device._session_refresher)
        self.assertTrue(device.read_only)
        session = device._session
        iv = session.ivb + seq.to_bytes(4, "big")
        dec = Cipher(algorithms.AES(session.lsk), modes.CBC(iv)).decryptor()
        request = json.loads(backend._unpad(dec.update(body[32:]) + dec.finalize()))
        method = request["params"]["requests"][0]["method"]
        self.assertIn(method, {"getLockStatus", "getDeviceRunningInfo", "get_device_info"})
        if method == "getLockStatus":
            result = {"lock_status": 0}
        elif method == "getDeviceRunningInfo" and device.model in ("DL105", "DL110"):
            result = {"battery": 80}
        else:
            result = {"device_id": identity, "model": device.model, "battery": 80}
        if not model_reported:
            result.pop("model", None)
        payload = json.dumps({"result": {"responses": [{"error_code": 0, "result": result}]}}).encode()
        enc = Cipher(algorithms.AES(session.lsk), modes.CBC(iv)).encryptor()
        ciphertext = enc.update(backend._pad(payload)) + enc.finalize()
        signature = backend._sha256(session.ldk, seq.to_bytes(4, "big"), ciphertext)
        return 200, (signature if signed else bytes(32)) + ciphertext

    async def test_verified_move_preserves_session_and_never_renews(self):
        device = self.make_device()
        commits = []
        def commit():
            commits.append(device.host)
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True, side_effect=self.post):
            state = await device.async_relocate(
                "172.20.0.99", expected_id="stable-lock-id",
                can_commit=lambda: True, commit_host=commit,
            )
        self.assertEqual(state["sysinfo"]["battery"], 80)
        self.assertEqual(commits, ["172.20.0.99"])
        self.assertEqual(device.host, "172.20.0.99")
        self.assertEqual(device.export_session()["seq"], 1236)
        self.saver.assert_awaited_once()
        self.refresher.assert_not_awaited()
        self.assertFalse(device.read_only)

    async def test_rejected_signature_and_missing_or_wrong_identity(self):
        for signed, identity in ((False, "stable-lock-id"), (True, ""), (True, "other")):
            with self.subTest(signed=signed, identity=identity):
                device = self.make_device()
                with patch.object(
                    backend.DLKLAPLocalDevice, "_post_sync", autospec=True,
                    side_effect=lambda dev, body, seq: self.post(dev, body, seq, signed=signed, identity=identity),
                ):
                    state = await device.async_relocate(
                        "172.20.0.99", expected_id="stable-lock-id",
                        can_commit=lambda: True, commit_host=lambda: self.fail("unexpected move"),
                    )
                self.assertIsNone(state)
                self.assertEqual(device.host, "172.20.0.100")
                self.assertGreater(device.export_session()["seq"], 1234)
                self.saver.assert_not_awaited()
                self.refresher.assert_not_awaited()

    async def test_relocation_requires_reported_model_not_configured_fallback(self):
        device = self.make_device()
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True,
                          side_effect=lambda dev, body, seq: self.post(dev, body, seq, model_reported=False)):
            self.assertIsNone(await device.async_relocate(
                "172.20.0.99", expected_id="stable-lock-id", can_commit=lambda: True,
                commit_host=lambda: self.fail("must not adopt a model-less candidate"),
            ))
        self.saver.assert_not_awaited()

    async def test_expired_session_and_read_only_model(self):
        device = self.make_device()
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync", return_value=(403, b"")):
            self.assertIsNone(await device.async_relocate(
                "172.20.0.99", expected_id="stable-lock-id", can_commit=lambda: True,
                commit_host=lambda: self.fail("unexpected move"),
            ))
        self.refresher.assert_not_awaited()
        device = self.make_device("DL110")
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync") as post:
            self.assertIsNone(await device.async_relocate(
                "172.20.0.99", expected_id="stable-lock-id", can_commit=lambda: True,
                commit_host=lambda: self.fail("unexpected move"),
            ))
            post.assert_not_called()

    async def test_relocation_renews_only_after_403_and_commits_signed_identity(self):
        from copy import deepcopy
        device = self.make_device()
        new_session = deepcopy(device.export_session())
        new_session["seq"] = 10
        new_session["local_seed"] = base64.b64encode(b"N" * 16).decode()
        device._relocation_refresher = AsyncMock(return_value=new_session)
        commits = []
        def post(dev, body, seq):
            if dev._session.seq > 1000:
                return 403, b""
            return self.post(dev, body, seq)
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True, side_effect=post):
            state = await device.async_relocate(
                "172.20.0.99", expected_id="stable-lock-id", renew=True,
                can_commit=lambda: True, commit_host=lambda: commits.append(device.host),
            )
        self.assertIsNotNone(state)
        self.assertEqual(commits, ["172.20.0.99"])
        self.assertEqual(device.export_session()["seq"], 12)
        device._relocation_refresher.assert_awaited_once_with("172.20.0.99")

    async def test_relocation_never_renews_after_invalid_signature(self):
        device = self.make_device()
        device._relocation_refresher = AsyncMock()
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True,
                          side_effect=lambda dev, body, seq: self.post(dev, body, seq, signed=False)):
            self.assertIsNone(await device.async_relocate(
                "172.20.0.99", expected_id="stable-lock-id", renew=True,
                can_commit=lambda: True, commit_host=lambda: self.fail("unexpected move"),
            ))
        device._relocation_refresher.assert_not_awaited()

    async def test_calibrated_models_can_relocate_using_signed_device_info(self):
        for model in ("DL105", "DL110"):
            for identity in ("stable-lock-id", "wrong-lock"):
                with self.subTest(model=model, identity=identity):
                    device = self.make_device(model)
                    device.configure_experimental_identity(expected_id="stable-lock-id", control_gate=lambda: True)
                    commits = []
                    with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True,
                                      side_effect=lambda dev, body, seq: self.post(dev, body, seq, identity=identity)):
                        state = await device.async_relocate("172.20.0.99", expected_id="stable-lock-id",
                                                          can_commit=lambda: True, commit_host=lambda: commits.append(device.host))
                    if identity == "stable-lock-id":
                        self.assertIsNotNone(state)
                        self.assertEqual(commits, ["172.20.0.99"])
                        self.assertTrue(device.experimental_control_enabled)
                    else:
                        self.assertIsNone(state)
                        self.assertEqual(commits, [])
                    self.refresher.assert_not_awaited()

    async def test_storage_failure_does_not_update_address(self):
        device = self.make_device()
        self.saver.side_effect = OSError("fixture")
        with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True, side_effect=self.post):
            with self.assertRaises(backend.DLKLAPLocalError):
                await device.async_relocate(
                    "172.20.0.99", expected_id="stable-lock-id", can_commit=lambda: True,
                    commit_host=lambda: self.fail("unexpected move"),
                )
        self.assertEqual(device.host, "172.20.0.100")


class RecoveryServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = types.SimpleNamespace(
            entry_id="entry-1", unique_id="stable-lock-id",
            data={"host": "172.20.0.100", "model": "DL100"},
            options={"auto_recovery": True, "recovery_network": "172.20.0.0/24"},
        )
        self.entries = [self.entry]
        self.updates = []
        def update(entry, *, data):
            self.assertIs(entry, self.entry)
            entry.data = data
            self.updates.append(data)
            return True
        self.hass = types.SimpleNamespace(
            data={}, config_entries=types.SimpleNamespace(
                async_entries=lambda domain: self.entries, async_update_entry=update
            ),
        )
        self.device = types.SimpleNamespace(
            host="172.20.0.100", read_only=False, async_relocate=AsyncMock(),
        )
        self.service = recovery.LockAddressRecovery(self.hass, self.entry)

    async def test_opt_in_scan_and_single_update(self):
        async def relocate(host, *, expected_id, can_commit, commit_host):
            self.assertEqual(expected_id, self.entry.unique_id)
            self.assertTrue(can_commit())
            commit_host()
            self.device.host = host
            return {"sysinfo": {"lock_status": 0}}
        self.device.async_relocate.side_effect = relocate
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=[advertised()])) as scanner:
            self.assertIsNotNone(await self.service.try_recover(self.device))
            scanner.assert_awaited_once_with("172.20.0.0/24", lock_only=True)
            self.assertIsNone(await self.service.try_recover(self.device))
        self.assertEqual(len(self.updates), 1)
        self.assertEqual(self.entry.data["host"], "172.20.0.99")
        self.assertEqual(self.entry.unique_id, "stable-lock-id")

    async def test_dhcp_hint_never_probes_until_recovery_and_requires_verification(self):
        self.entry.options["auto_recovery"] = False
        self.assertFalse(self.service.offer_hint("8.8.8.8"))
        self.assertFalse(self.service.offer_hint("172.20.0.100"))
        self.assertTrue(self.service.offer_hint("172.20.0.99"))
        self.device.async_relocate.assert_not_awaited()
        self.device.async_relocate.return_value = None
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock()) as scanner:
            self.assertIsNone(await self.service.try_recover(self.device))
            scanner.assert_not_awaited()
        self.device.async_relocate.assert_awaited_once()
        self.assertEqual(self.updates, [])

    async def test_verified_dhcp_hint_adopts_without_scan(self):
        self.entry.options["auto_recovery"] = False
        async def relocate(host, *, expected_id, can_commit, commit_host):
            self.assertEqual(expected_id, self.entry.unique_id)
            self.assertTrue(can_commit())
            commit_host()
            return {"sysinfo": {"lock_status": 0}}
        self.device.async_relocate.side_effect = relocate
        self.assertTrue(self.service.offer_hint("172.20.0.99"))
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock()) as scanner:
            self.assertIsNotNone(await self.service.try_recover(self.device))
            scanner.assert_not_awaited()
        self.assertEqual(self.entry.data["host"], "172.20.0.99")
        self.assertEqual(len(self.updates), 1)

    async def test_reciprocal_swap_needs_signed_sessions_and_no_renewal(self):
        self.entry.data.update(mac="aa:bb:cc:dd:ee:01", transport="dlklap")
        other = types.SimpleNamespace(entry_id="entry-2", unique_id="other-lock",
            data={"host": "172.20.0.99", "model": "DL100", "mac": "aa:bb:cc:dd:ee:02", "transport": "dlklap"},
            runtime_data=types.SimpleNamespace(device=types.SimpleNamespace(signatures_verified=True)))
        self.entries.append(other)
        self.device.signatures_verified = True
        self.device.supports_relocation_renewal = True
        self.service.offer_hint(other.data["host"])
        self.assertIn(other.data["host"], self.service._occupied_hosts(self.device))
        recovery.note_address_hint(self.hass, other, self.entry.data["host"])
        self.assertNotIn(other.data["host"], self.service._occupied_hosts(self.device))
        self.device.signatures_verified = False
        self.assertIn(other.data["host"], self.service._occupied_hosts(self.device))
        self.device.signatures_verified = True
        async def relocate(host, *, expected_id, can_commit, commit_host):
            self.assertTrue(can_commit())
            commit_host()
            return {"sysinfo": {"lock_status": 0}}
        self.device.async_relocate.side_effect = relocate
        self.assertIsNotNone(await self.service.try_recover(self.device))
        self.assertNotIn("renew", self.device.async_relocate.await_args.kwargs)
        self.assertEqual(self.entry.data["host"], "172.20.0.99")
        self.assertEqual(recovery.recent_address_hint(self.hass, other), "172.20.0.100")

    async def test_scan_detects_reciprocal_swap_only_with_two_exact_candidates(self):
        self.entry.data.update(mac="aa:bb:cc:dd:ee:01", transport="dlklap")
        other = types.SimpleNamespace(entry_id="entry-2", unique_id="other-lock",
            data={"host": "172.20.0.99", "model": "DL100", "mac": "aa:bb:cc:dd:ee:02", "transport": "dlklap"},
            runtime_data=types.SimpleNamespace(device=types.SimpleNamespace(signatures_verified=True)))
        self.entries.append(other)
        self.device.signatures_verified = True
        packet = advertised()
        self.service._offer_scan_swap(self.device, [packet], "172.20.0.0/24", self.entry.unique_id, self.device.host)
        self.assertIsNone(self.service._recent_hint())
        peer = advertised(host=self.device.host, identity=other.unique_id)
        self.service._offer_scan_swap(self.device, [packet, peer], "172.20.0.0/24", self.entry.unique_id, self.device.host)
        self.assertEqual(self.service._recent_hint(), "172.20.0.99")
        self.assertEqual(recovery.recent_address_hint(self.hass, other), "172.20.0.100")

    async def test_hint_survives_reload(self):
        self.assertTrue(self.service.offer_hint("172.20.0.99"))
        self.service = recovery.LockAddressRecovery(self.hass, self.entry)
        self.assertEqual(self.service._recent_hint(), "172.20.0.99")

    async def test_matching_mac_can_find_lock_without_discovery_id(self):
        self.entry.data["mac"] = "AA:BB:CC:DD:EE:FF"
        packet = advertised()
        packet["device_id"] = ""
        packet["mac"] = "aabbccddeeff"
        self.device.async_relocate.return_value = None
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=[packet])):
            await self.service.try_recover(self.device)
        self.device.async_relocate.assert_awaited_once()
        self.assertEqual(self.device.async_relocate.await_args.args[0], "172.20.0.99")

    async def test_owner_mac_lookup_is_temporary_and_requires_signed_relocation(self):
        packet = advertised()
        packet["device_id"] = ""
        packet["mac"] = "aabbccddeeff"
        self.service.owner_mac_lookup = AsyncMock(return_value="aabbccddeeff")
        self.device.async_relocate.return_value = None
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=[packet])):
            await self.service.try_recover(self.device)
            self.service.owner_mac_lookup.assert_awaited_once()
            self.device.async_relocate.assert_awaited_once()
            self.assertEqual(self.updates, [])
            self.assertNotIn("mac", self.entry.data)
            recovery.recovery_state(self.hass)["attempts"].clear()
            await self.service.try_recover(self.device)
            self.service.owner_mac_lookup.assert_awaited_once()

    async def test_disabled_and_ambiguous_do_not_probe(self):
        self.entry.options["auto_recovery"] = False
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock()) as scanner:
            self.assertIsNone(await self.service.try_recover(self.device))
            scanner.assert_not_awaited()
        self.entry.options["auto_recovery"] = True
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=[advertised(), advertised(host="172.20.0.98")])):
            self.assertIsNone(await self.service.try_recover(self.device))
        self.device.async_relocate.assert_not_awaited()
        self.assertEqual(self.updates, [])

    async def test_routed_subnet_not_inferred(self):
        self.entry.options["recovery_network"] = ""
        with patch.object(recovery, "async_detect_local_targets", new=AsyncMock(return_value=["192.168.0.0/24", "172.20.0.0/16"])):
            self.assertIsNone(await self.service._network("172.20.0.100"))

    async def test_automatic_scan_uses_real_matching_adapter(self):
        self.entry.options["recovery_network"] = ""
        with patch.object(recovery, "async_detect_local_targets", new=AsyncMock(return_value=["192.168.0.0/24", "172.20.0.0/24"])):
            self.assertEqual(await self.service._network("172.20.0.100"), "172.20.0.0/24")

    async def test_lock_scan_does_not_send_legacy_probes(self):
        async def send(sock, host, probes):
            self.assertEqual({port for port, _ in probes}, {20002, 20004})
            return len(probes)
        with (
            patch.object(scan, "_send", side_effect=send),
            patch.object(scan, "_tcp_probe_legacy", new=AsyncMock()) as tcp,
            patch.object(scan, "REPLY_GRACE_SECONDS", 0),
        ):
            await scan.async_scan_local_devices("172.20.0.0/30", lock_only=True)
            tcp.assert_not_awaited()



class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    """Run the actual polling method with a small HA-independent double."""

    def setUp(self):
        import ast
        import copy
        import logging

        source = ROOT / "custom_components" / "tapo_local" / "coordinator.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
        method = next(
            node for node in cls.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_async_poll_data"
        )

        class UpdateFailed(Exception):
            pass

        self.UpdateFailed = UpdateFailed
        namespace = {
            "Any": object, "DLKLAPConnectionError": backend.DLKLAPConnectionError,
            "DLKLAPSessionError": backend.DLKLAPSessionError,
            "TPLinkLocalRuntimeError": backend.TPLinkLocalRuntimeError,
            "TPLinkLocalAuthError": backend.TPLinkLocalAuthError,
            "UpdateFailed": UpdateFailed, "deepcopy": copy.deepcopy,
            "_LOGGER": logging.getLogger("test_recovery_coordinator"),
            "DLKLAP_CONNECTION_GRACE_POLLS": 2,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(
            body=[method], type_ignores=[]
        )), str(source), "exec"), namespace)
        self.poll = namespace["_async_poll_data"]
        self.old_data = {"sysinfo": {"model": "DL100", "lock_status": 0}}
        self.new_data = {"sysinfo": {"model": "DL100", "lock_status": 1}}
        self.coordinator = types.SimpleNamespace(
            is_lock=True, _last_good_data=self.old_data,
            lock_access_reader=access.LockAccessReader(), lock_access={},
            _consecutive_connection_failures=0, model="DL100", has_pir=False,
            sysinfo=self.old_data["sysinfo"],
            entry=types.SimpleNamespace(title="Fixture lock"),
            device=types.SimpleNamespace(get_state=AsyncMock(
                side_effect=backend.DLKLAPConnectionError("fixture connection failure")
            ), async_read_access=AsyncMock(side_effect=backend.DLKLAPLocalError("unsupported access read"))),
            _address_recovery=types.SimpleNamespace(
                try_recover=AsyncMock(return_value=self.new_data), _recent_hint=lambda: None
            ),
        )

    def assert_recovered_state(self, result):
        self.assertEqual(result["sysinfo"], self.new_data["sysinfo"])
        self.assertEqual(result["lock_access"], self.coordinator.lock_access)
        self.assertFalse(result["lock_access"]["supported"])
        self.assertEqual(self.coordinator._last_good_data, result)
        self.assertEqual(self.coordinator.device.async_read_access.await_count, 4)

    async def test_grace_polls_then_recovery_updates_fresh_state(self):
        for _ in range(2):
            self.assertEqual(await self.poll(self.coordinator), self.old_data)
        self.coordinator._address_recovery.try_recover.assert_not_awaited()
        self.coordinator.device.async_read_access.assert_not_awaited()
        self.assert_recovered_state(await self.poll(self.coordinator))
        self.coordinator._address_recovery.try_recover.assert_awaited_once()
        self.assertEqual(self.coordinator._consecutive_connection_failures, 0)
        self.assertEqual(self.coordinator.sysinfo["lock_status"], 1)

    async def test_no_verified_candidate_marks_unavailable(self):
        self.coordinator._consecutive_connection_failures = 2
        self.coordinator._address_recovery.try_recover.return_value = None
        with self.assertRaises(self.UpdateFailed):
            await self.poll(self.coordinator)

    async def test_initial_connection_failure_can_trigger_recovery(self):
        self.coordinator._last_good_data = None
        self.assert_recovered_state(await self.poll(self.coordinator))
        self.coordinator._address_recovery.try_recover.assert_awaited_once()

    async def test_recovered_lock_reports_supported_access_history(self):
        self.coordinator._last_good_data = None
        self.coordinator.device.async_read_access.side_effect = [
            {}, {}, {"lock": {"log_list": [{"timestamp": 1705262400,
                 "event_type": "unlock", "method": "keypad"}]}},
            {"lock": {"total_count": 1}},
        ]
        result = await self.poll(self.coordinator)
        self.assertEqual(result["sysinfo"], self.new_data["sysinfo"])
        self.assertTrue(result["lock_access"]["history_supported"])
        self.assertEqual(result["lock_access"]["last_unlock"]["method"], "keypad")
        self.assertEqual(self.coordinator._last_good_data, result)
        self.coordinator._address_recovery.try_recover.assert_awaited_once()

    async def test_session_error_does_not_trigger_address_scan(self):
        self.coordinator.device.get_state.side_effect = backend.DLKLAPSessionError("fixture session error")
        with self.assertRaises(self.UpdateFailed):
            await self.poll(self.coordinator)
        self.coordinator._address_recovery.try_recover.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
