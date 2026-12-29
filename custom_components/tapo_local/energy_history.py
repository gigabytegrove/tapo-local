"""Explicit, idempotent import of supported local daily energy totals."""
from __future__ import annotations

import asyncio
import calendar
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import math

from kasa import Module
from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .errors import TPLinkLocalRuntimeError
from .kasa_feature_entity import TPLinkKasaFeatureEntity


def history_store(hass, entry_id):
    return Store(hass, 1, f"{DOMAIN}.energy_history.{entry_id}",
                 private=True, atomic_writes=True)


def supports_history(target):
    module = target.get_module(Module.Energy)
    return bool(module and module.supports(module.ModuleFeature.PERIODIC_STATS)
                and target.get_feature("current_consumption") is not None)


def daily_totals(year, month, raw, today):
    """Only accept complete, real calendar days with finite nonnegative kWh."""
    if not isinstance(raw, dict):
        raise ValueError("Invalid device energy history")
    result = {}
    for day, value in raw.items():
        if type(day) is not int or not 1 <= day <= calendar.monthrange(year, month)[1]:
            raise ValueError("Invalid device energy history day")
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("Invalid device energy history value")
        day_date = date(year, month, day)
        if day_date < today:
            result[day_date.isoformat()] = float(value)
    return result


def statistics_rows(days, tz):
    """Assign each daily total to its final hour, without invented hourly data."""
    result = []
    total = 0.0
    for key, value in sorted(days.items()):
        day = date.fromisoformat(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("Invalid saved energy history")
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
        end_utc = end.astimezone(timezone.utc)
        if end_utc.minute or end_utc.second or end_utc.microsecond:
            raise ValueError("Device time zone does not align with recorder hourly statistics")
        start = end_utc - timedelta(hours=1)
        if not result:
            result.append({"start": start - timedelta(hours=1), "state": 0.0, "sum": 0.0})
        total += value
        if not math.isfinite(total):
            raise ValueError("Invalid accumulated energy")
        result.append({"start": start, "state": total, "sum": total})
    return result


class EnergyHistoryImportButton(TPLinkKasaFeatureEntity, ButtonEntity):
    """User-initiated retrieval; never schedules extra background requests."""
    _use_feature_icon = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:chart-timeline-variant"

    def __init__(self, coordinator, target):
        super().__init__(coordinator, "current_consumption", key="energy_history_import",
                         name="Import energy history", target=target)
        self._attr_entity_category = EntityCategory.CONFIG

    async def async_press(self):
        from homeassistant.components.recorder.models import StatisticMeanType
        from homeassistant.components.recorder.statistics import async_add_external_statistics
        if "recorder" not in self.hass.config.components:
            raise HomeAssistantError("Enable Home Assistant Recorder before importing energy history")
        coordinator = self.coordinator
        if not supports_history(self.target):
            raise HomeAssistantError("This device does not expose daily energy history")
        lock = getattr(coordinator, "_energy_history_lock", None)
        if lock is None:
            lock = coordinator._energy_history_lock = asyncio.Lock()
        if lock.locked():
            raise HomeAssistantError("An energy history import is already running")
        async with lock:
            try:
                tz = self.target.timezone
                if tz is None:
                    raise ValueError("Device time zone is unavailable")
                today = datetime.now(tz).date()
                previous = today.replace(day=1) - timedelta(days=1)
                months = [(previous.year, previous.month), (today.year, today.month)]
                days = {}
                for year, month in months:
                    # Each history request shares the per-device state poll gate.
                    async with coordinator._poll_gate.slot():
                        raw = await self.target.call_module(
                            Module.Energy, "get_daily_stats", year=year, month=month, kwh=True
                        )
                    days.update(daily_totals(year, month, raw, today))
                if not days:
                    raise ValueError("No completed daily energy readings returned")
                storage = history_store(self.hass, coordinator.entry.entry_id)
                saved = await storage.async_load() or {}
                identifier = sha256(self.unique_id.encode()).hexdigest()[:32]
                previous_data = saved.get(identifier, {})
                # A time-zone change must not shift previously imported dates.
                tz_key = str(tz)
                if previous_data and previous_data.get("timezone") != tz_key:
                    raise ValueError("Device time zone changed; existing history was not modified")
                merged = {**previous_data.get("days", {}), **days}
                rows = statistics_rows(merged, tz)
                await storage.async_save({
                    **saved, identifier: {"timezone": tz_key, "days": merged}
                })
                async_add_external_statistics(self.hass, {
                    "statistic_id": f"{DOMAIN}:energy_history_{identifier}",
                    "source": DOMAIN,
                    "name": f"{self.name} - {coordinator.entry.title} ({identifier[:6]})",
                    "unit_of_measurement": "kWh",
                    "unit_class": "energy",
                    "has_sum": True,
                    "mean_type": StatisticMeanType.NONE,
                }, rows)
            except (TPLinkLocalRuntimeError, ValueError, TypeError, OSError, AttributeError) as exc:
                raise HomeAssistantError("Energy history import failed; verify the device supports daily history and its time zone") from exc
