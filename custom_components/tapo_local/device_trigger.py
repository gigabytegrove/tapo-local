"""Native device triggers for newly observed local lock-access events."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_PLATFORM, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, device_registry as dr

from .const import DOMAIN, lock_base_model
from .lock_access import DOORBELL_RING, EVENT_TYPES

ACCESS_EVENT = f"{DOMAIN}_lock_access"
TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend({
    vol.Required(CONF_DOMAIN): DOMAIN,
    vol.Required(CONF_TYPE): vol.In(EVENT_TYPES),
})


async def async_get_triggers(hass: HomeAssistant, device_id: str):
    """Expose only lock-access entities registered to this integration."""
    registry = er.async_get(hass)
    if not any(entry.platform == DOMAIN and entry.domain == "event"
               and entry.unique_id.endswith("_access_event") and not entry.disabled
               for entry in er.async_entries_for_device(registry, device_id)):
        return []
    device = dr.async_get(hass).async_get(device_id)
    types = EVENT_TYPES if device and lock_base_model(device.model) == "DL105" else EVENT_TYPES - {DOORBELL_RING}
    return [{CONF_PLATFORM: "device", CONF_DOMAIN: DOMAIN, CONF_DEVICE_ID: device_id,
             CONF_TYPE: kind} for kind in sorted(types)]


async def async_attach_trigger(hass, config, action, trigger_info):
    """Listen to actual deduplicated device events, not restored sensor state."""
    config = TRIGGER_SCHEMA(config)
    event_config = event_trigger.TRIGGER_SCHEMA({
        CONF_PLATFORM: "event",
        "event_type": ACCESS_EVENT,
        "event_data": {"device_id": config[CONF_DEVICE_ID], "event_type": config[CONF_TYPE]},
    })
    return await event_trigger.async_attach_trigger(
        hass, event_config, action, trigger_info, platform_type="device"
    )
