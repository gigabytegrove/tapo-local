"""Portable, non-secret per-device settings for Tapo Local."""
from __future__ import annotations

from .const import (
    CONF_POLL_INTERVAL, CONF_LOCK_HISTORY_INTERVAL,
    CONF_CLOSE_CONNECTION_AFTER_POLL, CONF_AUTO_RECOVERY,
    CONF_RECOVERY_NETWORK, CONF_TRANSPORT, CONF_DEVICE_FAMILY,
    DEFAULT_POLL_INTERVAL, DEFAULT_LOCK_POLL_INTERVAL,
    DEFAULT_LOCK_HISTORY_INTERVAL, TRANSPORT_DLKLAP, TRANSPORT_XOR,
)
from .polling import validate_poll_interval, normalize_poll_interval, normalize_history_interval

PRESETS = {"custom": None, "responsive": 10, "balanced": 30, "battery_saver": 120}
PORTABLE_KEYS = {CONF_POLL_INTERVAL, CONF_LOCK_HISTORY_INTERVAL, CONF_CLOSE_CONNECTION_AFTER_POLL}
RESETTABLE_KEYS = PORTABLE_KEYS | {CONF_AUTO_RECOVERY, CONF_RECOVERY_NETWORK, "failure_backoff"}


def default_interval(entry):
    return DEFAULT_LOCK_POLL_INTERVAL if entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP else DEFAULT_POLL_INTERVAL


def compatible_entries(source, target):
    """Copy only between identical reported model, family, and transport."""
    fields = ("model", "device_type", CONF_DEVICE_FAMILY, CONF_TRANSPORT)
    return (
        source.entry_id != target.entry_id
        and bool(target.data.get("model"))
        and all(source.data.get(key) == target.data.get(key) for key in fields)
    )


def reset_preferences(entry):
    """Keep identity, credentials, calibration and unknown/private options."""
    return {key: value for key, value in entry.options.items() if key not in RESETTABLE_KEYS}


def copy_preferences(source, target, *, can_recycle_pir=False):
    """Never copy credentials, address scope, calibration, or recovery policy."""
    if not compatible_entries(source, target):
        raise ValueError("Incompatible source device")
    options = dict(target.options)
    options[CONF_POLL_INTERVAL] = normalize_poll_interval(
        source.options.get(CONF_POLL_INTERVAL, default_interval(source)), default_interval(target)
    )
    if target.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP:
        options[CONF_LOCK_HISTORY_INTERVAL] = normalize_history_interval(
            source.options.get(CONF_LOCK_HISTORY_INTERVAL, DEFAULT_LOCK_HISTORY_INTERVAL)
        )
    elif can_recycle_pir:
        options[CONF_CLOSE_CONNECTION_AFTER_POLL] = source.options.get(CONF_CLOSE_CONNECTION_AFTER_POLL) is True
    return options


def preset_interval(preset, value):
    if preset not in PRESETS:
        raise ValueError("Unknown polling preset")
    return validate_poll_interval(value if PRESETS[preset] is None else PRESETS[preset])
