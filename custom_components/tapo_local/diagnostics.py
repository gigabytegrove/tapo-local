"""Privacy-safe diagnostics for Tapo Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import safe_raw_lock_status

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


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Expose useful lock testing evidence without raw session data."""

    coordinator = entry.runtime_data

    if coordinator.is_lock:
        info = coordinator.sysinfo
        device = coordinator.device

        return {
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
        "entry": {
            "model": entry.data.get("model"),
        },
        "state": async_redact_data(
            coordinator.data or {},
            TO_REDACT,
        ),
    }
