"""Tests for the shared DLKLAP backend, including DL100 control."""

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
PKG = ROOT / "custom_components" / "tapo_local"

custom_components = types.ModuleType("custom_components")
custom_components.__path__ = [str(ROOT / "custom_components")]
sys.modules.setdefault("custom_components", custom_components)

pkg = types.ModuleType("custom_components.tapo_local")
pkg.__path__ = [str(PKG)]
sys.modules.setdefault("custom_components.tapo_local", pkg)

backend = importlib.import_module("custom_components.tapo_local.dlklap_backend")


def _state(seq: int = 1234) -> dict:
    return {
        "local_seed": base64.b64encode(b"L" * 16).decode(),
        "remote_seed": base64.b64encode(b"R" * 16).decode(),
        "lmk": base64.b64encode(b"M" * 32).decode(),
        "seq": seq,
        "cookie": "TP_SESSIONID=test-session",
    }


class DL100SessionTests(unittest.TestCase):
    def test_wrapped_probe_cache_import(self) -> None:
        state = _state()
        self.assertEqual(
            backend.extract_session_state({"session": state}),
            state,
        )

    def test_session_export_round_trip(self) -> None:
        original = backend.DLKLAPLocalSession.from_state(_state())
        restored = backend.DLKLAPLocalSession.from_state(original.export())
        self.assertEqual(restored.export(), original.export())

    def test_runtime_has_no_cloud_bootstrap_methods(self) -> None:
        self.assertFalse(hasattr(backend.DLKLAPLocalDevice, "_cloud_login"))
        self.assertFalse(hasattr(backend.DLKLAPLocalDevice, "_handshake0"))
        self.assertFalse(hasattr(backend.DLKLAPLocalDevice, "_fetch_control_key"))


class DL100PersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_request_is_not_checkpointed_without_reauth(self) -> None:
        saver = AsyncMock()
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100",
            session_state=_state(500),
            session_saver=saver,
        )

        device._post_sync = lambda body, seq: (403, b"")
        with self.assertRaises(backend.DLKLAPSessionError):
            await device.request("getLockStatus")

        saver.assert_not_awaited()

    async def test_http_403_reauthenticates_and_retries(self) -> None:
        saver = AsyncMock()
        refresher = AsyncMock(return_value=_state(900))
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100",
            session_state=_state(500),
            session_saver=saver,
            session_refresher=refresher,
        )

        # First session is rejected. The fresh session receives a valid
        # encrypted response by delegating response construction to that
        # session's own crypto primitives.
        calls = 0

        def post_sync(body, seq):
            nonlocal calls
            calls += 1
            if calls == 1:
                return 403, b""
            plaintext = b'{"result":{"responses":[{"error_code":0,"result":{"lock_status":0}}]}}'
            seq_bytes = device._session.seq.to_bytes(4, "big")
            iv = device._session.ivb + seq_bytes
            from cryptography.hazmat.primitives import padding
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            padder = padding.PKCS7(128).padder()
            padded = padder.update(plaintext) + padder.finalize()
            enc = Cipher(
                algorithms.AES(device._session.lsk),
                modes.CBC(iv),
            ).encryptor()
            ciphertext = enc.update(padded) + enc.finalize()
            return 200, b"X" * 32 + ciphertext

        device._post_sync = post_sync
        result = await device.request("getLockStatus")

        self.assertEqual(result["lock_status"], 0)
        refresher.assert_awaited_once()
        self.assertGreaterEqual(saver.await_count, 2)


def _reply(device, result, *, signed=True):
    """Encrypt a response as the lock does, with a good or a garbage signature."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    session = device._session
    seq = session.seq.to_bytes(4, "big")
    payload = {"result": {"responses": [{"error_code": 0, "result": result}]}}
    encryptor = Cipher(
        algorithms.AES(session.lsk), modes.CBC(session.ivb + seq)
    ).encryptor()
    body = encryptor.update(
        backend._pad(backend.json.dumps(payload).encode())
    ) + encryptor.finalize()
    signature = backend._sha256(session.ldk, seq, body) if signed else b"X" * 32
    return 200, signature + body


class ResponseAuthenticationTests(unittest.IsolatedAsyncioTestCase):
    def device(self, **kwargs):
        return backend.DLKLAPLocalDevice(
            "192.0.2.100", session_state=_state(), model="DL100", **kwargs
        )

    async def test_dl105_extended_history_comparison_signed_envelope(self) -> None:
        refresher = AsyncMock()
        saver = AsyncMock()
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100", session_state=_state(), model="DL105(US)",
            session_refresher=refresher, session_saver=saver,
        )
        requests = []

        def post(body, seq):
            requests.append(device._session.decrypt(body))
            return _reply(device, {"record_list": []})

        device._post_sync = post
        self.assertEqual(await device.async_probe_extended_access(), {"record_list": []})
        self.assertEqual(requests, [{"method": "multipleRequest", "params": {"requests": [
            {"method": "getDoorlockRecords", "params": {
                "fetch_type": 15, "user_limit": 0, "sa_user_id": "local_1"}}
        ]}}])
        self.assertTrue(device.signatures_verified)
        saver.assert_awaited_once()
        refresher.assert_not_awaited()

    async def test_dl105_extended_history_rejects_unsigned_and_never_renews(self) -> None:
        refresher = AsyncMock()
        saver = AsyncMock()
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100", session_state=_state(), model="DL105(US)",
            session_refresher=refresher, session_saver=saver,
        )
        device._post_sync = lambda *_: _reply(device, {"record_list": []}, signed=False)
        with self.assertRaises(backend.DLKLAPSessionError):
            await device.async_probe_extended_access()
        device._post_sync = lambda *_: (403, b"")
        with self.assertRaises(backend.DLKLAPSessionError):
            await device.async_probe_extended_access()
        saver.assert_not_awaited()
        refresher.assert_not_awaited()

    async def test_altered_reply_is_refused_after_one_valid_signature(self) -> None:
        device = self.device()
        device._post_sync = lambda *_: _reply(device, {"lock_status": 0})
        await device.request("getLockStatus")
        self.assertTrue(device.signatures_verified)
        device._post_sync = lambda *_: _reply(device, {"lock_status": 1}, signed=False)
        with self.assertRaises(backend.DLKLAPSessionError):
            await device.request("getLockStatus")

    async def test_known_signing_lock_is_enforced_from_the_first_reply(self) -> None:
        device = self.device(signatures_verified=True)
        device._post_sync = lambda *_: _reply(device, {"lock_status": 0}, signed=False)
        with self.assertRaises(backend.DLKLAPSessionError):
            await device.request("getLockStatus")

    async def test_unproven_lock_keeps_working_and_warns_once(self) -> None:
        device = self.device()
        device._post_sync = lambda *_: _reply(device, {"lock_status": 0}, signed=False)
        with self.assertLogs(backend._LOGGER, "WARNING") as logs:
            for _ in range(3):
                await device.request("getLockStatus")
        self.assertEqual(len(logs.output), 1)
        self.assertFalse(device.signatures_verified)

    async def test_truncated_reply_is_a_connection_error(self) -> None:
        device = self.device()

        def truncated(*_):
            raise backend.http.client.IncompleteRead(b"")

        device._post_sync = truncated
        with self.assertRaises(backend.DLKLAPConnectionError):
            await device.request("getLockStatus")

    async def test_failed_renewals_back_off(self) -> None:
        refresher = AsyncMock(side_effect=OSError("cloud offline"))
        device = self.device(session_refresher=refresher)
        device._post_sync = lambda *_: (403, b"")
        now = 1000.0
        with patch.object(backend, "monotonic", side_effect=lambda: now):
            for _ in range(10):
                with self.assertRaises(backend.DLKLAPSessionError):
                    await device.request("getLockStatus")
            self.assertEqual(refresher.await_count, 1)
            now += backend.RENEWAL_BACKOFF_SECONDS + 1
            with self.assertRaises(backend.DLKLAPSessionError):
                await device.request("getLockStatus")
        self.assertEqual(refresher.await_count, 2)

    async def test_refused_account_is_reported_as_an_auth_error(self) -> None:
        refresher = AsyncMock(side_effect=backend.DLKLAPAuthError("refused"))
        device = self.device(session_refresher=refresher)
        device._post_sync = lambda *_: (403, b"")
        with self.assertRaises(backend.TPLinkLocalAuthError):
            await device.request("getLockStatus")


class DL100ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_lock_uses_local_1_and_verifies_state(self) -> None:
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100",
            session_state=_state(),
        )
        device.request = AsyncMock(
            side_effect=[{}, {"lock_status": 0}]
        )
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await device.set_lock(True)

        self.assertEqual(
            device.request.await_args_list[0].args,
            (
                "setLockStatus",
                {"lock_status": 0, "sa_user_id": "local_1"},
            ),
        )
        self.assertEqual(
            device.request.await_args_list[1].args,
            ("getLockStatus",),
        )

    async def test_set_unlock_uses_local_1_and_verifies_state(self) -> None:
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100",
            session_state=_state(),
        )
        device.request = AsyncMock(
            side_effect=[{}, {"lock_status": 1}]
        )
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            await device.set_lock(False)

        self.assertEqual(
            device.request.await_args_list[0].args,
            (
                "setLockStatus",
                {"lock_status": 1, "sa_user_id": "local_1"},
            ),
        )
        self.assertEqual(
            device.request.await_args_list[1].args,
            ("getLockStatus",),
        )

    async def test_set_lock_raises_when_physical_state_does_not_change(self) -> None:
        device = backend.DLKLAPLocalDevice(
            "192.0.2.100",
            session_state=_state(),
        )
        device.request = AsyncMock(
            side_effect=[
                {},
                {"lock_status": 1},
                {"lock_status": 1},
                {"lock_status": 1},
            ]
        )
        with patch.object(backend.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(
                backend.DLKLAPLocalError,
                "physical state remained lock_status=1",
            ):
                await device.set_lock(True)


if __name__ == "__main__":
    unittest.main()
