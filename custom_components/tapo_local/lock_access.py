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

from .const import lock_base_model, DEFAULT_LOCK_HISTORY_INTERVAL
from .polling import normalize_history_interval
from .dlklap_backend import DLKLAPConnectionError, DLKLAPLocalError, DLKLAPSessionError

MODELS = frozenset(("DL100", "DL105", "DL110", "DL130", "DLW10"))
POLL_SECONDS = DEFAULT_LOCK_HISTORY_INTERVAL
RETRY_SECONDS = 600
MAX_RECORDS = 25
MAX_SCAN = 512
METHODS = {
    "app": "app", "manual": "manual", "keypad": "keypad", "pin": "keypad",
    "fingerprint": "fingerprint", "nfc": "nfc", "homekit": "homekit",
    "bluetooth": "bluetooth", "key": "key", "palm_vein": "palm_vein",
    "palm vein": "palm_vein", "voice": "voice",
}
DOORBELL_RING = "doorbell_ring"
# Accept explicit press/ring labels or the DL105 numeric pair confirmed in #31.
DOORBELL_LABELS = frozenset((DOORBELL_RING, "doorbell_press", "doorbell_pressed"))
EVENT_TYPES = frozenset(("lock", "unlock", "access_failed", "access", "alarm", DOORBELL_RING))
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


def _is_ring(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in DOORBELL_LABELS


def _ring_record(timestamp: int, index: int | None = None) -> dict:
    return {"record_index": index, "timestamp": timestamp, "event_type": DOORBELL_RING,
            "method": None, "user": None, "credential": None, "result": None}


def _record(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    timestamp = _timestamp(value.get("timestamp"))
    event_type = value.get("event_type")
    if timestamp is None or not isinstance(event_type, str):
        return None
    event_type = event_type.strip().lower()
    if _is_ring(event_type):
        # A visitor event is not an access attempt. Ignore credential metadata.
        return _ring_record(timestamp)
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


def _native_record(value: Any, *, model: Any = None) -> dict | None:
    """Decode only the native record types reported in issue #31."""
    if not isinstance(value, dict):
        return None
    timestamp = _timestamp(value.get("timestamp"))
    task = value.get("task_type")
    if timestamp is None:
        return None
    index = value.get("record_index")
    if type(index) is not int or not 0 <= index <= 2**63 - 1:
        index = None
    # DL105 hardware records from #31: task_type=3 AND record fetch_type=4.
    # This is the record's category, not the request mask (which remains 7).
    if (lock_base_model(model) == "DL105"
            and type(task) is int and task == 3
            and type(value.get("fetch_type")) is int and value["fetch_type"] == 4):
        return _ring_record(timestamp, index)
    # A numeric task code alone is insufficient evidence of a ring. Do not
    # override the established lock, unlock, or alarm meanings.
    if (task is None or (type(task) is int and task not in (0, 1, 2)) or _is_ring(task)):
        if _is_ring(value.get("event_type")) or _is_ring(task):
            return _ring_record(timestamp, index)
    if type(task) is not int or task not in (0, 1, 2):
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


def normalize_native(response: Any, *, model: Any = None) -> dict:
    """Normalize signed getDoorlockRecords replies without inventing fields."""
    raw = _payload(response).get("record_list")
    unique = {}
    if isinstance(raw, list):
        for item in raw[:MAX_SCAN]:
            record = _native_record(item, model=model)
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
        "last_doorbell_ring": next((r for r in ordered if r["event_type"] == DOORBELL_RING), None),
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
    ordered = sorted(unique.values(), key=lambda item: item["timestamp"], reverse=True)
    records = ordered[:MAX_RECORDS]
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
    latest_result = next((r["result"] for r in ordered if r["event_type"] != DOORBELL_RING),
                         direct_result)
    return {"supported": history or total is not None or last is not None or direct_result is not None,
            "history_supported": history, "total": total, "records": records,
            "last_unlock": last, "last_result": latest_result,
            "last_doorbell_ring": next((r for r in ordered if r["event_type"] == DOORBELL_RING), None)}


def native_record_summary(response: Any, *, model: Any = None) -> dict:
    """Report only bounded record codes/shapes for hardware qualification.

    No timestamps, IDs, labels, raw data, or arbitrary keys/strings leave
    the parser. The newest records are listed first solely for comparison.
    """
    raw = _payload(response).get("record_list")
    if not isinstance(raw, list):
        return {"record_list_present": False}
    groups: dict[tuple, int] = {}
    recent = []
    items = [item for item in raw[:MAX_SCAN] if isinstance(item, dict)]
    items.sort(key=lambda item: (_timestamp(item.get("timestamp")) or 0,
                                 item.get("record_index") if type(item.get("record_index")) is int else -1),
               reverse=True)
    for item in items:
        task = _alarm_code(item.get("task_type"))
        alarm = item.get("alarm_type")
        alarm = alarm if isinstance(alarm, dict) else {}
        parsed = _native_record(item, model=model)
        kind = parsed["event_type"] if parsed else None
        if kind not in EVENT_TYPES:
            kind = None
        # Only these explicitly selected, integer enum fields are exposed.
        doorbell = item.get("doorbell_type")
        doorbell_code = _alarm_code(doorbell.get("type")) if isinstance(doorbell, dict) else _alarm_code(doorbell)
        ring = item.get("ring_type")
        ring_code = _alarm_code(ring.get("type")) if isinstance(ring, dict) else _alarm_code(ring)
        alarm_code = _alarm_code(alarm.get("type"))
        wrong_try = _alarm_code(alarm.get("wrong_try_type"))
        fetch = _alarm_code(item.get("fetch_type"))
        key = (task, fetch, alarm_code, wrong_try, doorbell_code, ring_code, kind)
        groups[key] = groups.get(key, 0) + 1
        if len(recent) < 8:
            recent.append(key)

    def describe(key: tuple) -> dict:
        task, fetch, alarm, wrong_try, doorbell, ring, kind = key
        return {"task_type": task, "fetch_type": fetch, "alarm_type": alarm, "wrong_try_type": wrong_try,
                "doorbell_type": doorbell, "ring_type": ring, "recognized_event": kind}

    return {"record_list_present": True, "records_returned": len(raw),
            "records_scanned": len(items), "scan_truncated": len(raw) > MAX_SCAN,
            "record_groups": [{**describe(key), "count": count} for key, count in list(groups.items())[:32]],
            "groups_truncated": len(groups) > 32,
            "newest_record_types": [describe(key) for key in recent]}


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

    def __init__(self, interval: int = POLL_SECONDS) -> None:
        self.interval = normalize_history_interval(interval)
        self.next_poll = 0.0
        self.snapshot: dict = {}
        self.diagnostics: dict[str, str] = {}
        self.source: str | None = None
        self.native_summary: dict = {}

    async def async_probe_doorbell(self, device: Any) -> dict:
        """On-demand signed comparison; never replace the operational history."""
        result = {"normal_fetch_type": 7, "normal": self.native_summary,
                  "candidate_fetch_type": 15}
        try:
            response = await device.async_probe_extended_access()
        except (DLKLAPConnectionError, DLKLAPSessionError):
            return {**result, "candidate_status": "transport_or_signature_failure"}
        except DLKLAPLocalError:
            return {**result, "candidate_status": "device_rejected"}
        return {**result, "candidate_status": "response_received",
                "candidate": native_record_summary(response, model=getattr(device, "model", None))}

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
                model = getattr(device, "model", None)
                self.native_summary = native_record_summary(response, model=model)
                native = normalize_native(response, model=model)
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
        self.next_poll = monotonic() + (self.interval if valid else max(self.interval, RETRY_SECONDS))
        return self.snapshot
