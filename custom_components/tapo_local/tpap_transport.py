"""Local TPAP SPAKE2+ transport, without modifying the shared kasa package.

Protocol reference: mihai-dinculescu/tapo (MIT), TPAP Rust implementation,
and rabilrbl/tapo-p110-ha (MIT). See THIRD_PARTY_TPAP.md.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESCCM, ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from ecdsa import NIST256p, ellipticcurve
from kasa.credentials import Credentials
from kasa.exceptions import AuthenticationError, KasaException
from kasa.transports.basetransport import BaseTransport
from kasa.protocols.smartprotocol import SmartProtocol
from kasa.protocols.smartcamprotocol import SmartCamProtocol
from yarl import URL

MAX_RESPONSE = 2 * 1024 * 1024
MAX_ITERATIONS = 100_000
M = bytes.fromhex("02886e2f97ace46e55ba9dd7242579f2993b64e16ef3dcab95afd497333d8fa12f")
N = bytes.fromhex("03d8bbd6c639c62937b04d997f38c3770719c629d7014d49a24b4f98baa1292b49")
ORDER = NIST256p.order
TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,128}\Z")
PREFIX = "tpap:"
# Explicitly negotiated algorithms; suite 1 remains P-256/SHA-256.
CIPHERS = {
    "aes_128_ccm": ("aes128", 16, AESCCM),
    "aes_256_ccm": ("aes256", 32, AESCCM),
    "chacha20_poly1305": ("chacha20", 32, ChaCha20Poly1305),
}
PASSCODE_TYPES = {"default_userpw": 0, "userpw": 2, "shared_token": 3}


def advertised_passcodes(raw: object, *, port: int, https: bool) -> set[int]:
    """Accept only explicitly advertised, recognized non-DAC modes."""
    if (not isinstance(raw, dict) or type(raw.get("tls", 0)) is not int
            or raw.get("tls", 0) not in ((1, 2) if https else (0,))
            or type(raw.get("port")) is not int or raw["port"] != port
            or type(raw.get("dac", 0)) is not int or raw.get("dac", 0) != 0
            or not isinstance(raw.get("pake"), list)
            or any(type(value) is not int for value in raw["pake"])):
        return set()
    return set(raw["pake"]) & set(PASSCODE_TYPES.values())



def encode_auth(credentials: Credentials, fingerprint: str | None = None, passcode_type: str = "userpw") -> str:
    # This is reversible authorization material, not a password hash.
    # Persist only in the existing private credentials store.
    return PREFIX + base64.b64encode(json.dumps(
        {"un": credentials.username, "pwd": credentials.password, "fingerprint": fingerprint, "passcode_type": passcode_type},
        separators=(",", ":"),
    ).encode()).decode()


def _auth_data(value: str | None) -> dict:
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return {}
    try:
        data = json.loads(base64.b64decode(value[len(PREFIX):], validate=True))
        if isinstance(data, dict) and isinstance(data.get("un"), str) and isinstance(data.get("pwd"), str):
            return data
    except (ValueError, TypeError, UnicodeError):
        pass
    return {}


def decode_auth(value: str | None) -> Credentials | None:
    data = _auth_data(value)
    return Credentials(data["un"], data["pwd"]) if data else None


def normalize_fingerprint(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip().replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid SHA-256 certificate fingerprint")
    return value


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _unb64(value: object, minimum: int, maximum: int) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((maximum + 2) // 3):
        raise ValueError("Invalid TPAP field")
    data = base64.b64decode(value, validate=True)
    if not minimum <= len(data) <= maximum:
        raise ValueError("Invalid TPAP field length")
    return data


def _hkdf(key: bytes, label: bytes, length: int, salt: bytes | None = None) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=label).derive(key)


def _point(value: bytes):
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), value)
    coordinates = key.public_numbers()
    return ellipticcurve.Point(NIST256p.curve, coordinates.x, coordinates.y, ORDER)


def _serialize(point) -> bytes:
    if point == ellipticcurve.INFINITY:
        raise ValueError("Invalid TPAP point")
    return ec.EllipticCurvePublicNumbers(point.x(), point.y(), ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def _transform(password: str, extra: object, camera: bool = False, *, passcode_type: str = "userpw") -> str:
    # Setup passcodes and shared tokens must be provided by the authorized user.
    # They are never inferred from an identifier or tried as a fallback.
    if extra is None and passcode_type != "userpw":
        return password
    if extra is None and camera:
        return hashlib.md5(password.encode(), usedforsecurity=False).hexdigest()
    if not isinstance(extra, dict):
        raise ValueError("Unsupported TPAP password transform")
    params = extra.get("params")
    if not isinstance(params, dict):
        raise ValueError("Invalid TPAP password transform")
    if extra.get("type") == "password_sha_with_salt":
        name = params.get("sha_name")
        if type(name) is not int or name not in (0, 1):
            raise ValueError("Unsupported TPAP salted password name")
        salt = _unb64(params.get("sha_salt"), 1, 128).decode("utf-8")
        return hashlib.sha256((("admin" if name == 0 else "user") + salt + password).encode()).hexdigest()
    if extra.get("type") != "password_shadow":
        raise ValueError("Unsupported TPAP password transform")
    kind = params.get("passwd_id")
    if type(kind) is not int:
        raise ValueError("Invalid TPAP password transform")
    if kind == 2:
        return hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest()
    if kind == 4:
        return password
    if kind == 1:
        from passlib.hash import md5_crypt
        prefix = params.get("passwd_prefix")
        if not isinstance(prefix, str) or not re.fullmatch(r"\$1\$[./A-Za-z0-9]{1,8}\$?", prefix):
            raise ValueError("Invalid TPAP password salt")
        return md5_crypt.using(salt=prefix.split("$")[2]).hash(password)
    if kind == 5:
        from passlib.hash import sha256_crypt
        salt = params.get("passwd_salt")
        rounds = params.get("passwd_rounds", 5000)
        if (not isinstance(salt, str) or not re.fullmatch(r"[./A-Za-z0-9]{1,16}", salt)
                or type(rounds) is not int or not 1000 <= rounds <= MAX_ITERATIONS):
            raise ValueError("Invalid TPAP password salt or rounds")
        result = sha256_crypt.using(salt=salt, rounds=rounds).hash(password)
        return result.replace("$5$rounds=5000$", "$5$", 1) if rounds == 5000 else result
    raise ValueError("Unsupported TPAP password transform")


def _proof(password: str, user_random: bytes, register: dict, camera: bool = False, *, scalar=None, passcode_type: str = "userpw"):
    if type(register.get("cipher_suites")) is not int or register["cipher_suites"] != 1 or not isinstance(register.get("encryption"), str) or register["encryption"] not in CIPHERS:
        raise ValueError("Unsupported TPAP cipher suite")
    iters = register.get("iterations")
    if type(iters) is not int or not 1 <= iters <= MAX_ITERATIONS:
        raise ValueError("Invalid TPAP PBKDF2 iterations")
    salt = _unb64(register.get("dev_salt"), 1, 128)
    dev_random = _unb64(register.get("dev_random"), 32, 32)
    peer = _point(_unb64(register.get("dev_share"), 33, 65))
    password = _transform(password, register.get("extra_crypt"), camera, passcode_type=passcode_type)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iters, 80)
    w0 = int.from_bytes(derived[:40], "big") % ORDER
    w1 = int.from_bytes(derived[40:], "big") % ORDER
    x = scalar if scalar is not None else secrets.randbelow(ORDER - 1) + 1
    m, n = _point(M), _point(N)
    share = x * NIST256p.generator + w0 * m
    unmasked = peer + -(w0 * n)
    if not w0 or not w1 or unmasked == ellipticcurve.INFINITY:
        raise ValueError("Invalid TPAP secret")
    share_bytes, peer_bytes = _serialize(share), _serialize(peer)
    fields = (
        hashlib.sha256(b"PAKE V1" + user_random + dev_random).digest(),
        b"", b"", _serialize(m), _serialize(n), share_bytes, peer_bytes,
        _serialize(x * unmasked), _serialize(w1 * unmasked), w0.to_bytes(32, "big"),
    )
    transcript = b"".join(len(field).to_bytes(8, "little") + field for field in fields)
    main = hashlib.sha256(transcript).digest()
    confirms = _hkdf(main, b"ConfirmationKeys", 64)
    shared = _hkdf(main, b"SharedKey", 32)
    return share_bytes, hmac.digest(confirms[:32], peer_bytes, "sha256"), hmac.digest(confirms[32:], share_bytes, "sha256"), shared


def validate_announcement(raw: object, *, port: int, https: bool) -> bool:
    """Whether the account-password mode is explicitly supported."""
    return 2 in advertised_passcodes(raw, port=port, https=https)


class TpapProtocol(SmartProtocol):
    """Do not replay a command after an ambiguous transport failure."""

    async def query(self, request, retry_count=0):
        return await super().query(request, retry_count=0)


class TpapCameraProtocol(SmartCamProtocol):
    """Keep the native camera request dialect while preventing replay."""

    async def query(self, request, retry_count=0):
        return await super().query(request, retry_count=0)


class TpapTransport(BaseTransport):
    """TPAP explicit-credential transport using negotiated authenticated encryption.

    Failure after a request is sent is not automatically retried: a write
    may have taken effect. Login failures never cycle credentials.
    """

    def __init__(self, *, config, camera: bool = False, fingerprint: str | None = None, passcode_type: str | None = None):
        super().__init__(config=config)
        self._credentials = config.credentials or decode_auth(config.credentials_hash)
        self._camera = camera
        self._passcode_type = passcode_type if passcode_type is not None else _auth_data(config.credentials_hash).get("passcode_type", "userpw")
        if not isinstance(self._passcode_type, str) or self._passcode_type not in PASSCODE_TYPES:
            raise ValueError("Unsupported TPAP passcode type")
        self._cipher_type = "aes_128_ccm"
        self._fingerprint = normalize_fingerprint(fingerprint or _auth_data(config.credentials_hash).get("fingerprint"))
        self._tls = aiohttp.Fingerprint(bytes.fromhex(self._fingerprint)) if self._fingerprint else True
        self._https = bool(config.connection_type.https)
        self._base = URL.build(scheme="https" if self._https else "http", host=config.host, port=self._port)
        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()
        self._token = None
        self._key = None
        self._nonce = None
        self._seq = 0
        self._expiry = 0.0
        self._blocked_until = 0.0

    @property
    def default_port(self) -> int:
        return 443 if self._config.connection_type.https else 80

    @property
    def credentials_hash(self) -> str | None:
        return encode_auth(self._credentials, self._fingerprint, self._passcode_type) if self._credentials else None

    async def _post(self, url: URL, body: bytes, content_type: str) -> bytes:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout),
                                                  trust_env=False, cookie_jar=aiohttp.DummyCookieJar())
        try:
            async with self._session.post(url, data=body, headers={"Content-Type": content_type},
                                          allow_redirects=False, ssl=self._tls) as resp:
                if resp.status != 200:
                    raise KasaException(f"TPAP HTTP status {resp.status}")
                data = await resp.content.read(MAX_RESPONSE + 1)
                # StreamReader.read(n) can return a partial chunk.
                while len(data) <= MAX_RESPONSE and not resp.content.at_eof():
                    data += await resp.content.read(min(65536, MAX_RESPONSE + 1 - len(data)))
                if len(data) > MAX_RESPONSE:
                    raise KasaException("Oversized TPAP response")
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise KasaException("TPAP local request failed") from None

    async def _login(self, params: dict, *, auth: bool = False) -> dict:
        raw = await self._post(self._base, json.dumps({"method": "login", "params": params}).encode(),
                               "application/json")
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or type(data.get("error_code")) is not int:
                raise ValueError
            if data["error_code"] != 0:
                if auth:
                    self._blocked_until = time.monotonic() + 600
                    raise AuthenticationError("TPAP authentication rejected")
                raise KasaException("TPAP discovery rejected")
            if not isinstance(data.get("result"), dict):
                raise ValueError
            return data["result"]
        except (ValueError, TypeError):
            raise KasaException("Invalid TPAP login response") from None

    async def _handshake(self):
        if (not self._credentials or not self._credentials.password
                or (self._passcode_type == "userpw" and not self._credentials.username)):
            raise AuthenticationError("TPAP requires authorized credentials for the selected mode")
        if time.monotonic() < self._blocked_until:
            raise AuthenticationError("TPAP authentication cooldown")
        # The credential-free announcement is authoritative; never send a
        # password proof for a downgraded or unknown authentication mode.
        if self._https and self._camera and self._passcode_type == "userpw":
            # Cameras do not always answer the discovery RPC. The endpoint was
            # selected from explicit TPAP metadata; TLS must authenticate its
            # certificate (system trust or a user-supplied fingerprint).
            discover = {}
        else:
            discover = await self._login({"sub_method": "discover"})
            if PASSCODE_TYPES[self._passcode_type] not in advertised_passcodes(
                    discover.get("tpap"), port=self._port, https=self._https):
                raise KasaException("Unsupported TPAP announcement or attestation mode")
        owner = discover.get("owner")
        if self._passcode_type == "userpw" and owner and (not isinstance(owner, str) or not hmac.compare_digest(
                owner.lower(), hashlib.md5(self._credentials.username.encode(), usedforsecurity=False).hexdigest())):
            raise AuthenticationError("TPAP owner account mismatch")
        random = secrets.token_bytes(32)
        reg = await self._login({
            "sub_method": "pake_register", "username": hashlib.md5(b"admin", usedforsecurity=False).hexdigest(),
            "user_random": _b64(random), "cipher_suites": [1], "encryption": list(CIPHERS),
            "passcode_type": self._passcode_type,
        }, auth=True)
        try:
            share, confirm, expected, shared = await asyncio.to_thread(
                _proof, self._credentials.password, random, reg, self._camera, passcode_type=self._passcode_type)
        except (ValueError, TypeError, ArithmeticError):
            raise KasaException("Invalid or unsupported TPAP registration") from None
        # A failed or lost proof must never be replayed on the same poll.
        self._blocked_until = time.monotonic() + 600
        result = await self._login({"sub_method": "pake_share", "user_share": _b64(share),
                                    "user_confirm": _b64(confirm)}, auth=True)
        try:
            if not hmac.compare_digest(_unb64(result.get("dev_confirm"), 32, 32), expected):
                raise ValueError
            token = result.get("stok") or result.get("sessionId")
            seq = result.get("start_seq")
            if not isinstance(token, str) or not TOKEN.fullmatch(token) or type(seq) is not int or not -(2**31) <= seq < 2**31:
                raise ValueError
        except (ValueError, TypeError):
            raise AuthenticationError("TPAP device confirmation invalid") from None
        self._cipher_type = reg["encryption"]
        label, key_length, _ = CIPHERS[self._cipher_type]
        self._key = _hkdf(shared, f"tp-kdf-info-{label}-key".encode(), key_length,
                          f"tp-kdf-salt-{label}-key".encode())
        self._nonce = _hkdf(shared, f"tp-kdf-info-{label}-iv".encode(), 12,
                            f"tp-kdf-salt-{label}-iv".encode())
        self._token, self._seq = token, seq & 0xFFFFFFFF
        self._expiry = time.monotonic() + 23 * 3600
        self._blocked_until = 0.0

    async def send(self, request: str) -> dict:
        async with self._lock:
            if not self._token or time.monotonic() >= self._expiry or self._seq >= 0xFFFFFFFF:
                await self._handshake()
            seq = self._seq.to_bytes(4, "big")
            self._seq += 1
            nonce = self._nonce[:8] + seq
            cipher = CIPHERS[self._cipher_type][2](self._key)
            try:
                raw = await self._post(self._base / f"stok={self._token}" / "ds",
                                       seq + cipher.encrypt(nonce, request.encode(), None),
                                       "application/octet-stream")
                if len(raw) < 20 or raw[:4] != seq:
                    raise ValueError
                response = json.loads(cipher.decrypt(nonce, raw[4:], None))
                if not isinstance(response, dict):
                    raise ValueError
                return response
            except asyncio.CancelledError:
                self._token = None
                raise
            except Exception:
                self._token = None
                # KasaException (not RetryableError) prevents physical writes
                # being silently replayed by python-kasa.
                raise KasaException("TPAP request failed; outcome unknown") from None

    async def reset(self) -> None:
        self._token = self._key = self._nonce = None
        self._expiry = 0

    async def close(self) -> None:
        await self.reset()
        if self._session is not None:
            await self._session.close()
            self._session = None
