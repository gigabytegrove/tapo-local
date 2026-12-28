"""Optional signed access-history reads, isolated from bolt control.

The getLockLogs/getLockLogCount schema is a research candidate from the
unmerged python-kasa PR #1646 (HTTPS variant), not a verified DLKLAP API.
Only explicitly returned fields are interpreted. No credential writes.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
from time import monotonic
from typing import Any

from .dlklap_backend import DLKLAPConnectionError, DLKLAPLocalError, DLKLAPSessionError

MODELS = frozenset(("DL100", "DL105", "DL110", "DL130", "DLW10"))
POLL_SECONDS = 120
RETRY_SECONDS = 600
MAX_RECORDS = 25
MAX_SCAN = 512
METHODS = {
    "app": "app", "manual": "manual", "keypad": "keypad", "pin": "keypad",
    "fingerprint": "fingerprint", "nfc": "nfc", "homekit": "homekit",
    "bluetooth": "bluetooth", "key": "key", "palm_vein": "palm_vein",
    "palm vein": "palm_vein", "voice": "voice",
}
EVENT_TYPES = frozenset(("lock", "unlock", "access_failed", "access", "alarm"))
NATIVE_METHODS = {1: "fingerprint", 3: "app", 5: "keypad", 7: "manual", 10: "alexa"}
# DL105 firmware 1.0.12, reported in issue #31. Unknown codes are not failures.
NATIVE_WRONG_TRY = {
    0: ("fingerprint", "Failed fingerprint attempt"),
    1: ("keypad", "Too many failed keypad-code attempts"),
}
RESULTS = {"success": "success", "successful": "success", "accepted": "success",
           "failed": "failed", "failure": "failed", "denied": "failed"}


def _payload(value: Any) -> dict:
    if not isinstance(value, dict):
        return {}
    for key in ("lock", "lock_info"):
        if isinstance(value.get(key), dict):
            return value[key]
    return value


def _timestamp(value: Any) -> int | None:
    # Never use poll time, last_onoff_time, or an uncalibrated device clock
    # field as evidence of an unlock.
    if type(value) is not int:
        return None
    if 946684800000 <= value < 4102444800000:
        value //= 1000
    return value if 946684800 <= value < 4102444800 else None


def as_datetime(value: int | None) -> datetime | None:
    return datetime.fromtimestamp(value, timezone.utc) if value is not None else None


def _method(value: Any) -> str | None:
    return METHODS.get(value.strip().lower()) if isinstance(value, str) else None


def _user(value: Any) -> str | None:
    # Only the explicit label field is accepted. Do not expose likely PINs,
    # raw credential objects, byte strings, or control characters.
    if not isinstance(value, str) or not 0 < len(value) <= 80:
        return None
    value = value.strip()
    return value if value and value.isprintable() and not value.isdecimal() else None


def _result(value: Any) -> str | None:
    return RESULTS.get(value.strip().lower()) if isinstance(value, str) else None


def _record(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    timestamp = _timestamp(value.get("timestamp"))
    event_type = value.get("event_type")
    if timestamp is None or not isinstance(event_type, str):
        return None
    event_type = event_type.strip().lower()
    if event_type not in EVENT_TYPES:
        return None
    outcome = _result(value.get("result"))
    if outcome == "failed" or event_type == "access_failed":
        event_type, outcome = "access_failed", "failed"
    return {"timestamp": timestamp, "event_type": event_type,
            "method": _method(value.get("method")), "user": _user(value.get("user")),
            "result": outcome}


def _decode_label(value: Any) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= 512:
        return None
    try:
        return _user(base64.b64decode(value, validate=True).decode("utf-8"))
    except (binascii.Error, UnicodeError, ValueError):
        return None


def _alarm_code(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _native_record(value: Any) -> dict | None:
    """Decode only the native record types reported in issue #31."""
    if not isinstance(value, dict):
        return None
    timestamp = _timestamp(value.get("timestamp"))
    task = value.get("task_type")
    if timestamp is None or type(task) is not int or task not in (0, 1, 2):
        return None
    event_type = {0: "lock", 1: "unlock", 2: "alarm"}[task]
    details = value.get({0: "lock_type", 1: "unlock_type", 2: "alarm_type"}[task])
    details = details if isinstance(details, dict) else {}
    method = None
    result = "success" if task in (0, 1) else None
    if task == 1 and type(details.get("type")) is int:
        method = NATIVE_METHODS.get(details["type"])
    alarm = {}
    if task == 2:
        alarm_type = _alarm_code(details.get("type"))
        wrong_try_type = _alarm_code(details.get("wrong_try_type"))
        description = "Unrecognized lock alarm"
        if wrong_try_type in NATIVE_WRONG_TRY:
            method, description = NATIVE_WRONG_TRY[wrong_try_type]
            # Preserve the published beta's access_failed event contract.
            event_type, result = "access_failed", "failed"
        alarm = {
            "alarm_type": alarm_type,
            "wrong_try_type": wrong_try_type,
            "description": description,
        }
    index = value.get("record_index")
    if type(index) is not int or not 0 <= index <= 2**63 - 1:
        index = None
    return {
        "record_index": index, "timestamp": timestamp, "event_type": event_type,
        "method": method, "result": result,
        "user": _decode_label(details.get("user_name")) if task == 1 else None,
        "credential": _decode_label(details.get("name")) if task == 1 else None,
        **alarm,
    }


def record_key(record: dict) -> tuple:
    index = record.get("record_index")
    if index is not None:
        return ("native", record["timestamp"], index)
    return tuple(record.get(key) for key in ("timestamp", "event_type", "method", "user", "credential", "result", "alarm_type", "wrong_try_type"))


def normalize_native(response: Any) -> dict:
    """Normalize signed getDoorlockRecords replies without inventing fields."""
    raw = _payload(response).get("record_list")
    unique = {}
    if isinstance(raw, list):
        for item in raw[:MAX_SCAN]:
            record = _native_record(item)
            if record is not None:
                unique[record_key(record)] = record
    supported = isinstance(raw, list) and (not raw or bool(unique))
    ordered = sorted(unique.values(), key=lambda item: (
        item["timestamp"], item["record_index"] if item["record_index"] is not None else -1
    ), reverse=True)
    records = ordered[:MAX_RECORDS]
    return {
        "supported": supported, "history_supported": supported, "total": None,
        "records": records,
        "last_unlock": next((r for r in records if r["event_type"] == "unlock"), None),
        "last_result": next((r["result"] for r in ordered if r["result"] is not None), None),
        "last_alarm": next((r for r in ordered if "description" in r), None),
    }


def normalize(status: Any, logs: Any, count: Any) -> dict:
    """Normalize known candidate shapes; missing data stays unknown."""
    status, logs, count = _payload(status), _payload(logs), _payload(count)
    raw = logs.get("log_list")
    history = isinstance(raw, list)
    unique = {}
    if history:
        # Bound parsing and storage. Unknown schemas never become fake events.
        for item in raw[:MAX_SCAN]:
            record = _record(item)
            if record is not None:
                unique[record_key(record)] = record
    # A nonempty list containing no recognized records is not evidence of support.
    history = history and (not raw or bool(unique))
    records = sorted(unique.values(), key=lambda item: item["timestamp"], reverse=True)[:MAX_RECORDS]
    total = count.get("total_count")
    if type(total) is not int or not 0 <= total <= 2**31 - 1:
        total = None
    last = next((r for r in records if r["event_type"] == "unlock"), None)
    direct_time = _timestamp(status.get("last_unlock_time"))
    direct_method = _method(status.get("last_unlock_method"))
    direct_user = _user(status.get("last_unlock_user"))
    direct_result = _result(status.get("last_unlock_result"))
    if direct_result != "failed" and direct_time is not None:
        if last is None or direct_time > last["timestamp"]:
            last = {"timestamp": direct_time, "event_type": "unlock",
                    "method": direct_method, "user": direct_user, "result": direct_result}
        elif direct_time == last["timestamp"]:
            last = {**last, "method": last["method"] or direct_method,
                    "user": last["user"] or direct_user,
                    "result": last["result"] or direct_result}
    elif last is None and direct_result != "failed" and (direct_method is not None or direct_user is not None):
        last = {"timestamp": None, "event_type": "unlock", "method": direct_method,
                "user": direct_user, "result": direct_result}
    # Avoid creating synthetic historical records from current status.
    latest_result = records[0]["result"] if records else direct_result
    return {"supported": history or total is not None or last is not None or direct_result is not None,
            "history_supported": history, "total": total, "records": records,
            "last_unlock": last, "last_result": latest_result}


class EventCursor:
    """Suppress initial history and duplicate events within one runtime."""

    def __init__(self) -> None:
        self.watermark: int | None = None
        self.keys: set[tuple] = set()
        self.initialized = False

    def advance(self, records: list[dict]) -> list[dict]:
        if not self.initialized:
            self.initialized = True
            if records:
                self.watermark = max(r["timestamp"] for r in records)
                self.keys = {record_key(r) for r in records if r["timestamp"] == self.watermark}
            return []
        if not records:
            return []
        newest = max(r["timestamp"] for r in records)
        if self.watermark is None:
            self.watermark = newest
            self.keys = {record_key(r) for r in records if r["timestamp"] == newest}
            return list(reversed(records))
        previous = self.watermark
        emitted = [r for r in reversed(records)
                   if r["timestamp"] > previous
                   or (r["timestamp"] == previous and record_key(r) not in self.keys)]
        if newest > previous:
            self.watermark = newest
            self.keys = {record_key(r) for r in records if r["timestamp"] == newest}
        elif newest == previous:
            self.keys.update(record_key(r) for r in records if r["timestamp"] == newest)
        return emitted


class LockAccessReader:
    """Bound optional polling; failures cannot invalidate the main lock poll."""

    def __init__(self) -> None:
        self.next_poll = 0.0
        self.snapshot: dict = {}
        self.diagnostics: dict[str, str] = {}
        self.source: str | None = None

    async def async_update(self, device: Any) -> dict:
        now = monotonic()
        if now < self.next_poll:
            return self.snapshot
        responses: dict[str, dict] = {}
        outcomes: dict[str, str] = {}
        snapshot = None
        if self.source != "legacy":
            try:
                response = await device.async_read_access("getDoorlockRecords")
                outcomes["getDoorlockRecords"] = "response_received"
                native = normalize_native(response)
                if native["supported"]:
                    snapshot = native
                    self.source = "native"
            except (DLKLAPConnectionError, DLKLAPSessionError):
                outcomes["getDoorlockRecords"] = "transport_or_signature_failure"
                return self._finish(None, outcomes)
            except DLKLAPLocalError:
                outcomes["getDoorlockRecords"] = "device_rejected"
            if self.source == "native":
                return self._finish(snapshot, outcomes)

        if snapshot is None:
            for method in ("getLockStatus", "getLockLogs", "getLockLogCount"):
                try:
                    responses[method] = await device.async_read_access(method)
                    outcomes[method] = "response_received"
                except (DLKLAPConnectionError, DLKLAPSessionError):
                    outcomes[method] = "transport_or_signature_failure"
                    return self._finish(None, outcomes)
                except DLKLAPLocalError:
                    outcomes[method] = "device_rejected"
            snapshot = normalize(responses.get("getLockStatus"), responses.get("getLockLogs"),
                                 responses.get("getLockLogCount"))
            if snapshot["history_supported"]:
                self.source = "legacy"
        return self._finish(snapshot, outcomes)

    def _finish(self, snapshot: dict | None, outcomes: dict[str, str]) -> dict:
        valid = bool(snapshot and snapshot["supported"])
        if valid:
            self.snapshot = {**snapshot, "fresh": True}
        else:
            self.snapshot = {**(self.snapshot or normalize({}, {}, {})), "fresh": False}
        self.diagnostics = outcomes
        self.next_poll = monotonic() + (POLL_SECONDS if valid else RETRY_SECONDS)
        return self.snapshot
