"""Per-device polling limits shared by normal and forced refreshes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from time import monotonic
from typing import Any

from .const import MAX_POLL_INTERVAL, MIN_POLL_INTERVAL


def validate_poll_interval(value: Any) -> int:
    """Accept only whole seconds in the supported configurable range."""
    if isinstance(value, bool):
        raise ValueError("Polling interval must be a whole number")
    try:
        seconds = int(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("Polling interval must be a whole number") from exc
    if not isinstance(value, str) and seconds != value:
        raise ValueError("Polling interval must be a whole number")
    if not MIN_POLL_INTERVAL <= seconds <= MAX_POLL_INTERVAL:
        raise ValueError("Polling interval is outside the allowed range")
    return seconds


def normalize_poll_interval(value: Any, default: int) -> int:
    """Safely clamp historical options, even if the stored value is invalid."""
    if isinstance(value, bool):
        return default
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(MIN_POLL_INTERVAL, min(MAX_POLL_INTERVAL, seconds))


class PollGate:
    """Serialize device polls and enforce a minimum quiet period after each.

    This uses monotonic time, not the wall clock. The completion timestamp is
    recorded even on failure or cancellation, so an immediate retry cannot
    bypass the limit. A cancelled waiter that never polls does not change it.
    """

    def __init__(self, *, clock=monotonic, sleep=asyncio.sleep) -> None:
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._finished_at: float | None = None

    @asynccontextmanager
    async def slot(self):
        """Wait for the next permitted poll, then exclusively occupy its slot."""
        async with self._lock:
            while self._finished_at is not None:
                remaining = MIN_POLL_INTERVAL - (self._clock() - self._finished_at)
                if remaining <= 0:
                    break
                await self._sleep(remaining)
            try:
                yield
            finally:
                self._finished_at = self._clock()
