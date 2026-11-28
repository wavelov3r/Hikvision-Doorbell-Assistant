"""Assist pipeline selection for the door station."""

from homeassistant.components.assist_pipeline import AssistPipelineSelect, async_get_pipelines
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_PIPELINE, DOMAIN
from .entity_ids import suggested_entity_id


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the pipeline selector."""
    async_add_entities([DoorbellPipelineSelect(hass, entry)])


class DoorbellPipelineSelect(AssistPipelineSelect):
    """Keep the selected pipeline in the integration's config entry."""

    _attr_has_entity_name = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._entry = entry
        super().__init__(hass, DOMAIN, entry.entry_id)
        self.entity_id = suggested_entity_id("select", entry.title, entry.entry_id, "pipeline")
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    @property
    def current_option(self) -> str | None:
        """Return the name of the explicitly configured pipeline."""
        return next(
            (pipeline.name for pipeline in async_get_pipelines(self.hass)
             if pipeline.id == self._entry.data[CONF_PIPELINE]),
            None,
        )

    @callback
    def _update_options(self) -> None:
        """Refresh options without implicitly switching to the preferred pipeline."""
        self._attr_options = sorted(pipeline.name for pipeline in async_get_pipelines(self.hass))

    async def async_select_option(self, option: str) -> None:
        """Persist the chosen pipeline for all satellite operations."""
        matches = [pipeline for pipeline in async_get_pipelines(self.hass) if pipeline.name == option]
        if len(matches) != 1:
            raise ServiceValidationError("The pipeline name is missing or ambiguous")
        self.hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_PIPELINE: matches[0].id}
        )
        self.async_write_ha_state()
