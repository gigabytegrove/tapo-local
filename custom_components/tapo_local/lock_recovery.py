"""Follow a lock to its new address after its IP changes.

Home Assistant reports a new address for a known MAC; otherwise a bounded scan
looks for the lock. Both are only hints. The lock must prove itself under its
own session keys before its saved address changes.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .const import (
    CONF_AUTO_RECOVERY, CONF_MAC, CONF_RECOVERY_NETWORK, DOMAIN, SUPPORTED_LOCK_MODELS,
    lock_base_model,
)
from .dlklap_backend import DLKLAPLocalError
from .lock_identity import normalize_mac
from .network_scan import (
    async_detect_local_targets, async_scan_local_devices, validate_discovery_target,
)

_LOGGER = logging.getLogger(__name__)
# Search again after 5 minutes, then less often while a lock stays offline.
RECOVERY_COOLDOWN = 300.0
MAX_RECOVERY_COOLDOWN = 3600.0
RENEWAL_COOLDOWN = 300.0
MAC_LOOKUP_COOLDOWN = 21600.0
MAX_RECOVERY_ADDRESSES = 256
# A sleeping lock can miss a probe, so look more than once.
SCAN_PASSES = 3
SCAN_TIMEOUT = 25
MAX_UNIDENTIFIED = 4
MAX_HINT_ATTEMPTS = 5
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


def _shared(hass: Any) -> dict[str, Any]:
    """Return state that must outlive one setup attempt."""
    return hass.data.setdefault(
        _SCAN_KEY,
        {"lock": asyncio.Lock(), "attempts": {}, "hints": {}, "renewals": {}, "lookups": {}},
    )


def note_address_hint(hass: Any, entry_id: str, host: str) -> None:
    """Remember where Home Assistant last saw this lock's MAC."""
    _shared(hass)["hints"][entry_id] = {"host": host, "attempts": 0}


def rank_candidates(
    candidates: list[dict[str, str]], *, network: str, expected_id: str,
    expected_mac: str | None, model: str, old_host: str,
    occupied_hosts: set[str], other_identities: set[str],
) -> tuple[list[str], bool]:
    """Return addresses worth proving, and whether they were identified.

    One lock advertising the saved MAC or device ID is identified. Without
    such a match, unknown locks of the same model may still be this one. They
    are returned as unidentified, and must prove it with the saved session.
    """
    if not stable_identity(expected_id) or expected_id == old_host:
        return [], False
    expected_mac = normalize_mac(expected_mac)
    subnet = ipaddress.IPv4Network(network)
    identified: set[str] = set()
    unknown: set[str] = set()
    for item in candidates:
        if (
            item.get("device_type") != "SMART.TAPOLOCK"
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
        mac = normalize_mac(item.get("mac"))
        device_id = item.get("device_id")
        if (expected_mac and mac == expected_mac) or device_id == expected_id:
            identified.add(str(address))
        elif (expected_mac and mac) or {mac, device_id} & other_identities:
            continue
        else:
            unknown.add(str(address))
    if identified:
        # More than one match, or a match at the saved address, is not a move.
        host = next(iter(identified))
        if len(identified) > 1 or host == old_host or host in occupied_hosts:
            return [], True
        return [host], True
    usable = unknown - occupied_hosts - {old_host}
    return sorted(usable, key=ipaddress.IPv4Address)[:MAX_UNIDENTIFIED], False


class LockAddressRecovery:
    """Find where a lock went, then let its backend prove and adopt it."""

    def __init__(self, hass: Any, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.mac_lookup: Callable[[], Awaitable[str | None]] | None = None

    async def _network(self, old_host: str) -> str:
        explicit = validate_recovery_network(
            self.entry.options.get(CONF_RECOVERY_NETWORK, "")
        )
        if explicit:
            return explicit
        # Use a matching Home Assistant network of /24 or smaller. Otherwise
        # search only the 256 addresses around the old one, never a whole /16.
        address = ipaddress.IPv4Address(old_host)
        targets = []
        for item in await async_detect_local_targets(self.hass):
            try:
                target = validate_recovery_network(item)
            except ValueError:
                continue
            if target and address in ipaddress.IPv4Network(target):
                targets.append(target)
        if targets:
            return max(targets, key=lambda item: ipaddress.IPv4Network(item).prefixlen)
        return validate_recovery_network(f"{old_host}/24")

    def _others(self) -> list[Any]:
        return [
            other
            for other in self.hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != self.entry.entry_id
        ]

    def _occupied_hosts(self) -> set[str]:
        """Return addresses where another configured device works right now.

        Devices that all received new addresses can swap them, so the saved
        address of a device that is itself offline does not count.
        """
        return {
            str(other.data.get("host") or "")
            for other in self._others()
            if getattr(getattr(other, "runtime_data", None), "last_update_success", False)
            and getattr(getattr(other, "state", None), "value", None) == "loaded"
        }

    def _other_identities(self) -> set[str]:
        known = set()
        for other in self._others():
            known.add(other.unique_id)
            known.add(normalize_mac(other.data.get(CONF_MAC)))
        return known - {None, ""}

    async def _adopt(self, device: Any, host: str, *, identified: bool) -> dict[str, Any] | None:
        """Let the lock prove itself at one address and save it."""
        expected_id = self.entry.unique_id
        old_host = device.host
        renewals = _shared(self.hass)["renewals"]
        now = time.monotonic()
        last = renewals.get(self.entry.entry_id)
        renew = identified and (last is None or now - last >= RENEWAL_COOLDOWN)
        if renew:
            renewals[self.entry.entry_id] = now

        def can_commit() -> bool:
            return (
                self.entry.unique_id == expected_id
                and self.entry.data.get("host") == old_host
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

        try:
            result = await device.async_relocate(
                host, expected_id=expected_id,
                can_commit=can_commit, commit_host=commit_host, renew=renew,
            )
        except (ValueError, OSError, TimeoutError, DLKLAPLocalError):
            # Never expose session material or arbitrary remote responses.
            _LOGGER.debug("The address offered for %s could not be verified", self.entry.title)
            return None
        if result is not None:
            shared = _shared(self.hass)
            for key in ("attempts", "hints", "renewals"):
                shared[key].pop(self.entry.entry_id, None)
            _LOGGER.warning(
                "%s moved from %s to %s; its saved address was updated",
                self.entry.title, old_host, host,
            )
        return result

    async def _try_hint(self, device: Any) -> dict[str, Any] | None:
        hints = _shared(self.hass)["hints"]
        hint = hints.get(self.entry.entry_id)
        if hint is None:
            return None
        hint["attempts"] += 1
        if hint["host"] == device.host or hint["attempts"] > MAX_HINT_ATTEMPTS:
            hints.pop(self.entry.entry_id, None)
            return None
        return await self._adopt(device, hint["host"], identified=True)

    async def _scan(self, network: str, rank: Callable[..., tuple[list[str], bool]]) -> list[dict[str, str]]:
        """Collect locks over a few passes, stopping once this one is found."""
        found: dict[str, dict[str, str]] = {}
        try:
            async with asyncio.timeout(SCAN_TIMEOUT):
                for _ in range(SCAN_PASSES):
                    for item in await async_scan_local_devices(network, lock_only=True):
                        found[item["host"]] = item
                    if rank(list(found.values()))[1]:
                        break
        except TimeoutError:
            pass
        return list(found.values())

    async def _known_mac(self) -> str | None:
        """Ask the owner account for a MAC that was never saved."""
        lookups = _shared(self.hass)["lookups"]
        now = time.monotonic()
        last = lookups.get(self.entry.entry_id)
        if self.mac_lookup is None or (
            last is not None and now - last < MAC_LOOKUP_COOLDOWN
        ):
            return None
        lookups[self.entry.entry_id] = now
        try:
            return await self.mac_lookup()
        except Exception:  # noqa: BLE001 - optional help; never blocks a poll
            _LOGGER.debug("The owner account did not provide a lock MAC")
            return None

    async def try_recover(self, device: Any) -> dict[str, Any] | None:
        if lock_base_model(self.entry.data.get("model")) not in SUPPORTED_LOCK_MODELS:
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

        # One address search at a time per Home Assistant instance.
        shared = _shared(self.hass)
        async with shared["lock"]:
            if (result := await self._try_hint(device)) is not None:
                return result
            if self.entry.options.get(CONF_AUTO_RECOVERY, True) is not True:
                return None
            now = time.monotonic()
            attempts = shared["attempts"]
            last, wait = attempts.get(self.entry.entry_id, (None, 0.0))
            if last is not None and now - last < wait:
                return None
            attempts[self.entry.entry_id] = (
                now,
                RECOVERY_COOLDOWN if last is None else min(MAX_RECOVERY_COOLDOWN, wait * 2),
            )
            try:
                network = await self._network(old_host)

                def rank(items: list[dict[str, str]]) -> tuple[list[str], bool]:
                    return rank_candidates(
                        items, network=network, expected_id=expected_id,
                        expected_mac=self.entry.data.get(CONF_MAC),
                        model=self.entry.data.get("model", ""), old_host=old_host,
                        occupied_hosts=self._occupied_hosts(),
                        other_identities=self._other_identities(),
                    )

                candidates = await self._scan(network, rank)
                hosts, identified = rank(candidates)
                for host in hosts:
                    if (result := await self._adopt(device, host, identified=identified)) is not None:
                        return result
                if hosts and not identified and await self._known_mac():
                    hosts, identified = rank(candidates)
                    if identified and hosts:
                        return await self._adopt(device, hosts[0], identified=True)
            except (ValueError, OSError):
                _LOGGER.debug("The search for %s could not run", self.entry.title)
            return None
