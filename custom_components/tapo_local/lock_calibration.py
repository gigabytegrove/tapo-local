"""Read-only, identity-bound calibration for experimental DLKLAP locks."""

from __future__ import annotations

import asyncio
from typing import Any

from .const import (
    CONF_DL100_DEVICE_ID,
    CONF_TRANSPORT,
    TRANSPORT_DLKLAP,
    is_experimental_lock_model,
    lock_base_model,
)
from .errors import TPLinkLocalRuntimeError
from .lock_identity import stable_id, runtime_identity_matches

CONF_LOCK_CALIBRATION = "lock_status_calibration"
CALIBRATION_VERSION = 2
CONF_EXPERIMENTAL_CONTROL = "experimental_lock_control"

CALIBRATION_POSITIONS = (
    "Locked",
    "Unlocked",
    "Locked",
)


class CalibrationError(ValueError):
    """Calibration could not establish a trustworthy state."""


def status_code(value: Any) -> int | None:
    """Accept only currently qualified candidate bolt-state codes."""

    if type(value) is int and value in (0, 1):
        return value

    if type(value) is str and value in ("0", "1"):
        return int(value)

    return None


def identity_binding(entry: Any) -> dict[str, str] | None:
    """Bind calibration to an existing experimental lock entry."""

    data = entry.data

    if data.get(CONF_TRANSPORT) != TRANSPORT_DLKLAP:
        return None

    model = lock_base_model(data.get("model"))

    if not is_experimental_lock_model(model):
        return None

    unique_id = stable_id(entry.unique_id)
    pending_id = data.get(CONF_DL100_DEVICE_ID)
    host = data.get("host")

    if unique_id is None or not isinstance(host, str) or not host:
        return None

    if pending_id is not None and stable_id(pending_id) != unique_id:
        return None

    return {
        "device_id": unique_id,
        "model": model,
        "host": host,
    }


def build_calibration(
    binding: dict[str, str],
    samples: list[int],
) -> dict[str, Any]:
    """Require a reproducible Locked-Unlocked-Locked sequence."""

    if len(samples) != 3:
        raise CalibrationError("Three observations are required")

    if any(type(value) is not int for value in samples):
        raise CalibrationError("Invalid bolt-state observation")

    locked, unlocked, repeated_locked = samples

    if {locked, unlocked} != {0, 1}:
        raise CalibrationError("Bolt-state codes must be distinct")

    if repeated_locked != locked:
        raise CalibrationError("Locked observation was not reproducible")

    return {
        "version": CALIBRATION_VERSION,
        "identity": dict(binding),
        "locked_code": locked,
        "unlocked_code": unlocked,
    }


def calibrated_label(
    entry: Any,
    value: Any,
) -> str | None:
    """Interpret a fresh observation using this entry's calibration."""

    binding = identity_binding(entry)

    if binding is None:
        return None

    record = entry.options.get(CONF_LOCK_CALIBRATION)

    if not isinstance(record, dict):
        return None

    if (
        type(record.get("version")) is not int
        or record["version"] != CALIBRATION_VERSION
        or not isinstance(record.get("identity"), dict)
        or any(record["identity"].get(key) != binding[key] for key in ("device_id", "model"))
    ):
        return None

    locked = record.get("locked_code")
    unlocked = record.get("unlocked_code")

    if (
        type(locked) is not int
        or type(unlocked) is not int
        or {locked, unlocked} != {0, 1}
    ):
        return None

    observed = status_code(value)

    if observed == locked:
        return "Locked"

    if observed == unlocked:
        return "Unlocked"

    return None


async def async_capture_status(
    entry: Any,
    binding: dict[str, str],
) -> int:
    """Obtain two consistent local readings without sending commands."""

    if identity_binding(entry) != binding:
        raise CalibrationError("Lock identity changed")

    coordinator = getattr(entry, "runtime_data", None)
    device = getattr(coordinator, "device", None)

    if device is None or not getattr(device, "read_only", False):
        raise CalibrationError("Experimental runtime is unavailable")

    if getattr(device, "expected_device_id", None) != binding["device_id"]:
        raise CalibrationError("Saved session identity could not be verified")

    if (
        getattr(device, "host", None) != binding["host"]
        or lock_base_model(getattr(device, "model", None))
        != binding["model"]
    ):
        raise CalibrationError("Runtime identity mismatch")

    observations: list[int] = []

    for index in range(2):
        if index:
            await asyncio.sleep(0.5)

        try:
            state = await device.get_state()
        except TPLinkLocalRuntimeError as exc:
            raise CalibrationError("Local status query failed") from exc

        if identity_binding(entry) != binding:
            raise CalibrationError("Lock identity changed during reading")

        info = state.get("sysinfo") if isinstance(state, dict) else None

        if not isinstance(info, dict):
            raise CalibrationError("No usable lock status")

        if lock_base_model(info.get("model")) != binding["model"]:
            raise CalibrationError("Unexpected lock model")

        if not runtime_identity_matches(
            [info],
            binding["device_id"],
            getattr(device, "expected_mac", None),
            require_evidence=False,
        ):
            raise CalibrationError("Unexpected lock identity")

        code = status_code(info.get("lock_status"))

        if code is None:
            raise CalibrationError("Unknown or non-terminal lock status")

        observations.append(code)

    if observations[0] != observations[1]:
        raise CalibrationError("Lock state changed during observation")

    return observations[0]


def experimental_control_allowed(
    entry: Any,
    expected_id: str,
    host: str,
    model: str,
) -> bool:
    """Enable ordinary lock control after successful identity-bound calibration.

    The old experimental_lock_control option is intentionally ignored so
    existing calibrated entries upgrade without a second approval step.
    """

    binding = identity_binding(entry)

    if binding is None:
        return False

    if (
        binding["device_id"] != expected_id
        or binding["host"] != host
        or binding["model"] != lock_base_model(model)
    ):
        return False

    # Status calibration alone does not establish a new command encoding.
    # The community-tested experimental command path uses 0/1.
    return (
        calibrated_label(entry, 0) == "Locked"
        and calibrated_label(entry, 1) == "Unlocked"
    )
