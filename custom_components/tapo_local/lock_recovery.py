"""Bounded, identity-verified automatic lock address recovery."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from typing import Any

from .const import (
    CONF_AUTO_RECOVERY, CONF_MAC, CONF_RECOVERY_NETWORK, CONF_TRANSPORT, DOMAIN, SUPPORTED_LOCK_MODELS, TRANSPORT_DLKLAP,
    lock_base_model,
)
from .dlklap_backend import DLKLAPLocalError
from .lock_identity import normalize_mac
from .network_scan import (
    async_detect_local_targets, async_scan_local_devices, validate_discovery_target,
)

_LOGGER = logging.getLogger(__name__)
RECOVERY_COOLDOWN = 300.0
MAX_RECOVERY_COOLDOWN = 3600.0
DHCP_HINT_TTL = 900.0
OWNER_LOOKUP_COOLDOWN = 21600.0
MAX_RECOVERY_ADDRESSES = 256
_SCAN_KEY = f"{DOMAIN}_lock_recovery"


def validate_recovery_network(value: str) -> str:
    """Blank means adapter autodetection; otherwise require private IPv4 /24+."""
    if not isinstance(value, str):
        raise ValueError("Recovery network must be a CIDR")
    value = value.strip()
    if not value:
        return ""
    if "/" not in value:
        raise ValueError("Recovery network must be a CIDR")
    network = ipaddress.IPv4Network(validate_discovery_target(value))
    if network.num_addresses > MAX_RECOVERY_ADDRESSES:
        raise ValueError("Recovery network must be /24 or smaller")
    return str(network)


def stable_identity(value: object) -> bool:
    """Do not treat an IP-address fallback as persistent identity."""
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return True
    return False


def select_candidate(
    candidates: list[dict[str, str]], *, network: str, expected_id: str,
    model: str, old_host: str, occupied_hosts: set[str], expected_mac: str | None = None,
) -> str | None:
    """Treat discovery only as a hint; reject missing or ambiguous identity."""
    if not stable_identity(expected_id) or expected_id == old_host:
        return None
    subnet = ipaddress.IPv4Network(network)
    matches: set[str] = set()
    for item in candidates:
        if (
            item.get("device_type") != "SMART.TAPOLOCK"
            or lock_base_model(item.get("model")) != lock_base_model(model)
        ):
            continue
        reported_id = item.get("device_id")
        reported_mac = normalize_mac(item.get("mac"))
        known_mac = normalize_mac(expected_mac)
        # Matching known MAC is an address hint, never identity proof.
        # An explicitly conflicting ID or MAC cannot be a candidate.
        if reported_id and reported_id != expected_id:
            continue
        if reported_mac and known_mac and reported_mac != known_mac:
            continue
        if reported_id != expected_id and not (known_mac and reported_mac == known_mac):
            continue
        try:
            address = ipaddress.IPv4Address(item.get("host", ""))
        except ValueError:
            continue
        if address not in subnet or (
            subnet.prefixlen < 31 and address in (subnet.network_address, subnet.broadcast_address)
        ):
            continue
        matches.add(str(address))
    if len(matches) != 1:
        return None
    host = next(iter(matches))
    return host if host != old_host and host not in occupied_hosts else None


def recovery_state(hass):
    """Retain hints across setup retries and entry reloads."""
    return hass.data.setdefault(_SCAN_KEY, {"lock": asyncio.Lock(), "attempts": {}, "hints": {}, "owner_lookup": {}})


def note_address_hint(hass, entry, host):
    try:
        if ("/" in host or validate_discovery_target(host) != host
                or host == "255.255.255.255" or host == entry.data.get("host")):
            return False
    except ValueError:
        return False
    recovery_state(hass)["hints"][entry.entry_id] = (host, time.monotonic())
    return True


def recent_address_hint(hass, entry):
    hints = recovery_state(hass)["hints"]
    hint = hints.get(entry.entry_id)
    if hint is None:
        return None
    host, received = hint
    if time.monotonic() - received > DHCP_HINT_TTL or host == entry.data.get("host"):
        hints.pop(entry.entry_id, None)
        return None
    return host


class LockAddressRecovery:
    """Find one matching lock, then let its backend authenticate and adopt it."""

    def __init__(self, hass: Any, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.owner_mac_lookup = None

    def offer_hint(self, host: str) -> bool:
        return note_address_hint(self.hass, self.entry, host)

    def _recent_hint(self) -> str | None:
        return recent_address_hint(self.hass, self.entry)

    async def _network(self, old_host: str) -> str | None:
        explicit = validate_recovery_network(
            self.entry.options.get(CONF_RECOVERY_NETWORK, "")
        )
        if explicit:
            return explicit
        # Never infer an IoT VLAN's mask from an IP. Use only a real enabled
        # HA adapter containing the former address, and never sweep a /16.
        address = ipaddress.IPv4Address(old_host)
        targets = []
        for item in await async_detect_local_targets(self.hass):
            try:
                target = validate_recovery_network(item)
            except ValueError:
                continue
            if target and address in ipaddress.IPv4Network(target):
                targets.append(target)
        return max(targets, key=lambda item: ipaddress.IPv4Network(item).prefixlen) if targets else None

    def _swap_peer(self, other, host: str) -> bool:
        """A reciprocal, identity-bound hint allows one signed move at a time."""
        mac = normalize_mac(self.entry.data.get(CONF_MAC))
        other_mac = normalize_mac(other.data.get(CONF_MAC))
        runtime = getattr(other, "runtime_data", None)
        return (
            other.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP
            and stable_identity(other.unique_id) and other.unique_id != self.entry.unique_id
            and mac is not None and other_mac is not None and mac != other_mac
            and getattr(getattr(runtime, "device", None), "signatures_verified", False) is True
            and self._recent_hint() == host
            and recent_address_hint(self.hass, other) == self.entry.data.get("host")
        )

    def _occupied_hosts(self, device=None) -> set[str]:
        allow_swap = getattr(device, "signatures_verified", False) is True
        return {
            str(other.data.get("host") or "")
            for other in self.hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != self.entry.entry_id
            and not (allow_swap and self._swap_peer(other, str(other.data.get("host") or "")))
        }

    def _offer_scan_swap(self, device, candidates, network, expected_id, old_host):
        """Only record reciprocal discovery evidence; signed verification follows."""
        if getattr(device, "signatures_verified", False) is not True:
            return
        host = select_candidate(
            candidates, network=network, expected_id=expected_id,
            model=self.entry.data.get("model", ""), old_host=old_host,
            occupied_hosts=set(), expected_mac=self.entry.data.get(CONF_MAC),
        )
        if not host:
            return
        peers = [
            other for other in self.hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != self.entry.entry_id and other.data.get("host") == host
        ]
        if len(peers) != 1:
            return
        peer = peers[0]
        if (peer.data.get(CONF_TRANSPORT) != TRANSPORT_DLKLAP
                or not normalize_mac(peer.data.get(CONF_MAC))
                or not normalize_mac(self.entry.data.get(CONF_MAC))
                or normalize_mac(peer.data.get(CONF_MAC)) == normalize_mac(self.entry.data.get(CONF_MAC))
                or getattr(getattr(getattr(peer, "runtime_data", None), "device", None), "signatures_verified", False) is not True):
            return
        if select_candidate(
            candidates, network=network, expected_id=peer.unique_id,
            model=peer.data.get("model", ""), old_host=host,
            occupied_hosts=set(), expected_mac=peer.data.get(CONF_MAC),
        ) == old_host:
            note_address_hint(self.hass, self.entry, host)
            note_address_hint(self.hass, peer, old_host)

    async def try_recover(self, device: Any) -> dict[str, Any] | None:
        hint = self._recent_hint()
        scan_enabled = self.entry.options.get(CONF_AUTO_RECOVERY, True) is True
        if (
            (not scan_enabled and hint is None)
            or lock_base_model(self.entry.data.get("model")) not in SUPPORTED_LOCK_MODELS
        ):
            return None
        expected_id = self.entry.unique_id
        old_host = str(self.entry.data.get("host") or "")
        if not stable_identity(expected_id) or expected_id == old_host or device.host != old_host:
            return None
        try:
            # Reject non-private original hosts before even selecting a scope.
            if "/" in old_host or validate_discovery_target(old_host) == "255.255.255.255":
                return None
        except ValueError:
            return None

        # One automatic scan at a time per HA instance, including setup retries.
        shared = recovery_state(self.hass)
        guard = shared["lock"]
        if guard.locked():
            return None
        async with guard:
            now = time.monotonic()
            attempts = shared["attempts"]
            last, delay = attempts.get(self.entry.entry_id, (None, RECOVERY_COOLDOWN))
            if last is not None and now - last < delay:
                return None
            attempts[self.entry.entry_id] = (
                now, RECOVERY_COOLDOWN if last is None else min(delay * 2, MAX_RECOVERY_COOLDOWN)
            )
            try:
                if hint is not None:
                    # One hint attempt per cooldown; never scan or probe other
                    # candidates in the same recovery transaction.
                    host = hint
                    if host == old_host or host in self._occupied_hosts(device):
                        return None
                else:
                    network = await self._network(old_host)
                    if network is None:
                        _LOGGER.debug("Lock recovery has no eligible subnet; configure the recovery network")
                        return None
                    async with asyncio.timeout(15):
                        candidates = await async_scan_local_devices(network, lock_only=True)
                    self._offer_scan_swap(device, candidates, network, expected_id, old_host)
                    host = select_candidate(
                        candidates, network=network, expected_id=expected_id,
                        model=self.entry.data.get("model", ""), old_host=old_host,
                        occupied_hosts=self._occupied_hosts(device), expected_mac=self.entry.data.get(CONF_MAC),
                    )
                    # A cloud-owner MAC is only a temporary discovery hint for
                    # the exact saved identity. Never register it as signed LAN proof.
                    if (host is None and not self.entry.data.get(CONF_MAC)
                            and self.owner_mac_lookup is not None
                            and any(
                                item.get("device_type") == "SMART.TAPOLOCK"
                                and lock_base_model(item.get("model")) == lock_base_model(self.entry.data.get("model"))
                                and not item.get("device_id")
                                and normalize_mac(item.get("mac"))
                                for item in candidates
                            )):
                        owner_attempts = shared["owner_lookup"]
                        last_owner = owner_attempts.get(self.entry.entry_id)
                        if last_owner is None or now - last_owner >= OWNER_LOOKUP_COOLDOWN:
                            owner_attempts[self.entry.entry_id] = now
                            mac = await self.owner_mac_lookup()
                            if mac:
                                host = select_candidate(
                                    candidates, network=network, expected_id=expected_id,
                                    model=self.entry.data.get("model", ""), old_host=old_host,
                                    occupied_hosts=self._occupied_hosts(device), expected_mac=mac,
                                )
                    if host is None:
                        return None
                    note_address_hint(self.hass, self.entry, host)

                def can_commit() -> bool:
                    return (
                        self.entry.unique_id == expected_id
                        and self.entry.data.get("host") == old_host
                        and (hint is not None or self.entry.options.get(CONF_AUTO_RECOVERY, True) is True)
                        and host not in self._occupied_hosts(device)
                        and any(
                            other is self.entry
                            for other in self.hass.config_entries.async_entries(DOMAIN)
                        )
                    )

                def commit_host() -> None:
                    if not can_commit():
                        raise RuntimeError("Lock recovery configuration changed during verification")
                    changed = self.hass.config_entries.async_update_entry(
                        self.entry, data={**self.entry.data, "host": host},
                    )
                    if not changed:
                        raise RuntimeError("Lock recovery could not update the address")

                occupied = any(
                    other.entry_id != self.entry.entry_id and other.data.get("host") == host
                    for other in self.hass.config_entries.async_entries(DOMAIN)
                )
                renewal = {"renew": True} if not occupied and getattr(device, "supports_relocation_renewal", False) is True else {}
                result = await device.async_relocate(
                    host, expected_id=expected_id,
                    can_commit=can_commit, commit_host=commit_host, **renewal,
                )
                if result is not None:
                    attempts.pop(self.entry.entry_id, None)
                    shared["hints"].pop(self.entry.entry_id, None)
                    _LOGGER.info("Recovered lock address from %s to %s", old_host, host)
                return result
            except (ValueError, OSError, TimeoutError, DLKLAPLocalError):
                # Never expose session material or arbitrary remote responses.
                _LOGGER.debug("Automatic lock address recovery did not verify a new address")
                return None
