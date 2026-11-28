"""Manual Assist activation."""

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity_ids import suggested_entity_id


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([StartAssistButton(entry)])


class StartAssistButton(ButtonEntity):
    """Activate the configured pipeline without a wake word."""

    _attr_has_entity_name = True
    _attr_translation_key = "start"

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}-start"
        self.entity_id = suggested_entity_id("button", entry.title, entry.entry_id, "start")
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    async def async_press(self) -> None:
        satellite = self._entry.runtime_data.satellite
        if satellite is None:
            raise HomeAssistantError("Assist satellite is not available")
        if self._context is not None:
            satellite.async_set_context(self._context)
        await satellite.async_start_local()

