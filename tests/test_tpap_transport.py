"""Exercise the real TPAP wire handshake with an independent verifier."""
import base64
import hashlib
import hmac
import json
import ssl
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

import test_kasa_backend  # registers the dependency-only package
from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESCCM, ChaCha20Poly1305
from ecdsa import NIST256p, VerifyingKey
from kasa import Credentials
from kasa.exceptions import AuthenticationError, KasaException

from custom_components.tapo_local import kasa_backend as backend
from custom_components.tapo_local import tpap_transport as tpap


def b64(value):
    return base64.b64encode(value).decode()


def point(value):
    return VerifyingKey.from_string(value, curve=NIST256p).pubkey.point


def encode(point):
    return b"\x04" + int(point.x()).to_bytes(32, "big") + int(point.y()).to_bytes(32, "big")


def hkdf(key, label, length, salt=b""):
    prk = hmac.digest(salt, key, "sha256")
    result = previous = b""
    for index in range(1, (length + 31) // 32 + 1):
        previous = hmac.digest(prk, previous + label + bytes([index]), "sha256")
        result += previous
    return result[:length]


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.commands = []
        self.bad_confirmation = False
        self.bad_sequence = False
        self.dac = 0
        self.pake = [2]
        self.encryption = "aes_128_ccm"
        self.passcode_type = "userpw"
        self.extra_crypt = {"type": "password_shadow", "params": {"passwd_id": 4}}
        self.smart_mode = False
        self.device_on = False
        self.m, self.n = point(tpap.M), point(tpap.N)
        self.salt = b"0123456789abcdef"
        self.dev_random = bytes(range(32))
        self.y = 123456789
        w = hashlib.pbkdf2_hmac("sha256", b"test-password", self.salt, 1000, 80)
        self.w0, self.w1 = (int.from_bytes(w[i:i+40], "big") % NIST256p.order for i in (0, 40))
        self.Y = self.y * NIST256p.generator + self.w0 * self.n

        app = web.Application()
        app.router.add_post("/", self.login)
        app.router.add_post("/stok=fixture-token/ds", self.command)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        self.app = app
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self.runner.cleanup)

    def transport(self, password="test-password", stored=None, passcode_type=None):
        config = backend.kasa_device_config("127.0.0.1", device_family="SMART.TAPOPLUG",
                                            encryption_type="AES", http_port=self.port,
                                            username="owner@example.invalid" if stored is None else None,
                                            password=password if stored is None else None,
                                            credentials_hash=stored)
        config.port_override = self.port
        transport = tpap.TpapTransport(config=config, passcode_type=passcode_type)
        self.addAsyncCleanup(transport.close)
        return transport

    async def login(self, request):
        data = await request.json()
        params = data["params"]
        self.requests.append(params)
        method = params["sub_method"]
        if method == "discover":
            result = {"tpap": {"port": int(request.host.rsplit(":", 1)[1]), "tls": int(request.secure), "pake": self.pake, "dac": self.dac}}
        elif method == "pake_register":
            self.assertEqual(params["passcode_type"], self.passcode_type)
            self.assertIn(self.encryption, params["encryption"])
            self.context = hashlib.sha256(b"PAKE V1" + base64.b64decode(params["user_random"]) + self.dev_random).digest()
            result = {"dev_random": b64(self.dev_random), "dev_salt": b64(self.salt),
                      "dev_share": b64(encode(self.Y)), "cipher_suites": 1,
                      "iterations": 1000, "encryption": self.encryption,
                      "extra_crypt": self.extra_crypt}
        elif method == "pake_share":
            X = point(base64.b64decode(params["user_share"]))
            Z = self.y * (X + -(self.w0 * self.m))
            V = (self.y * self.w1 % NIST256p.order) * NIST256p.generator
            fields = [self.context, b"", b"", encode(self.m), encode(self.n), encode(X), encode(self.Y),
                      encode(Z), encode(V), self.w0.to_bytes(32, "big")]
            main = hashlib.sha256(b"".join(len(field).to_bytes(8, "little") + field for field in fields)).digest()
            keys = hkdf(main, b"ConfirmationKeys", 64)
            if not hmac.compare_digest(base64.b64decode(params["user_confirm"]), hmac.digest(keys[:32], encode(self.Y), "sha256")):
                return web.json_response({"error_code": -1})
            shared = hkdf(main, b"SharedKey", 32)
            label, size = {"aes_128_ccm": ("aes128", 16), "aes_256_ccm": ("aes256", 32),
                           "chacha20_poly1305": ("chacha20", 32)}[self.encryption]
            self.key = hkdf(shared, f"tp-kdf-info-{label}-key".encode(), size, f"tp-kdf-salt-{label}-key".encode())
            self.iv = hkdf(shared, f"tp-kdf-info-{label}-iv".encode(), 12, f"tp-kdf-salt-{label}-iv".encode())
            proof = hmac.digest(keys[32:], encode(X), "sha256")
            result = {"dev_confirm": b64(bytes(32) if self.bad_confirmation else proof),
                      "stok": "fixture-token", "start_seq": 42}
        else:
            raise AssertionError(method)
        return web.json_response({"error_code": 0, "result": result})

    async def command(self, request):
        raw = await request.read()
        seq = raw[:4]
        nonce = self.iv[:8] + seq
        cipher = ChaCha20Poly1305(self.key) if self.encryption == "chacha20_poly1305" else AESCCM(self.key)
        self.commands.append(json.loads(cipher.decrypt(nonce, raw[4:], None)))
        if self.smart_mode:
            message = self.commands[-1]
            def result_for(item):
                method = item["method"]
                if method == "component_nego":
                    result = {"component_list": [{"id":"device","ver_code":1}]}
                elif method == "get_device_info":
                    result = {"device_id":"fixture-tpap-id", "model":"P110", "type":"SMART.TAPOPLUG",
                              "nickname":b64(b"Fixture plug"), "mac":"AA-BB-CC-DD-EE-FF", "device_on":self.device_on,
                              "fw_ver":"1.0.0 Build 1", "hw_ver":"1.0", "rssi":-45,
                              "ip":"127.0.0.1", "signal_level":3, "on_time":0}
                elif method == "set_device_info":
                    self.device_on = item["params"]["device_on"]
                    result = {}
                else:
                    result = {}
                return {"method":method,"error_code":0,"result":result}
            if message["method"] == "multipleRequest":
                response = {"error_code":0,"result":{"responses":[result_for(item) for item in message["params"]["requests"]]}}
            else:
                response = result_for(message)
            clear = json.dumps(response).encode()
        else:
            clear = b'{"error_code":0,"result":{"device_on":true}}'
        answer = cipher.encrypt(nonce, clear, None)
        if self.bad_sequence:
            seq = bytes(4)
        return web.Response(body=seq+answer)

    async def test_real_handshake_and_authenticated_encrypted_commands(self):
        transport = self.transport()
        result = await transport.send('{"method":"get_device_info"}')
        self.assertTrue(result["result"]["device_on"])
        await transport.send('{"method":"set_device_info","params":{"device_on":true}}')
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(len(self.commands), 2)
        self.assertNotIn("test-password", json.dumps(self.requests))

    async def test_all_message_ciphers(self):
        for encryption in ("aes_128_ccm", "aes_256_ccm", "chacha20_poly1305"):
            with self.subTest(encryption=encryption):
                self.encryption = encryption
                transport = self.transport()
                self.assertEqual((await transport.send('{"method":"get_device_info"}'))["error_code"], 0)
                await transport.send('{"method":"set_device_info"}')
        self.assertEqual(len(self.commands), 6)

    async def test_mixed_advertisement_keeps_account_mode(self):
        self.pake = [0, 2, 3]
        self.assertEqual((await self.transport().send('{"method":"get_device_info"}'))["error_code"], 0)
        self.assertEqual(self.requests[1]["passcode_type"], "userpw")

    async def test_explicit_passcode_modes_and_private_storage(self):
        self.extra_crypt = None
        for code, mode in ((0, "default_userpw"), (3, "shared_token")):
            with self.subTest(mode=mode):
                self.pake = [code]
                self.passcode_type = mode
                t = self.transport(passcode_type=mode)
                self.assertEqual((await t.send('{"method":"get_device_info"}'))["error_code"], 0)
                restored = self.transport(stored=t.credentials_hash)
                self.assertEqual((await restored.send('{"method":"get_device_info"}'))["error_code"], 0)

    async def test_no_automatic_fallback_to_setup_mode(self):
        self.pake = [0]
        with self.assertRaises(KasaException):
            await self.transport().send('{"method":"get_device_info"}')
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.commands)

    async def test_backend_exposes_and_controls_native_plug(self):
        self.smart_mode = True
        device = backend.KasaLocalDevice("127.0.0.1", device_family="SMART.TAPOPLUG",
                                         encryption_type="TPAP", http_port=self.port,
                                         username="owner@example.invalid", password="test-password")
        self.addAsyncCleanup(device.async_disconnect)
        native = await device.async_connect()
        self.assertEqual(native.device_id, "fixture-tpap-id")
        self.assertFalse(native.is_on)
        await device.set_feature("state", True)
        self.assertTrue(self.device_on)
        await device.get_state()
        self.assertTrue(native.is_on)

    async def test_reloaded_private_authorization(self):
        value = tpap.encode_auth(Credentials("owner@example.invalid", "test-password"))
        result = await self.transport(stored=value).send('{"method":"get_device_info"}')
        self.assertEqual(result["error_code"], 0)

    async def test_tls_certificate_pin_is_required_for_private_certificate(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "TPAP fixture")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
                .sign(key, hashes.SHA256()))
        with tempfile.TemporaryDirectory() as directory:
            certfile, keyfile = Path(directory) / "cert.pem", Path(directory) / "key.pem"
            certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certfile, keyfile)
            site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=context)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            def make(pin):
                config = backend.kasa_device_config("127.0.0.1", device_family="SMART.TAPOPLUG",
                    encryption_type="AES", https=True, http_port=port,
                    username="owner@example.invalid", password="test-password")
                config.port_override = port
                transport = tpap.TpapTransport(config=config, fingerprint=pin)
                self.addAsyncCleanup(transport.close)
                return transport
            for pin in (None, "0" * 64):
                with self.assertRaises(KasaException):
                    await make(pin).send('{"method":"get_device_info"}')
            self.assertFalse(self.requests)
            result = await make(cert.fingerprint(hashes.SHA256()).hex()).send('{"method":"get_device_info"}')
            self.assertEqual(result["error_code"], 0)

    async def test_wrong_password_cools_down(self):
        transport = self.transport(password="incorrect")
        for _ in range(2):
            with self.assertRaises(AuthenticationError):
                await transport.send('{"method":"get_device_info"}')
        self.assertEqual(len(self.requests), 3)
        self.assertFalse(self.commands)

    async def test_bad_confirmation_never_sends_command(self):
        self.bad_confirmation = True
        with self.assertRaises(AuthenticationError):
            await self.transport().send('{"method":"get_device_info"}')
        self.assertFalse(self.commands)

    async def test_unknown_attestation_never_sends_proof(self):
        self.dac = 1
        with self.assertRaises(KasaException):
            await self.transport().send('{"method":"get_device_info"}')
        self.assertEqual(len(self.requests), 1)

    async def test_wrong_sequence_never_replays_write(self):
        self.bad_sequence = True
        protocol = tpap.TpapProtocol(transport=self.transport())
        with self.assertRaises(KasaException):
            await protocol.query({"set_device_info": {"device_on": True}})
        self.assertEqual(len(self.commands), 1)


class KnownAnswers(unittest.TestCase):
    def test_salted_sha256_password(self):
        fixture = {"type": "password_sha_with_salt", "params": {"sha_name": 1, "sha_salt": b64(b"test-salt")}}
        self.assertEqual(tpap._transform("test-password", fixture),
                         hashlib.sha256(b"usertest-salttest-password").hexdigest())
        fixture["params"]["sha_name"] = 2
        with self.assertRaises(ValueError):
            tpap._transform("test-password", fixture)

    def test_invalid_cipher_rejected_before_proof(self):
        for value in ("unknown", [], None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                tpap._proof("test-password", bytes(32), {"cipher_suites": 1, "encryption": value})


    def test_sha256_shadow(self):
        extra = {"type":"password_shadow","params":{"passwd_id":5,"passwd_salt":"SanLv2iJ5eS/8F85","passwd_rounds":5000}}
        self.assertEqual(tpap._transform("hunter2", extra),
                         "$5$SanLv2iJ5eS/8F85$bpyBLtYAtKvh8tnNopK6r.tH3KYe39JLToe4minczu6")

    def test_ccm_reference_vector(self):
        shared = bytes(range(32))
        key = tpap._hkdf(shared, b"tp-kdf-info-aes128-key", 16, b"tp-kdf-salt-aes128-key")
        iv = tpap._hkdf(shared, b"tp-kdf-info-aes128-iv", 12, b"tp-kdf-salt-aes128-iv")
        seq = bytes.fromhex("01020304")
        result = seq + AESCCM(key).encrypt(iv[:8]+seq, b'{"method":"get_device_info"}', None)
        self.assertEqual(result.hex(), "01020304c0331c1c36a5df4ce0c68e5a27b2667ebf842dc994a3fd24b9e860a60fab76d4b66b9b669d95cca10c012f13")
