"""Privacy-safe state polling instrumentation; no additional device traffic."""
from __future__ import annotations

from dataclasses import dataclass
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

    def snapshot(self) -> dict:
        return {
            "attempts": self.attempts,
            "successes": self.successes,
            "consecutive_failures": self.consecutive_failures,
            "outcome": self.outcome,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_duration_ms": self.last_duration_ms,
        }
