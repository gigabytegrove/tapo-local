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
    MAC = "AABBCC000001"

    def rank(self, candidates, occupied=(), mac=None, others=()):
        return recovery.rank_candidates(
            candidates, network="172.20.0.0/24", expected_id="stable-lock-id",
            expected_mac=mac, model="DL100", old_host="172.20.0.100",
            occupied_hosts=set(occupied), other_identities=set(others),
        )

    def test_exact_match_and_duplicate_packet(self):
        self.assertEqual(self.rank([advertised(), advertised()]), (["172.20.0.99"], True))

    def test_saved_mac_identifies_a_lock_whose_id_has_another_format(self):
        moved = {**advertised(identity="local-id"), "mac": "AA-BB-CC-00-00-01"}
        neighbour = {**advertised(host="172.20.0.98", identity="x"), "mac": "AABBCC000002"}
        self.assertEqual(self.rank([neighbour, moved], mac=self.MAC), (["172.20.0.99"], True))
        self.assertEqual(self.rank([neighbour], mac=self.MAC), ([], False))

    def test_unknown_locks_must_prove_themselves(self):
        found = [advertised(identity="b", host="172.20.0.120"), advertised(identity="a")]
        self.assertEqual(self.rank(found), (["172.20.0.99", "172.20.0.120"], False))
        self.assertEqual(self.rank(found, others=["a"]), (["172.20.0.120"], False))
        self.assertEqual(len(self.rank(
            [advertised(identity=str(n), host=f"172.20.0.{n}") for n in range(1, 20)]
        )[0]), recovery.MAX_UNIDENTIFIED)

    def test_wrong_model_type_or_scope(self):
        for item in (
            advertised(model="DL130"), advertised(host="172.21.0.99"),
            advertised(host="172.20.0.255"), advertised(host="172.20.0.0"),
            {**advertised(), "device_type": "SMART.TAPOPLUG"},
        ):
            with self.subTest(item=item):
                self.assertEqual(self.rank([item]), ([], False))

    def test_ambiguous_or_occupied_or_old_address(self):
        for found, occupied in (
            ([advertised(), advertised(host="172.20.0.98")], ()),
            ([advertised()], ["172.20.0.99"]),
            ([advertised(host="172.20.0.100")], ()),
            ([advertised(), advertised(host="172.20.0.100")], ()),
        ):
            with self.subTest(found=found):
                self.assertEqual(self.rank(found, occupied), ([], True))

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

    def post(self, device, body, seq, *, identity="stable-lock-id", signed=True):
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

    async def test_session_keys_prove_the_lock_whatever_id_format_it_reports(self):
        for identity in ("", "local-format-id"):
            with self.subTest(identity=identity):
                device = self.make_device()
                commits = []
                with patch.object(
                    backend.DLKLAPLocalDevice, "_post_sync", autospec=True,
                    side_effect=lambda dev, body, seq: self.post(dev, body, seq, identity=identity),
                ):
                    self.assertIsNotNone(await device.async_relocate(
                        "172.20.0.99", expected_id="stable-lock-id",
                        can_commit=lambda: True, commit_host=lambda: commits.append(1),
                    ))
                self.assertEqual(commits, [1])
                self.assertTrue(device.signatures_verified)

    async def test_lock_with_a_new_session_is_authorized_at_the_new_address(self):
        device = self.make_device()
        fresh = {**saved_session(), "lmk": base64.b64encode(b"N" * 32).decode(), "seq": 7}
        self.refresher.side_effect = lambda host: self.assertEqual(host, "172.20.0.99") or fresh
        def post(dev, body, seq):
            return (403, b"") if dev._session.lmk == b"M" * 32 else self.post(dev, body, seq)
        for renew, moved in ((False, False), (True, True)):
            with patch.object(backend.DLKLAPLocalDevice, "_post_sync", autospec=True, side_effect=post):
                state = await device.async_relocate(
                    "172.20.0.99", expected_id="stable-lock-id",
                    can_commit=lambda: True, commit_host=lambda: None, renew=renew,
                )
            self.assertEqual(state is not None, moved)
        self.refresher.assert_awaited_once()
        self.assertEqual(device._session.lmk, b"N" * 32)

    async def test_refused_authorization_keeps_the_old_address(self):
        for error in (backend.DLKLAPAuthError("refused"), RuntimeError("15033")):
            with self.subTest(error=error):
                device = self.make_device()
                self.refresher.side_effect = error
                with patch.object(backend.DLKLAPLocalDevice, "_post_sync", return_value=(403, b"")):
                    self.assertIsNone(await device.async_relocate(
                        "172.20.0.99", expected_id="stable-lock-id", can_commit=lambda: True,
                        commit_host=lambda: self.fail("unexpected move"), renew=True,
                    ))
                self.assertEqual(device.host, "172.20.0.100")

    async def test_unsigned_reply_from_a_lock_known_to_sign(self):
        for signed, identity in ((False, "stable-lock-id"),):
            with self.subTest(signed=signed, identity=identity):
                device = self.make_device()
                device.signatures_verified = True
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
            entry_id="entry-1", unique_id="stable-lock-id", title="Front door",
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
        async def relocate(host, *, expected_id, can_commit, commit_host, renew):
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

    async def test_disabled_and_ambiguous_do_not_probe(self):
        self.entry.options["auto_recovery"] = False
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock()) as scanner:
            self.assertIsNone(await self.service.try_recover(self.device))
            scanner.assert_not_awaited()
        self.entry.options["auto_recovery"] = True
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=[advertised(), advertised(host="172.20.0.98")])) as scanner:
            self.assertIsNone(await self.service.try_recover(self.device))
            self.assertIsNone(await self.service.try_recover(self.device))
            scanner.assert_awaited_once()
        self.device.async_relocate.assert_not_awaited()
        self.assertEqual(self.updates, [])

    async def test_search_is_on_by_default_and_never_covers_a_large_network(self):
        self.entry.options.clear()
        with (
            patch.object(recovery, "async_detect_local_targets", new=AsyncMock(return_value=["192.168.0.0/24", "172.20.0.0/16"])),
            patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=[])) as scanner,
        ):
            self.assertIsNone(await self.service.try_recover(self.device))
        self.assertEqual(scanner.await_count, recovery.SCAN_PASSES)
        self.assertEqual({call.args for call in scanner.await_args_list}, {("172.20.0.0/24",)})

    async def test_reported_address_is_tried_even_when_the_search_is_off(self):
        self.entry.options["auto_recovery"] = False
        self.device.async_relocate.return_value = {"sysinfo": {}}
        recovery.note_address_hint(self.hass, "entry-1", "172.21.0.5")
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock()) as scanner:
            self.assertIsNotNone(await self.service.try_recover(self.device))
            scanner.assert_not_awaited()
        self.assertEqual(self.device.async_relocate.await_args.args, ("172.21.0.5",))
        self.assertTrue(self.device.async_relocate.await_args.kwargs["renew"])

    async def test_wrong_hint_is_dropped_and_renewal_is_rate_limited(self):
        self.entry.options["auto_recovery"] = False
        self.device.async_relocate.return_value = None
        recovery.note_address_hint(self.hass, "entry-1", "172.20.0.5")
        for _ in range(8):
            self.assertIsNone(await self.service.try_recover(self.device))
        calls = self.device.async_relocate.await_args_list
        self.assertEqual(len(calls), recovery.MAX_HINT_ATTEMPTS)
        self.assertEqual([call.kwargs["renew"] for call in calls], [True] + [False] * 4)

    async def test_account_mac_identifies_a_lock_that_lost_its_session(self):
        found = [
            {**advertised(identity="x", host="172.20.0.98"), "mac": "AABBCC000002"},
            {**advertised(identity="y"), "mac": "AABBCC000001"},
        ]
        async def lookup():
            self.entry.data = {**self.entry.data, "mac": "aa:bb:cc:00:00:01"}
            return "aa:bb:cc:00:00:01"
        self.service.mac_lookup = AsyncMock(side_effect=lookup)
        self.device.async_relocate.side_effect = [None, None, {"sysinfo": {}}]
        with patch.object(recovery, "async_scan_local_devices", new=AsyncMock(return_value=found)):
            self.assertIsNotNone(await self.service.try_recover(self.device))
        calls = self.device.async_relocate.await_args_list
        self.assertEqual([call.args[0] for call in calls], ["172.20.0.98", "172.20.0.99", "172.20.0.99"])
        self.assertEqual([call.kwargs["renew"] for call in calls], [False, False, True])

    async def test_offline_neighbour_does_not_reserve_its_old_address(self):
        neighbour = types.SimpleNamespace(
            entry_id="entry-2", unique_id="other", data={"host": "172.20.0.99"},
            state=types.SimpleNamespace(value="setup_retry"), runtime_data=None,
        )
        self.entries.append(neighbour)
        self.assertEqual(self.service._occupied_hosts(), set())
        neighbour.state.value = "loaded"
        neighbour.runtime_data = types.SimpleNamespace(last_update_success=True)
        self.assertEqual(self.service._occupied_hosts(), {"172.20.0.99"})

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
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_async_update_data"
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
        self.poll = namespace["_async_update_data"]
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
                try_recover=AsyncMock(return_value=self.new_data)
            ),
        )

    def assert_recovered_state(self, result):
        self.assertEqual(result["sysinfo"], self.new_data["sysinfo"])
        self.assertEqual(result["lock_access"], self.coordinator.lock_access)
        self.assertFalse(result["lock_access"]["supported"])
        self.assertEqual(self.coordinator._last_good_data, result)
        self.assertEqual(self.coordinator.device.async_read_access.await_count, 3)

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
            {}, {"lock": {"log_list": [{"timestamp": 1705262400,
                 "event_type": "unlock", "method": "keypad"}]}},
            {"lock": {"total_count": 1}},
        ]
        result = await self.poll(self.coordinator)
        self.assertEqual(result["sysinfo"], self.new_data["sysinfo"])
        self.assertTrue(result["lock_access"]["history_supported"])
        self.assertEqual(result["lock_access"]["last_unlock"]["method"], "keypad")
        self.assertEqual(self.coordinator._last_good_data, result)
        self.coordinator._address_recovery.try_recover.assert_awaited_once()

    async def test_another_device_at_the_old_address_starts_a_search(self):
        self.coordinator.device.get_state.side_effect = backend.DLKLAPSessionError("fixture")
        self.assert_recovered_state(await self.poll(self.coordinator))
        self.coordinator._address_recovery.try_recover.return_value = None
        with self.assertRaises(self.UpdateFailed):
            await self.poll(self.coordinator)
        self.coordinator._address_recovery.try_recover.reset_mock()
        self.coordinator.device.get_state.side_effect = backend.DLKLAPLocalError("fixture")
        with self.assertRaises(self.UpdateFailed):
            await self.poll(self.coordinator)
        self.coordinator._address_recovery.try_recover.assert_not_awaited()

if __name__ == "__main__":
    unittest.main()
