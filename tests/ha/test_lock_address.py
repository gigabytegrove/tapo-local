"""Locks follow their MAC to a new IP address in a real Home Assistant."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.tapo_local as integration
from custom_components.tapo_local import dlklap_auth, dlklap_backend, lock_recovery

DOMAIN = "tapo_local"
BACK, GARAGE = "aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"


def session(key: bytes) -> dict:
    return {
        "local_seed": base64.b64encode(b"L" * 16).decode(),
        "remote_seed": base64.b64encode(b"R" * 16).decode(),
        "lmk": base64.b64encode(key * 32).decode(),
        "seq": 100,
        "cookie": "TP_SESSIONID=test",
    }


class Network:
    """Locks by address. Each answers only under its own session key."""

    def __init__(self) -> None:
        self.locks: dict[str, tuple[bytes, str]] = {}
        self.methods: list[tuple[str, bytes]] = []
        self.renewals: list[tuple[str, str]] = []

    def post(self, device, _body, _seq):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        if device.host not in self.locks:
            raise ConnectionRefusedError(111, "Connection refused")
        key, _mac = self.locks[device.host]
        current = device._session
        if current.lmk != key * 32:
            return 403, b""
        seq = current.seq.to_bytes(4, "big")
        payload = {"result": {"responses": [
            {"error_code": 0, "result": {"lock_status": 0, "battery": 80}}
        ]}}
        enc = Cipher(algorithms.AES(current.lsk), modes.CBC(current.ivb + seq)).encryptor()
        body = enc.update(dlklap_backend._pad(json.dumps(payload).encode())) + enc.finalize()
        return 200, dlklap_backend._sha256(current.ldk, seq, body) + body

    async def scan(self, _network, *, lock_only):
        assert lock_only
        return [
            {
                "host": host, "model": "DL100", "alias": "DL100",
                "device_id": f"local-{mac}", "device_type": "SMART.TAPOLOCK",
                "mac": mac.replace(":", "").upper(),
            }
            for host, (_key, mac) in self.locks.items()
        ]

    async def discover(self, host):
        if host not in self.locks:
            return None
        return {
            "device_type": "SMART.TAPOLOCK", "device_model": "DL100(US)",
            "mac": self.locks[host][1].replace(":", "-").upper(),
        }

    def establish(self, host, _username, _password, *, terminal_uuid, device_id):
        self.renewals.append((host, device_id))
        key, mac = self.locks[host]
        if mac != {"back-id": BACK, "garage-id": GARAGE}[device_id]:
            raise dlklap_auth.DLKLAPProvisioningError("mismatch", stage="control_key", code=15033)
        return {"session": session(key), "terminal_uuid": terminal_uuid, "device_id": device_id}


@pytest.fixture
def network():
    fake = Network()
    with (
        patch.object(dlklap_backend.DLKLAPLocalDevice, "_post_sync",
                     lambda device, body, seq: fake.post(device, body, seq)),
        patch.object(lock_recovery, "async_scan_local_devices", fake.scan),
        patch.object(lock_recovery, "async_detect_local_targets",
                     AsyncMock(return_value=["172.20.0.0/16"])),
        patch.object(integration, "async_targeted_tdp_discovery", fake.discover),
        patch.object(dlklap_auth, "establish_session", fake.establish),
    ):
        yield fake


def lock_entry(hass, title, unique_id, host, key, **options):
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, title=title, unique_id=unique_id, options=options,
        data={
            "host": host, "model": "DL100", "transport": "dlklap",
            "device_type": "SMART.TAPOLOCK", "session": session(key),
            "cloud_username": "owner@example.com", "cloud_password": "password",
            "terminal_uuid": "UUID", "dl100_device_id": unique_id,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def start(hass, *entries):
    for entry in entries:
        if entry.state is ConfigEntryState.NOT_LOADED:
            await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def macs(hass, entry):
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return [value for device in devices for kind, value in device.connections if kind == "mac"]


async def test_locks_that_moved_before_the_update_are_found(hass, network):
    """Both moved, no MAC was saved, and the old form had stored the search as off."""
    network.locks = {"172.20.0.90": (b"G", GARAGE), "172.20.0.91": (b"B", BACK)}
    garage = lock_entry(hass, "Garage", "garage-id", "172.20.0.79", b"G", auto_recovery=False)
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B", auto_recovery=False)
    await start(hass, garage, back)
    for entry, host, mac in ((garage, "172.20.0.90", GARAGE), (back, "172.20.0.91", BACK)):
        assert entry.state is ConfigEntryState.LOADED
        assert entry.data["host"] == host
        assert entry.data["mac"] == mac
        assert macs(hass, entry) == [mac]
        assert "auto_recovery" not in entry.options
    assert network.renewals == []


async def test_unpowered_lock_does_not_take_over_another(hass, network):
    network.locks = {"172.20.0.91": (b"B", BACK)}
    garage = lock_entry(hass, "Garage", "garage-id", "172.20.0.79", b"G")
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B")
    with patch.object(dlklap_auth, "list_owned_dlklap_devices", return_value=[
        {"device_id": "garage-id", "alias": "Garage", "model": "DL100", "mac": "AABBCC000002"},
    ]):
        await start(hass, garage, back)
    assert back.state is ConfigEntryState.LOADED and back.data["host"] == "172.20.0.91"
    assert garage.state is ConfigEntryState.SETUP_RETRY
    assert garage.data["host"] == "172.20.0.79"
    assert network.renewals == []


async def test_dhcp_notice_moves_a_lock_without_searching(hass, network):
    network.locks = {"172.20.0.64": (b"B", BACK)}
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B")
    await start(hass, back)
    hass.config_entries.async_update_entry(back, options={"auto_recovery": False})
    network.locks = {"172.21.4.9": (b"B", BACK)}
    packet = SimpleNamespace(ip="172.21.4.9", hostname="dl100", macaddress=BACK.replace(":", ""))
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "dhcp"}, data=packet
    )
    assert result["reason"] == "already_configured"
    for _ in range(3):
        await back.runtime_data.async_refresh()
    assert back.data["host"] == "172.21.4.9"
    assert back.runtime_data.last_update_success


async def test_dhcp_notice_retries_a_lock_that_failed_setup(hass, network):
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B", auto_recovery=False)
    hass.config_entries.async_update_entry(
        back, minor_version=2, options={"auto_recovery": False}, data={**back.data, "mac": BACK}
    )
    await start(hass, back)
    assert back.state is ConfigEntryState.SETUP_RETRY
    network.locks = {"172.20.0.91": (b"B", BACK)}
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "dhcp"},
        data=SimpleNamespace(ip="172.20.0.91", hostname="", macaddress=BACK.replace(":", "")),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert back.state is ConfigEntryState.LOADED
    assert back.data["host"] == "172.20.0.91"


async def test_two_locks_swap_addresses(hass, network):
    network.locks = {"172.20.0.64": (b"B", BACK), "172.20.0.79": (b"G", GARAGE)}
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B")
    garage = lock_entry(hass, "Garage", "garage-id", "172.20.0.79", b"G")
    await start(hass, back, garage)
    network.locks = {"172.20.0.64": (b"G", GARAGE), "172.20.0.79": (b"B", BACK)}
    for entry in (back, garage):
        await entry.runtime_data.async_refresh()
    hass.data[lock_recovery._SCAN_KEY]["attempts"].clear()
    await back.runtime_data.async_refresh()
    assert back.data["host"] == "172.20.0.79"
    assert garage.data["host"] == "172.20.0.64"
    assert back.runtime_data.last_update_success and garage.runtime_data.last_update_success


async def test_moved_lock_that_lost_its_session_is_authorized_again(hass, network):
    network.locks = {"172.20.0.91": (b"N", BACK)}
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B")
    hass.config_entries.async_update_entry(back, data={**back.data, "mac": BACK})
    await start(hass, back)
    assert back.state is ConfigEntryState.LOADED
    assert back.data["host"] == "172.20.0.91"
    assert network.renewals == [("172.20.0.91", "back-id")]


async def test_a_mac_shared_with_a_router_device_is_not_a_problem(hass, network):
    router = MockConfigEntry(domain="unifi")
    router.add_to_hass(hass)
    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=router.entry_id, connections={(dr.CONNECTION_NETWORK_MAC, BACK)}
    )
    network.locks = {"172.20.0.64": (b"B", BACK)}
    back = lock_entry(hass, "Back", "back-id", "172.20.0.64", b"B")
    await start(hass, back)
    assert back.state is ConfigEntryState.LOADED
    assert back.data["mac"] == BACK
    assert await hass.config_entries.async_reload(back.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert back.state is ConfigEntryState.LOADED
    assert macs(hass, back) == [BACK]
