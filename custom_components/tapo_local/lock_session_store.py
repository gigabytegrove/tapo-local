"""Throttled private storage for one lock's local session.

Every lock request advances the session sequence. Writing each step to disk
wears out flash storage, so routine progress is saved at most once per
interval, and always on unload, on shutdown, and after a new authorization.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from .const import CONF_SESSION, DL100_SESSION_STORE_VERSION, DOMAIN

SAVE_INTERVAL_SECONDS = 900


def lock_store(hass: HomeAssistant, entry_id: str) -> Store[dict]:
    """Return the private Store of one lock entry."""
    return Store(
        hass,
        DL100_SESSION_STORE_VERSION,
        f"{DOMAIN}.dl100_session.{entry_id}",
        private=True,
        atomic_writes=True,
    )


def _superseded(saved: Any, current: Any) -> bool:
    """Return whether storage already holds a newer session than ours.

    Reconfigure and reauthentication save a fresh session before the running
    entry unloads. The outgoing runtime must never overwrite it.
    """
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    identity = ("local_seed", "remote_seed", "lmk", "cookie")
    if any(saved.get(key) != current.get(key) for key in identity):
        return True
    try:
        return int(saved["seq"]) >= int(current["seq"])
    except (KeyError, TypeError, ValueError):
        return False


class LockSessionStore:
    """Own the saved private data of one loaded lock entry."""

    def __init__(
        self, hass: HomeAssistant, store: Store[dict], data: dict[str, Any]
    ) -> None:
        self._hass = hass
        self._store = store
        self.data = data
        self._dirty = False
        self._write_lock = asyncio.Lock()
        self._cancel_timer: Callable[[], None] | None = None
        self._cancel_stop: Callable[[], None] | None = None

    async def async_save_now(self) -> None:
        """Write immediately, for example after a new authorization."""
        async with self._write_lock:
            self._cancel_pending()
            self._dirty = False
            await self._store.async_save(dict(self.data))

    @callback
    def async_note_progress(self, session: dict[str, Any]) -> None:
        """Remember an advanced session and save it within the interval."""
        self.data[CONF_SESSION] = session
        self._dirty = True
        if self._cancel_timer is None:
            self._cancel_timer = async_call_later(
                self._hass, SAVE_INTERVAL_SECONDS, self._async_timer
            )
        if self._cancel_stop is None:
            self._cancel_stop = self._hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STOP, self._async_stop
            )

    async def async_flush(self) -> None:
        """Save outstanding progress unless storage already has newer data."""
        async with self._write_lock:
            self._cancel_pending()
            if not self._dirty:
                return
            self._dirty = False
            saved = await self._store.async_load()
            if isinstance(saved, dict) and _superseded(
                saved.get(CONF_SESSION), self.data.get(CONF_SESSION)
            ):
                return
            await self._store.async_save(dict(self.data))

    @callback
    def _cancel_pending(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None
        if self._cancel_stop is not None:
            self._cancel_stop()
            self._cancel_stop = None

    async def _async_timer(self, _now: Any) -> None:
        self._cancel_timer = None
        await self.async_flush()

    async def _async_stop(self, _event: Any) -> None:
        self._cancel_stop = None
        await self.async_flush()
