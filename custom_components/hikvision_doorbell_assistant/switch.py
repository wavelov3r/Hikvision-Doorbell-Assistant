"""Controls for the door station's conversation greeting."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_APPLY_START_CONVERSATION,
    CONF_GREETING_ENABLED,
    CONF_WAKE_SOUND,
    DOMAIN,
)
from .entity_ids import suggested_entity_id


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([
        GreetingSwitch(entry, CONF_GREETING_ENABLED, True),
        GreetingSwitch(entry, CONF_WAKE_SOUND, False),
        GreetingSwitch(entry, CONF_APPLY_START_CONVERSATION, False),
    ])


class GreetingSwitch(SwitchEntity):
    """Persist a greeting control without reloading the satellite."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, key: str, default: bool) -> None:
        self._entry = entry
        self._key = key
        self._default = default
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}-{key}"
        self.entity_id = suggested_entity_id("switch", entry.title, entry.entry_id, key)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    @property
    def is_on(self) -> bool:
        return self._entry.data.get(self._key, self._default)

    async def async_turn_on(self, **kwargs: object) -> None:
        self._set_value(True)

    async def async_turn_off(self, **kwargs: object) -> None:
        self._set_value(False)

    def _set_value(self, value: bool) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, self._key: value}
        )
        self.async_write_ha_state()
