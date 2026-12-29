"""Privacy-safe diagnostics for Tapo Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_ENCRYPTION_TYPE, CONF_TRANSPORT, TRANSPORT_XOR, lock_base_model, safe_raw_lock_status
from .transport_migration import entry_mac

TO_REDACT = {
    "deviceId", "device_id", "mac", "mic_mac", "alias",
    "latitude_i", "longitude_i", "credentials_hash",
    "username", "password", "cookie", "local_seed",
    "remote_seed", "lmk", "token", "access_token",
    "refresh_token", "controlKey", "control_key",
    "cloud_username", "cloud_password", "terminal_uuid",
    "accountId", "account_id", "deviceMac", "device_mac",
    "session", "secret", "authorization", "serial_number",
    "serialNumber", "lock_identity_mac", "sa_user_id",
    "email", "nickname", "device_name",
    # Power strips build each outlet ID from the full device ID.
    "id",
}

SAFE_LOCK_FIELDS = (
    "battery_percentage",
    "battery_percent",
    "battery",
    "battery_low",
    "rssi",
    "sw_ver",
    "fw_ver",
    "firmware_version",
    "hw_ver",
    "hardware_version",
)


def _safe_scalar(value: Any) -> Any:
    if type(value) in (int, float, bool):
        return value

    if type(value) is str and len(value) <= 80:
        if all(
            character.isascii()
            and (
                character.isalnum()
                or character in " ._()-+"
            )
            for character in value
        ):
            return value

    return None


def _entry_details(entry: ConfigEntry) -> dict[str, Any]:
    """Describe the connection and tell units apart without a full MAC.

    Diagnostics are attached to public issues. The last four digits match the
    full MAC shown on the device page and usually the default device name.
    """
    mac = entry_mac(entry)
    return {
        "model": _safe_scalar(entry.data.get("model")),
        "device_type": _safe_scalar(entry.data.get("device_type")),
        "transport": entry.data.get(CONF_TRANSPORT, TRANSPORT_XOR),
        "encryption_type": entry.data.get(CONF_ENCRYPTION_TYPE),
        "mac_ending": mac.replace(":", "")[-4:].upper() if mac else None,
        "setup_state": getattr(entry.state, "value", None),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Expose useful lock testing evidence without raw session data."""

    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        # Setup never succeeded, which is when this information matters most.
        return {"entry": _entry_details(entry)}

    if coordinator.is_lock:
        info = coordinator.sysinfo
        device = coordinator.device
        reader = getattr(coordinator, "lock_access_reader", None)
        # Explicitly downloading diagnostics is the only trigger for this
        # candidate local read. No extra background battery drain; reported
        # codes are strictly redacted and never used to fire events.
        doorbell_probe = None
        if (lock_base_model(entry.data.get("model")) == "DL105"
                and reader is not None and reader.source == "native"
                and reader.snapshot.get("fresh") and coordinator.lock_status_is_fresh):
            doorbell_probe = await reader.async_probe_doorbell(device)

        return {
            "entry": _entry_details(entry),
            "connection_health": coordinator.connection_health.snapshot(),
            "poll_interval_seconds": coordinator.update_interval.total_seconds(),
            "lock_history_interval_seconds": reader.interval if reader else None,
            "model": _safe_scalar(entry.data.get("model")),
            "fresh_status": coordinator.lock_status_is_fresh,
            "raw_lock_status": safe_raw_lock_status(
                info.get("lock_status")
            ) if coordinator.lock_status_is_fresh else None,
            "experimental_control_enabled": (
                device.experimental_control_enabled
            ),
            "last_experimental_result": (
                device.experimental_last_result
            ),
            "access_research": {
                "reads": dict(coordinator.lock_access_reader.diagnostics)
                if getattr(coordinator, "lock_access_reader", None) is not None else {},
                "doorbell_probe": doorbell_probe,
                "history_shape_recognized": bool(getattr(coordinator, "lock_access", {}).get("history_supported")),
                "last_unlock_fields_present": {
                    key: value is not None
                    for key, value in (getattr(coordinator, "lock_access", {}).get("last_unlock") or {}).items()
                },
            },
            "metadata": {
                key: _safe_scalar(info[key])
                for key in SAFE_LOCK_FIELDS
                if key in info
            },
        }

    return {
        "entry": _entry_details(entry),
        "connection_health": coordinator.connection_health.snapshot(),
        "poll_interval_seconds": coordinator.update_interval.total_seconds(),
        "state": async_redact_data(
            coordinator.data or {},
            TO_REDACT,
        ),
    }
