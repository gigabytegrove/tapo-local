"""Move legacy XOR entries to KLAP when a device drops its TCP 9999 interface.

Some Kasa plugs and strips (issue #24, HS300) stop answering the credential-free
XOR protocol and keep only authenticated KLAP on HTTP 80. The physical device is
unchanged, so its config entry, unique ID and entities must be kept.

An unauthenticated discovery reply only *suggests* a new transport. An entry is
changed solely after an authenticated KLAP session reports the same device.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.storage import Store

from .const import (
    CONF_CREDENTIALS_HASH,
    CONF_DEVICE_FAMILY,
    CONF_ENCRYPTION_TYPE,
    CONF_HTTP_PORT,
    CONF_HTTPS,
    CONF_LOGIN_VERSION,
    CONF_MAC,
    CONF_TRANSPORT,
    DOMAIN,
    KASA_CREDENTIAL_STORE_VERSION,
    TRANSPORT_DLKLAP,
    TRANSPORT_SMART,
    TRANSPORT_XOR,
)
from .discovery import (
    DISCOVERY_SUPPORTED,
    async_targeted_tdp_discovery,
    classify_discovery,
    smart_connection_from_discovery,
)
from .lock_identity import extract_mac, normalize_mac

_LOGGER = logging.getLogger(__name__)

STATUS_UNREACHABLE = "cannot_connect"
STATUS_WRONG_DEVICE = "wrong_device"

# A strip that is still booting can answer discovery before TCP 9999 is open.
# Ask for credentials only after this many consecutive KLAP-only setups.
PROMPT_AFTER_ATTEMPTS = 3
MAX_STORED_HASHES = 3
_ATTEMPTS_KEY = f"{DOMAIN}_legacy_transport_attempts"


@dataclass(frozen=True, slots=True)
class TransportCheck:
    """Result of asking one address which local protocol it now offers.

    `status` is DISCOVERY_SUPPORTED or a config-flow error key.
    """

    status: str
    connection: dict[str, Any] | None = None
    model: str = ""


def format_mac(value: Any) -> str | None:
    """Return a valid MAC in Home Assistant's aa:bb:cc:dd:ee:ff format."""
    mac = normalize_mac(value)
    if mac is None:
        return None
    mac = mac.lower()
    return ":".join(mac[index:index + 2] for index in range(0, 12, 2))


def entry_mac(entry: ConfigEntry) -> str | None:
    """Return the MAC a plug, switch or light entry is bound to.

    Entries created before 0.8.3 have no stored MAC, but python-kasa has always
    used the MAC as the unique ID of IOT-family devices. Locks may have a
    separately verified registered MAC, never a unique-ID fallback.
    """
    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP:
        return format_mac(entry.data.get(CONF_MAC))
    return format_mac(entry.data.get(CONF_MAC)) or format_mac(entry.unique_id)


def device_label(entry: ConfigEntry) -> str:
    """Identify a device in logs without publishing its whole MAC address."""
    mac = entry_mac(entry)
    if mac is None:
        return str(entry.title)
    return f"{entry.title} (MAC ending {mac.replace(':', '')[-4:].upper()})"


def same_device(entry: ConfigEntry, info: dict[str, Any]) -> bool:
    """Return whether verified device information belongs to this entry."""
    observed_id = str(info.get("device_id") or "")
    if observed_id and observed_id == entry.unique_id:
        return True
    observed_mac = format_mac(info.get("mac")) or format_mac(observed_id)
    return observed_mac is not None and observed_mac == entry_mac(entry)


async def async_check_transport(
    host: str, expected_mac: str | None = None
) -> TransportCheck:
    """Ask one host which protocol it offers, without sending credentials."""
    discovery = await async_targeted_tdp_discovery(host)
    if not discovery:
        return TransportCheck(STATUS_UNREACHABLE)
    observed_mac = format_mac(extract_mac(discovery))
    if expected_mac and observed_mac and expected_mac != observed_mac:
        return TransportCheck(STATUS_WRONG_DEVICE)
    return TransportCheck(
        classify_discovery(discovery),
        smart_connection_from_discovery(discovery),
        str(discovery.get("device_model") or ""),
    )


def credential_store(hass: HomeAssistant, entry_id: str) -> Store[dict]:
    """Return the private credential-hash store of one entry."""
    return Store(
        hass,
        KASA_CREDENTIAL_STORE_VERSION,
        f"{DOMAIN}.kasa_credentials.{entry_id}",
        private=True,
        atomic_writes=True,
    )


def pending_tpap_store(hass: HomeAssistant, unique_id: str) -> Store[dict]:
    """Keep setup authorization private even before an entry ID exists."""
    key = sha256(unique_id.encode()).hexdigest()
    return Store(hass, KASA_CREDENTIAL_STORE_VERSION, f"{DOMAIN}.tpap_pending.{key}",
                 private=True, atomic_writes=True)


async def async_load_credentials_hash(
    hass: HomeAssistant, entry: ConfigEntry
) -> str | None:
    """Load one entry's private credential hash."""
    stored = await credential_store(hass, entry.entry_id).async_load()
    value = stored.get(CONF_CREDENTIALS_HASH) if isinstance(stored, dict) else None
    value = value or entry.data.get(CONF_CREDENTIALS_HASH)
    return str(value) if value else None


def smart_entry_data(
    entry: ConfigEntry,
    host: str,
    connection: dict[str, Any],
    info: dict[str, Any],
) -> dict[str, Any]:
    """Return entry data for a verified authenticated connection."""
    data = dict(entry.data)
    for key in (CONF_LOGIN_VERSION, CONF_HTTP_PORT, CONF_CREDENTIALS_HASH):
        data.pop(key, None)
    data.update(
        {
            CONF_HOST: host,
            CONF_TRANSPORT: TRANSPORT_SMART,
            CONF_DEVICE_FAMILY: connection["device_family"],
            CONF_ENCRYPTION_TYPE: connection["encryption_type"],
            CONF_HTTPS: bool(connection.get("https", False)),
        }
    )
    for key, value in (
        (CONF_LOGIN_VERSION, connection.get("login_version")),
        (CONF_HTTP_PORT, connection.get("http_port")),
        (CONF_MAC, format_mac(info.get("mac")) or entry_mac(entry)),
        ("model", info.get("model")),
        ("device_type", info.get("device_type")),
    ):
        if value not in (None, ""):
            data[key] = value
    return data


async def async_prepare_smart_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    host: str,
    connection: dict[str, Any],
    info: dict[str, Any],
    credentials_hash: str,
) -> dict[str, Any]:
    """Save the hash privately first, then return the new entry data."""
    await credential_store(hass, entry.entry_id).async_save(
        {CONF_CREDENTIALS_HASH: credentials_hash}
    )
    return smart_entry_data(entry, host, connection, info)


def _klap_generation(family: Any, login_version: Any) -> int:
    """Return the KLAP hash generation; hashes only work within one generation."""
    if str(family).startswith("SMART."):
        return 2
    try:
        return 2 if int(login_version or 0) >= 2 else 1
    except (TypeError, ValueError):
        return 1


async def _async_reusable_hashes(
    hass: HomeAssistant, entry: ConfigEntry, connection: dict[str, Any]
) -> list[str]:
    """Find KLAP hashes that already authorize the user's other devices."""
    if connection["encryption_type"] != "KLAP":
        return []
    wanted = _klap_generation(
        connection["device_family"], connection.get("login_version")
    )
    found: list[str] = []
    for other in hass.config_entries.async_entries(DOMAIN):
        if (
            other.entry_id == entry.entry_id
            or other.data.get(CONF_TRANSPORT) != TRANSPORT_SMART
            or other.data.get(CONF_ENCRYPTION_TYPE) != "KLAP"
            or _klap_generation(
                other.data.get(CONF_DEVICE_FAMILY), other.data.get(CONF_LOGIN_VERSION)
            ) != wanted
        ):
            continue
        value = await async_load_credentials_hash(hass, other)
        if value and value not in found:
            found.append(value)
    return found[:MAX_STORED_HASHES]


def clear_attempts(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget earlier KLAP-only sightings after a good connection."""
    hass.data.get(_ATTEMPTS_KEY, {}).pop(entry.entry_id, None)


async def async_recover_legacy_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Handle an XOR entry whose device refused the legacy connection.

    Returns True when the entry was moved to KLAP and setup should continue, or
    False when the device is simply offline. Raises when a person must act.
    """
    if entry.data.get(CONF_TRANSPORT, TRANSPORT_XOR) not in (TRANSPORT_XOR, TRANSPORT_SMART):
        return False
    if not entry.unique_id:
        return False

    host = entry.data[CONF_HOST]
    label = device_label(entry)
    check = await async_check_transport(host, entry_mac(entry))

    if check.status == STATUS_UNREACHABLE:
        clear_attempts(hass, entry)
        return False
    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART and (
        check.status != DISCOVERY_SUPPORTED or not check.connection
    ):
        return False
    if check.status == STATUS_WRONG_DEVICE:
        raise ConfigEntryNotReady(
            f"{label}: a different device now answers at {host}. "
            "Use Reconfigure to enter this device's current address"
        )
    if check.status != DISCOVERY_SUPPORTED or check.connection is None:
        raise ConfigEntryNotReady(
            f"{label} is reachable at {host}, but its legacy local interface "
            "(TCP 9999) is closed and it offers no other supported local protocol"
        )

    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART:
        if check.connection["encryption_type"] == "TPAP" and entry.data.get(CONF_ENCRYPTION_TYPE) != "TPAP":
            raise ConfigEntryAuthFailed(f"{label} now requires local TPAP authorization; reauthenticate")
        return False

    kasa_module = await async_import_module(hass, f"{__package__}.kasa_backend")
    for credentials_hash in await _async_reusable_hashes(
        hass, entry, check.connection
    ):
        backend = kasa_module.KasaLocalDevice(
            host, **check.connection, credentials_hash=credentials_hash
        )
        try:
            info = await backend.async_probe()
        except kasa_module.TPLinkLocalAuthenticationError:
            continue
        except kasa_module.TPLinkLocalBackendError as exc:
            raise ConfigEntryNotReady(
                f"{label} now uses KLAP at {host} but did not complete a "
                f"connection: {exc}"
            ) from exc
        if not same_device(entry, info):
            raise ConfigEntryNotReady(
                f"{label}: a different device now answers at {host}"
            )
        data = await async_prepare_smart_data(
            hass, entry, host, check.connection, info, credentials_hash
        )
        hass.config_entries.async_update_entry(entry, data=data)
        clear_attempts(hass, entry)
        _LOGGER.warning(
            "%s no longer offers its legacy local interface (TCP 9999). Tapo "
            "Local verified the same device over KLAP and updated the existing "
            "entry; entities are unchanged",
            label,
        )
        return True

    attempts = hass.data.setdefault(_ATTEMPTS_KEY, {})
    attempts[entry.entry_id] = attempts.get(entry.entry_id, 0) + 1
    message = (
        f"{label} is reachable at {host}, but its legacy local interface (TCP "
        "9999) is closed and it now requires TP-Link account authentication (KLAP)"
    )
    if attempts[entry.entry_id] < PROMPT_AFTER_ATTEMPTS:
        raise ConfigEntryNotReady(message)
    clear_attempts(hass, entry)
    raise ConfigEntryAuthFailed(message)
