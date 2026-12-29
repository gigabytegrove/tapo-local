"""Strict identity matching for experimental DLKLAP locks."""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from .const import lock_base_model

CONF_LOCK_IDENTITY_MAC = "lock_identity_mac"

MAC_KEYS = (
    "mac",
    "deviceMac",
    "device_mac",
    "mic_mac",
    "mac_address",
    "macAddress",
)

ID_KEYS = (
    "device_id",
    "deviceId",
)


def stable_id(value: Any) -> str | None:
    """Reject empty identifiers and IP-address fallbacks."""

    if not isinstance(value, str):
        return None

    value = value.strip()

    if not value or len(value) > 256:
        return None

    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value

    return None


def normalize_mac(value: Any) -> str | None:
    """Accept only structurally valid unicast MAC addresses."""

    if not isinstance(value, str):
        return None

    value = value.strip()

    patterns = (
        r"[0-9A-Fa-f]{12}",
        r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}",
        r"(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}",
    )

    if not any(re.fullmatch(pattern, value) for pattern in patterns):
        return None

    normalized = value.replace(":", "").replace("-", "").upper()

    if normalized in {"000000000000", "FFFFFFFFFFFF"}:
        return None

    if int(normalized[:2], 16) & 1:
        return None

    return normalized


def extract_mac(record: dict[str, Any]) -> str | None:
    """Reject contradictory or malformed MAC evidence."""

    observed = set()

    for key in MAC_KEYS:
        value = record.get(key)

        if value in (None, ""):
            continue

        normalized = normalize_mac(value)

        if normalized is None:
            return "!"

        observed.add(normalized)

    if len(observed) > 1:
        return "!"

    return next(iter(observed), None)


def match_owner_lock(
    records: list[dict[str, Any]],
    *,
    model: str,
    local_id: str | None,
    local_mac: str | None,
) -> dict[str, Any] | None:
    """Require a unique owner record with matching identity evidence."""

    expected_model = lock_base_model(model)
    local_id = stable_id(local_id)

    if local_mac and normalize_mac(local_mac) is None:
        return None

    local_mac = normalize_mac(local_mac)

    if local_id:
        exact = [
            record for record in records
            if stable_id(record.get("device_id")) == local_id
        ]

        if exact:
            if len(exact) != 1:
                return None

            record = exact[0]

            if lock_base_model(record.get("model")) != expected_model:
                return None

            owner_mac = extract_mac(record)

            if owner_mac == "!":
                return None

            if local_mac and owner_mac and local_mac != owner_mac:
                return None

            return record

    if local_mac is None:
        return None

    matches = [
        record for record in records
        if lock_base_model(record.get("model")) == expected_model
        and extract_mac(record) == local_mac
        and stable_id(record.get("device_id")) is not None
    ]

    return matches[0] if len(matches) == 1 else None


def runtime_identity_matches(
    records: list[dict[str, Any]],
    expected_id: str,
    expected_mac: str | None,
    *,
    require_evidence: bool,
) -> bool:
    """Check available device evidence without trusting a model alone."""

    expected_id = stable_id(expected_id)

    if expected_id is None:
        return False

    expected_mac = normalize_mac(expected_mac)
    positive = False

    for record in records:
        for key in ID_KEYS:
            value = record.get(key)

            if value in (None, ""):
                continue

            if stable_id(value) != expected_id:
                return False

            positive = True

        observed_mac = extract_mac(record)

        if observed_mac == "!":
            return False

        if observed_mac and expected_mac:
            if observed_mac != expected_mac:
                return False

            positive = True

    return positive or not require_evidence


def signed_state_mac(record: dict[str, Any], *, expected_id: str | None,
                     expected_model: str, signatures_verified: bool) -> str | None:
    """Register a MAC only with verified signed state and exact device identity."""
    if not signatures_verified or not stable_id(expected_id):
        return None
    ids = [record[key] for key in ID_KEYS if record.get(key)]
    if not ids or any(value != expected_id for value in ids):
        return None
    if lock_base_model(record.get("model")) != lock_base_model(expected_model):
        return None
    mac = extract_mac(record)
    return normalize_mac(mac)
