"""Data coordinator for Tapo Local."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from time import monotonic
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_POLL_INTERVAL,
    CONF_LOCK_HISTORY_INTERVAL,
    DEFAULT_LOCK_HISTORY_INTERVAL,
    CONF_CLOSE_CONNECTION_AFTER_POLL,
    CONF_TRANSPORT,
    CONF_ENCRYPTION_TYPE,
    DOMAIN,
    DEFAULT_LOCK_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    TRANSPORT_DLKLAP,
    TRANSPORT_SMART,
    TRANSPORT_XOR,
)
from .dlklap_backend import DLKLAPConnectionError, DLKLAPSessionError
from .errors import TPLinkLocalAuthError, TPLinkLocalRuntimeError
from .lock_recovery import LockAddressRecovery
from .polling import PollGate, normalize_poll_interval, normalize_history_interval, failure_quiet_period
from .connection_health import ConnectionHealth
from .const import lock_base_model
from .lock_access import LockAccessReader, MODELS
from .discovery import DISCOVERY_SUPPORTED
from .lock_session_store import LockSessionStore
from .transport_migration import async_check_transport, device_label, entry_mac

_LOGGER = logging.getLogger(__name__)
_POLL_GATES_KEY = f"{DOMAIN}_poll_gates"

# DLKLAP locks are battery-powered Wi-Fi devices. A single missed LAN poll should not
# immediately make every Home Assistant entity unavailable. Retain the last
# known-good state for two consecutive transport failures, then mark the device
# unavailable on the third miss. Protocol/session failures are never masked.
DLKLAP_CONNECTION_GRACE_POLLS = 2

# A plug can refuse a valid login briefly while it restarts. Ask the owner for
# credentials only when a working device keeps refusing them.
AUTH_FAILURES_BEFORE_PROMPT = 3

# A legacy device that stops answering may have switched to KLAP. Check after a
# few failed polls, then only occasionally while it stays offline.
LEGACY_TRANSPORT_CHECK_AFTER = 3
LEGACY_TRANSPORT_CHECK_EVERY = 60


class TPLinkLocalCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll a device through its deterministic local backend."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        device: Any,
    ) -> None:
        self.entry = entry
        self.device = device
        self.sysinfo: dict[str, Any] = {}
        self.model = str(entry.data.get("model", "Unknown"))
        self.is_lock = entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP
        self.has_pir = False
        if not self.is_lock and hasattr(device, "close_connection_after_poll"):
            device.close_connection_after_poll = (
                entry.options.get(CONF_CLOSE_CONNECTION_AFTER_POLL) is True
            )
        self._last_good_data: dict[str, Any] | None = None
        self._consecutive_connection_failures = 0
        self._consecutive_auth_failures = 0
        self._address_recovery = LockAddressRecovery(hass, entry) if self.is_lock else None

        self.lock_access_reader = (
            LockAccessReader(normalize_history_interval(
                entry.options.get(CONF_LOCK_HISTORY_INTERVAL, DEFAULT_LOCK_HISTORY_INTERVAL)
            )) if self.is_lock and lock_base_model(self.model) in MODELS else None
        )
        self.connection_health = ConnectionHealth()
        self.last_recovery_result = "not_attempted"
        self._doorbell_probe_result = None
        self._doorbell_probe_requested = False
        self._connection_test_task = None
        self.lock_access: dict[str, Any] = {}
        self.session_store: LockSessionStore | None = None

        default_interval = (
            DEFAULT_LOCK_POLL_INTERVAL if self.is_lock else DEFAULT_POLL_INTERVAL
        )
        poll_interval = normalize_poll_interval(
            entry.options.get(CONF_POLL_INTERVAL, default_interval), default_interval
        )
        # Keep the rate limiter across config-entry reloads, reconfiguration
        # and transport migration. All child entities share this device gate.
        gates = hass.data.setdefault(_POLL_GATES_KEY, {})
        gate_key = entry.unique_id or entry.entry_id
        if gate_key not in gates:
            gates[gate_key] = PollGate()
        self._poll_gate = gates[gate_key]

        super().__init__(
            hass,
            logger=_LOGGER,
            name=f"Tapo Local {entry.title}",
            config_entry=entry,
            update_interval=timedelta(seconds=poll_interval),
        )

    @property
    def lock_status_is_fresh(self) -> bool:
        """Return whether the last lock poll actually succeeded."""
        return (
            self.is_lock
            and self.last_update_success
            and self._consecutive_connection_failures == 0
        )

    async def _async_check_legacy_transport(self) -> None:
        """Reload a running XOR entry once its device offers only KLAP.

        Setup then verifies the device and updates the entry, or asks for the
        account credentials. The first refresh is handled by setup itself.
        """
        if (
            self._last_good_data is None
            or self.entry.data.get(CONF_TRANSPORT, TRANSPORT_XOR) not in (TRANSPORT_XOR, TRANSPORT_SMART)
        ):
            return
        self._consecutive_connection_failures += 1
        failures = self._consecutive_connection_failures
        if (
            failures != LEGACY_TRANSPORT_CHECK_AFTER
            and failures % LEGACY_TRANSPORT_CHECK_EVERY
        ):
            return
        check = await async_check_transport(
            self.entry.data[CONF_HOST], entry_mac(self.entry)
        )
        if check.status == DISCOVERY_SUPPORTED and check.connection and (
            self.entry.data.get(CONF_TRANSPORT, TRANSPORT_XOR) == TRANSPORT_XOR
            or (check.connection["encryption_type"] == "TPAP" and self.entry.data.get(CONF_ENCRYPTION_TYPE) != "TPAP")
        ):
            _LOGGER.warning(
                "%s stopped answering its legacy local interface but offers "
                "a new authenticated protocol; reloading the entry to update its connection",
                device_label(self.entry),
            )
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    async def _async_update_data(self) -> dict[str, Any]:
        # Scheduled, explicit and service-triggered coordinator refreshes all
        # take the same slot, including the first refresh after a reload.
        quiet = 10
        if self.entry.options.get("failure_backoff") is True:
            quiet = failure_quiet_period(
                int(self.update_interval.total_seconds()), self.connection_health.consecutive_failures
            )
        async with self._poll_gate.slot(quiet):
            started = monotonic()
            outcome = "error"
            try:
                data = await self._async_poll_data()
                outcome = "stale" if self.is_lock and self._consecutive_connection_failures else "success"
                return data
            except ConfigEntryAuthFailed:
                outcome = "authentication"
                raise
            except UpdateFailed as exc:
                outcome = "authentication" if isinstance(exc.__cause__, TPLinkLocalAuthError) else "unreachable"
                raise
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            finally:
                self.connection_health.record(started, outcome)
                self._update_connection_issue(outcome)

    def _update_connection_issue(self, outcome):
        """Surface persistent failures once; clear the repair on successful recovery."""
        from homeassistant.helpers import issue_registry as ir
        issue_id = f"connection_{self.entry.entry_id}"
        if outcome == "success":
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        elif outcome != "cancelled" and self.connection_health.consecutive_failures == 5:
            ir.async_create_issue(
                self.hass, DOMAIN, issue_id, is_fixable=False,
                severity=ir.IssueSeverity.WARNING, translation_key="persistent_connection_failure",
                translation_placeholders={"device": self.entry.title},
            )

    async def async_test_connection(self):
        """Use the normal refresh path, including all timing and identity guards."""
        if self._connection_test_task is None or self._connection_test_task.done():
            self._connection_test_task = self.hass.async_create_task(self.async_refresh())
        await asyncio.shield(self._connection_test_task)
        return self.connection_health.outcome == "success"

    async def async_request_doorbell_probe(self):
        """Run an explicitly requested research read within a normal gated poll."""
        self._doorbell_probe_requested = True
        self._doorbell_probe_result = None
        try:
            await self.async_refresh()
            return self._doorbell_probe_result
        finally:
            self._doorbell_probe_requested = False

    async def _async_poll_data(self) -> dict[str, Any]:
        try:
            data = await self.device.get_state()
        except DLKLAPConnectionError as exc:
            if not self.is_lock:
                raise UpdateFailed(str(exc)) from exc
            self._consecutive_connection_failures += 1
            if (
                self._last_good_data is not None
                and self._consecutive_connection_failures <= DLKLAP_CONNECTION_GRACE_POLLS
            ):
                _LOGGER.warning(
                    "DLKLAP lock %s missed local poll %s/%s; retaining last-known state: %s",
                    self.entry.title,
                    self._consecutive_connection_failures,
                    DLKLAP_CONNECTION_GRACE_POLLS,
                    exc,
                )
                return deepcopy(self._last_good_data)

            recovered = (
                await self._address_recovery.try_recover(self.device)
                if self._address_recovery is not None else None
            )
            self.last_recovery_result = "not_verified" if recovered is None else "recovered"
            if recovered is None:
                _LOGGER.error(
                    "DLKLAP lock %s local connection unavailable; no verified new address",
                    self.entry.title,
                )
                raise UpdateFailed(str(exc)) from exc
            data = recovered
        except TPLinkLocalAuthError as exc:
            self._consecutive_auth_failures += 1
            if (
                self.is_lock
                or self._last_good_data is None
                or self._consecutive_auth_failures >= AUTH_FAILURES_BEFORE_PROMPT
            ):
                raise ConfigEntryAuthFailed(
                    f"{device_label(self.entry)}: TP-Link account credentials "
                    "were refused"
                ) from exc
            raise UpdateFailed(f"{device_label(self.entry)}: {exc}") from exc
        except TPLinkLocalRuntimeError as exc:
            if self.is_lock:
                recovered = None
                if (isinstance(exc, DLKLAPSessionError) and self._address_recovery is not None
                        and self._address_recovery._recent_hint() is not None):
                    recovered = await self._address_recovery.try_recover(self.device)
                if recovered is not None:
                    self.last_recovery_result = "recovered"
                if recovered is None:
                    _LOGGER.error(
                        "DLKLAP lock %s protocol/session poll failed; device is being "
                        "marked unavailable: %s", self.entry.title, exc,
                    )
                    raise UpdateFailed(str(exc)) from exc
                data = recovered
            else:
                await self._async_check_legacy_transport()
                raise UpdateFailed(f"{device_label(self.entry)}: {exc}") from exc

        if self.is_lock and self._consecutive_connection_failures:
            _LOGGER.info(
                "DLKLAP lock %s local polling recovered after %s missed poll(s)",
                self.entry.title,
                self._consecutive_connection_failures,
            )
        self._consecutive_connection_failures = 0
        self._consecutive_auth_failures = 0

        self.sysinfo = data["sysinfo"]
        current_model = self.sysinfo.get("model")
        if current_model:
            self.model = str(current_model)

        self.has_pir = (
            False
            if self.is_lock
            else bool(getattr(self.device, "has_pir", False))
        )
        if self.lock_access_reader is not None:
            self.lock_access = await self.lock_access_reader.async_update(self.device)
            data = {**data, "lock_access": self.lock_access}
            if getattr(self, "_doorbell_probe_requested", False):
                self._doorbell_probe_requested = False
                if (lock_base_model(self.model) == "DL105"
                        and self.lock_access_reader.source == "native"
                        and self.lock_access.get("fresh")):
                    self._doorbell_probe_result = await self.lock_access_reader.async_probe_doorbell(self.device)
        self._last_good_data = deepcopy(data)
        return data
