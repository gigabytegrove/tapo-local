"""Targeted local TDP discovery for non-XOR identification."""

from __future__ import annotations

import asyncio
import binascii
import json
import os
import socket
import struct
import time
from typing import Any

from .const import SUPPORTED_SMART_FAMILIES

DISCOVERY_SUPPORTED = "supported"

_TDP_DISCOVERY_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAsQHlvpg/kSyR9zerchtW
gUWwaR64Z9AT0fLV1Btw4fSdzkAaZ89dexQDi9z4Y8iaGJ6EZtxskKhh+PSVGErf
SMzdFAy8qS30DVjBOH9nkGwFUBjpkGHgevJ4WQ4Y/b9xegORZNxvKzexph14x8aO
TEvSu37Cz1qklT9PktrZqoHLGIOiaze5qjE5Ki+A6jSutXxWnCV8SNR/EUYX4hI3
MgSK3Rt1XjuUqVEvUKR1538doPIaBc+P1ugKjB/vGOMBQ0R+zwZX4jpMYzRr69yN
jJ+W56LcIquUBIVezxEWXesMHkvraLj7la2TZ2pUiQIyo/oMvrc/0xR6JHa3U1Cl
DQIDAQAB
-----END PUBLIC KEY-----
"""

TDP_PORTS = (20002, 20004)
TDP_TIMEOUT = 1.5
TDP_ATTEMPTS = 4
TDP_RETRY_DELAY = 0.35


def smart_connection_from_discovery(
    discovery: dict[str, Any],
) -> dict[str, Any] | None:
    """Return an explicit supported SMART connection from targeted TDP data."""
    family = str(discovery.get("device_type") or "")
    if family not in SUPPORTED_SMART_FAMILIES:
        return None

    scheme = discovery.get("mgt_encrypt_schm")
    tpap = discovery.get("tpap")
    # TPAP can be announced alongside legacy transport metadata. Do not
    # downgrade such a device to KLAP/AES.
    if isinstance(tpap, dict):
        port = tpap.get("port")
        tls = tpap.get("tls", 0)
        if (not family.startswith("SMART.")
                or type(port) is not int or not 1 <= port <= 65535
                or type(tls) is not int or tls not in (0, 1, 2)
                or type(tpap.get("dac", 0)) is not int or tpap.get("dac", 0) != 0
                or not isinstance(tpap.get("pake"), list)
                or any(type(mode) is not int for mode in tpap["pake"])
                or not {0, 2, 3}.intersection(tpap["pake"])):
            return None
        if family in {"SMART.IPCAMERA", "SMART.TAPODOORBELL"} and tls == 0:
            return None
        return {"device_family": family, "encryption_type": "TPAP",
                "login_version": None, "https": tls != 0, "http_port": port}
    if not isinstance(scheme, dict):
        return None

    encryption = str(scheme.get("encrypt_type") or "").upper()
    if encryption == "TPAP":
        if (not family.startswith("SMART.")
                or type(scheme.get("is_support_https", False)) is not bool):
            return None
        https = scheme.get("is_support_https", False)
        if family in {"SMART.IPCAMERA", "SMART.TAPODOORBELL"} and not https:
            return None
        port = scheme.get("http_port", 443 if https else 80)
        if type(port) is not int or not 1 <= port <= 65535:
            return None
        # The transport confirms the exact settings using credential-free HTTP discovery.
        return {"device_family": family, "encryption_type": "TPAP",
                "login_version": None, "https": https, "http_port": port}
    if encryption not in {"AES", "KLAP"}:
        return None
    # IOT-family firmware speaks either legacy XOR or KLAP, never SMART AES.
    if family.startswith("IOT.") and encryption != "KLAP":
        return None

    # python-kasa uses explicit SSL AES for cameras/doorbells, and
    # SSL or KLAP for vacuums. Never guess an incompatible transport.
    https = scheme.get("is_support_https", False)
    if type(https) is not bool:
        return None
    if family in {"SMART.IPCAMERA", "SMART.TAPODOORBELL"} and (
        encryption != "AES" or not https
    ):
        return None
    if family == "SMART.TAPOROBOVAC" and not https:
        return None

    login_version = scheme.get("lv")
    if login_version not in (None, ""):
        try:
            login_version = int(login_version)
        except (TypeError, ValueError):
            return None
    else:
        login_version = None

    http_port = scheme.get("http_port")
    if http_port not in (None, ""):
        try:
            http_port = int(http_port)
        except (TypeError, ValueError):
            return None
    else:
        http_port = None

    return {
        "device_family": family,
        "encryption_type": encryption,
        "login_version": login_version,
        "https": https,
        "http_port": http_port,
    }


def classify_discovery(discovery: dict[str, Any]) -> str:
    """Separate an unsupported family from an unsupported protocol.

    Returns DISCOVERY_SUPPORTED or the matching config-flow error key.
    """
    if str(discovery.get("device_type") or "") not in SUPPORTED_SMART_FAMILIES:
        return "unsupported_device"
    scheme = discovery.get("mgt_encrypt_schm")
    if smart_connection_from_discovery(discovery) is not None:
        return DISCOVERY_SUPPORTED
    if ("tpap" in discovery or isinstance(scheme, dict)
            and str(scheme.get("encrypt_type") or "").upper() == "TPAP"):
        return "unsupported_tpap"
    return "unsupported_transport"


def _build_tdp_packet() -> bytes:
    payload = json.dumps(
        {"params": {"rsa_key": _TDP_DISCOVERY_PUBLIC_KEY}},
        separators=(",", ":"),
    ).encode("utf-8")

    header = struct.pack(
        ">BBHHBBII",
        2,
        0,
        1,
        len(payload),
        17,
        0,
        int.from_bytes(os.urandom(4), "big"),
        0x5A6B7C8D,
    )
    packet = bytearray(header + payload)
    packet[12:16] = binascii.crc32(packet).to_bytes(4, "big")
    return bytes(packet)


def _tdp_probe_sync(host: str) -> dict[str, Any] | None:
    packet = _build_tdp_packet()

    # Replies carry an IP address, so a configured hostname must be resolved
    # before they can be matched to the requested device.
    try:
        host = socket.gethostbyname(host)
    except OSError:
        return None

    try:
        with socket.create_connection((host, 80), timeout=1.0):
            pass
    except OSError:
        pass

    time.sleep(TDP_RETRY_DELAY)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.25)
    try:
        for attempt in range(TDP_ATTEMPTS):
            for port in TDP_PORTS:
                try:
                    sock.sendto(packet, (host, port))
                except OSError:
                    pass

            deadline = time.monotonic() + TDP_TIMEOUT
            while time.monotonic() < deadline:
                try:
                    response, source = sock.recvfrom(65535)
                except socket.timeout:
                    continue

                if source[0] != host or len(response) < 16:
                    continue

                try:
                    parsed = json.loads(response[16:].decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue

                if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict):
                    return parsed["result"]

            if attempt + 1 < TDP_ATTEMPTS:
                time.sleep(TDP_RETRY_DELAY)
    finally:
        sock.close()

    return None


async def async_targeted_tdp_discovery(host: str) -> dict[str, Any] | None:
    """Query only the supplied host. No cloud or broadcast discovery."""
    reply = await asyncio.to_thread(_tdp_probe_sync, host)
    # Some firmware advertises a legacy encryption scheme over UDP while
    # its credential-free HTTP discovery reports TPAP. Check only the
    # requested device; never send account credentials here.
    if reply and ("tpap" in reply or not str(reply.get("device_type", "")).startswith("SMART.")
                  or reply.get("device_type") == "SMART.TAPOLOCK"):
        return reply
    import aiohttp
    from yarl import URL
    try:
        url = URL.build(scheme="http", host=host, port=80)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3), trust_env=False) as session:
            async with session.post(url, json={"method": "login", "params": {"sub_method": "discover"}},
                                    allow_redirects=False) as response:
                if response.status != 200:
                    return reply
                raw = await response.content.read(16385)
                if len(raw) > 16384 or not response.content.at_eof():
                    return reply
                body = json.loads(raw)
                result = body.get("result")
                if body.get("error_code") != 0 or not isinstance(result, dict) or not isinstance(result.get("tpap"), dict):
                    return reply
                merged = dict(reply or {})
                for field in ("device_type", "device_model", "device_id", "mac"):
                    if field not in merged and isinstance(result.get(field), str):
                        merged[field] = result[field]
                merged["tpap"] = result["tpap"]
                return merged
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
        return reply
