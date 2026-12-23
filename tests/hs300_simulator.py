"""Loopback HS300 that speaks TP-Link's XOR, KLAP v2 and TDP protocols.

It is built from python-kasa's own cryptography, but answers over real sockets
so tests cover the whole connection rather than mocked library calls. The
identity below is invented; it does not belong to a real device.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import secrets
from typing import Any

from aiohttp import web
from kasa.credentials import Credentials
from kasa.transports.klaptransport import KlapEncryptionSession, KlapTransportV2

HOST = "127.0.0.1"
MAC = "02:00:5E:10:EE:72"
DEVICE_ID = "8006" + "A1" * 18
USERNAME = "owner@example.invalid"
PASSWORD = "correct-password"


def auth_hash(username: str = USERNAME, password: str = PASSWORD) -> bytes:
    return KlapTransportV2.generate_auth_hash(Credentials(username, password))


def _xor(data: bytes, *, decrypt: bool) -> bytes:
    key, out = 171, bytearray()
    for value in data:
        result = value ^ key
        key = value if decrypt else result
        out.append(result)
    return bytes(out)


class SimulatedHS300:
    """One six-outlet strip whose interfaces can be opened and closed."""

    def __init__(self, mac: str = MAC) -> None:
        self.mac = mac
        self.family = "IOT.SMARTPLUGSWITCH"
        self.encryption = "KLAP"
        self.relays = [0] * 6
        self.klap_port = 0
        self.klap_queries = 0
        self.failed_logins = 0
        self._xor_server: asyncio.Server | None = None
        self._xor_writers: set[asyncio.StreamWriter] = set()
        self._runner: web.AppRunner | None = None
        self._tdp: asyncio.DatagramTransport | None = None
        self._handshake: tuple[bytes, bytes] | None = None
        self._session: KlapEncryptionSession | None = None

    @property
    def child_ids(self) -> list[str]:
        return [f"{DEVICE_ID}{index:02d}" for index in range(6)]

    def sysinfo(self) -> dict[str, Any]:
        return {
            "alias": "TP-LINK_Power Strip_EE72",
            "child_num": 6,
            "children": [
                {
                    "alias": f"Outlet {index + 1}",
                    "id": child_id,
                    "next_action": {"type": -1},
                    "on_time": 60 if self.relays[index] else 0,
                    "state": self.relays[index],
                }
                for index, child_id in enumerate(self.child_ids)
            ],
            "deviceId": DEVICE_ID,
            "err_code": 0,
            "feature": "TIM:ENE",
            "hwId": "0" * 32,
            "hw_ver": "2.0",
            "latitude_i": 0,
            "led_off": 0,
            "longitude_i": 0,
            "mac": self.mac,
            "mic_type": self.family,
            "model": "HS300(US)",
            "oemId": "0" * 32,
            "rssi": -50,
            "status": "new",
            "sw_ver": "1.1.2 Build 241220 Rel.171333",
            "updating": 0,
        }

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        """Answer one IOT query like firmware, including unknown modules."""
        request = copy.deepcopy(request)
        context = request.pop("context", {}).get("child_ids")
        response: dict[str, Any] = {}
        for module, methods in request.items():
            answers = response.setdefault(module, {})
            for method, params in (methods or {}).items():
                if (module, method) == ("system", "get_sysinfo"):
                    answers[method] = self.sysinfo()
                elif (module, method) == ("system", "set_relay_state"):
                    for child_id in context or self.child_ids:
                        self.relays[self.child_ids.index(child_id)] = params["state"]
                    answers[method] = {"err_code": 0}
                elif (module, method) == ("emeter", "get_realtime"):
                    answers[method] = {
                        "current_ma": 500, "err_code": 0, "power_mw": 60000,
                        "total_wh": 1234, "voltage_mv": 120000,
                    }
                elif (module, method) == ("emeter", "get_daystat"):
                    answers[method] = {"day_list": [], "err_code": 0}
                elif (module, method) == ("emeter", "get_monthstat"):
                    answers[method] = {"month_list": [], "err_code": 0}
                elif (module, method) == ("time", "get_time"):
                    answers[method] = {
                        "err_code": 0, "year": 2026, "month": 12, "mday": 23,
                        "hour": 12, "min": 0, "sec": 0,
                    }
                elif (module, method) == ("cnCloud", "get_info"):
                    answers[method] = {
                        "binded": 1, "cld_connection": 0, "err_code": 0,
                        "fwDlPage": "", "fwNotifyType": -1, "illegalType": 0,
                        "server": "", "stopConnect": 0, "tcspInfo": "",
                        "tcspStatus": 0, "username": "",
                    }
                elif (module, method) == ("time", "get_timezone"):
                    answers[method] = {"err_code": 0, "index": 18}
                else:
                    answers[method] = {"err_code": -1, "err_msg": "module not support"}
        return response

    # Legacy XOR on TCP 9999 -------------------------------------------------
    async def start_xor(self) -> None:
        self._xor_server = await asyncio.start_server(self._serve_xor, HOST, 9999)

    async def _serve_xor(self, reader, writer) -> None:
        self._xor_writers.add(writer)
        try:
            while True:
                length = int.from_bytes(await reader.readexactly(4), "big")
                request = _xor(await reader.readexactly(length), decrypt=True)
                body = _xor(
                    json.dumps(self.answer(json.loads(request))).encode(),
                    decrypt=False,
                )
                writer.write(len(body).to_bytes(4, "big") + body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._xor_writers.discard(writer)
            writer.close()

    async def stop_xor(self) -> None:
        if self._xor_server is None:
            return
        self._xor_server.close()
        for writer in list(self._xor_writers):
            writer.close()
        await asyncio.sleep(0.05)
        self._xor_server = None

    # KLAP v2 over HTTP ------------------------------------------------------
    async def start_klap(self) -> None:
        app = web.Application()
        app.router.add_post("/app/handshake1", self._handshake1)
        app.router.add_post("/app/handshake2", self._handshake2)
        app.router.add_post("/app/request", self._request)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, HOST, 0)
        await site.start()
        self.klap_port = self._runner.addresses[0][1]

    async def _handshake1(self, request: web.Request) -> web.Response:
        local_seed, remote_seed = await request.read(), secrets.token_bytes(16)
        self._handshake = (local_seed, remote_seed)
        digest = hashlib.sha256(local_seed + remote_seed + auth_hash()).digest()
        response = web.Response(body=remote_seed + digest)
        response.set_cookie("TP_SESSIONID", secrets.token_hex(16))
        return response

    async def _handshake2(self, request: web.Request) -> web.Response:
        local_seed, remote_seed = self._handshake
        expected = hashlib.sha256(remote_seed + local_seed + auth_hash()).digest()
        if await request.read() != expected:
            self.failed_logins += 1
            return web.Response(status=403)
        self._session = KlapEncryptionSession(local_seed, remote_seed, auth_hash())
        return web.Response()

    async def _request(self, request: web.Request) -> web.Response:
        if self._session is None:
            return web.Response(status=403)
        sequence = int(request.query["seq"])
        self._session._seq = sequence
        self._session._generate_cipher()
        query = json.loads(self._session.decrypt(await request.read()))
        self.klap_queries += 1
        self._session._seq = sequence - 1  # encrypt() advances it to `sequence`
        body, _ = self._session.encrypt(json.dumps(self.answer(query)))
        return web.Response(body=body)

    # TDP discovery on UDP 20002 ----------------------------------------------
    async def start_discovery(self) -> None:
        device = self

        class Responder(asyncio.DatagramProtocol):
            def connection_made(self, transport) -> None:
                self.transport = transport

            def datagram_received(self, data, addr) -> None:
                self.transport.sendto(
                    bytes(16) + json.dumps(
                        {"error_code": 0, "result": device.discovery()}
                    ).encode(),
                    addr,
                )

        self._tdp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            Responder, local_addr=(HOST, 20002)
        )

    def discovery(self) -> dict[str, Any]:
        """Return a discovery reply; its hashed ID differs from sysinfo."""
        return {
            "device_id": hashlib.md5(DEVICE_ID.encode()).hexdigest(),
            "device_model": "HS300(US)",
            "device_type": self.family,
            "ip": HOST,
            "mac": self.mac.replace(":", "-"),
            "mgt_encrypt_schm": {
                "encrypt_type": self.encryption,
                "http_port": self.klap_port or 80,
                "is_support_https": False,
                "lv": 2,
            },
        }

    async def close(self) -> None:
        await self.stop_xor()
        if self._tdp is not None:
            self._tdp.close()
        if self._runner is not None:
            await self._runner.cleanup()
