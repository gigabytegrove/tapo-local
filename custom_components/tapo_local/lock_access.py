"""Optional signed access-history reads, isolated from bolt control.

The getLockLogs/getLockLogCount schema is a research candidate from the
unmerged python-kasa PR #1646 (HTTPS variant), not a verified DLKLAP API.
Only explicitly returned fields are interpreted. No credential writes.
"""
from __future__ import annotations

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
EVENT_TYPES = frozenset(("lock", "unlock", "access_failed", "access"))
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


def record_key(record: dict) -> tuple:
    return tuple(record[key] for key in ("timestamp", "event_type", "method", "user", "result"))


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

    async def async_update(self, device: Any) -> dict:
        now = monotonic()
        if now < self.next_poll:
            return self.snapshot
        responses: dict[str, dict] = {}
        outcomes: dict[str, str] = {}
        for method in ("getLockStatus", "getLockLogs", "getLockLogCount"):
            try:
                responses[method] = await device.async_read_access(method)
                outcomes[method] = "response_received"
            except (DLKLAPConnectionError, DLKLAPSessionError):
                outcomes[method] = "transport_or_signature_failure"
                break
            except DLKLAPLocalError:
                outcomes[method] = "device_rejected"
        snapshot = normalize(responses.get("getLockStatus"), responses.get("getLockLogs"),
                             responses.get("getLockLogCount"))
        self.diagnostics = outcomes
        self.snapshot = snapshot
        self.next_poll = monotonic() + (POLL_SECONDS if snapshot["supported"] else RETRY_SECONDS)
        return snapshot
