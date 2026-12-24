"""Tapo Local Home Assistant integration."""

from __future__ import annotations

import logging
from functools import partial

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.storage import Store

from .const import (
    CONF_AUTO_RECOVERY,
    CONF_CREDENTIALS_HASH,
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_DL100_DEVICE_ID,
    CONF_TERMINAL_UUID,
    CONF_DEVICE_FAMILY,
    CONF_ENCRYPTION_TYPE,
    CONF_HTTPS,
    CONF_HTTP_PORT,
    CONF_LOGIN_VERSION,
    CONF_MAC,
    CONF_SESSION,
    CONF_SIGNATURES_VERIFIED,
    CONF_TRANSPORT,
    DOMAIN,
    KASA_CREDENTIAL_STORE_VERSION,
    TRANSPORT_DLKLAP,
    TRANSPORT_SMART,
)
from .dependency import TPLinkLocalDependencyError, async_ensure_kasa
from .const import is_experimental_lock_model, lock_base_model
from .discovery import async_targeted_tdp_discovery
from .lock_identity import CONF_LOCK_IDENTITY_MAC, extract_mac, stable_id
from .errors import TPLinkLocalAuthError
from .lock_calibration import experimental_control_allowed
from .lock_session_store import LockSessionStore, lock_store
from .transport_migration import (
    async_recover_legacy_entry,
    clear_attempts,
    credential_store as kasa_credential_store,
    device_label,
    entry_mac,
    format_mac,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.FAN,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_migrate_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    """Migrate older Tapo Local config entries to the current schema."""
    _LOGGER.debug(
        "Migrating Tapo Local entry %s from version %s.%s",
        entry.title,
        entry.version,
        entry.minor_version,
    )

    if entry.version > 4:
        _LOGGER.error(
            "Cannot migrate Tapo Local entry %s from future version %s",
            entry.title,
            entry.version,
        )
        return False

    # Versions 1 and 2 already stored the host/model/device_type/transport
    # fields used by the XOR runtime. Version 3 added DL100. Version 4 adds
    # authenticated SMART transport metadata. Existing entries need no
    # destructive data transformation.
    if entry.version < 4:
        hass.config_entries.async_update_entry(entry, version=4)

    # Before 0.8.5 the options form saved address recovery as off whenever any
    # option was changed. It is now on unless it is turned off again.
    if entry.minor_version < 2:
        options = dict(entry.options)
        if options.get(CONF_AUTO_RECOVERY) is False:
            options.pop(CONF_AUTO_RECOVERY)
        hass.config_entries.async_update_entry(
            entry, options=options, minor_version=2
        )

    _LOGGER.debug(
        "Migration of Tapo Local entry %s to version %s.%s successful",
        entry.title,
        entry.version,
        entry.minor_version,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Tapo Local from a config entry."""
    is_dl100 = entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP

    # DLKLAP locks have their own local backend and must not depend on
    # python-kasa being healthy. Switch entries still use the managed
    # python-kasa runtime.
    if not is_dl100:
        try:
            await async_ensure_kasa(hass)
        except TPLinkLocalDependencyError as exc:
            raise ConfigEntryNotReady(str(exc)) from exc

    coordinator_module = await async_import_module(
        hass, f"{__package__}.coordinator"
    )
    TPLinkLocalCoordinator = coordinator_module.TPLinkLocalCoordinator

    if is_dl100:
        dlklap_module = await async_import_module(
            hass, f"{__package__}.dlklap_backend"
        )
        DLKLAPLocalDevice = dlklap_module.DLKLAPLocalDevice
        auth_module = await async_import_module(
            hass, f"{__package__}.dlklap_auth"
        )
        establish_session = auth_module.establish_session

        store = lock_store(hass, entry.entry_id)
        stored = await store.async_load()
        private_data = dict(stored) if isinstance(stored, dict) else {}
        session_store = LockSessionStore(hass, store, private_data)

        # Migrate setup-time sensitive values into the private Store.
        for key in (
            CONF_SESSION,
            CONF_CLOUD_USERNAME,
            CONF_CLOUD_PASSWORD,
            CONF_TERMINAL_UUID,
            CONF_DL100_DEVICE_ID,
            CONF_LOCK_IDENTITY_MAC,
        ):
            if key not in private_data and entry.data.get(key) is not None:
                private_data[key] = entry.data[key]

        session_state = private_data.get(CONF_SESSION)
        username = private_data.get(CONF_CLOUD_USERNAME)
        password = private_data.get(CONF_CLOUD_PASSWORD)
        terminal_uuid = private_data.get(CONF_TERMINAL_UUID)
        device_id = private_data.get(CONF_DL100_DEVICE_ID)

        async def _save_private_session(state: dict) -> None:
            if device.signatures_verified and not private_data.get(
                CONF_SIGNATURES_VERIFIED
            ):
                private_data[CONF_SESSION] = state
                private_data[CONF_SIGNATURES_VERIFIED] = True
                await session_store.async_save_now()
                return
            session_store.async_note_progress(state)

        async def _refresh_dl100_session(host: str | None = None) -> dict:
            if is_experimental_lock_model(entry.data.get("model")):
                if stable_id(device_id) != stable_id(entry.unique_id) or not stable_id(device_id):
                    raise RuntimeError(
                        "Experimental lock saved identity is unavailable"
                    )

            if not username or not password:
                raise RuntimeError(
                    "DLKLAP owner credentials are unavailable for automatic reauthentication"
                )
            try:
                provisioned = await hass.async_add_executor_job(
                    partial(
                        establish_session,
                        host or entry.data[CONF_HOST],
                        str(username),
                        str(password),
                        terminal_uuid=str(terminal_uuid) if terminal_uuid else None,
                        device_id=str(device_id) if device_id else None,
                    )
                )
            except auth_module.DLKLAPProvisioningError as exc:
                if auth_module.is_credential_error(exc):
                    raise dlklap_module.DLKLAPAuthError(
                        "TP-Link refused the saved owner account"
                    ) from exc
                raise
            if is_experimental_lock_model(entry.data.get("model")):
                if stable_id(provisioned.get("device_id")) != stable_id(device_id):
                    raise RuntimeError(
                        "Experimental session renewal identity mismatch"
                    )

            private_data[CONF_SESSION] = provisioned["session"]
            private_data[CONF_TERMINAL_UUID] = provisioned["terminal_uuid"]
            private_data[CONF_DL100_DEVICE_ID] = provisioned["device_id"]
            await session_store.async_save_now()
            return provisioned["session"]

        if not isinstance(session_state, dict):
            if username and password:
                try:
                    session_state = await _refresh_dl100_session()
                except TPLinkLocalAuthError as exc:
                    raise ConfigEntryAuthFailed(
                        "TP-Link refused the saved owner account"
                    ) from exc
                except Exception as exc:
                    raise ConfigEntryNotReady(
                        "DLKLAP automatic session provisioning failed; reauthorize the lock"
                    ) from exc
            else:
                raise ConfigEntryAuthFailed(
                    "DLKLAP session and owner credentials are missing"
                )

        try:
            device = DLKLAPLocalDevice(
                entry.data[CONF_HOST],
                session_state=session_state,
                session_saver=_save_private_session,
                session_refresher=_refresh_dl100_session if username and password else None,
                model=entry.data.get("model"),
                signatures_verified=bool(private_data.get(CONF_SIGNATURES_VERIFIED)),
            )

            if is_experimental_lock_model(entry.data.get("model")):
                expected_id = stable_id(private_data.get(CONF_DL100_DEVICE_ID))

                if expected_id and expected_id == stable_id(entry.unique_id):
                    device.configure_experimental_identity(
                        expected_id=expected_id,
                        expected_mac=private_data.get(CONF_LOCK_IDENTITY_MAC),
                        control_gate=lambda: experimental_control_allowed(
                            entry,
                            expected_id,
                            device.host,
                            device.model,
                        ),
                    )

        except Exception as exc:
            raise ConfigEntryNotReady("DLKLAP local session is invalid; reauthorize the lock") from exc
    else:
        kasa_module = await async_import_module(
            hass, f"{__package__}.kasa_backend"
        )
        KasaLocalDevice = kasa_module.KasaLocalDevice

        if entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART:
            credential_store: Store[dict] = Store(
                hass,
                KASA_CREDENTIAL_STORE_VERSION,
                f"{DOMAIN}.kasa_credentials.{entry.entry_id}",
                private=True,
                atomic_writes=True,
            )
            stored_credentials = await credential_store.async_load()
            credentials_hash = None
            if isinstance(stored_credentials, dict):
                credentials_hash = stored_credentials.get(CONF_CREDENTIALS_HASH)
            if credentials_hash is None:
                credentials_hash = entry.data.get(CONF_CREDENTIALS_HASH)

            if not credentials_hash:
                raise ConfigEntryNotReady(
                    "Local device credential hash is missing; re-add the device"
                )

            device = KasaLocalDevice(
                entry.data[CONF_HOST],
                device_family=entry.data[CONF_DEVICE_FAMILY],
                encryption_type=entry.data[CONF_ENCRYPTION_TYPE],
                login_version=entry.data.get(CONF_LOGIN_VERSION),
                https=bool(entry.data.get(CONF_HTTPS, False)),
                http_port=entry.data.get(CONF_HTTP_PORT),
                credentials_hash=str(credentials_hash),
            )
        else:
            device = KasaLocalDevice(entry.data[CONF_HOST])

    coordinator = TPLinkLocalCoordinator(hass, entry, device)
    if is_dl100:
        known_mac = entry_mac(entry) or format_mac(
            private_data.get(CONF_LOCK_IDENTITY_MAC)
        )
        if known_mac:
            _remember_lock_mac(hass, entry, known_mac)
        elif username and password and device_id:
            async def _lookup_mac() -> str | None:
                locks = await hass.async_add_executor_job(
                    auth_module.list_owned_dlklap_devices, str(username), str(password)
                )
                mac = next(
                    (
                        format_mac(lock.get("mac"))
                        for lock in locks
                        if lock["device_id"] == device_id
                    ),
                    None,
                )
                if mac:
                    _remember_lock_mac(hass, entry, mac)
                return mac

            coordinator.set_mac_lookup(_lookup_mac)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        if is_dl100:
            raise
        await device.async_disconnect()
        if not await async_recover_legacy_entry(hass, entry):
            raise
        # The same entry now has verified KLAP settings; set it up with them.
        return await async_setup_entry(hass, entry)
    finally:
        # A failed setup is retried from storage, so keep it current.
        if is_dl100 and not coordinator.last_update_success:
            await session_store.async_flush()

    if not is_dl100:
        observed_mac = format_mac(device.mac)
        expected_mac = entry_mac(entry)
        if observed_mac and expected_mac and observed_mac != expected_mac:
            # DHCP can hand a device's old address to another Kasa device.
            await device.async_disconnect()
            raise ConfigEntryNotReady(
                f"{device_label(entry)}: a different device now answers at "
                f"{entry.data[CONF_HOST]}. Use Reconfigure to enter this "
                "device's current address"
            )
        clear_attempts(hass, entry)
        mac = observed_mac or expected_mac
        if mac and entry.data.get(CONF_MAC) != mac:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_MAC: mac}
            )

    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART:
        await credential_store.async_save(
            {CONF_CREDENTIALS_HASH: str(credentials_hash)}
        )
        if CONF_CREDENTIALS_HASH in entry.data:
            new_data = dict(entry.data)
            new_data.pop(CONF_CREDENTIALS_HASH, None)
            hass.config_entries.async_update_entry(entry, data=new_data)

    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP:
        private_data[CONF_SESSION] = device.export_session()
        await session_store.async_save_now()
        coordinator.session_store = session_store

        # Keep cloud credentials and session keys out of the normal config entry.
        sensitive_keys = {
            CONF_SESSION,
            CONF_CLOUD_USERNAME,
            CONF_CLOUD_PASSWORD,
            CONF_TERMINAL_UUID,
            CONF_DL100_DEVICE_ID,
            CONF_LOCK_IDENTITY_MAC,
        }
        if any(key in entry.data for key in sensitive_keys):
            new_data = {
                key: value
                for key, value in entry.data.items()
                if key not in sensitive_keys
            }
            hass.config_entries.async_update_entry(entry, data=new_data)

        reported_mac = format_mac(extract_mac(coordinator.sysinfo))
        if entry_mac(entry) is None and reported_mac:
            _remember_lock_mac(hass, entry, reported_mac)

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if hasattr(device, "async_disconnect"):
        entry.async_on_unload(device.async_disconnect)
    if is_dl100 and entry_mac(entry) is None:
        entry.async_create_background_task(
            hass, _async_learn_lock_mac(hass, entry), f"{DOMAIN} lock MAC"
        )
    return True


def _remember_lock_mac(hass: HomeAssistant, entry: ConfigEntry, mac: str) -> None:
    """Bind a lock to its MAC so Home Assistant reports its address changes."""
    if entry.data.get(CONF_MAC) != mac:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MAC: mac}
        )
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        connection = (dr.CONNECTION_NETWORK_MAC, mac)
        if connection in device.connections:
            continue
        try:
            registry.async_update_device(
                device.id, new_connections={*device.connections, connection}
            )
        except HomeAssistantError:
            # Another integration already owns this connection. Home Assistant
            # adds it to the lock the next time its entities are set up.
            _LOGGER.debug("%s shares its MAC with another device", entry.title)


async def _async_learn_lock_mac(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Ask a working lock for its MAC once. Entries before 0.8.5 lack it."""
    host = entry.data[CONF_HOST]
    discovery = await async_targeted_tdp_discovery(host)
    mac = format_mac(extract_mac(discovery)) if discovery else None
    if (
        mac is None
        or lock_base_model(discovery.get("device_model"))
        != lock_base_model(entry.data.get("model"))
        or entry.data[CONF_HOST] != host
        or not entry.runtime_data.last_update_success
    ):
        _LOGGER.debug("%s did not report its MAC address", entry.title)
        return
    _remember_lock_mac(hass, entry, mac)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.runtime_data.session_store is not None:
        await entry.runtime_data.session_store.async_flush()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete saved account credentials and sessions with their device."""
    await lock_store(hass, entry.entry_id).async_remove()
    await kasa_credential_store(hass, entry.entry_id).async_remove()

