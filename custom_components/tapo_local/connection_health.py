"""Privacy-safe state polling instrumentation; no additional device traffic."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic


@dataclass
class ConnectionHealth:
    """Track completed poll outcomes, never record remote exception text."""

    attempts: int = 0
    successes: int = 0
    consecutive_failures: int = 0
    outcome: str = "not_polled"
    last_success: datetime | None = None
    last_duration_ms: int | None = None

    _trace_until: float = field(default=0.0, init=False, repr=False)
    _trace: deque = field(default_factory=lambda: deque(maxlen=128), init=False, repr=False)

    def start_trace(self) -> None:
        """Enable a fresh, in-memory, privacy-safe 15-minute poll trace."""
        self._trace.clear()
        self._trace_until = monotonic() + 900

    def _trace_active(self) -> bool:
        if monotonic() >= self._trace_until:
            self._trace.clear()
            self._trace_until = 0.0
            return False
        return True

    def record(self, started: float, outcome: str) -> None:
        if outcome not in {"success", "unreachable", "authentication", "stale", "cancelled", "error"}:
            raise ValueError("Unknown poll outcome")
        self.attempts += 1
        self.outcome = outcome
        self.last_duration_ms = max(0, round((monotonic() - started) * 1000))
        if outcome == "success":
            self.successes += 1
            self.consecutive_failures = 0
            self.last_success = datetime.now(timezone.utc)
        elif outcome != "cancelled":
            self.consecutive_failures += 1

        if self._trace_active():
            self._trace.append({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "outcome": outcome,
                "duration_ms": self.last_duration_ms,
            })

    def snapshot(self) -> dict:
        return {
            "troubleshooting_trace": list(self._trace) if self._trace_active() else [],
            "attempts": self.attempts,
            "successes": self.successes,
            "consecutive_failures": self.consecutive_failures,
            "outcome": self.outcome,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_duration_ms": self.last_duration_ms,
        }
