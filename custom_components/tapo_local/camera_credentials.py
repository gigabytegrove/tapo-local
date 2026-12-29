"""Private, per-entry local camera streaming credentials."""
from homeassistant.helpers.storage import Store
from .const import DOMAIN, CONF_CAMERA_USERNAME, CONF_CAMERA_PASSWORD


def camera_store(hass, entry_id):
    return Store(hass, 1, f"{DOMAIN}.camera_credentials.{entry_id}",
                 private=True, atomic_writes=True)


async def async_load_camera_credentials(hass, entry_id):
    stored = await camera_store(hass, entry_id).async_load()
    if not isinstance(stored, dict):
        return None
    username = stored.get(CONF_CAMERA_USERNAME)
    password = stored.get(CONF_CAMERA_PASSWORD)
    if isinstance(username, str) and username and isinstance(password, str) and password:
        from kasa import Credentials
        return Credentials(username, password)
    return None
