"""Hikvision Doorbell Assistant."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant

from .audio_transport import DoorbellAudioClient
from .const import CONF_HTTPS

if TYPE_CHECKING:
    from .assist_satellite import DoorbellSatellite

PLATFORMS = [
    Platform.ASSIST_SATELLITE, Platform.BUTTON, Platform.SELECT, Platform.SWITCH,
    Platform.TEXT, Platform.NUMBER,
]


@dataclass
class RuntimeData:
    """Resources shared by the entry's platforms."""

    client: DoorbellAudioClient
    satellite: "DoorbellSatellite | None" = None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a door station."""
    data = entry.data
    entry.runtime_data = RuntimeData(DoorbellAudioClient(
        data[CONF_HOST], data[CONF_PORT], data[CONF_USERNAME], data[CONF_PASSWORD],
        https=data[CONF_HTTPS],
    ))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await entry.runtime_data.client.close()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the satellite and close its HTTP client."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.client.close()
    return True
