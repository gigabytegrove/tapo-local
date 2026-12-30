"""Constants for Tapo Local."""

DOMAIN = "tapo_local"
NAME = "Tapo Local"

CONF_POLL_INTERVAL = "poll_interval"
CONF_LOCK_HISTORY_INTERVAL = "lock_history_interval"
DEFAULT_LOCK_HISTORY_INTERVAL = 120
MIN_LOCK_HISTORY_INTERVAL = 10
MAX_LOCK_HISTORY_INTERVAL = 3600
CONF_CLOSE_CONNECTION_AFTER_POLL = "close_connection_after_poll"
PIR_TIMEOUT_MIN_MS = 5000
PIR_TIMEOUT_MAX_MS = 1800000
CONF_AUTO_RECOVERY = "auto_recovery"
CONF_RECOVERY_NETWORK = "recovery_network"
CONF_TRANSPORT = "transport"
CONF_SESSION = "session"
CONF_DEVICE_FAMILY = "device_family"
CONF_ENCRYPTION_TYPE = "encryption_type"
CONF_LOGIN_VERSION = "login_version"
CONF_HTTPS = "https"
CONF_HTTP_PORT = "http_port"
CONF_CREDENTIALS_HASH = "credentials_hash"
CONF_MAC = "mac"
CONF_CAMERA_USERNAME = "camera_username"
CONF_CAMERA_PASSWORD = "camera_password"
CONF_CAMERA_CLEAR = "camera_clear_credentials"
CONF_CLOUD_USERNAME = "cloud_username"
CONF_CLOUD_PASSWORD = "cloud_password"
CONF_TERMINAL_UUID = "terminal_uuid"
CONF_DL100_DEVICE_ID = "dl100_device_id"
CONF_SIGNATURES_VERIFIED = "response_signatures_verified"

TRANSPORT_XOR = "xor"
TRANSPORT_SMART = "smart"
TRANSPORT_DLKLAP = "dlklap"

# Tapo locks that speak the local DLKLAP protocol (SMART.TAPOLOCK on
# HTTP port 80). The DL130 reports device_model "DL130(US)" and uses the same
# handshake, getLockStatus/getDeviceRunningInfo methods and lock_status values.
VERIFIED_LOCK_MODELS = ("DL100", "DL130", "DLW10")
EXPERIMENTAL_LOCK_MODELS = ("DL105", "DL110")
SUPPORTED_LOCK_MODELS = VERIFIED_LOCK_MODELS + EXPERIMENTAL_LOCK_MODELS


def lock_base_model(model: object) -> str:
    """Return the base lock model without its region suffix, e.g. DL130(US) -> DL130."""
    return str(model or "").split("(", 1)[0].strip().upper()


def is_supported_lock_model(model: object) -> bool:
    """Return True when a reported model is a DLKLAP lock this integration supports."""
    return lock_base_model(model) in SUPPORTED_LOCK_MODELS

DEFAULT_PORT = 9999
DEFAULT_TIMEOUT = 5.0
DEFAULT_POLL_INTERVAL = 10
DEFAULT_LOCK_POLL_INTERVAL = 30
MIN_POLL_INTERVAL = 10
MAX_POLL_INTERVAL = 300

SUPPORTED_LEGACY_DEVICE_TYPES = {
    "Plug",
    "WallSwitch",
    "Dimmer",
    "Strip",
    "Bulb",
    "LightStrip",
}

SUPPORTED_SMART_FAMILIES = {
    "IOT.SMARTPLUGSWITCH",  # Kasa plugs and strips using KLAP (issue #24).
    "SMART.KASAPLUG",
    "SMART.KASASWITCH",
    "SMART.TAPOPLUG",
    "SMART.TAPOBULB",
    "SMART.TAPOSWITCH",
    "SMART.KASAHUB",
    "SMART.TAPOHUB",
    "SMART.IPCAMERA",
    "SMART.TAPODOORBELL",
    "SMART.TAPOROBOVAC",
    "SMART.TAPOCHIME",
}

SUPPORTED_SMART_DEVICE_TYPES = {
    "Plug",
    "WallSwitch",
    "Dimmer",
    "Strip",
    "Bulb",
    "LightStrip",
    "Hub",
    "Fan",
    "Camera",
    "Doorbell",
    "Vacuum",
    "Chime",
    "Sensor",
    "Thermostat",
}

PIR_MODULE = "smartlife.iot.PIR"

DL100_SESSION_IMPORT = ".storage/tapo_local_dl100_session_import.json"
DL100_SESSION_STORE_VERSION = 2
KASA_CREDENTIAL_STORE_VERSION = 1


def is_experimental_lock_model(model: object) -> bool:
    return lock_base_model(model) in EXPERIMENTAL_LOCK_MODELS


def is_experimental_dlklap_discovery(identity: dict) -> bool:
    """Require explicit DLKLAP over HTTP port 80 for experimental locks."""
    scheme = identity.get("mgt_encrypt_schm")
    return (
        is_experimental_lock_model(identity.get("device_model"))
        and identity.get("device_type") == "SMART.TAPOLOCK"
        and isinstance(scheme, dict)
        and str(scheme.get("encrypt_type") or "").upper() == "DLKLAP"
        and str(scheme.get("http_port")) == "80"
        and scheme.get("is_support_https", False) is False
    )


def safe_raw_lock_status(value: object) -> int | str | None:
    """Expose a bounded status scalar, not arbitrary device response data."""
    if type(value) is int and 0 <= value <= 255:
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"locked", "unlocked", "jammed", "locking", "unlocking"}:
            return normalized
        if normalized.isascii() and normalized.isdecimal() and len(normalized) <= 3:
            code = int(normalized)
            if code <= 255:
                return code
    return None
