"""Run Tapo Local inside a real Home Assistant core with a simulated HS300."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import custom_components  # noqa: E402
from hs300_simulator import SimulatedHS300  # noqa: E402

# The test plugin ships its own custom_components package; add this repository's.
custom_components.__path__ = [
    str(ROOT / "custom_components"), *custom_components.__path__
]


@pytest.fixture(autouse=True)
def _custom_integration(enable_custom_integrations, socket_enabled):
    """Load this repository's integration and allow loopback sockets."""


@pytest.fixture(scope="session", autouse=True)
def mock_bluetooth_adapters():
    """Skip the test plugin's Bluetooth setup; this integration uses none."""


@pytest.fixture
async def strip():
    """A strip with KLAP and discovery available, and legacy XOR closed."""
    device = SimulatedHS300()
    await device.start_klap()
    await device.start_discovery()
    yield device
    await device.close()


@pytest.fixture(autouse=True)
def polling_clock(monkeypatch):
    """Run actual poll gates against a deterministic monotonic test clock."""
    import asyncio
    from custom_components.tapo_local import coordinator
    from custom_components.tapo_local.polling import PollGate

    class Clock:
        now = 0.0

        def time(self):
            return self.now

        async def sleep(self, delay):
            self.now += delay
            await asyncio.sleep(0)

    clock = Clock()
    monkeypatch.setattr(
        coordinator, "PollGate",
        lambda: PollGate(clock=clock.time, sleep=clock.sleep),
    )
    return clock
