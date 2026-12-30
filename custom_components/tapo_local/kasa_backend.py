"""python-kasa backend for TAPO Local.

TAPO Local owns Home Assistant setup and entity behavior. python-kasa owns
wire-protocol, modules, and feature behavior. Connections are constructed from
explicit DeviceConfig values so runtime never falls back to protocol guessing.
"""

from __future__ import annotations

import asyncio
from enum import Enum
from functools import wraps
import logging
from typing import Any, Mapping

from kasa import Device, DeviceConfig, Feature, Module
from kasa.credentials import Credentials
from kasa.device import Device as KasaDevice
from kasa.deviceconfig import (
    DeviceConnectionParameters,
    DeviceEncryptionType,
    DeviceFamily,
)
from kasa.exceptions import AuthenticationError, KasaException
from kasa.interfaces.light import LightState

from kasa.protocols.iotprotocol import IotProtocol
from kasa.transports.xortransport import XorTransport

from .const import PIR_TIMEOUT_MIN_MS, PIR_TIMEOUT_MAX_MS
from .lock_identity import normalize_mac
from .errors import TPLinkLocalAuthError, TPLinkLocalRuntimeError


_LOGGER = logging.getLogger(__name__)


def _serialized(method):
    """Keep root-device operations from interleaving with PIR maintenance."""
    @wraps(method)
    async def run(self, *args, **kwargs):
        async with self._operation_lock:
            return await method(self, *args, **kwargs)
    return run


class TPLinkLocalBackendError(TPLinkLocalRuntimeError):
    """Base error from the python-kasa backend."""


class TPLinkLocalAuthenticationError(TPLinkLocalBackendError, TPLinkLocalAuthError):
    """The device rejected the supplied local authentication material."""


async def _call_native_module(module, method: str, *args, **kwargs):
    """Translate public module failures without retrying physical commands."""
    action = getattr(module, method, None)
    if not callable(action):
        raise TPLinkLocalBackendError("The device does not expose this capability")
    try:
        return await action(*args, **kwargs)
    except AuthenticationError as exc:
        raise TPLinkLocalAuthenticationError(str(exc)) from exc
    except (KasaException, OSError, ValueError, TypeError, KeyError) as exc:
        raise TPLinkLocalBackendError("The local device rejected the capability request") from exc


def kasa_device_config(
    host: str,
    timeout: int = 5,
    *,
    device_family: str = DeviceFamily.IotSmartPlugSwitch.value,
    encryption_type: str = DeviceEncryptionType.Xor.value,
    login_version: int | None = None,
    https: bool = False,
    http_port: int | None = None,
    username: str | None = None,
    password: str | None = None,
    credentials_hash: str | None = None,
) -> DeviceConfig:
    """Build an explicit local python-kasa device configuration."""
    credentials = None
    if username is not None or password is not None:
        credentials = Credentials(username or "", password or "")

    return DeviceConfig(
        host=host,
        timeout=timeout,
        credentials=credentials,
        credentials_hash=credentials_hash,
        connection_type=DeviceConnectionParameters.from_values(
            device_family,
            encryption_type,
            login_version=login_version,
            https=https,
            http_port=http_port,
        ),
    )


def xor_device_config(host: str, timeout: int = 5) -> DeviceConfig:
    """Build the deterministic credential-free legacy IOT/XOR config."""
    return kasa_device_config(host, timeout)


def _normalize_feature_value(value: Any) -> Any:
    """Normalize enum values for coordinator snapshots/logging."""
    if isinstance(value, Enum):
        return (
            value.value
            if isinstance(value.value, (str, int, float, bool))
            else value.name
        )
    return value


class KasaLocalChild:
    """Feature adapter for a python-kasa child device such as a strip outlet."""

    is_child = True

    def __init__(self, device: KasaDevice, operation_lock: asyncio.Lock | None = None) -> None:
        self._device = device
        self._operation_lock = operation_lock or asyncio.Lock()

    @property
    def features(self) -> Mapping[str, Feature]:
        try:
            return self._device.features
        except KasaException:
            return {}

    def get_feature(self, feature_id: str) -> Feature | None:
        return self.features.get(feature_id)

    def feature_value(self, feature_id: str, default: Any = None) -> Any:
        feature = self.get_feature(feature_id)
        if feature is None:
            return default
        try:
            return feature.value
        except (KasaException, ValueError, KeyError, TypeError, AttributeError):
            return default

    @_serialized
    async def set_feature(self, feature_id: str, value: Any = None) -> None:
        feature = self.get_feature(feature_id)
        if feature is None:
            raise TPLinkLocalBackendError(
                f"Child device does not expose python-kasa feature '{feature_id}'"
            )
        try:
            await feature.set_value(value)
        except (KasaException, ValueError, TypeError) as exc:
            raise TPLinkLocalBackendError(str(exc)) from exc

    @property
    def timezone(self):
        """Return the device-reported time zone from its cached time module."""
        try:
            return self._device.timezone if self._device else None
        except (KasaException, AttributeError, ValueError, KeyError):
            return None

    def get_module(self, module):
        """Return an initialized module on this child."""
        try:
            return self._device.modules.get(module)
        except (KasaException, AttributeError):
            return None

    @_serialized
    async def call_module(self, module, method: str, *args, **kwargs):
        """Serialize native child writes with parent polling and maintenance."""
        return await _call_native_module(self.get_module(module), method, *args, **kwargs)

    @property
    def device_id(self) -> str:
        try:
            return str(self._device.device_id)
        except (KasaException, AttributeError):
            return str(id(self._device))

    @property
    def entity_key(self) -> str:
        return f"child_{self.device_id}"

    @property
    def alias(self) -> str:
        try:
            return str(self._device.alias or self._device.model)
        except (KasaException, AttributeError):
            return "Outlet"

    @property
    def model(self) -> str:
        try:
            return str(self._device.model)
        except (KasaException, AttributeError):
            return "TP-Link child device"

    @property
    def device_type(self) -> str:
        try:
            return self._device.device_type.name
        except (KasaException, AttributeError):
            return "Unknown"


class KasaLocalDevice:
    """Local-only python-kasa adapter with explicit connection parameters."""

    is_child = False

    def __init__(
        self,
        host: str,
        *,
        timeout: int = 5,
        device_family: str = DeviceFamily.IotSmartPlugSwitch.value,
        encryption_type: str = DeviceEncryptionType.Xor.value,
        login_version: int | None = None,
        https: bool = False,
        http_port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        credentials_hash: str | None = None,
        tpap_fingerprint: str | None = None,
        tpap_passcode_type: str | None = None,
    ) -> None:
        self.host = host
        self.timeout = timeout
        self.device_family = device_family
        self.encryption_type = encryption_type
        self.login_version = login_version
        self.https = https
        self.http_port = http_port
        self.username = username
        self.password = password
        self.credentials_hash = credentials_hash
        self.tpap_fingerprint = tpap_fingerprint
        self.tpap_passcode_type = tpap_passcode_type
        self._device: KasaDevice | None = None
        self._operation_lock = asyncio.Lock()
        self.close_connection_after_poll = False

    def _config(self) -> DeviceConfig:
        return kasa_device_config(
            self.host,
            self.timeout,
            device_family=self.device_family,
            encryption_type="AES" if self.encryption_type == "TPAP" else self.encryption_type,
            login_version=self.login_version,
            https=self.https,
            http_port=self.http_port,
            username=self.username,
            password=self.password,
            credentials_hash=self.credentials_hash,
        )

    @property
    def device(self) -> KasaDevice | None:
        """Return the connected python-kasa device."""
        return self._device

    @property
    def mac(self) -> str | None:
        """Return the connected device's MAC address."""
        if self._device is None:
            return None
        try:
            return str(self._device.mac)
        except (KasaException, AttributeError, KeyError, ValueError):
            return None

    @property
    def features(self) -> Mapping[str, Feature]:
        """Expose the complete python-kasa feature map for the connected device."""
        if self._device is None:
            return {}
        try:
            return self._device.features
        except KasaException:
            return {}

    @property
    def children(self) -> list[KasaLocalChild]:
        """Expose initialized python-kasa child devices."""
        if self._device is None:
            return []
        try:
            return [KasaLocalChild(child, self._operation_lock) for child in self._device.children]
        except (KasaException, AttributeError):
            return []

    @property
    def has_pir(self) -> bool:
        """Return whether python-kasa exposed PIR features."""
        features = self.features
        return "pir_enabled" in features or "pir_triggered" in features

    @property
    def is_fan(self) -> bool:
        """Return whether the device exposes fan speed control."""
        return self.get_feature("fan_speed_level") is not None

    @property
    def is_light(self) -> bool:
        """Return whether the device exposes primary light capabilities."""
        features = self.features
        return any(
            feature_id in features
            for feature_id in ("brightness", "color_temperature", "hsv")
        )

    @property
    def timezone(self):
        """Return the device-reported time zone from its cached time module."""
        try:
            return self._device.timezone if self._device else None
        except (KasaException, AttributeError, ValueError, KeyError):
            return None

    def get_module(self, module):
        """Return an initialized public python-kasa capability module."""
        if self._device is None:
            return None
        try:
            return self._device.modules.get(module)
        except (KasaException, AttributeError):
            return None

    @_serialized
    async def call_module(self, module, method: str, *args, **kwargs):
        """Serialize native writes with device polling and maintenance."""
        await self.async_connect()
        return await _call_native_module(self.get_module(module), method, *args, **kwargs)

    def get_feature(self, feature_id: str) -> Feature | None:
        """Return a python-kasa feature by id."""
        return self.features.get(feature_id)

    def feature_value(self, feature_id: str, default: Any = None) -> Any:
        """Read a feature value without making Home Assistant depend on module APIs."""
        feature = self.get_feature(feature_id)
        if feature is None:
            return default
        try:
            return feature.value
        except (KasaException, ValueError, KeyError, TypeError, AttributeError):
            return default

    def feature_snapshot(self) -> dict[str, Any]:
        """Return all readable python-kasa feature values from the latest update."""
        snapshot: dict[str, Any] = {}
        for feature_id, feature in self.features.items():
            try:
                snapshot[feature_id] = _normalize_feature_value(feature.value)
            except (KasaException, ValueError, KeyError, TypeError, AttributeError):
                continue
        return snapshot

    async def async_connect(self) -> KasaDevice:
        """Connect directly using the explicitly configured local transport."""
        if self._device is not None:
            return self._device

        try:
            if self.encryption_type == "TPAP":
                # Create an instance-specific protocol/transport. No monkey
                # patch, dependency replacement or fallback to AES.
                from kasa.smart import SmartDevice
                from .tpap_transport import TpapCameraProtocol, TpapProtocol, TpapTransport
                if not self.device_family.startswith("SMART."):
                    raise KasaException("Unsupported TPAP device family")
                config = self._config()
                config.port_override = self.http_port or (443 if self.https else 80)
                camera = self.https and self.device_family in {
                    "SMART.IPCAMERA", "SMART.TAPODOORBELL", "SMART.TAPOHUB"
                }
                transport = TpapTransport(config=config, camera=camera, fingerprint=self.tpap_fingerprint,
                                          passcode_type=self.tpap_passcode_type)
                if camera:
                    from kasa.smartcam import SmartCamDevice
                    candidate = SmartCamDevice(config.host, protocol=TpapCameraProtocol(transport=transport))
                else:
                    candidate = SmartDevice(config.host, protocol=TpapProtocol(transport=transport))
                protocol = candidate.protocol
                try:
                    await candidate.update()
                except BaseException:
                    await protocol.close()
                    raise
                self._device = candidate
            else:
                self._device = await Device.connect(config=self._config())
        except AuthenticationError as exc:
            raise TPLinkLocalAuthenticationError(str(exc)) from exc
        except (KasaException, OSError) as exc:
            raise TPLinkLocalBackendError(str(exc)) from exc

        return self._device

    @_serialized
    async def async_disconnect(self) -> None:
        """Close python-kasa resources."""
        if self._device is None:
            return
        try:
            await self._device.disconnect()
        finally:
            self._device = None

    async def async_probe(self) -> dict[str, Any]:
        """Connect once and return local identity and capability information."""
        device = await self.async_connect()
        try:
            sysinfo = dict(getattr(device, "sys_info", {}) or {})
            return {
                "model": device.model,
                "alias": device.alias,
                "device_id": device.device_id,
                "mac": self.mac,
                "device_type": device.device_type.name,
                "sysinfo": sysinfo,
                "has_pir": self.has_pir,
                "is_light": self.is_light,
                "is_fan": self.is_fan,
                "features": sorted(self.features),
                "children": [
                    {
                        "device_id": child.device_id,
                        "alias": child.alias,
                        "model": child.model,
                        "device_type": child.device_type,
                        "features": sorted(child.features),
                    }
                    for child in self.children
                ],
                "credentials_hash": device.credentials_hash,
            }
        finally:
            await self.async_disconnect()

    @property
    def legacy_pir_motion(self):
        """Return the actual legacy PIR module, not a model-name guess."""
        if self._device is None:
            return None
        protocol = self._device.protocol
        if not isinstance(protocol, IotProtocol) or not isinstance(
            protocol._transport, XorTransport
        ):
            return None
        return self._device.modules.get(Module.IotMotion)

    @property
    def supports_pir_maintenance(self) -> bool:
        motion = self.legacy_pir_motion
        return motion is not None and self.get_feature("pir_enabled") is not None

    @property
    def pir_inactivity_timeout(self) -> int | None:
        motion = self.legacy_pir_motion
        if motion is None:
            return None
        try:
            value = motion.inactivity_timeout
        except (KasaException, ValueError, KeyError, TypeError, AttributeError):
            return None
        return value if type(value) is int else None

    async def _check_pir_identity(self, expected_mac: str) -> KasaDevice:
        """Refresh identity before any new maintenance write."""
        expected = normalize_mac(expected_mac)
        if not expected:
            raise TPLinkLocalBackendError("A verified device MAC is required for PIR maintenance")
        device = await self.async_connect()
        await device.update()
        if normalize_mac(self.mac) != expected:
            raise TPLinkLocalBackendError("A different device answered; PIR maintenance stopped")
        if not self.supports_pir_maintenance:
            raise TPLinkLocalBackendError("Device does not expose legacy PIR maintenance")
        return device

    @_serialized
    async def set_pir_inactivity_timeout(self, value: int, expected_mac: str) -> None:
        """Set the hardware inactivity timeout in milliseconds."""
        if type(value) is not int or not PIR_TIMEOUT_MIN_MS <= value <= PIR_TIMEOUT_MAX_MS:
            raise TPLinkLocalBackendError("PIR timeout must be a whole number from 5000 to 1800000 ms")
        try:
            await self._check_pir_identity(expected_mac)
            await self.legacy_pir_motion.set_inactivity_timeout(value)
        except (KasaException, OSError, ValueError, TypeError) as exc:
            raise TPLinkLocalBackendError("Unable to set PIR inactivity timeout") from exc

    @_serialized
    async def safe_pir_restart(self, expected_mac: str) -> None:
        """Reboot once, then rearm an enabled PIR on the same verified device."""
        try:
            device = await self._check_pir_identity(expected_mac)
            was_enabled = self.feature_value("pir_enabled")
            if type(was_enabled) is not bool:
                raise TPLinkLocalBackendError("Cannot determine whether PIR is enabled; restart cancelled")
            await device.reboot(delay=1)
        except (KasaException, OSError) as exc:
            raise TPLinkLocalBackendError("Restart could not be confirmed; check the switch before retrying") from exc

        # The command is never replayed. The restart budget is bounded.
        try:
            async with asyncio.timeout(120):
                await asyncio.sleep(5)
                while True:
                    try:
                        await self._check_pir_identity(expected_mac)
                        break
                    except (KasaException, OSError):
                        await asyncio.sleep(3)
                if was_enabled:
                    motion = self.legacy_pir_motion
                    await motion.set_enabled(False)
                    await motion.set_enabled(True)
                    await device.update()
                    if self.feature_value("pir_enabled") is not True:
                        raise TPLinkLocalBackendError("PIR did not report enabled after restart; toggle it manually")
        except (TimeoutError, KasaException, OSError) as exc:
            raise TPLinkLocalBackendError(
                "Restart recovery or PIR reactivation failed; check the switch and restore PIR manually"
            ) from exc

    async def _recycle_pir_connection(self) -> None:
        """Close only the socket, preserving cached features and entity identity."""
        if not self.close_connection_after_poll or not self.supports_pir_maintenance:
            return
        protocol = self._device.protocol
        try:
            # Query lock is present in all supported python-kasa versions.
            async with protocol._query_lock:
                await protocol.close()
        except Exception:
            # Closing an optional connection must not discard a successful poll.
            # CancelledError is deliberately not caught.
            _LOGGER.warning("Could not recycle legacy PIR connection after successful poll")

    @_serialized
    async def get_state(self) -> dict[str, Any]:
        """Refresh and normalize device state through python-kasa."""
        new_connection = self._device is None
        device = await self.async_connect()

        try:
            if not new_connection:
                await device.update()
        except AuthenticationError as exc:
            raise TPLinkLocalAuthenticationError(str(exc)) from exc
        except (KasaException, OSError) as exc:
            raise TPLinkLocalBackendError(str(exc)) from exc

        data = {
            "sysinfo": dict(getattr(device, "sys_info", {}) or {}),
            "features": self.feature_snapshot(),
        }
        await self._recycle_pir_connection()
        return data

    @_serialized
    async def set_feature(self, feature_id: str, value: Any = None) -> None:
        """Set or execute a python-kasa feature through its public Feature API."""
        await self.async_connect()
        feature = self.get_feature(feature_id)
        if feature is None:
            raise TPLinkLocalBackendError(
                f"Device does not expose python-kasa feature '{feature_id}'"
            )
        try:
            await feature.set_value(value)
        except AuthenticationError as exc:
            raise TPLinkLocalAuthenticationError(str(exc)) from exc
        except (KasaException, ValueError, TypeError) as exc:
            raise TPLinkLocalBackendError(str(exc)) from exc

    @_serialized
    async def set_light_state(
        self,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        hue: int | None = None,
        saturation: int | None = None,
        color_temp: int | None = None,
        transition: int | None = None,
    ) -> None:
        """Set a light/dimmer through python-kasa's public Light module."""
        device = await self.async_connect()
        try:
            light = device.modules.get(Module.Light)
        except (KasaException, AttributeError):
            light = None
        if light is None:
            raise TPLinkLocalBackendError(
                "Device does not expose python-kasa's Light module"
            )

        try:
            await light.set_state(
                LightState(
                    light_on=on,
                    brightness=brightness,
                    hue=hue,
                    saturation=saturation,
                    color_temp=color_temp,
                    transition=transition,
                )
            )
        except AuthenticationError as exc:
            raise TPLinkLocalAuthenticationError(str(exc)) from exc
        except (KasaException, ValueError, TypeError) as exc:
            raise TPLinkLocalBackendError(str(exc)) from exc

    async def set_relay(self, on: bool) -> None:
        """Set relay state using python-kasa's generic state feature."""
        await self.set_feature("state", on)

    async def set_led(self, on: bool) -> None:
        """Set LED state using python-kasa's LED feature."""
        await self.set_feature("led", on)

    async def set_pir_enabled(self, enabled: bool) -> None:
        """Enable or disable PIR through python-kasa's feature API."""
        await self.set_feature("pir_enabled", enabled)

    async def set_pir_range(self, value: str | int) -> None:
        """Set PIR range through python-kasa's feature API."""
        feature = self.get_feature("pir_range")
        if feature is None:
            await self.async_connect()
            feature = self.get_feature("pir_range")
        if feature is None:
            raise TPLinkLocalBackendError("Device does not expose PIR range")

        if isinstance(value, int):
            choices = feature.choices or []
            try:
                value = choices[value]
            except IndexError as exc:
                raise TPLinkLocalBackendError("Invalid PIR range index") from exc
        await self.set_feature("pir_range", value)
