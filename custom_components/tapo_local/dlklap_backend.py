"""Local-only DLKLAP runtime for supported Tapo locks.

This module restores an already-authorized encrypted LAN session. It contains
no TP-Link account login, cloud API, handshake0 provisioning, or credential
fallback. Session material is expected to have been obtained from an authorized
DLKLAP session and is advanced/persisted as requests are made.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import hashlib
import hmac
import http.client
import json
import logging
from time import monotonic
from typing import Any
from urllib.parse import urlencode

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import VERIFIED_LOCK_MODELS, lock_base_model, is_experimental_lock_model
from .lock_identity import stable_id, normalize_mac, runtime_identity_matches
from .errors import TPLinkLocalAuthError, TPLinkLocalRuntimeError

SESSION_COOKIE_NAME = "TP_SESSIONID"

_LOGGER = logging.getLogger(__name__)

# Wait between failed cloud renewals, so an outage cannot turn every status poll
# into another TP-Link account login.
RENEWAL_BACKOFF_SECONDS = 60.0
MAX_RENEWAL_BACKOFF_SECONDS = 900.0


class DLKLAPLocalError(TPLinkLocalRuntimeError):
    """Base DLKLAP local runtime error."""


class DLKLAPSessionError(DLKLAPLocalError):
    """Saved DLKLAP session is missing, invalid, or rejected."""


class DLKLAPRejectedSessionError(DLKLAPSessionError):
    """An explicit HTTP 403 rejection, not a malformed or unsigned response."""


class DLKLAPAuthError(DLKLAPSessionError, TPLinkLocalAuthError):
    """TP-Link refused the saved owner account; new credentials are needed."""


class DLKLAPConnectionError(DLKLAPLocalError):
    """DLKLAP lock could not be reached locally."""


def _sha256(*parts: bytes) -> bytes:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.digest()


def _pad(data: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    return padder.update(data) + padder.finalize()


def _unpad(data: bytes) -> bytes:
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(data) + unpadder.finalize()


def _extract_json(data: bytes) -> dict[str, Any]:
    start = data.find(b"{")
    if start < 0:
        raise DLKLAPSessionError("DLKLAP response contained no JSON object")
    try:
        value, _ = json.JSONDecoder().raw_decode(data[start:].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DLKLAPSessionError("DLKLAP response contained invalid JSON") from exc
    if not isinstance(value, dict):
        raise DLKLAPSessionError("DLKLAP response was not a JSON object")
    return value


class DLKLAPLocalSession:
    """Restorable encrypted DLKLAP LAN session."""

    def __init__(
        self,
        local_seed: bytes,
        remote_seed: bytes,
        lmk: bytes,
        seq: int,
        cookie: str,
    ) -> None:
        if len(local_seed) != 16 or len(remote_seed) != 16 or len(lmk) != 32:
            raise DLKLAPSessionError("Saved DLKLAP session has invalid key sizes")
        if seq < 0:
            raise DLKLAPSessionError("Saved DLKLAP sequence is invalid")
        if not cookie.startswith(f"{SESSION_COOKIE_NAME}="):
            raise DLKLAPSessionError("Saved DLKLAP session cookie is invalid")

        self.local_seed = local_seed
        self.remote_seed = remote_seed
        self.lmk = lmk
        self.seq = seq
        self.cookie = cookie

        self.lsk = self._kdf(b"lsk")[:16]
        self.ldk = self._kdf(b"ldk")[:28]
        iv_full = self._kdf(b"iv")
        self.ivb = iv_full[:12]

    def _kdf(self, tag: bytes) -> bytes:
        return _sha256(tag, self.local_seed, self.remote_seed, self.lmk)

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> "DLKLAPLocalSession":
        """Restore the exact saved-session format used by the verified probe."""
        try:
            return cls(
                base64.b64decode(str(state["local_seed"]), validate=True),
                base64.b64decode(str(state["remote_seed"]), validate=True),
                base64.b64decode(str(state["lmk"]), validate=True),
                int(state["seq"]),
                str(state["cookie"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DLKLAPSessionError("Saved DLKLAP session is invalid") from exc

    def export(self) -> dict[str, Any]:
        return {
            "local_seed": base64.b64encode(self.local_seed).decode("ascii"),
            "remote_seed": base64.b64encode(self.remote_seed).decode("ascii"),
            "lmk": base64.b64encode(self.lmk).decode("ascii"),
            "seq": self.seq,
            "cookie": self.cookie,
        }

    def encrypt(self, value: dict[str, Any]) -> tuple[bytes, int]:
        self.seq += 1
        seq_bytes = self.seq.to_bytes(4, "big")
        iv = self.ivb + seq_bytes
        plaintext = json.dumps(value, separators=(",", ":")).encode()

        encryptor = Cipher(algorithms.AES(self.lsk), modes.CBC(iv)).encryptor()
        ciphertext = encryptor.update(_pad(plaintext)) + encryptor.finalize()
        mac = _sha256(self.ldk, seq_bytes, ciphertext)
        return mac + ciphertext, self.seq

    def decrypt(self, body: bytes) -> dict[str, Any]:
        if len(body) < 48:
            raise DLKLAPSessionError(
                f"DLKLAP encrypted response was too short ({len(body)} bytes)"
            )

        seq_bytes = self.seq.to_bytes(4, "big")
        iv = self.ivb + seq_bytes
        decryptor = Cipher(
            algorithms.AES(self.lsk), modes.CBC(iv)
        ).decryptor()
        try:
            plaintext = _unpad(
                decryptor.update(body[32:]) + decryptor.finalize()
            )
        except ValueError as exc:
            raise DLKLAPSessionError(
                "DLKLAP response could not be decrypted with the saved session"
            ) from exc
        return _extract_json(plaintext)


def extract_session_state(value: dict[str, Any]) -> dict[str, Any]:
    """Accept either the probe cache wrapper or the raw session object."""
    state = value.get("session") if isinstance(value.get("session"), dict) else value
    if not isinstance(state, dict):
        raise DLKLAPSessionError("Session import does not contain a session object")
    # Validate before returning a normalized copy.
    return DLKLAPLocalSession.from_state(state).export()


SessionSaver = Callable[[dict[str, Any]], Awaitable[None]]
SessionRefresher = Callable[[], Awaitable[dict[str, Any]]]


class DLKLAPLocalDevice:
    """Local-only controller for one supported Tapo DLKLAP lock using a restored DLKLAP session."""

    def __init__(
        self,
        host: str,
        *,
        session_state: dict[str, Any],
        session_saver: SessionSaver | None = None,
        session_refresher: SessionRefresher | None = None,
        relocation_refresher: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        relocation_saver: SessionSaver | None = None,
        timeout: float = 5.0,
        model: str | None = None,
        signatures_verified: bool = False,
    ) -> None:
        self.host = host
        self.timeout = timeout
        # Supported Tapo DL-series locks share this DLKLAP runtime; keep the configured model
        # as the fallback when the lock omits it from its running info.
        self.model = str(model or "DL100")
        self._read_only = lock_base_model(self.model) not in VERIFIED_LOCK_MODELS
        self._session = DLKLAPLocalSession.from_state(session_state)
        self._session_saver = session_saver
        self._session_refresher = session_refresher
        self._relocation_refresher = relocation_refresher
        self._relocation_saver = relocation_saver
        self._request_lock = asyncio.Lock()
        self._require_response_signature = False
        # Once this lock has proven that it signs responses, an unsigned or
        # altered response is never accepted from it again.
        self.signatures_verified = signatures_verified
        self._signature_warned = False
        self._renewal_not_before = 0.0
        self._renewal_failures = 0
        self._experimental_command_lock = asyncio.Lock()
        self.expected_device_id: str | None = None
        self.expected_mac: str | None = None
        self._experimental_gate: Callable[[], bool] | None = None
        self.experimental_last_result = "not_attempted"

    @property
    def read_only(self) -> bool:
        return self._read_only

    def configure_experimental_identity(
        self,
        *,
        expected_id: str,
        expected_mac: str | None = None,
        control_gate: Callable[[], bool] | None = None,
    ) -> None:
        """Bind the experimental runtime to the authorized owner device."""

        if not is_experimental_lock_model(self.model):
            return

        self.expected_device_id = stable_id(expected_id)
        self.expected_mac = normalize_mac(expected_mac)
        self._experimental_gate = control_gate

    @property
    def experimental_control_enabled(self) -> bool:
        """The generic experimental write guard always remains active."""

        return bool(
            self.read_only
            and is_experimental_lock_model(self.model)
            and self.expected_device_id
            and self._experimental_gate is not None
            and self._experimental_gate()
        )

    def export_session(self) -> dict[str, Any]:
        return self._session.export()

    async def _persist_session(self) -> None:
        if self._session_saver is not None:
            await self._session_saver(self.export_session())

    def _post_sync(self, body: bytes, seq: int) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection(
            self.host,
            80,
            timeout=self.timeout,
        )
        try:
            connection.request(
                "POST",
                f"/app/request?{urlencode({'seq': seq})}",
                body=body,
                headers={
                    "Content-Type": "text/plain",
                    "Referer": f"http://{self.host}:80/",
                    "Accept": "application/json",
                    "requestByApp": "true",
                    "Cookie": self._session.cookie,
                },
            )
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def _check_signature(self, raw: bytes, seq: int, *, required: bool) -> None:
        """Verify a response, and remember locks that are known to sign."""
        expected = _sha256(self._session.ldk, seq.to_bytes(4, "big"), raw[32:])
        if len(raw) >= 48 and hmac.compare_digest(raw[:32], expected):
            self.signatures_verified = True
            return
        if required or self._require_response_signature or self.signatures_verified:
            _LOGGER.debug("DLKLAP response signature was not verified")
            raise DLKLAPSessionError(
                "DLKLAP could not authenticate the response signature"
            )
        if not self._signature_warned:
            self._signature_warned = True
            _LOGGER.warning(
                "DLKLAP lock %s (%s) has not sent a verifiable response "
                "signature yet, so its status cannot be authenticated. Please "
                "report this at "
                "https://github.com/gigabytegrove/tapo-local/issues",
                self.host,
                self.model,
            )

    async def _refresh_session(self, reason: str) -> None:
        if self._session_refresher is None:
            raise DLKLAPSessionError(reason)
        if monotonic() < self._renewal_not_before:
            raise DLKLAPSessionError(f"{reason}; waiting before the next renewal")
        _LOGGER.warning(
            "DLKLAP %s session rejected; establishing a fresh DLKLAP session",
            self.host,
        )
        try:
            state = await self._session_refresher()
            self._session = DLKLAPLocalSession.from_state(state)
            await self._persist_session()
        except DLKLAPAuthError:
            raise
        except Exception as exc:
            self._renewal_failures += 1
            self._renewal_not_before = monotonic() + min(
                MAX_RENEWAL_BACKOFF_SECONDS,
                RENEWAL_BACKOFF_SECONDS * 2 ** min(self._renewal_failures - 1, 6),
            )
            raise DLKLAPSessionError(
                f"{reason}; automatic reauthentication failed"
            ) from exc
        self._renewal_failures = 0
        self._renewal_not_before = 0.0
        _LOGGER.info("DLKLAP %s automatic DLKLAP reauthentication succeeded", self.host)

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a normal local request with existing session recovery."""

        return await self._request(
            method,
            params,
        )

    async def _request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        experimental_target: int | None = None,
        require_signature: bool = False,
        allow_renewal: bool = True,
    ) -> dict[str, Any]:
        """Execute a guarded request; experimental writes never replay."""

        async with self._request_lock:
            access_params = {
                "getLockLogs": {"lock": {}},
                "getLockLogCount": {"lock": {}},
                "getDoorlockRecords": {"fetch_type": 7, "user_limit": 0, "sa_user_id": "local_1"},
            }
            access_read = method in access_params
            # fetch_type=15 is a bounded, unverified extension of the native
            # history request, permitted only for a DL105 diagnostic comparison.
            extended_access = (method == "getDoorlockRecords"
                               and lock_base_model(getattr(self, "model", "")) == "DL105"
                               and params == {"fetch_type": 15, "user_limit": 0, "sa_user_id": "local_1"}
                               and type(params["fetch_type"]) is int)
            if access_read and (
                (params != access_params[method] and not extended_access)
                or not require_signature
                or allow_renewal
                or experimental_target is not None
            ):
                raise DLKLAPLocalError("Invalid access history read")
            if self.read_only:
                if not access_read and method not in {"getLockStatus", "getDeviceRunningInfo", "get_device_info"}:
                    if (
                        method != "setLockStatus"
                        or type(experimental_target) is not int
                        or experimental_target not in (0, 1)
                        or not self.experimental_control_enabled
                        or not require_signature
                        or allow_renewal
                        or not isinstance(params, dict)
                        or set(params) != {"lock_status", "sa_user_id"}
                        or type(params["lock_status"]) is not int
                        or params["lock_status"] != experimental_target
                        or params["sa_user_id"] != "local_1"
                    ):
                        raise DLKLAPLocalError(
                            "Experimental lock: direct write request refused"
                        )

            for attempt in range(2):
                request: dict[str, Any] = {"method": method}
                if params is not None:
                    request["params"] = params

                envelope = {
                    "method": "multipleRequest",
                    "params": {"requests": [request]},
                }
                body, seq = self._session.encrypt(envelope)

                try:
                    status, raw = await asyncio.to_thread(self._post_sync, body, seq)
                except (OSError, TimeoutError, http.client.HTTPException) as exc:
                    # The sequence is uncertain after a transport failure. Keep the
                    # in-memory increment, but do not checkpoint it until a response
                    # is successfully received.
                    raise DLKLAPConnectionError(
                        f"Unable to reach DLKLAP lock {self.host}:80: {exc}"
                    ) from exc

                if status == 403:
                    if allow_renewal and attempt == 0 and self._session_refresher is not None:
                        await self._refresh_session(
                            "DLKLAP rejected the saved local session (HTTP 403)"
                        )
                        continue
                    raise DLKLAPRejectedSessionError(
                        "DLKLAP rejected the saved local session (HTTP 403)"
                    )
                if status != 200:
                    raise DLKLAPConnectionError(
                        f"DLKLAP returned HTTP {status} for {method}"
                    )

                try:
                    self._check_signature(raw, seq, required=require_signature)
                    decoded = self._session.decrypt(raw)
                except DLKLAPSessionError as exc:
                    if allow_renewal and attempt == 0 and self._session_refresher is not None:
                        await self._refresh_session(str(exc))
                        continue
                    raise

                # Only checkpoint sequence state after a valid response. If the
                # request outcome was unknown, the next hard session failure will
                # establish a fresh DLKLAP session rather than restoring a guessed seq.
                await self._persist_session()

                result = decoded.get("result")
                responses = result.get("responses") if isinstance(result, dict) else None
                if not isinstance(responses, list) or not responses:
                    raise DLKLAPSessionError(
                        f"DLKLAP {method} response had no nested response"
                    )

                item = responses[0]
                if not isinstance(item, dict):
                    raise DLKLAPSessionError(
                        f"DLKLAP {method} returned an invalid nested response"
                    )
                if item.get("error_code", 0) != 0:
                    raise DLKLAPLocalError(
                        f"DLKLAP {method} returned error_code {item.get('error_code')}"
                    )

                nested = item.get("result")
                result_dict = nested if isinstance(nested, dict) else {}

                if method == "setLockStatus":
                    _LOGGER.info(
                        "DLKLAP setLockStatus acknowledged by %s at sequence %s",
                        self.host,
                        self._session.seq,
                    )

                return result_dict

            raise DLKLAPSessionError("DLKLAP session retry exhausted")

    @property
    def supports_relocation_renewal(self) -> bool:
        return self._relocation_refresher is not None and not self.read_only

    async def async_relocate(
        self,
        host: str,
        *,
        expected_id: str,
        can_commit: Callable[[], bool],
        commit_host: Callable[[], None],
        renew: bool = False,
    ) -> dict[str, Any] | None:
        """Verify and adopt a new address without replaying physical writes.

        Only a positive HTTP 403 can trigger owner-authorized renewal on a
        matched address hint. New keys remain isolated until signed identity
        verification succeeds; bad signatures do not authorize renewal.
        """
        if not expected_id or host == self.host:
            return None
        if self.read_only and (
            not is_experimental_lock_model(self.model)
            or self.expected_device_id != expected_id
        ):
            return None
        async with self._request_lock:
            if not can_commit():
                return None
            candidate = DLKLAPLocalDevice(
                host, session_state=self.export_session(),
                timeout=self.timeout, model=self.model,
            )
            candidate._read_only = True
            candidate._require_response_signature = True
            renewed = False
            try:
                try:
                    state = await candidate.get_state()
                except DLKLAPRejectedSessionError:
                    refresher = self._relocation_refresher
                    if not renew or not self.supports_relocation_renewal or not can_commit() or refresher is None:
                        raise
                    self._session.seq = max(self._session.seq, candidate._session.seq)
                    session = await refresher(host)
                    candidate = DLKLAPLocalDevice(
                        host, session_state=session, timeout=self.timeout, model=self.model,
                        signatures_verified=True,
                    )
                    candidate._read_only = True
                    candidate._require_response_signature = True
                    renewed = True
                    state = await candidate.get_state()
                if is_experimental_lock_model(self.model):
                    info = state["sysinfo"]
                    records = [info]
                    if lock_base_model(self.model) == "DL110" or not any(
                        info.get(key) for key in ("device_id", "deviceId")
                    ):
                        details = await candidate.request("get_device_info")
                        flattened: dict[str, Any] = {}
                        self._merge_result(flattened, details)
                        records.extend((details, flattened))
                        if flattened.get("model"):
                            if lock_base_model(flattened["model"]) != lock_base_model(self.model):
                                return None
                            info.setdefault("model", flattened["model"])
                        if not runtime_identity_matches(records, expected_id, self.expected_mac, require_evidence=True):
                            return None
                        for key in ("device_id", "deviceId"):
                            if flattened.get(key):
                                info[key] = flattened[key]
                    elif not runtime_identity_matches(records, expected_id, self.expected_mac, require_evidence=True):
                        return None
            except (DLKLAPLocalError, OSError, ValueError, TimeoutError):
                _LOGGER.debug("Address recovery saved-session verification failed")
                return None
            finally:
                # Do not reuse key/IV sequence values already attempted by the
                # candidate, even when its response is missing or rejected.
                if not renewed:
                    self._session.seq = max(self._session.seq, candidate._session.seq)

            info = state["sysinfo"]
            observed = [info[key] for key in ("device_id", "deviceId") if info.get(key)]
            if (
                not observed
                or any(not isinstance(value, str) or value != expected_id for value in observed)
                or lock_base_model(info.get("model")) != lock_base_model(self.model)
                or type(info.get("lock_status")) is not int
                or not can_commit()
            ):
                return None

            # Candidate is the same authenticated device. Its sequence is now
            # authoritative. Persist before changing the configured address.
            previous_session = self._session
            previous_signatures = self.signatures_verified
            self._session = candidate._session
            self.signatures_verified = True
            try:
                if self._relocation_saver is not None:
                    await self._relocation_saver(self.export_session())
                else:
                    await self._persist_session()
            except Exception as exc:
                self._session = previous_session
                self.signatures_verified = previous_signatures
                raise DLKLAPLocalError("Could not save verified lock recovery session") from exc
            if not can_commit():
                return None
            old_host = self.host
            self.host = host
            try:
                commit_host()
            except Exception as exc:
                self.host = old_host
                raise DLKLAPLocalError("Could not save verified lock recovery address") from exc
            return state

    @staticmethod
    def _merge_result(target: dict[str, Any], result: dict[str, Any]) -> None:
        target.update(result)
        for key in ("device_info", "basic_info", "lock_info"):
            nested = result.get(key)
            if isinstance(nested, dict):
                target.update(nested)

    async def async_read_access(self, method: str) -> dict[str, Any]:
        """Read an explicitly allowlisted access candidate using the saved session."""
        if method == "getLockStatus":
            params = None
        elif method in ("getLockLogs", "getLockLogCount"):
            params = {"lock": {}}
        elif method == "getDoorlockRecords":
            params = {"fetch_type": 7, "user_limit": 0, "sa_user_id": "local_1"}
        else:
            raise DLKLAPLocalError("Unknown access read")
        return await self._request(
            method, params, require_signature=True, allow_renewal=False
        )

    async def async_probe_extended_access(self) -> dict[str, Any]:
        """Compare DL105 history with a candidate widened read mask on demand.

        Do not interpret the mask or its numeric record codes as verified;
        no additional writes, credentials, renewal or background polling.
        """
        if lock_base_model(self.model) != "DL105":
            raise DLKLAPLocalError("Extended history probe is for DL105 only")
        return await self._request(
            "getDoorlockRecords",
            {"fetch_type": 15, "user_limit": 0, "sa_user_id": "local_1"},
            require_signature=True, allow_renewal=False,
        )

    async def get_state(self) -> dict[str, Any]:
        """Read identity, lock state, and running/battery metadata locally."""
        sysinfo: dict[str, Any] = {}
        # These two methods were verified against the target DL100 using the
        # restored local session. Keep setup/runtime polling on the proven set.
        status_info: dict[str, Any] = {}
        for method in ("getLockStatus", "getDeviceRunningInfo"):
            result = await self.request(method)
            self._merge_result(sysinfo, result)
            if method == "getLockStatus":
                self._merge_result(status_info, result)

        if not self._require_response_signature:
            sysinfo.setdefault("model", self.model)
        # Never enable writes from a response on an experimental entry.
        if lock_base_model(sysinfo.get("model", self.model)) not in VERIFIED_LOCK_MODELS:
            self._read_only = True
        if self.read_only:
            sysinfo.pop("lock_status", None)
            if "lock_status" in status_info:
                sysinfo["lock_status"] = status_info["lock_status"]
        sysinfo.setdefault("mic_type", "SMART.TAPOLOCK")
        return {"sysinfo": sysinfo}

    async def set_lock(self, locked: bool) -> None:
        """Set the physical bolt and verify the resulting lock state locally."""
        if self.read_only:
            if not self.experimental_control_enabled:
                raise DLKLAPLocalError(
                    "Complete lock status calibration first"
                )

            await self._set_experimental_lock(locked)
            return

        target_status = 0 if locked else 1
        action = "LOCK" if locked else "UNLOCK"

        _LOGGER.info(
            "DLKLAP %s requested for %s (starting sequence %s)",
            action,
            self.host,
            self._session.seq,
        )

        await self.request(
            "setLockStatus",
            {
                "lock_status": target_status,
                "sa_user_id": "local_1",
            },
        )

        # The independently device-verified DL100 implementation waits about
        # three seconds for the bolt motor before refreshing state. Give the
        # lock the same movement window, then allow a few short verification
        # retries for slower physical travel.
        await asyncio.sleep(3)

        last_status: int | None = None
        for attempt in range(3):
            result = await self.request("getLockStatus")
            status_info: dict[str, Any] = {}
            self._merge_result(status_info, result)

            raw_status = status_info.get("lock_status")
            try:
                last_status = int(raw_status) if raw_status is not None else None
            except (TypeError, ValueError):
                last_status = None

            _LOGGER.info(
                "DLKLAP %s verification %s/3 for %s: lock_status=%s sequence=%s",
                action,
                attempt + 1,
                self.host,
                last_status,
                self._session.seq,
            )

            if last_status == target_status:
                _LOGGER.info(
                    "DLKLAP %s verified for %s at sequence %s",
                    action,
                    self.host,
                    self._session.seq,
                )
                return

            if last_status in (3, 4):
                raise DLKLAPLocalError(
                    f"DLKLAP {action} command was acknowledged but the lock "
                    f"reported jammed state {last_status}"
                )

            if attempt < 2:
                await asyncio.sleep(2)

        if last_status is None:
            raise DLKLAPLocalError(
                f"DLKLAP {action} command was acknowledged but getLockStatus "
                "did not return a usable lock_status"
            )

        raise DLKLAPLocalError(
            f"DLKLAP {action} command was acknowledged but physical state "
            f"remained lock_status={last_status}"
        )


    async def _experimental_state(self) -> int | None:
        """Authenticate the target once before a command; renew the initial read if needed."""

        if not self.experimental_control_enabled:
            raise DLKLAPLocalError("Experimental control authorization changed")

        records: list[dict[str, Any]] = []
        status_info: dict[str, Any] = {}

        # DL110 status responses omit device identity (hardware report #8).
        # DL105 also uses device info when the status replies omit identity.
        methods = ["getLockStatus", "getDeviceRunningInfo"]
        if lock_base_model(self.model) == "DL110":
            methods.append("get_device_info")

        for method in methods:
            result = await self._request(
                method,
                require_signature=True,
                allow_renewal=(method == "getLockStatus"),
            )

            info: dict[str, Any] = {}
            self._merge_result(info, result)

            if method == "getLockStatus":
                status_info = info

            records.append(result)

            for key in ("device_info", "basic_info", "lock_info"):
                nested = result.get(key)

                if isinstance(nested, dict):
                    records.append(nested)

            reported_model = info.get("model")

            if (
                reported_model
                and lock_base_model(reported_model)
                != lock_base_model(self.model)
            ):
                raise DLKLAPLocalError(
                    "Experimental lock model verification failed"
                )

            if method == "getDeviceRunningInfo" and "get_device_info" not in methods:
                # Do not turn a conflicting identity into a fallback success.
                if not runtime_identity_matches(records, self.expected_device_id, self.expected_mac, require_evidence=False):
                    raise DLKLAPLocalError("Experimental lock identity mismatch")
                if not runtime_identity_matches(records, self.expected_device_id, self.expected_mac, require_evidence=True):
                    methods.append("get_device_info")

        if not runtime_identity_matches(
            records,
            self.expected_device_id,
            self.expected_mac,
            require_evidence=True,
        ):
            raise DLKLAPLocalError(
                "Experimental lock identity could not be verified"
            )

        return self._bolt_status(status_info)

    @staticmethod
    def _bolt_status(info: dict[str, Any]) -> int | None:
        value = info.get("lock_status")
        if type(value) is str and value in ("0", "1"):
            return int(value)
        if type(value) is int and 0 <= value <= 255:
            return value
        return None

    async def _read_command_status(self) -> int | None:
        """Verify the physical result using a signed read, not a second preflight."""
        result = await self._request("getLockStatus", require_signature=True, allow_renewal=False)
        info: dict[str, Any] = {}
        self._merge_result(info, result)
        return self._bolt_status(info)

    async def _set_experimental_lock(self, locked: bool) -> None:
        """Send at most one experimental command and verify the result."""

        async with self._experimental_command_lock:
            target = 0 if locked else 1
            sent = False
            self.experimental_last_result = "preflight"

            try:
                if not self.experimental_control_enabled:
                    raise DLKLAPLocalError(
                        "Experimental control is not authorized"
                    )

                current = await self._experimental_state()

                if current == target:
                    self.experimental_last_result = "already_in_position"
                    return

                if not self.experimental_control_enabled:
                    raise DLKLAPLocalError(
                        "Experimental control authorization changed"
                    )

                _LOGGER.info(
                    "%s local %s command requested",
                    lock_base_model(self.model),
                    "lock" if locked else "unlock",
                )

                sent = True

                await self._request(
                    "setLockStatus",
                    {
                        "lock_status": target,
                        "sa_user_id": "local_1",
                    },
                    experimental_target=target,
                    require_signature=True,
                    allow_renewal=False,
                )

                await asyncio.sleep(3)

                for attempt in range(3):
                    observed = await self._read_command_status()

                    if observed == target:
                        self.experimental_last_result = "verified"
                        _LOGGER.info(
                            "%s local command verified",
                            lock_base_model(self.model),
                        )
                        return

                    if attempt < 2:
                        await asyncio.sleep(2)

                raise DLKLAPLocalError(
                    "Experimental command was not confirmed by physical status"
                )

            except asyncio.CancelledError:
                self.experimental_last_result = (
                    "outcome_unknown" if sent else "preflight_failed"
                )
                raise

            except Exception as exc:
                self.experimental_last_result = (
                    "outcome_unknown" if sent else "preflight_failed"
                )

                _LOGGER.warning(
                    "%s local control failed (%s). "
                    "No automatic command replay. Report issue #8.",
                    lock_base_model(self.model),
                    self.experimental_last_result,
                )

                if isinstance(exc, DLKLAPLocalError):
                    raise

                raise DLKLAPLocalError(
                    "Experimental lock operation failed. "
                    "Check the physical bolt and report issue #8."
                ) from exc
