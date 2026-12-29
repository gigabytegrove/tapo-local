"""Native local RTSP for supported direct-connected Tapo cameras and doorbells."""
import asyncio
from time import monotonic

from kasa import Module, StreamResolution
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.exceptions import HomeAssistantError

from .camera_credentials import async_load_camera_credentials
from .entity import TPLinkLocalEntity
from .errors import TPLinkLocalRuntimeError


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    if coordinator.is_lock:
        return
    module = coordinator.device.get_module(Module.Camera)
    if module is None:
        return
    credentials = await async_load_camera_credentials(hass, entry.entry_id)
    # Never reuse the owner/cloud account for RTSP. Hub children that
    # do not advertise an RTSP endpoint retain their generic controls.
    if credentials and module.stream_rtsp_url(credentials):
        from homeassistant.setup import async_setup_component
        if not await async_setup_component(hass, "stream", {}):
            return
        # FFmpeg is needed only for still images, not for every Tapo entry.
        await async_setup_component(hass, "ffmpeg", {})
        async_add_entities([TapoLocalCamera(coordinator, credentials)])


class TapoLocalCamera(TPLinkLocalEntity, Camera):
    """Stream through Home Assistant, without embedding account data in states."""
    _attr_name = "Live view"

    def __init__(self, coordinator, credentials):
        TPLinkLocalEntity.__init__(self, coordinator, key="live_view", name="Live view")
        Camera.__init__(self)
        self._credentials = credentials
        self._image = None
        self._image_at = -300.0
        self._image_lock = asyncio.Lock()

    @property
    def _module(self):
        return self.coordinator.device.get_module(Module.Camera)

    @property
    def supported_features(self):
        flags = CameraEntityFeature.STREAM
        if self.coordinator.device.get_module(Module.LensMask) is not None:
            flags |= CameraEntityFeature.ON_OFF
        return flags

    @property
    def is_on(self):
        return bool(self._module and self._module.is_on)

    @property
    def available(self):
        return super().available and self._module is not None

    async def stream_source(self):
        if not self.available or not self.is_on:
            return None
        return self._module.stream_rtsp_url(self._credentials, stream_resolution=StreamResolution.HD)

    async def async_camera_image(self, width=None, height=None):
        if not self.available or not self.is_on:
            self._image = None
            return None
        async with self._image_lock:
            if not self.available or not self.is_on:
                self._image = None
                return None
            now = monotonic()
            if now - self._image_at < 300:
                return self._image
            self._image_at = now
            source = self._module.stream_rtsp_url(
                self._credentials, stream_resolution=StreamResolution.SD
            )
            if not source:
                return None
            from homeassistant.components import ffmpeg
            if "ffmpeg" not in self.hass.config.components:
                return None
            try:
                async with asyncio.timeout(15):
                    # Use one cached full-frame image; HA can scale the result.
                    self._image = await ffmpeg.async_get_image(self.hass, source)
            except (TimeoutError, OSError, HomeAssistantError):
                self._image = None
            if not self.available or not self.is_on:
                self._image = None
            return self._image

    async def _set_state(self, on):
        if not self.supported_features & CameraEntityFeature.ON_OFF:
            raise HomeAssistantError("Camera privacy control is not supported")
        try:
            await self.coordinator.device.call_module(Module.Camera, "set_state", on)
        except TPLinkLocalRuntimeError as exc:
            raise HomeAssistantError("Local camera privacy command failed") from exc
        self._image = None
        self._image_at = -300.0
        if not on and self.stream:
            await self.stream.stop()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self):
        await self._set_state(True)

    async def async_turn_off(self):
        await self._set_state(False)
