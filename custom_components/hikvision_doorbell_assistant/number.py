"""Device audio volume controls."""

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .audio_transport import AudioTransportError, VolumeControl
from .const import DOMAIN
from .entity_ids import suggested_entity_id

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    try:
        controls = await entry.runtime_data.client.volume_controls()
    except AudioTransportError as exc:
        raise ConfigEntryNotReady(f"Could not discover door station volumes: {exc}") from exc
    if not controls:
        _LOGGER.info("No audio volume controls advertised by %s", entry.title)
    async_add_entities([DoorbellVolume(entry, control) for control in controls], True)


class DoorbellVolume(NumberEntity):
    """A volume stored on the door station."""

    _attr_has_entity_name = True
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, entry: ConfigEntry, control: VolumeControl) -> None:
        self._client = entry.runtime_data.client
        self._control = control
        self._attr_translation_key = control.key
        self._attr_unique_id = f"{entry.entry_id}-{control.key}"
        self._attr_native_min_value = control.minimum
        self._attr_native_max_value = control.maximum
        self.entity_id = suggested_entity_id("number", entry.title, entry.entry_id, control.key)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    async def async_update(self) -> None:
        try:
            self._attr_native_value = await self._client.volume(self._control.key)
        except AudioTransportError as exc:
            if self._attr_native_value is None:
                self._attr_available = False
            _LOGGER.debug("Could not read door station volume: %s", exc)
        else:
            self._attr_available = True

    async def async_set_native_value(self, value: float) -> None:
        if value % 1 != 0 or not self._control.minimum <= value <= self._control.maximum:
            raise HomeAssistantError("Volume must be a whole number within device bounds")
        try:
            self._attr_native_value = await self._client.set_volume(self._control, int(value))
        except AudioTransportError as exc:
            self._attr_available = False
            self.async_write_ha_state()
            raise HomeAssistantError(f"Could not change door station volume: {exc}") from exc
        self._attr_available = True
        self.async_write_ha_state()
