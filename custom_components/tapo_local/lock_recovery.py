"""Opt-in, bounded, identity-verified automatic lock address recovery."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from typing import Any

from .const import (
    CONF_AUTO_RECOVERY, CONF_RECOVERY_NETWORK, DOMAIN, SUPPORTED_LOCK_MODELS,
    lock_base_model,
)
from .dlklap_backend import DLKLAPLocalError
from .network_scan import (
    async_detect_local_targets, async_scan_local_devices, validate_discovery_target,
)

_LOGGER = logging.getLogger(__name__)
RECOVERY_COOLDOWN = 300.0
DHCP_HINT_TTL = 900.0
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
    model: str, old_host: str, occupied_hosts: set[str],
) -> str | None:
    """Treat discovery only as a hint; reject missing or ambiguous identity."""
    if not stable_identity(expected_id) or expected_id == old_host:
        return None
    subnet = ipaddress.IPv4Network(network)
    matches: set[str] = set()
    for item in candidates:
        if (
            item.get("device_type") != "SMART.TAPOLOCK"
            or item.get("device_id") != expected_id
            or lock_base_model(item.get("model")) != lock_base_model(model)
        ):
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


class LockAddressRecovery:
    """Find one matching lock, then let its backend authenticate and adopt it."""

    def __init__(self, hass: Any, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self._dhcp_hint: tuple[str, float] | None = None

    def offer_hint(self, host: str) -> bool:
        """Retain a DHCP hint without sending requests or changing the entry."""
        try:
            if ("/" in host or validate_discovery_target(host) != host
                    or host == "255.255.255.255"
                    or host == self.entry.data.get("host")):
                return False
        except ValueError:
            return False
        self._dhcp_hint = (host, time.monotonic())
        return True

    def _recent_hint(self) -> str | None:
        if self._dhcp_hint is None:
            return None
        host, received = self._dhcp_hint
        if time.monotonic() - received > DHCP_HINT_TTL:
            self._dhcp_hint = None
            return None
        return host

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

    def _occupied_hosts(self) -> set[str]:
        return {
            str(other.data.get("host") or "")
            for other in self.hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != self.entry.entry_id
        }

    async def try_recover(self, device: Any) -> dict[str, Any] | None:
        hint = self._recent_hint()
        scan_enabled = self.entry.options.get(CONF_AUTO_RECOVERY) is True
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
        shared = self.hass.data.setdefault(_SCAN_KEY, {"lock": asyncio.Lock(), "attempts": {}})
        guard = shared["lock"]
        if guard.locked():
            return None
        async with guard:
            now = time.monotonic()
            attempts = shared["attempts"]
            last = attempts.get(self.entry.entry_id)
            if last is not None and now - last < RECOVERY_COOLDOWN:
                return None
            attempts[self.entry.entry_id] = now
            try:
                if hint is not None:
                    # One hint attempt per cooldown; never scan or probe other
                    # candidates in the same recovery transaction.
                    self._dhcp_hint = None
                    host = hint
                    if host == old_host or host in self._occupied_hosts():
                        return None
                else:
                    network = await self._network(old_host)
                    if network is None:
                        _LOGGER.debug("Lock recovery has no eligible subnet; configure the recovery network")
                        return None
                    async with asyncio.timeout(15):
                        candidates = await async_scan_local_devices(network, lock_only=True)
                    host = select_candidate(
                        candidates, network=network, expected_id=expected_id,
                        model=self.entry.data.get("model", ""), old_host=old_host,
                        occupied_hosts=self._occupied_hosts(),
                    )
                    if host is None:
                        return None

                def can_commit() -> bool:
                    return (
                        self.entry.unique_id == expected_id
                        and self.entry.data.get("host") == old_host
                        and (hint is not None or self.entry.options.get(CONF_AUTO_RECOVERY) is True)
                        and host not in self._occupied_hosts()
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

                result = await device.async_relocate(
                    host, expected_id=expected_id,
                    can_commit=can_commit, commit_host=commit_host,
                )
                if result is not None:
                    _LOGGER.info("Recovered lock address from %s to %s", old_host, host)
                return result
            except (ValueError, OSError, TimeoutError, DLKLAPLocalError):
                # Never expose session material or arbitrary remote responses.
                _LOGGER.debug("Automatic lock address recovery did not verify a new address")
                return None
