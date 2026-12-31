"""Compatibility with Home Assistant's device-linking registry APIs."""

from inspect import signature
from typing import Any


def parent_device_link(
    registry: Any,
    parent_identifier: tuple[str, str],
    parent_registry_id: str,
) -> dict[str, str | tuple[str, str]]:
    """Select the parent-link argument accepted by this HA device registry.

    Older versions resolve a (domain, identifier) tuple. Newer versions accept
    the parent's actual registry ID and deprecate the tuple-based argument.
    DeviceEntry.via_device_id exists on both, so inspecting that field alone
    cannot distinguish the registry APIs.
    """
    parameters = signature(registry.async_get_or_create).parameters
    if "via_device_id" in parameters:
        return {"via_device_id": parent_registry_id}
    return {"via_device": parent_identifier}
