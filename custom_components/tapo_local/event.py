"""Native Home Assistant access events from signed, normalized lock history."""
from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import lock_base_model
from .entity import TPLinkLocalEntity
from .lock_access import EventCursor, EVENT_TYPES, MODELS, as_datetime


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    if coordinator.is_lock and lock_base_model(entry.data.get("model")) in MODELS:
        async_add_entities([TPLinkLockAccessEvent(coordinator)])


class TPLinkLockAccessEvent(TPLinkLocalEntity, EventEntity):
    """Emit newly observed records without replaying initial history."""

    _attr_event_types = sorted(EVENT_TYPES)

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, key="access_event", name="Access event")
        self.cursor = EventCursor()
        if coordinator.lock_access.get("history_supported"):
            self.cursor.advance(coordinator.lock_access.get("records", []))

    @property
    def available(self) -> bool:
        return (super().available and self.coordinator.lock_status_is_fresh
                and bool(self.coordinator.lock_access.get("history_supported"))
                and self.coordinator.lock_access.get("fresh", True))

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.available:
            for record in self.cursor.advance(self.coordinator.lock_access.get("records", [])):
                self._trigger_event(record["event_type"], {
                    "method": record["method"], "user": record["user"],
                    "credential": record.get("credential"),
                    "record_index": record.get("record_index"),
                    "result": record["result"],
                    **{key: record[key] for key in ("alarm_type", "wrong_try_type", "description")
                       if key in record},
                    "device_timestamp": as_datetime(record["timestamp"]).isoformat(),
                })
                self.async_write_ha_state()
                if getattr(self, "hass", None) is not None:
                    from homeassistant.helpers import entity_registry as er
                    from .device_trigger import ACCESS_EVENT
                    registered = er.async_get(self.hass).async_get(self.entity_id)
                    if registered is not None and registered.device_id:
                        # No user names, credential IDs, timestamps or access details
                        # are copied into the general-purpose device trigger.
                        self.hass.bus.async_fire(ACCESS_EVENT, {
                            "device_id": registered.device_id,
                            "event_type": record["event_type"],
                        })
        super()._handle_coordinator_update()
