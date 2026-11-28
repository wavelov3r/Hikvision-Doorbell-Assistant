"""Editable greeting for the door station."""

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_GREETING, DOMAIN
from .entity_ids import suggested_entity_id


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([GreetingText(entry)])


class GreetingText(TextEntity):
    """Keep the greeting in the same config entry as the reconfigure flow."""

    _attr_has_entity_name = True
    _attr_translation_key = "greeting"
    _attr_native_max = 255

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}-greeting"
        self.entity_id = suggested_entity_id("text", entry.title, entry.entry_id, "greeting")
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    @property
    def native_value(self) -> str:
        return self._entry.data[CONF_GREETING]

    async def async_set_value(self, value: str) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_GREETING: value}
        )
        self.async_write_ha_state()
