"""Config flow for TP-Link Local."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
from functools import partial
from pathlib import Path
from typing import Any
from types import SimpleNamespace

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.importlib import async_import_module

from .const import (
    CONF_CREDENTIALS_HASH,
    CONF_CAMERA_USERNAME, CONF_CAMERA_PASSWORD, CONF_CAMERA_CLEAR,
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
    CONF_POLL_INTERVAL,
    CONF_LOCK_HISTORY_INTERVAL,
    DEFAULT_LOCK_HISTORY_INTERVAL,
    MIN_LOCK_HISTORY_INTERVAL,
    MAX_LOCK_HISTORY_INTERVAL,
    CONF_CLOSE_CONNECTION_AFTER_POLL,
    CONF_AUTO_RECOVERY,
    CONF_RECOVERY_NETWORK,
    CONF_SESSION,
    CONF_TRANSPORT,
    DEFAULT_LOCK_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DL100_SESSION_IMPORT,
    DL100_SESSION_STORE_VERSION,
    KASA_CREDENTIAL_STORE_VERSION,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    SUPPORTED_LEGACY_DEVICE_TYPES,
    SUPPORTED_SMART_DEVICE_TYPES,
    TRANSPORT_DLKLAP,
    TRANSPORT_SMART,
    TRANSPORT_XOR,
    is_supported_lock_model,
    is_experimental_lock_model,
    is_experimental_dlklap_discovery,
    SUPPORTED_LOCK_MODELS,
    lock_base_model,
)
from .dependency import TPLinkLocalDependencyError, async_ensure_kasa
from .discovery import (
    DISCOVERY_SUPPORTED,
    async_targeted_tdp_discovery,
    classify_discovery,
    smart_connection_from_discovery,
)
from .network_scan import async_scan_selected_networks, validate_discovery_target
from .lock_recovery import validate_recovery_network, note_address_hint
from .polling import normalize_poll_interval, validate_poll_interval, normalize_history_interval
from .transport_migration import (
    STATUS_UNREACHABLE,
    async_check_transport,
    async_load_credentials_hash,
    pending_tpap_store,
    async_prepare_smart_data,
    device_label,
    entry_mac,
    format_mac,
    same_device,
)
from .lock_identity import (
    CONF_LOCK_IDENTITY_MAC,
    extract_mac,
    match_owner_lock,
    stable_id,
)
from .lock_calibration import (
    CALIBRATION_POSITIONS,
    CONF_LOCK_CALIBRATION,
    CONF_EXPERIMENTAL_CONTROL,
    CalibrationError,
    async_capture_status,
    build_calibration,
    identity_binding,
)


_LOGGER = logging.getLogger(__name__)

CONF_SCAN_TARGET = "scan_target"
CONF_DISCOVERED_HOST = "discovered_host"
USER_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_HOST, default=""): cv.string,
        vol.Optional(CONF_SCAN_TARGET, default=""): cv.string,
    }
)
SMART_CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
        vol.Optional("tpap_fingerprint", default=""): cv.string,
        vol.Optional("tpap_passcode_type", default="userpw"): vol.In({
            "userpw": "Account password",
            "default_userpw": "Device setup passcode",
            "shared_token": "Shared authorization token",
        }),
    }
)
DL100_RETRY_SCHEMA = vol.Schema({})
DL100_CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
    }
)


def _valid_reconfigure_host(host: str) -> bool:
    """Accept hostnames, IPv4 and unbracketed IPv6, but never URLs or ports."""
    if not host or any(char in host for char in "/\\@?# \t\r\n") or "://" in host:
        return False
    if ":" in host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
    return True


def _read_session_import(path: str) -> dict[str, Any]:
    """Read the one-time DL100 import without importing protocol modules."""
    payload = json.loads(Path(path).read_text())
    if not isinstance(payload, dict):
        raise ValueError("DL100 session import must be a JSON object")

    session = payload.get("session")
    if not isinstance(session, dict):
        # Also accept a raw session-only object for manually prepared imports.
        required = {"local_seed", "remote_seed", "lmk", "seq", "cookie"}
        if required.issubset(payload):
            session = payload
        else:
            raise ValueError("DL100 session import contains no session object")

    return {
        "session": session,
        "host": str(payload.get("host") or "").strip() or None,
        "device_id": str(
            payload.get("device_id") or payload.get("deviceId") or ""
        ).strip() or None,
        "terminal_uuid": str(payload.get("terminal_uuid") or "").strip() or None,
    }


def _write_session_import(
    path: str,
    state: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    """Persist sequence advancement without losing DL100 identity metadata."""
    target = Path(path)
    tmp = target.with_name(f"{target.name}.tmp")
    payload = {
        key: value
        for key, value in metadata.items()
        if key in {"host", "device_id", "terminal_uuid"} and value
    }
    payload["session"] = state
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.chmod(0o600)
    tmp.replace(target)


def _remove_session_import(path: str) -> None:
    Path(path).unlink(missing_ok=True)


def _find_saved_dl100_sessions(config_dir: str) -> list[dict[str, Any]]:
    """Find orphaned Tapo Local DL100 private session stores.

    Removing a Home Assistant config entry does not necessarily remove the
    integration's private Store file. Re-add flows can therefore recover the
    previously authorized DLKLAP session instead of forcing a manual import.
    """
    storage_dir = Path(config_dir) / ".storage"
    candidates: list[dict[str, Any]] = []
    required = {"local_seed", "remote_seed", "lmk", "seq", "cookie"}

    for path in sorted(storage_dir.glob(f"{DOMAIN}.dl100_session.*")):
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue

        # Home Assistant Store files wrap the integration payload in "data".
        data = payload.get("data")
        if not isinstance(data, dict):
            data = payload

        session = data.get("session") if isinstance(data, dict) else None
        if not isinstance(session, dict) or not required.issubset(session):
            continue

        candidates.append(
            {
                "path": str(path),
                "session": session,
            }
        )

    return candidates


def _remove_saved_session(path: str) -> None:
    """Remove a verified orphaned private session store after migration."""
    Path(path).unlink(missing_ok=True)


class TPLinkLocalConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a TP-Link Local config flow."""

    VERSION = 4

    def __init__(self) -> None:
        self._pending_dl100: dict[str, Any] | None = None
        self._dl100_owner_credentials: dict[str, str] | None = None
        self._dl100_owner_candidates: dict[str, str] = {}
        self._pending_smart: dict[str, Any] | None = None
        self._pending_transport_host: str | None = None
        self._pending_transport_entry_id: str | None = None
        self._discovered: dict[str, dict[str, str]] = {}
        self._scan_task: asyncio.Task[list[dict[str, str]]] | None = None
        self._scan_error: str | None = None
        self._configured_on_scan = 0
        self._pending_dl100_reconfigure_host: str | None = None
        self._pending_dl100_reconfigure_entry_id: str | None = None

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Add a device by address using deterministic local protocols."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input.get(CONF_HOST) or "").strip()
            if not host:
                target = str(user_input.get(CONF_SCAN_TARGET) or "").strip()
                try:
                    if target:
                        target = validate_discovery_target(target)
                except ValueError:
                    errors[CONF_SCAN_TARGET] = "invalid_scan_target"
                else:
                    # A config-flow progress step keeps large CIDR scans responsive.
                    self._discovered = {}
                    self._scan_error = None
                    self._configured_on_scan = 0
                    self._scan_task = self.hass.async_create_task(
                        async_scan_selected_networks(
                            self.hass,
                            target,
                            progress_callback=self.async_update_progress,
                        )
                    )
                    return await self.async_step_scan()
                return self.async_show_form(
                    step_id="user", data_schema=USER_SCHEMA, errors=errors
                )
            if not _valid_reconfigure_host(host):
                errors[CONF_HOST] = "invalid_host"
                return self.async_show_form(
                    step_id="user", data_schema=USER_SCHEMA, errors=errors
                )

            # Do not start a new DLKLAP handshake for an already registered
            # device. Cloud provisioning can invalidate its usable local
            # session. Reconfigure the existing entry instead.
            configured = next(
                (
                    entry
                    for entry in self._async_current_entries()
                    if str(entry.data.get(CONF_HOST) or "").strip() == host
                ),
                None,
            )
            if configured is not None:
                # A legacy entry that cannot connect may only need its
                # transport updated, so re-adding it repairs it in place.
                if (self._legacy_entry_is_offline(configured) or (
                    configured.data.get(CONF_TRANSPORT) == TRANSPORT_SMART
                    and (configured.state is not config_entries.ConfigEntryState.LOADED
                         or not configured.runtime_data.last_update_success)
                )):
                    check = await async_check_transport(host, entry_mac(configured))
                    if check.status == DISCOVERY_SUPPORTED and (
                        configured.data.get(CONF_TRANSPORT) != TRANSPORT_SMART
                        or (check.connection and check.connection["encryption_type"] == "TPAP")
                    ):
                        return await self._async_start_transport_update(
                            configured, host
                        )
                return self.async_abort(reason="already_configured")

            # If an authorized DL100 session import explicitly belongs to this
            # host, use it before python-kasa/XOR or TDP. The encrypted DLKLAP
            # exchange itself is the authoritative verification.
            import_path = self.hass.config.path(DL100_SESSION_IMPORT)
            import_bundle: dict[str, Any] | None = None
            try:
                import_bundle = await self.hass.async_add_executor_job(
                    _read_session_import, import_path
                )
            except (FileNotFoundError, ValueError, json.JSONDecodeError):
                pass

            if (
                import_bundle
                and import_bundle.get("host") == host
                and import_bundle.get("device_id")
            ):
                _LOGGER.info(
                    "Using saved DLKLAP local-session identity for %s; "
                    "skipping python-kasa/XOR and TDP discovery",
                    host,
                )
                self._pending_dl100 = {
                    "host": host,
                    "model": str(import_bundle.get("model") or "DL100"),
                    "device_type": "SMART.TAPOLOCK",
                    "device_id": import_bundle["device_id"],
                }
                return await self.async_step_dl100_credentials()

            try:
                await async_ensure_kasa(self.hass)
            except TPLinkLocalDependencyError:
                errors["base"] = "dependency_unavailable"
            else:
                kasa_module = await async_import_module(
                    self.hass, f"{__package__}.kasa_backend"
                )
                KasaLocalDevice = kasa_module.KasaLocalDevice
                TPLinkLocalBackendError = kasa_module.TPLinkLocalBackendError

                backend = KasaLocalDevice(host)

                try:
                    info = await backend.async_probe()
                except TPLinkLocalBackendError:
                    # A verified DL100 cache created by the repository tooling
                    # contains its original host and stable device_id. Prefer
                    # that explicit local identity over intermittent/sleep-
                    # sensitive TDP discovery, then cryptographically verify the
                    # session in async_step_dl100_session.
                    import_path = self.hass.config.path(DL100_SESSION_IMPORT)
                    import_bundle: dict[str, Any] | None = None
                    try:
                        import_bundle = await self.hass.async_add_executor_job(
                            _read_session_import, import_path
                        )
                    except (FileNotFoundError, ValueError, json.JSONDecodeError):
                        pass

                    if (
                        import_bundle
                        and import_bundle.get("device_id")
                        and (
                            import_bundle.get("host") is None
                            or import_bundle.get("host") == host
                        )
                    ):
                        _LOGGER.info(
                            "DLKLAP saved-session metadata matches the supplied "
                            "host; verifying the encrypted LAN session directly"
                        )
                        self._pending_dl100 = {
                            "host": host,
                            "model": str(import_bundle.get("model") or "DL100"),
                            "device_type": "SMART.TAPOLOCK",
                            "device_id": import_bundle["device_id"],
                        }
                        return await self.async_step_dl100_credentials()

                    discovery = await async_targeted_tdp_discovery(host)
                    if discovery:
                        model = str(discovery.get("device_model") or "")
                        dtype = str(discovery.get("device_type") or "")
                        # A missing DL100 ID must be resolved from the
                        # owner's cloud device list, never replaced by its IP.
                        device_id = str(
                            discovery.get("device_id")
                            or discovery.get("deviceId")
                            or ""
                        )
                        if (
                            is_supported_lock_model(model)
                            and dtype == "SMART.TAPOLOCK"
                            and (
                                not is_experimental_lock_model(model)
                                or is_experimental_dlklap_discovery(discovery)
                            )
                        ):
                            # A stable local ID can match an existing lock
                            # even after DHCP address changes. Never renew it
                            # as a second config entry.
                            if device_id and any(
                                entry.unique_id == device_id
                                for entry in self._async_current_entries()
                            ):
                                return self.async_abort(reason="already_configured")
                            self._pending_dl100 = {
                                "host": host,
                                "model": model or "DL100",
                                "device_type": dtype,
                                "device_id": device_id,
                                "identity_mac": extract_mac(discovery),
                            }
                            return await self.async_step_dl100_credentials()

                        smart_connection = smart_connection_from_discovery(
                            discovery
                        )
                        if smart_connection is not None:
                            self._pending_smart = {
                                "host": host,
                                "model": model,
                                "device_id": device_id,
                                **smart_connection,
                            }
                            return await self.async_step_smart_credentials()

                        errors["base"] = classify_discovery(discovery)
                        _LOGGER.warning(
                            "Device at %s answered discovery but cannot be added "
                            "(%s): model=%s family=%s",
                            host, errors["base"], model, dtype,
                        )
                    else:
                        errors["base"] = "cannot_connect"
                else:
                    model = str(info["model"])
                    device_type = str(info.get("device_type") or "")
                    if device_type not in SUPPORTED_LEGACY_DEVICE_TYPES:
                        errors["base"] = "unsupported_device"
                    elif not info.get("device_id"):
                        # An IP address is not an identity: it can be reassigned.
                        errors["base"] = "device_identity_unavailable"
                    else:
                        await self.async_set_unique_id(str(info["device_id"]))
                        self._abort_if_unique_id_configured(
                            updates={CONF_HOST: host}
                        )

                        data = {
                            CONF_HOST: host,
                            "model": model,
                            "device_type": device_type,
                            CONF_TRANSPORT: TRANSPORT_XOR,
                        }
                        mac = format_mac(info.get("mac"))
                        if mac:
                            data[CONF_MAC] = mac
                        return self.async_create_entry(
                            title=str(info.get("alias") or model),
                            data=data,
                        )

        return self.async_show_form(
            step_id="user",
            data_schema=USER_SCHEMA,
            errors=errors,
        )

    async def async_step_scan(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show ongoing scan progress and import its result only on completion."""
        if self._scan_task is None:
            return self.async_abort(reason="scan_not_started")
        if not self._scan_task.done():
            return self.async_show_progress(
                step_id="scan",
                progress_action="scanning",
                progress_task=self._scan_task,
            )

        try:
            found = self._scan_task.result()
        except (OSError, ValueError):
            _LOGGER.exception("Tapo Local subnet discovery failed")
            self._scan_error = "scan_failed"
            found = []
        except asyncio.CancelledError:
            self._scan_error = "scan_failed"
            found = []
        finally:
            self._scan_task = None

        existing = tuple(self._async_current_entries())
        self._configured_on_scan = sum(
            1 for item in found
            if any(
                entry.data.get(CONF_HOST) == item["host"]
                or (
                    item.get("device_id")
                    and entry.unique_id == item["device_id"]
                )
                for entry in existing
            )
        )
        self._discovered = {
            item["host"]: item
            for item in found
            if not any(
                entry.data.get(CONF_HOST) == item["host"]
                or (
                    item.get("device_id")
                    and entry.unique_id == item["device_id"]
                )
                for entry in existing
            )
        }
        if not self._discovered and not self._scan_error:
            self._scan_error = "no_devices_found"
        return self.async_show_progress_done(next_step_id="discovered")

    async def async_step_discovered(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Filter, select one, or explicitly queue a bounded group of devices."""
        if not self._discovered:
            return self.async_show_form(
                step_id="user", data_schema=USER_SCHEMA,
                errors={"base": self._scan_error or "no_devices_found"},
            )
        labels = {
            addr: self._discovery_label(item)
            for addr, item in sorted(self._discovered.items(), key=lambda pair: (
                pair[1].get("device_type", ""), pair[1]["model"], pair[0]
            ))
        }
        errors = {}
        query = str((user_input or {}).get("discovery_filter", "")).strip().casefold()[:100]
        filtered = {addr: label for addr, label in labels.items() if query in label.casefold()}
        if user_input is not None:
            host = str(user_input.get(CONF_DISCOVERED_HOST) or "")
            batch = user_input.get("batch_hosts", [])
            if user_input.get("apply_discovery_filter"):
                pass
            elif batch:
                if (host or not isinstance(batch, list) or len(batch) > 32
                        or any(not isinstance(addr, str) or addr not in filtered for addr in batch)):
                    errors["base"] = "invalid_batch_selection"
                else:
                    self._batch_hosts = list(dict.fromkeys(batch))
                    return await self.async_step_batch_credentials()
            elif host not in filtered:
                errors[CONF_DISCOVERED_HOST] = "invalid_selection"
            else:
                return await self.async_step_user({CONF_HOST: host})
        return self.async_show_form(
            step_id="discovered",
            data_schema=vol.Schema({
                vol.Optional(CONF_DISCOVERED_HOST): vol.In(filtered),
                vol.Optional("batch_hosts"): cv.multi_select(filtered),
                vol.Optional("discovery_filter", default=query): cv.string,
                vol.Optional("apply_discovery_filter", default=False): bool,
            }),
            errors=errors,
            description_placeholders={
                "already_configured": str(self._configured_on_scan),
                "new_devices": str(len(labels)),
                "matching_devices": str(len(filtered)),
            },
        )

    async def async_step_batch_credentials(self, user_input=None) -> ConfigFlowResult:
        """Optional account reuse for explicitly selected ordinary SMART devices."""
        from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
        errors = {}
        if user_input is not None:
            username = user_input.get(CONF_USERNAME, "")
            password = user_input.get(CONF_PASSWORD, "")
            if bool(username) != bool(password):
                errors["base"] = "batch_credentials_incomplete"
            else:
                self._batch_task = self.hass.async_create_task(
                    self._async_run_batch(username, password)
                )
                return await self.async_step_batch_progress()
        return self.async_show_form(
            step_id="batch_credentials", errors=errors,
            data_schema=vol.Schema({
                vol.Optional(CONF_USERNAME): TextSelector(),
                vol.Optional(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }),
            description_placeholders={"count": str(len(self._batch_hosts))},
        )

    async def _async_run_batch(self, username, password):
        """Use transient credentials only inside the explicitly requested task."""
        counts = {"added": 0, "pending": 0, "skipped": 0}
        manager = self.hass.config_entries.flow
        for index, host in enumerate(self._batch_hosts):
            self.async_update_progress(index / len(self._batch_hosts))
            item = self._discovered[host]
            if any(entry.data.get(CONF_HOST) == host or (
                item.get("device_id") and entry.unique_id == item["device_id"]
            ) for entry in self._async_current_entries()):
                counts["skipped"] += 1
                continue
            if any(flow["context"].get("batch_host") == host
                   for flow in manager.async_progress_by_handler(DOMAIN)):
                counts["skipped"] += 1
                continue
            result = await manager.async_init(DOMAIN, context={
                "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                "batch_host": host,
                "title_placeholders": {"name": self._discovery_label(item)},
            }, data={CONF_HOST: host})
            # Locks require individual owner authorization and identity selection.
            # TPAP may require a device-specific certificate pin or passcode.
            if (username and password and result.get("step_id") == "smart_credentials"
                    and item.get("transport") in {"AES", "KLAP"}
                    and any(flow["flow_id"] == result["flow_id"]
                            and flow["context"].get("batch_account_password") is True
                            for flow in manager.async_progress_by_handler(DOMAIN))):
                result = await manager.async_configure(result["flow_id"], {
                    CONF_USERNAME: username, CONF_PASSWORD: password,
                })
            if result["type"] == "create_entry":
                counts["added"] += 1
            elif result["type"] == "abort":
                counts["skipped"] += 1
            else:
                counts["pending"] += 1
        self._batch_hosts = []
        return counts

    async def async_step_batch_progress(self, user_input=None):
        if not self._batch_task.done():
            return self.async_show_progress(
                step_id="batch_progress", progress_action="adding_devices",
                progress_task=self._batch_task,
            )
        try:
            self._batch_counts = self._batch_task.result()
        except Exception:
            _LOGGER.warning("Bulk Tapo setup stopped; review already created entries and pending flows")
            self._batch_counts = None
        finally:
            self._batch_task = None
        return self.async_show_progress_done(next_step_id="batch_summary")

    async def async_step_batch_summary(self, user_input=None):
        if self._batch_counts is None:
            return self.async_abort(reason="batch_failed")
        return self.async_abort(reason="batch_complete", description_placeholders={
            key: str(value) for key, value in self._batch_counts.items()
        })

    async def async_step_integration_discovery(self, discovery_info) -> ConfigFlowResult:
        """Run normal verified onboarding for each explicitly queued host."""
        result = await self.async_step_user({CONF_HOST: discovery_info[CONF_HOST]})
        if result.get("step_id") == "smart_credentials" and self._pending_smart:
            self.context["batch_account_password"] = self._pending_smart.get("encryption_type") in {"AES", "KLAP"}
        return result

    @staticmethod
    def _discovery_label(item: dict[str, str]) -> str:
        """Keep device-originated text short and safe for config-flow labels."""
        name = "".join(ch for ch in item["alias"] if ch.isprintable())[:48]
        model = "".join(ch for ch in item["model"] if ch.isprintable())[:24]
        kind = "".join(ch for ch in item.get("device_type", "") if ch.isprintable())[:32]
        transport = item.get("transport", "")
        return f"{name} ({model}) — {item['host']} · {kind} · {transport}".rstrip(" ·")

    async def async_step_smart_credentials(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Authenticate a modern Kasa/Tapo device locally, then store only its hash."""
        if self._pending_smart is None:
            return self.async_abort(reason="cannot_connect")

        errors: dict[str, str] = {}

        if user_input is not None:
            kasa_module = await async_import_module(
                self.hass, f"{__package__}.kasa_backend"
            )
            KasaLocalDevice = kasa_module.KasaLocalDevice
            TPLinkLocalAuthenticationError = (
                kasa_module.TPLinkLocalAuthenticationError
            )
            TPLinkLocalBackendError = kasa_module.TPLinkLocalBackendError

            pending = self._pending_smart
            if pending["encryption_type"] == "TPAP":
                from .tpap_transport import normalize_fingerprint
                try:
                    normalize_fingerprint(user_input.get("tpap_fingerprint"))
                except ValueError:
                    return self.async_show_form(step_id="smart_credentials", data_schema=SMART_CREDENTIALS_SCHEMA,
                                                errors={"tpap_fingerprint": "invalid_tpap_fingerprint"})
            backend = KasaLocalDevice(
                pending["host"],
                device_family=pending["device_family"],
                encryption_type=pending["encryption_type"],
                login_version=pending.get("login_version"),
                https=bool(pending.get("https", False)),
                http_port=pending.get("http_port"),
                username=user_input[CONF_USERNAME],
                password=user_input[CONF_PASSWORD],
                **({"tpap_fingerprint": user_input.get("tpap_fingerprint"),
                    "tpap_passcode_type": user_input.get("tpap_passcode_type", "userpw")} if pending["encryption_type"] == "TPAP" else {}),
            )

            try:
                info = await backend.async_probe()
            except TPLinkLocalAuthenticationError:
                errors["base"] = "invalid_auth"
            except TPLinkLocalBackendError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception(
                    "Unexpected local SMART verification failure for %s",
                    pending["host"],
                )
                errors["base"] = "unknown"
            else:
                device_type = str(info.get("device_type") or "")
                credentials_hash = info.get("credentials_hash")
                if device_type not in SUPPORTED_SMART_DEVICE_TYPES:
                    errors["base"] = "unsupported_device"
                elif not credentials_hash:
                    errors["base"] = "credentials_hash_unavailable"
                elif not (info.get("device_id") or pending.get("device_id")):
                    errors["base"] = "device_identity_unavailable"
                else:
                    unique_id = str(
                        info.get("device_id") or pending.get("device_id")
                    )
                    # A pending repair prompt for this device must not block it.
                    await self.async_set_unique_id(
                        unique_id, raise_on_progress=False
                    )
                    existing = next(
                        (
                            entry
                            for entry in self._async_current_entries()
                            if entry.data.get(CONF_TRANSPORT) != TRANSPORT_DLKLAP
                            and same_device(entry, info)
                        ),
                        None,
                    )
                    if existing is not None:
                        # Same physical device: keep its entry and entities,
                        # and update how it is reached.
                        return self.async_update_reload_and_abort(
                            existing,
                            data=await async_prepare_smart_data(
                                self.hass,
                                existing,
                                pending["host"],
                                pending,
                                info,
                                str(credentials_hash),
                            ),
                            reason="connection_updated",
                        )
                    self._abort_if_unique_id_configured()

                    data = {
                        CONF_HOST: pending["host"],
                        "model": str(info.get("model") or pending.get("model") or ""),
                        "device_type": device_type,
                        CONF_TRANSPORT: TRANSPORT_SMART,
                        CONF_DEVICE_FAMILY: pending["device_family"],
                        CONF_ENCRYPTION_TYPE: pending["encryption_type"],
                        CONF_HTTPS: bool(pending.get("https", False)),
                        CONF_CREDENTIALS_HASH: str(credentials_hash),
                    }
                    if pending["encryption_type"] == "TPAP":
                        await pending_tpap_store(self.hass, unique_id).async_save(
                            {CONF_CREDENTIALS_HASH: data.pop(CONF_CREDENTIALS_HASH)}
                        )
                    if pending.get("login_version") is not None:
                        data[CONF_LOGIN_VERSION] = pending["login_version"]
                    if pending.get("http_port") is not None:
                        data[CONF_HTTP_PORT] = pending["http_port"]
                    mac = format_mac(info.get("mac"))
                    if mac:
                        data[CONF_MAC] = mac

                    return self.async_create_entry(
                        title=str(
                            info.get("alias")
                            or info.get("model")
                            or pending.get("model")
                            or "TP-Link device"
                        ),
                        data=data,
                    )

        return self.async_show_form(
            step_id="smart_credentials",
            data_schema=SMART_CREDENTIALS_SCHEMA,
            errors=errors,
        )

    @staticmethod
    def _legacy_entry_is_offline(entry: config_entries.ConfigEntry) -> bool:
        """Return whether an XOR entry currently has no working connection."""
        if entry.data.get(CONF_TRANSPORT, TRANSPORT_XOR) != TRANSPORT_XOR:
            return False
        if entry.state is not config_entries.ConfigEntryState.LOADED:
            return True
        return not entry.runtime_data.last_update_success

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Repair an entry whose device now requires local authentication."""
        entry = self._get_reauth_entry()
        if entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP:
            self._pending_dl100_reconfigure_host = entry.data[CONF_HOST]
            self._pending_dl100_reconfigure_entry_id = entry.entry_id
            return await self.async_step_reconfigure_dl100_credentials()
        return await self._async_start_transport_update(entry, entry.data[CONF_HOST])

    async def _async_start_transport_update(
        self, entry: config_entries.ConfigEntry, host: str
    ) -> ConfigFlowResult:
        """Ask for the account that authorizes this device locally."""
        self._pending_transport_host = host
        self._pending_transport_entry_id = entry.entry_id
        return await self.async_step_update_transport()

    async def async_step_update_transport(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Verify the same device over KLAP, then update its existing entry."""
        host = self._pending_transport_host
        entry = self.hass.config_entries.async_get_entry(
            self._pending_transport_entry_id or ""
        )
        if not host or entry is None:
            return self.async_abort(reason="cannot_connect")

        errors: dict[str, str] = {}
        if user_input is not None:
            check = await async_check_transport(host, entry_mac(entry))
            connection = check.connection
            if (
                check.status == STATUS_UNREACHABLE
                and entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART
            ):
                # Discovery is optional when the protocol is already known.
                connection = {
                    "device_family": entry.data[CONF_DEVICE_FAMILY],
                    "encryption_type": entry.data[CONF_ENCRYPTION_TYPE],
                    "login_version": entry.data.get(CONF_LOGIN_VERSION),
                    "https": bool(entry.data.get(CONF_HTTPS, False)),
                    "http_port": entry.data.get(CONF_HTTP_PORT),
                }
            try:
                await async_ensure_kasa(self.hass)
            except TPLinkLocalDependencyError:
                errors["base"] = "dependency_unavailable"
            else:
                if connection is None:
                    errors["base"] = check.status

            if not errors and connection["encryption_type"] == "TPAP":
                from .tpap_transport import normalize_fingerprint
                try:
                    normalize_fingerprint(user_input.get("tpap_fingerprint"))
                except ValueError:
                    errors["tpap_fingerprint"] = "invalid_tpap_fingerprint"
            if not errors:
                kasa_module = await async_import_module(
                    self.hass, f"{__package__}.kasa_backend"
                )
                backend = kasa_module.KasaLocalDevice(
                    host,
                    **connection,
                    username=str(user_input[CONF_USERNAME]).strip(),
                    password=user_input[CONF_PASSWORD],
                    **({"tpap_fingerprint": user_input.get("tpap_fingerprint"),
                    "tpap_passcode_type": user_input.get("tpap_passcode_type", "userpw")} if connection["encryption_type"] == "TPAP" else {}),
                )
                try:
                    info = await backend.async_probe()
                except kasa_module.TPLinkLocalAuthenticationError:
                    errors["base"] = "invalid_auth"
                except kasa_module.TPLinkLocalBackendError:
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception(
                        "Unexpected local verification failure for %s",
                        device_label(entry),
                    )
                    errors["base"] = "unknown"
                else:
                    if not same_device(entry, info):
                        errors["base"] = "wrong_device"
                    elif not info.get("credentials_hash"):
                        errors["base"] = "credentials_hash_unavailable"
                    else:
                        return self.async_update_reload_and_abort(
                            entry,
                            data=await async_prepare_smart_data(
                                self.hass,
                                entry,
                                host,
                                connection,
                                info,
                                str(info["credentials_hash"]),
                            ),
                            reason="connection_updated",
                        )

        return self.async_show_form(
            step_id="update_transport",
            data_schema=SMART_CREDENTIALS_SCHEMA,
            errors=errors,
            description_placeholders={
                "device": device_label(entry),
                "host": host,
            },
        )

    async def async_step_dhcp(self, discovery_info: Any) -> ConfigFlowResult:
        """Follow an already added device to a new DHCP address.

        A DHCP packet is only a hint. The address changes after the device
        there proves its identity, or advertises this device's MAC over KLAP
        so that setup can verify it before any control is possible.
        """
        mac = format_mac(discovery_info.macaddress)
        host = str(discovery_info.ip)
        entry = next(
            (
                item
                for item in self._async_current_entries()
                if mac is not None and entry_mac(item) == mac
            ),
            None,
        )
        if entry is None:
            return self.async_abort(reason="no_devices_found")
        if entry.data.get(CONF_HOST) == host:
            return self.async_abort(reason="already_configured")
        try:
            ipaddress.ip_address(str(entry.data.get(CONF_HOST)))
        except ValueError:
            return self.async_abort(reason="already_configured")
        if entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP:
            # A private LAN DHCP hint survives setup retries. Do not contact
            # the new address here or change a loaded lock's session.
            if note_address_hint(self.hass, entry, host):
                if entry.state is not config_entries.ConfigEntryState.LOADED:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(reason="lock_recovery_hint_saved")
            return self.async_abort(reason="already_configured")
        if (entry.state is config_entries.ConfigEntryState.LOADED
                and entry.runtime_data.last_update_success):
            # A one-shot DHCP notice can arrive before a scheduled poll sees
            # the move. Refresh through the same ten-second per-device gate.
            await entry.runtime_data.async_refresh()
            if entry.runtime_data.last_update_success:
                return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(entry.unique_id)

        try:
            await async_ensure_kasa(self.hass)
        except TPLinkLocalDependencyError:
            return self.async_abort(reason="cannot_connect")
        kasa_module = await async_import_module(
            self.hass, f"{__package__}.kasa_backend"
        )
        kwargs: dict[str, Any] = {}
        if entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART:
            kwargs = {
                "device_family": entry.data[CONF_DEVICE_FAMILY],
                "encryption_type": entry.data[CONF_ENCRYPTION_TYPE],
                "login_version": entry.data.get(CONF_LOGIN_VERSION),
                "https": bool(entry.data.get(CONF_HTTPS, False)),
                "http_port": entry.data.get(CONF_HTTP_PORT),
                "credentials_hash": await async_load_credentials_hash(
                    self.hass, entry
                ),
            }
        try:
            info = await kasa_module.KasaLocalDevice(host, **kwargs).async_probe()
        except kasa_module.TPLinkLocalBackendError:
            verified = (
                entry.data.get(CONF_TRANSPORT, TRANSPORT_XOR) == TRANSPORT_XOR
                and (await async_check_transport(host, mac)).status
                == DISCOVERY_SUPPORTED
            )
        else:
            verified = same_device(entry, info)
        if not verified:
            return self.async_abort(reason="cannot_connect")
        _LOGGER.info("%s moved to %s", device_label(entry), host)
        return self.async_update_reload_and_abort(
            entry, data_updates={CONF_HOST: host}, reason="connection_updated"
        )

    async def async_step_dl100_credentials(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Resolve the owner's specific lock BEFORE requesting a control key."""
        if self._pending_dl100 is None:
            return self.async_abort(reason="cannot_connect")

        errors: dict[str, str] = {}
        if user_input is not None:
            pending_host = self._pending_dl100["host"]
            pending_id = self._pending_dl100.get("device_id")
            if any(
                entry.data.get(CONF_HOST) == pending_host
                or (pending_id and entry.unique_id == pending_id)
                for entry in self._async_current_entries()
            ):
                return self.async_abort(reason="already_configured")

            auth_module = await async_import_module(
                self.hass, f"{__package__}.dlklap_auth"
            )
            establish_session = auth_module.establish_session
            DLKLAPProvisioningError = auth_module.DLKLAPProvisioningError
            selected_device_id = str(
                user_input.get("_selected_cloud_device") or ""
            ).strip()

            if not selected_device_id:
                # Only one owner-account login/device-list call is needed to
                # identify candidate locks. No handshake0 occurs here.
                self._dl100_owner_credentials = None
                self._dl100_owner_candidates = {}
                try:
                    cloud_devices = await self.hass.async_add_executor_job(
                        auth_module.list_owned_dlklap_devices,
                        str(user_input[CONF_USERNAME]),
                        str(user_input[CONF_PASSWORD]),
                    )
                except DLKLAPProvisioningError as exc:
                    _LOGGER.warning(
                        "DLKLAP owner device selection failed for %s: %s",
                        pending_host, exc
                    )
                    errors["base"] = (
                        "dl100_cloud_login_failed"
                        if exc.stage == "cloud_login"
                        else "dl100_cloud_device_failed"
                    )
                except Exception:
                    _LOGGER.exception(
                        "Unexpected DLKLAP owner device lookup failure for %s",
                        pending_host
                    )
                    errors["base"] = "unknown"
                else:
                    registered = {
                        str(value)
                        for entry in self._async_current_entries()
                        for value in (
                            entry.unique_id,
                            entry.data.get(CONF_DL100_DEVICE_ID),
                        )
                        if value
                    }
                    choices = {
                        item["device_id"]: (
                            f"{item['alias']} — ID ending {item['device_id'][-6:]}"
                        )
                        for item in cloud_devices
                        if item["device_id"] not in registered
                        and is_experimental_lock_model(item.get("model"))
                        == is_experimental_lock_model(self._pending_dl100.get("model"))
                        and (
                            not is_experimental_lock_model(
                                self._pending_dl100.get("model")
                            )
                            or lock_base_model(item.get("model"))
                            == lock_base_model(
                                self._pending_dl100.get("model")
                            )
                        )
                    }
                    if is_experimental_lock_model(self._pending_dl100.get("model")):
                        matched = match_owner_lock(
                            cloud_devices,
                            model=self._pending_dl100["model"],
                            local_id=pending_id,
                            local_mac=self._pending_dl100.get("identity_mac"),
                        )

                        if matched is None:
                            choices = {}
                            errors["base"] = "experimental_identity_unverified"
                        else:
                            matched_id = matched["device_id"]

                            if matched_id not in choices:
                                return self.async_abort(reason="already_configured")

                            choices = {matched_id: choices[matched_id]}
                            pending_id = matched_id
                            self._pending_dl100["identity_mac"] = (
                                extract_mac(matched)
                                or self._pending_dl100.get("identity_mac")
                            )

                    if not choices:
                        errors.setdefault("base", "dl100_no_unconfigured_locks")
                    else:
                        self._dl100_owner_credentials = {
                            CONF_USERNAME: str(user_input[CONF_USERNAME]).strip(),
                            CONF_PASSWORD: str(user_input[CONF_PASSWORD]),
                        }
                        self._dl100_owner_candidates = choices
                        # An exact local TDP/cloud identity is authoritative.
                        # Otherwise, require the user to select; never guess
                        # from the order of two locks returned by the cloud.
                        if pending_id and pending_id in choices:
                            selected_device_id = pending_id
                        else:
                            return await self.async_step_dl100_choose()
            else:
                # Hidden internal marker may ONLY be supplied by a validated
                # owner-account choice from the preceding step.
                if (
                    not self._dl100_owner_credentials
                    or selected_device_id not in self._dl100_owner_candidates
                ):
                    errors["base"] = "dl100_cloud_device_failed"

            if selected_device_id and not errors:
                # Recheck existing identities after a possibly long cloud
                # lookup; never steal a running lock's session.
                if any(
                    entry.unique_id == selected_device_id
                    or entry.data.get(CONF_DL100_DEVICE_ID) == selected_device_id
                    for entry in self._async_current_entries()
                ):
                    self._dl100_owner_credentials = None
                    self._dl100_owner_candidates = {}
                    return self.async_abort(reason="already_configured")
                # Guarantee the selected, owner-listed ID takes precedence
                # over a nonmatching locally advertised TDP identifier.
                self._pending_dl100["device_id"] = selected_device_id
                try:
                    provisioned = await self.hass.async_add_executor_job(
                        partial(
                            establish_session,
                            self._pending_dl100["host"],
                            user_input[CONF_USERNAME],
                            user_input[CONF_PASSWORD],
                            device_id=selected_device_id,
                        )
                    )
                except DLKLAPProvisioningError as exc:
                    _LOGGER.warning(
                        "DLKLAP automatic session provisioning failed for %s: %s",
                        self._pending_dl100["host"],
                        exc,
                    )
                    errors["base"] = {
                        "cloud_login": "dl100_cloud_login_failed",
                        "cloud_device": "dl100_cloud_device_failed",
                        "handshake0": "dl100_local_handshake_failed",
                        "handshake1": "dl100_local_handshake_failed",
                        "handshake2": "dl100_local_handshake_failed",
                        "control_key": (
                            "dl100_control_key_account_mismatch"
                            if getattr(exc, "code", None) == 15033
                            else "dl100_control_key_failed"
                        ),
                    }.get(getattr(exc, "stage", None), "dl100_auth_failed")
                except Exception:
                    _LOGGER.exception(
                        "Unexpected DLKLAP automatic session provisioning failure for %s",
                        self._pending_dl100["host"],
                    )
                    errors["base"] = "unknown"
                else:
                    session_state = provisioned["session"]
                    dlklap_module = await async_import_module(
                        self.hass, f"{__package__}.dlklap_backend"
                    )
                    DLKLAPLocalDevice = dlklap_module.DLKLAPLocalDevice
                    DLKLAPLocalError = dlklap_module.DLKLAPLocalError

                    device = DLKLAPLocalDevice(
                        self._pending_dl100["host"],
                        session_state=session_state,
                        model=self._pending_dl100.get("model"),
                    )
                    try:
                        state = await device.get_state()
                    except DLKLAPLocalError as exc:
                        _LOGGER.warning(
                            "Fresh DLKLAP session verification failed for %s: %s",
                            self._pending_dl100["host"],
                            exc,
                        )
                        errors["base"] = "dl100_auth_failed"
                    else:
                        unique_id = str(
                            provisioned.get("device_id")
                            or self._pending_dl100.get("device_id")
                            or self._pending_dl100["host"]
                        )
                        await self.async_set_unique_id(unique_id)
                        self._abort_if_unique_id_configured(
                            updates={CONF_HOST: self._pending_dl100["host"]}
                        )

                        sysinfo = state["sysinfo"]
                        title = str(
                            sysinfo.get("nickname")
                            or sysinfo.get("device_name")
                            or self._pending_dl100["model"]
                        )

                        # A fresh automatically provisioned session supersedes
                        # any legacy manual-import cache left from older releases.
                        legacy_import = self.hass.config.path(DL100_SESSION_IMPORT)
                        await self.hass.async_add_executor_job(
                            _remove_session_import, legacy_import
                        )

                        entry_data = {
                                CONF_HOST: self._pending_dl100["host"],
                                "model": self._pending_dl100["model"],
                                "device_type": self._pending_dl100["device_type"],
                                CONF_TRANSPORT: TRANSPORT_DLKLAP,
                                CONF_SESSION: device.export_session(),
                                CONF_CLOUD_USERNAME: user_input[CONF_USERNAME],
                                CONF_CLOUD_PASSWORD: user_input[CONF_PASSWORD],
                                CONF_TERMINAL_UUID: provisioned["terminal_uuid"],
                                CONF_DL100_DEVICE_ID: provisioned["device_id"],
                        }

                        if is_experimental_lock_model(entry_data["model"]):
                            if stable_id(provisioned["device_id"]) != stable_id(selected_device_id):
                                return self.async_abort(
                                    reason="experimental_identity_unverified"
                                )

                            identity_mac = self._pending_dl100.get("identity_mac")

                            if identity_mac:
                                entry_data[CONF_LOCK_IDENTITY_MAC] = identity_mac

                            device.configure_experimental_identity(
                                expected_id=unique_id,
                                expected_mac=identity_mac,
                            )

                            provisional_entry = SimpleNamespace(
                                unique_id=unique_id,
                                data=entry_data,
                                options={},
                                runtime_data=SimpleNamespace(device=device),
                            )

                            self._initial_lock_entry = provisional_entry
                            self._initial_lock_title = title
                            self._initial_lock_samples = []

                            return await self.async_step_initial_lock_calibration()

                        return self.async_create_entry(
                            title=title,
                            data=entry_data,
                        )

        return self.async_show_form(
            step_id="dl100_credentials",
            data_schema=DL100_CREDENTIALS_SCHEMA,
            errors=errors,
        )


    async def async_step_initial_lock_calibration(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Offer read-only calibration during experimental onboarding."""

        entry = getattr(self, "_initial_lock_entry", None)
        samples = getattr(self, "_initial_lock_samples", None)

        if entry is None or samples is None:
            return self.async_abort(reason="experimental_identity_unverified")

        binding = identity_binding(entry)
        errors: dict[str, str] = {}
        action = user_input.get("action") if user_input else None

        if action == "skip":
            entry.data[CONF_SESSION] = (
                entry.runtime_data.device.export_session()
            )

            return self.async_create_entry(
                title=self._initial_lock_title,
                data=entry.data,
            )

        if action == "capture":
            try:
                if binding is None:
                    raise CalibrationError("Identity unavailable")

                code = await async_capture_status(entry, binding)
                candidate = [*samples, code]

                if len(candidate) == 2 and candidate[0] == candidate[1]:
                    raise CalibrationError("Bolt did not change state")

                if len(candidate) == 3:
                    record = build_calibration(binding, candidate)

                    entry.data[CONF_SESSION] = (
                        entry.runtime_data.device.export_session()
                    )

                    return self.async_create_entry(
                        title=self._initial_lock_title,
                        data=entry.data,
                        options={
                            CONF_LOCK_CALIBRATION: record,
                        },
                    )

                self._initial_lock_samples = candidate
                samples = candidate

            except CalibrationError:
                errors["base"] = "calibration_read_failed"

        return self.async_show_form(
            step_id="initial_lock_calibration",
            data_schema=vol.Schema({
                vol.Required("action"): vol.In({
                    "capture": "Confirm physical position and read status",
                    "skip": "Skip calibration and remain read-only",
                }),
            }),
            errors=errors,
            description_placeholders={
                "step": str(len(samples) + 1),
                "position": CALIBRATION_POSITIONS[len(samples)],
            },
        )

    async def async_step_dl100_choose(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm exactly which owned DL100 is at the selected LAN host."""
        if (
            self._pending_dl100 is None
            or not self._dl100_owner_credentials
            or not self._dl100_owner_candidates
        ):
            return await self.async_step_dl100_credentials()

        errors: dict[str, str] = {}
        if user_input is not None:
            device_id = str(user_input.get("dl100_cloud_device") or "")
            if device_id not in self._dl100_owner_candidates:
                errors["dl100_cloud_device"] = "invalid_selection"
            elif any(
                entry.unique_id == device_id
                or entry.data.get(CONF_DL100_DEVICE_ID) == device_id
                for entry in self._async_current_entries()
            ):
                self._dl100_owner_credentials = None
                self._dl100_owner_candidates = {}
                return self.async_abort(reason="already_configured")
            else:
                credentials = dict(self._dl100_owner_credentials)
                credentials["_selected_cloud_device"] = device_id
                return await self.async_step_dl100_credentials(credentials)

        return self.async_show_form(
            step_id="dl100_choose",
            data_schema=vol.Schema({
                vol.Required("dl100_cloud_device"): vol.In(
                    self._dl100_owner_candidates
                ),
            }),
            errors=errors,
            description_placeholders={
                "host": self._pending_dl100["host"],
            },
        )

    async def async_step_dl100_session(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Import and verify an existing authorized DL100 LAN session."""
        if self._pending_dl100 is None:
            return self.async_abort(reason="cannot_connect")

        import_path = self.hass.config.path(DL100_SESSION_IMPORT)
        errors: dict[str, str] = {}

        dlklap_module = await async_import_module(
            self.hass, f"{__package__}.dlklap_backend"
        )
        DLKLAPLocalDevice = dlklap_module.DLKLAPLocalDevice
        DLKLAPLocalError = dlklap_module.DLKLAPLocalError

        # Prefer the explicit one-time import when present. If it is absent,
        # recover any orphaned private session stores left by an earlier Tapo
        # Local config entry and verify them cryptographically against this lock.
        candidates: list[dict[str, Any]] = []
        import_bundle: dict[str, Any] | None = None
        try:
            import_bundle = await self.hass.async_add_executor_job(
                _read_session_import, import_path
            )
        except FileNotFoundError:
            saved = await self.hass.async_add_executor_job(
                _find_saved_dl100_sessions,
                self.hass.config.config_dir,
            )
            candidates.extend(
                {
                    "source": "saved",
                    "path": item["path"],
                    "session": item["session"],
                }
                for item in saved
            )
        except Exception:
            errors["base"] = "dl100_session_invalid"
        else:
            candidates.append(
                {
                    "source": "import",
                    "path": import_path,
                    "session": import_bundle["session"],
                }
            )

        if not errors and not candidates:
            errors["base"] = "dl100_session_missing"

        last_error: Exception | None = None
        for candidate in candidates:
            async def _save_candidate_session(
                state: dict[str, Any],
                *,
                _candidate: dict[str, Any] = candidate,
            ) -> None:
                if _candidate["source"] == "import" and import_bundle is not None:
                    await self.hass.async_add_executor_job(
                        _write_session_import,
                        import_path,
                        state,
                        import_bundle,
                    )

            device = DLKLAPLocalDevice(
                self._pending_dl100["host"],
                session_state=candidate["session"],
                session_saver=_save_candidate_session,
                model=self._pending_dl100.get("model"),
            )
            try:
                state = await device.get_state()
            except DLKLAPLocalError as exc:
                last_error = exc
                _LOGGER.debug(
                    "DLKLAP saved-session candidate %s did not verify for %s: %s",
                    candidate["path"],
                    self._pending_dl100["host"],
                    exc,
                )
                continue
            except Exception as exc:
                last_error = exc
                _LOGGER.exception(
                    "Unexpected DLKLAP local-session verification failure for %s",
                    self._pending_dl100["host"],
                )
                continue

            _LOGGER.info(
                "DLKLAP local-session verification succeeded for %s using %s",
                self._pending_dl100["host"],
                candidate["source"],
            )
            latest_session = device.export_session()
            unique_id = self._pending_dl100["device_id"]
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: self._pending_dl100["host"]}
            )

            sysinfo = state["sysinfo"]
            title = str(
                sysinfo.get("nickname")
                or sysinfo.get("device_name")
                or self._pending_dl100["model"]
            )

            if candidate["source"] == "import":
                await self.hass.async_add_executor_job(
                    _remove_session_import, import_path
                )
            else:
                await self.hass.async_add_executor_job(
                    _remove_saved_session, candidate["path"]
                )

            return self.async_create_entry(
                title=title,
                data={
                    CONF_HOST: self._pending_dl100["host"],
                    "model": self._pending_dl100["model"],
                    "device_type": self._pending_dl100["device_type"],
                    CONF_TRANSPORT: TRANSPORT_DLKLAP,
                    CONF_SESSION: latest_session,
                },
            )

        if candidates and not errors:
            _LOGGER.warning(
                "Saved DLKLAP local sessions did not verify at %s; "
                "offering a fresh owner-authorized session",
                self._pending_dl100["host"],
            )
        # Older in-progress installation flows must never strand the user
        # on an invalid imported session. Fresh authorization uses the owner
        # credentials form and preserves the existing config entry.
        return await self.async_step_dl100_credentials()

    async def async_step_reconfigure_dl100_credentials(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Renew a lock's LAN session, then reload its existing entry."""
        entry = (
            self._get_reauth_entry()
            if self.source == config_entries.SOURCE_REAUTH
            else self._get_reconfigure_entry()
        )
        host = self._pending_dl100_reconfigure_host
        if (
            not host
            or self._pending_dl100_reconfigure_entry_id != entry.entry_id
            or entry.data.get(CONF_TRANSPORT) != TRANSPORT_DLKLAP
            or not entry.unique_id
        ):
            return self.async_abort(reason="cannot_connect")

        errors: dict[str, str] = {}
        if user_input is not None:
            # Only the previously authorized device identity may be used for
            # DLKLAP provisioning. Never discover a replacement lock by IP.
            from homeassistant.helpers.storage import Store

            store = Store(
                self.hass,
                DL100_SESSION_STORE_VERSION,
                f"{DOMAIN}.dl100_session.{entry.entry_id}",
                private=True,
                atomic_writes=True,
            )
            saved = await store.async_load()
            private_data = dict(saved) if isinstance(saved, dict) else {}
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            terminal_uuid = private_data.get(CONF_TERMINAL_UUID) or entry.data.get(
                CONF_TERMINAL_UUID
            )
            auth_module = await async_import_module(
                self.hass, f"{__package__}.dlklap_auth"
            )
            try:
                provisioned = await self.hass.async_add_executor_job(
                    partial(
                        auth_module.establish_session,
                        host,
                        username,
                        password,
                        terminal_uuid=str(terminal_uuid) if terminal_uuid else None,
                        device_id=str(entry.unique_id),
                    )
                )
            except auth_module.DLKLAPProvisioningError:
                _LOGGER.warning(
                    "DLKLAP session renewal failed at %s; existing address retained",
                    host,
                )
                errors["base"] = "dl100_auth_failed"
            except Exception:
                _LOGGER.exception("Unexpected DLKLAP renewal failure at %s", host)
                errors["base"] = "unknown"
            else:
                if str(provisioned.get("device_id") or "") != str(entry.unique_id):
                    errors["base"] = "wrong_device"
                else:
                    dlklap_module = await async_import_module(
                        self.hass, f"{__package__}.dlklap_backend"
                    )
                    try:
                        device = dlklap_module.DLKLAPLocalDevice(
                            host,
                            session_state=provisioned["session"],
                            model=entry.data.get("model"),
                        )
                        state = await device.get_state()
                    except dlklap_module.DLKLAPConnectionError:
                        errors["base"] = "cannot_connect"
                    except dlklap_module.DLKLAPLocalError:
                        errors["base"] = "dl100_auth_failed"
                    except Exception:
                        _LOGGER.exception(
                            "Unexpected fresh DL100 verification failure at %s",
                            host,
                        )
                        errors["base"] = "unknown"
                    else:
                        info = state.get("sysinfo", {})
                        observed_id = str(
                            info.get("device_id") or info.get("deviceId") or ""
                        )
                        if observed_id and observed_id != str(entry.unique_id):
                            errors["base"] = "wrong_device"
                        else:
                            await self.async_set_unique_id(entry.unique_id)
                            self._abort_if_unique_id_mismatch()
                            # All sensitive values remain in the same private
                            # entry store. Do not overwrite a working original
                            # session or original host until validation succeeds.
                            private_data.update(
                                {
                                    CONF_SESSION: device.export_session(),
                                    CONF_CLOUD_USERNAME: username,
                                    CONF_CLOUD_PASSWORD: password,
                                    CONF_TERMINAL_UUID: provisioned["terminal_uuid"],
                                    CONF_DL100_DEVICE_ID: provisioned["device_id"],
                                }
                            )
                            try:
                                await store.async_save(private_data)
                            except Exception:
                                _LOGGER.exception(
                                    "Could not persist verified DLKLAP renewal at %s",
                                    host,
                                )
                                errors["base"] = "unknown"
                            else:
                                return self.async_update_reload_and_abort(
                                    entry, data_updates={CONF_HOST: host}
                                )

        return self.async_show_form(
            step_id="reconfigure_dl100_credentials",
            data_schema=DL100_CREDENTIALS_SCHEMA,
            errors=errors,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Change a device's network address without replacing its config entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            if not _valid_reconfigure_host(host):
                errors[CONF_HOST] = "invalid_host"
            elif host == entry.data[CONF_HOST] and not self._legacy_entry_is_offline(
                entry
            ):
                # No network availability is needed to leave the address alone.
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_HOST: host},
                    reload_even_if_entry_is_unchanged=False,
                )
            elif not entry.unique_id:
                # An older entry with no stable identity cannot safely prove
                # that the new address belongs to the same physical device.
                errors["base"] = "device_identity_unavailable"
            elif entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP:
                # DL100 session material belongs to the existing entry and
                # must remain in its private store, not in the config flow.
                from homeassistant.helpers.storage import Store

                store = Store(
                    self.hass,
                    DL100_SESSION_STORE_VERSION,
                    f"{DOMAIN}.dl100_session.{entry.entry_id}",
                    private=True,
                    atomic_writes=True,
                )
                # Storage trails the running lock, so catch up before reusing it.
                running = getattr(entry, "runtime_data", None)
                if getattr(running, "session_store", None) is not None:
                    await running.session_store.async_flush()
                stored = await store.async_load()
                private_data = dict(stored) if isinstance(stored, dict) else {}
                session = private_data.get(CONF_SESSION) or entry.data.get(CONF_SESSION)
                needs_refresh = not isinstance(session, dict)

                if not needs_refresh:
                    dlklap_module = await async_import_module(
                        self.hass, f"{__package__}.dlklap_backend"
                    )
                    DLKLAPLocalDevice = dlklap_module.DLKLAPLocalDevice
                    DLKLAPConnectionError = dlklap_module.DLKLAPConnectionError
                    DLKLAPSessionError = dlklap_module.DLKLAPSessionError
                    DLKLAPLocalError = dlklap_module.DLKLAPLocalError

                    try:
                        device = DLKLAPLocalDevice(
                            host, session_state=session, model=entry.data.get("model")
                        )
                        state = await device.get_state()
                    except DLKLAPConnectionError:
                        errors["base"] = "cannot_connect"
                    except DLKLAPSessionError:
                        # Session cookies/sequence are allowed to expire. Use
                        # saved owner authorization rather than trapping the
                        # user on an unrecoverable cached session.
                        needs_refresh = True
                    except DLKLAPLocalError:
                        errors["base"] = "dl100_session_rejected"
                    except Exception:
                        _LOGGER.exception(
                            "Unexpected DLKLAP address verification error for %s", host
                        )
                        errors["base"] = "unknown"
                    else:
                        # A successful encrypted DLKLAP exchange authenticates
                        # the previously paired lock. Check any device ID in
                        # its reply before accepting the address.
                        sysinfo = state.get("sysinfo", {})
                        observed_id = str(
                            sysinfo.get("device_id") or sysinfo.get("deviceId") or ""
                        )
                        if observed_id and observed_id != entry.unique_id:
                            errors["base"] = "wrong_device"
                        else:
                            await self.async_set_unique_id(entry.unique_id)
                            self._abort_if_unique_id_mismatch()
                            private_data[CONF_SESSION] = device.export_session()
                            try:
                                await store.async_save(private_data)
                            except Exception:
                                _LOGGER.exception(
                                    "Unable to save DLKLAP session after address check"
                                )
                                errors["base"] = "unknown"
                            else:
                                return self.async_update_reload_and_abort(
                                    entry, data_updates={CONF_HOST: host}
                                )

                if needs_refresh:
                    self._pending_dl100_reconfigure_host = host
                    self._pending_dl100_reconfigure_entry_id = entry.entry_id
                    # The owner has already authorized Home Assistant to
                    # retain these credentials for automatic DL100 renewal.
                    # No cloud call is made unless the saved LAN session has
                    # failed or is missing.
                    username = private_data.get(CONF_CLOUD_USERNAME) or entry.data.get(
                        CONF_CLOUD_USERNAME
                    )
                    password = private_data.get(CONF_CLOUD_PASSWORD) or entry.data.get(
                        CONF_CLOUD_PASSWORD
                    )
                    if username and password:
                        return await self.async_step_reconfigure_dl100_credentials(
                            {CONF_USERNAME: username, CONF_PASSWORD: password}
                        )
                    return await self.async_step_reconfigure_dl100_credentials()
            else:
                # Both XOR and SMART addresses are verified against the
                # device's stable ID. SMART retains the exact previously
                # approved transport and private credential hash.
                try:
                    await async_ensure_kasa(self.hass)
                except TPLinkLocalDependencyError:
                    errors["base"] = "dependency_unavailable"
                else:
                    kasa_module = await async_import_module(
                        self.hass, f"{__package__}.kasa_backend"
                    )
                    KasaLocalDevice = kasa_module.KasaLocalDevice
                    TPLinkLocalAuthenticationError = (
                        kasa_module.TPLinkLocalAuthenticationError
                    )
                    TPLinkLocalBackendError = kasa_module.TPLinkLocalBackendError
                    kwargs: dict[str, Any] = {}
                    if entry.data.get(CONF_TRANSPORT) == TRANSPORT_SMART:
                        from homeassistant.helpers.storage import Store

                        credential_store = Store(
                            self.hass,
                            KASA_CREDENTIAL_STORE_VERSION,
                            f"{DOMAIN}.kasa_credentials.{entry.entry_id}",
                            private=True,
                            atomic_writes=True,
                        )
                        stored = await credential_store.async_load()
                        credentials_hash = (
                            stored.get(CONF_CREDENTIALS_HASH)
                            if isinstance(stored, dict)
                            else None
                        ) or entry.data.get(CONF_CREDENTIALS_HASH)
                        if not credentials_hash:
                            errors["base"] = "credentials_hash_unavailable"
                        else:
                            kwargs = {
                                "device_family": entry.data[CONF_DEVICE_FAMILY],
                                "encryption_type": entry.data[CONF_ENCRYPTION_TYPE],
                                "login_version": entry.data.get(CONF_LOGIN_VERSION),
                                "https": bool(entry.data.get(CONF_HTTPS, False)),
                                "http_port": entry.data.get(CONF_HTTP_PORT),
                                "credentials_hash": str(credentials_hash),
                            }
                    if not errors:
                        backend = KasaLocalDevice(host, **kwargs)
                        try:
                            info = await backend.async_probe()
                        except TPLinkLocalAuthenticationError:
                            errors["base"] = "invalid_auth"
                        except TPLinkLocalBackendError:
                            errors["base"] = "cannot_connect"
                            if entry.data.get(CONF_TRANSPORT) != TRANSPORT_DLKLAP:
                                check = await async_check_transport(
                                    host, entry_mac(entry)
                                )
                                if check.status == DISCOVERY_SUPPORTED and (
                                    entry.data.get(CONF_TRANSPORT) != TRANSPORT_SMART
                                    or (check.connection and check.connection["encryption_type"] != entry.data.get(CONF_ENCRYPTION_TYPE))
                                ):
                                    return await self._async_start_transport_update(
                                        entry, host
                                    )
                                if check.status != DISCOVERY_SUPPORTED:
                                    errors["base"] = check.status
                        except Exception:
                            _LOGGER.exception(
                                "Unexpected device address verification error for %s",
                                host,
                            )
                            errors["base"] = "unknown"
                        else:
                            observed_id = str(info.get("device_id") or "")
                            if not observed_id:
                                errors["base"] = "device_identity_unavailable"
                            else:
                                await self.async_set_unique_id(
                                    entry.unique_id
                                    if same_device(entry, info)
                                    else observed_id,
                                    raise_on_progress=False,
                                )
                                self._abort_if_unique_id_mismatch()
                                return self.async_update_reload_and_abort(
                                    entry, data_updates={CONF_HOST: host}
                                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {vol.Required(CONF_HOST, default=entry.data[CONF_HOST]): cv.string}
            ),
            errors=errors,
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return options flow."""
        return TPLinkLocalOptionsFlow()


class TPLinkLocalOptionsFlow(config_entries.OptionsFlowWithReload):
    """Options flow; Home Assistant reloads once after options changes."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Manage polling and bounded automatic lock address recovery."""
        is_lock = self.config_entry.data.get(CONF_TRANSPORT) == TRANSPORT_DLKLAP
        can_recover = is_lock and lock_base_model(
            self.config_entry.data.get("model")
        ) in SUPPORTED_LOCK_MODELS
        can_calibrate = is_lock and is_experimental_lock_model(
            self.config_entry.data.get("model")
        )
        runtime = getattr(self.config_entry, "runtime_data", None)
        can_recycle_pir = not is_lock and (
            bool(getattr(getattr(runtime, "device", None), "supports_pir_maintenance", False))
            or self.config_entry.options.get(CONF_CLOSE_CONNECTION_AFTER_POLL) is True
        )
        # Only direct camera and doorbell entries can configure local RTSP.
        can_stream = not is_lock and self.config_entry.data.get(CONF_DEVICE_FAMILY) in {
            "SMART.IPCAMERA", "SMART.TAPODOORBELL"
        }
        from .preferences import compatible_entries, copy_preferences, reset_preferences, preset_interval
        from homeassistant.helpers import entity_registry as er
        from homeassistant.const import EntityCategory

        default = DEFAULT_LOCK_POLL_INTERVAL if is_lock else DEFAULT_POLL_INTERVAL
        sources = {
            other.entry_id: other
            for other in self.hass.config_entries.async_entries(DOMAIN)
            if compatible_entries(other, self.config_entry)
        }
        registry = er.async_get(self.hass)
        optional_entities = {
            item.entity_id: item
            for item in er.async_entries_for_config_entry(registry, self.config_entry.entry_id)
            if item.entity_category in (EntityCategory.CONFIG, EntityCategory.DIAGNOSTIC)
            and item.hidden_by in (None, er.RegistryEntryHider.USER)
        }
        maintenance = {"": "None"}
        if runtime is not None:
            maintenance["test_connection"] = "Test connection"
            maintenance["start_trace"] = "Start troubleshooting trace"
            device = getattr(runtime, "device", None)
            reboot = getattr(device, "features", {}).get("reboot") if not is_lock else None
            if reboot is not None:
                from kasa import Feature
                if reboot.type == Feature.Type.Action:
                    maintenance["restart"] = "Restart device"
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = dict(user_input)
            advanced_values = user_input.pop("advanced", {})
            if isinstance(advanced_values, dict):
                user_input.update(advanced_values)
            action = user_input.pop("maintenance_action", "")
            if action == "none":
                action = ""
            confirmed = user_input.pop("confirm_restart", False)
            reset = user_input.pop("reset_preferences", False)
            source_id = user_input.pop("copy_preferences_from", "")
            preset = user_input.pop("polling_preset", "custom")
            visible = user_input.pop("visible_optional_entities", None)
            if action:
                if (action not in maintenance or reset or source_id
                        or user_input.get("calibrate_lock_status") or any(
                            user_input.get(key) for key in (CONF_CAMERA_USERNAME, CONF_CAMERA_PASSWORD, CONF_CAMERA_CLEAR)
                        )):
                    errors["base"] = "conflicting_preferences"
                elif action == "restart" and not confirmed:
                    errors["base"] = "restart_confirmation"
                elif action == "start_trace":
                    runtime.connection_health.start_trace()
                    return self.async_abort(reason="trace_started")
                else:
                    try:
                        if action == "restart":
                            if getattr(device, "supports_pir_maintenance", False):
                                await device.safe_pir_restart(entry_mac(self.config_entry))
                            else:
                                await device.set_feature("reboot")
                        successful = await runtime.async_test_connection()
                    except Exception:
                        # Never expose protocol exceptions or replay a restart.
                        successful = False
                    return self.async_abort(reason="maintenance_success" if successful else "maintenance_failed")
            if (reset or source_id) and not errors:
                # These actions deliberately ignore the displayed editable values.
                if (reset and source_id) or user_input.get("calibrate_lock_status") or any(
                    user_input.get(key) for key in (CONF_CAMERA_USERNAME, CONF_CAMERA_PASSWORD, CONF_CAMERA_CLEAR)
                ):
                    errors["base"] = "conflicting_preferences"
                elif reset:
                    return self.async_create_entry(title="", data=reset_preferences(self.config_entry))
                elif source_id not in sources:
                    errors["base"] = "invalid_preferences_source"
                else:
                    return self.async_create_entry(title="", data=copy_preferences(
                        sources[source_id], self.config_entry, can_recycle_pir=can_recycle_pir
                    ))
            if visible is not None and (
                not isinstance(visible, list) or any(
                    not isinstance(item, str) or item not in optional_entities for item in visible
                )
            ):
                errors["visible_optional_entities"] = "invalid_selection"
            if CONF_POLL_INTERVAL in user_input or preset != "custom":
                try:
                    user_input[CONF_POLL_INTERVAL] = preset_interval(
                        preset, user_input.get(CONF_POLL_INTERVAL, default)
                    )
                except ValueError:
                    errors[CONF_POLL_INTERVAL] = "invalid_poll_interval"
            if is_lock and CONF_LOCK_HISTORY_INTERVAL in user_input:
                try:
                    user_input[CONF_LOCK_HISTORY_INTERVAL] = validate_poll_interval(
                        user_input[CONF_LOCK_HISTORY_INTERVAL],
                        minimum=MIN_LOCK_HISTORY_INTERVAL, maximum=MAX_LOCK_HISTORY_INTERVAL,
                    )
                except ValueError:
                    errors[CONF_LOCK_HISTORY_INTERVAL] = "invalid_history_interval"
            elif not is_lock:
                user_input.pop(CONF_LOCK_HISTORY_INTERVAL, None)
            if not can_recycle_pir:
                user_input.pop(CONF_CLOSE_CONNECTION_AFTER_POLL, None)
            camera_username = user_input.pop(CONF_CAMERA_USERNAME, "")
            camera_password = user_input.pop(CONF_CAMERA_PASSWORD, "")
            camera_clear = user_input.pop(CONF_CAMERA_CLEAR, False)
            if can_stream and (camera_username or camera_password or camera_clear):
                if camera_clear and (camera_username or camera_password):
                    errors["base"] = "camera_credentials_incomplete"
                elif not camera_clear and not (
                    isinstance(camera_username, str) and camera_username.strip()
                    and isinstance(camera_password, str) and camera_password
                    and len(camera_username) <= 256 and len(camera_password) <= 256
                ):
                    errors["base"] = "camera_credentials_incomplete"

            calibrate = user_input.pop("calibrate_lock_status", False)
            # Ignore and retire the legacy separate control switch.
            user_input.pop(CONF_EXPERIMENTAL_CONTROL, None)
            saved_options = dict(self.config_entry.options)
            saved_options.pop(CONF_EXPERIMENTAL_CONTROL, None)
            saved_options[CONF_POLL_INTERVAL] = normalize_poll_interval(
                saved_options.get(CONF_POLL_INTERVAL, default), default
            )
            if calibrate and not errors:
                binding = identity_binding(self.config_entry)
                if not can_calibrate or binding is None:
                    errors["base"] = "calibration_identity"
                else:
                    self._calibration_binding = binding
                    self._calibration_samples = []
                    self._calibration_options = {
                        **saved_options, **user_input
                    }
                    return await self.async_step_calibrate_lock_status()
            if can_recover:
                try:
                    user_input = {
                        **user_input,
                        CONF_RECOVERY_NETWORK: validate_recovery_network(
                            user_input.get(CONF_RECOVERY_NETWORK, saved_options.get(CONF_RECOVERY_NETWORK, ""))
                        ),
                    }
                except ValueError:
                    errors[CONF_RECOVERY_NETWORK] = "invalid_recovery_network"
            if not errors:
                if can_stream and (camera_clear or camera_username):
                    from .camera_credentials import camera_store
                    store = camera_store(self.hass, self.config_entry.entry_id)
                    if camera_clear:
                        await store.async_remove()
                    else:
                        await store.async_save({
                            CONF_CAMERA_USERNAME: camera_username.strip(),
                            CONF_CAMERA_PASSWORD: camera_password,
                        })
                    # Changing only the private store still needs a reload.
                    user_input["camera_credentials_revision"] = (
                        int(saved_options.get("camera_credentials_revision", 0)) + 1
                    )
                if visible is not None:
                    for entity_id, item in optional_entities.items():
                        hidden = None if entity_id in visible else er.RegistryEntryHider.USER
                        if item.hidden_by != hidden:
                            registry.async_update_entity(entity_id, hidden_by=hidden)
                return self.async_create_entry(
                    title="", data={**saved_options, **user_input}
                )

        values = user_input if user_input is not None else self.config_entry.options
        fields = {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=normalize_poll_interval(values.get(CONF_POLL_INTERVAL, default), default),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_POLL_INTERVAL, max=MAX_POLL_INTERVAL),
            ),
        }
        from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode
        fields[vol.Optional("polling_preset", default="custom")] = SelectSelector(SelectSelectorConfig(
            options=["custom", "responsive", "balanced", "battery_saver"],
            translation_key="polling_preset", mode=SelectSelectorMode.DROPDOWN,
        ))
        if runtime is not None:
            fields[vol.Optional("maintenance_action", default="none")] = SelectSelector(SelectSelectorConfig(
                options=["none", *[key for key in maintenance if key]],
                translation_key="maintenance_action", mode=SelectSelectorMode.DROPDOWN,
            ))
            if "restart" in maintenance:
                fields[vol.Optional("confirm_restart", default=False)] = bool
        fields[vol.Optional("reset_preferences", default=False)] = bool
        advanced_fields = {
            vol.Optional("failure_backoff", default=bool(values.get("failure_backoff", False))): bool
        }
        if sources:
            fields[vol.Optional("copy_preferences_from", default="")] = vol.In({
                "": "Do not copy", **{key: other.title for key, other in sources.items()}
            })
        if optional_entities:
            fields[vol.Optional("visible_optional_entities", default=[
                entity_id for entity_id, item in optional_entities.items() if item.hidden_by is None
            ])] = cv.multi_select({
                entity_id: item.name or item.original_name or entity_id
                for entity_id, item in optional_entities.items()
            })
        if is_lock:
            fields[vol.Required(
                CONF_LOCK_HISTORY_INTERVAL,
                default=normalize_history_interval(values.get(
                    CONF_LOCK_HISTORY_INTERVAL, DEFAULT_LOCK_HISTORY_INTERVAL)),
            )] = vol.All(vol.Coerce(int), vol.Range(
                min=MIN_LOCK_HISTORY_INTERVAL, max=MAX_LOCK_HISTORY_INTERVAL))
        if can_stream:
            from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
            fields[vol.Optional(CONF_CAMERA_USERNAME)] = TextSelector()
            fields[vol.Optional(CONF_CAMERA_PASSWORD)] = TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            )
            fields[vol.Optional(CONF_CAMERA_CLEAR, default=False)] = bool
        if can_recycle_pir:
            advanced_fields[vol.Optional(
                CONF_CLOSE_CONNECTION_AFTER_POLL,
                default=bool(values.get(CONF_CLOSE_CONNECTION_AFTER_POLL, False)),
            )] = bool
        if can_calibrate:
            advanced_fields[vol.Optional(
                "calibrate_lock_status", default=False
            )] = bool

        if can_recover:
            advanced_fields.update({
                vol.Required(
                    CONF_AUTO_RECOVERY, default=bool(values.get(CONF_AUTO_RECOVERY, True))
                ): bool,
                vol.Optional(
                    CONF_RECOVERY_NETWORK, default=str(values.get(CONF_RECOVERY_NETWORK, ""))
                ): cv.string,
            })
        from homeassistant.data_entry_flow import section
        fields[vol.Optional("advanced")] = section(vol.Schema(advanced_fields), {"collapsed": True})
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(fields), errors=errors
        )


    async def async_step_calibrate_lock_status(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Record physical bolt observations without commanding the lock."""

        binding = getattr(self, "_calibration_binding", None)
        samples = getattr(self, "_calibration_samples", None)

        if binding is None or samples is None:
            return await self.async_step_init()

        errors: dict[str, str] = {}

        if user_input is not None:
            if user_input.get("confirm") is not True:
                errors["base"] = "calibration_confirmation"
            else:
                try:
                    code = await async_capture_status(
                        self.config_entry, binding
                    )

                    candidate = [*samples, code]

                    if len(candidate) == 2 and candidate[0] == candidate[1]:
                        raise CalibrationError("Bolt did not change state")

                    if len(candidate) == 3:
                        record = build_calibration(binding, candidate)

                        return self.async_create_entry(
                            title="",
                            data={
                                **self._calibration_options,
                                CONF_LOCK_CALIBRATION: record,
                            },
                        )

                    self._calibration_samples = candidate
                    samples = candidate

                except CalibrationError:
                    errors["base"] = "calibration_read_failed"

        return self.async_show_form(
            step_id="calibrate_lock_status",
            data_schema=vol.Schema({
                vol.Required("confirm", default=False): bool,
            }),
            errors=errors,
            description_placeholders={
                "step": str(len(samples) + 1),
                "position": CALIBRATION_POSITIONS[len(samples)],
            },
        )
