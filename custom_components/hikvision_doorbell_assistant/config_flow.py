"""Configuration flow for the door station."""

import logging

import httpx
import voluptuous as vol

from homeassistant.components.assist_pipeline import async_get_pipelines
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.helpers import selector

from .audio_transport import AudioTransportError, DoorbellAudioClient
from .const import (
    CONF_CHANNEL, CONF_CODEC, CONF_GREETING, CONF_HTTPS, CONF_PIPELINE,
    DEFAULT_GREETING, DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class DoorbellConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure an explicitly chosen pipeline and a G.711 door station."""

    VERSION = 1

    def _pipeline_selector(self) -> selector.SelectSelector:
        return selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[selector.SelectOptionDict(value=p.id, label=p.name)
                         for p in async_get_pipelines(self.hass)],
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        errors = {}
        pipelines = async_get_pipelines(self.hass)
        if user_input is not None:
            client = DoorbellAudioClient(
                user_input[CONF_HOST], user_input[CONF_PORT], user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD], https=user_input[CONF_HTTPS],
            )
            try:
                channels = await client.channels()
                channel = next(
                    (c for c in channels if c.codec in ("G.711ulaw", "G.711alaw")),
                    None,
                )
                if channel is None:
                    errors["base"] = "unsupported_audio"
                elif not any(p.id == user_input[CONF_PIPELINE] for p in pipelines):
                    errors["base"] = "invalid_pipeline"
                else:
                    device_name = await client.device_name()
                    if not device_name:
                        _LOGGER.warning("Door station returned no device name; using its host")
                    await self.async_set_unique_id(
                        f"{user_input[CONF_HOST].lower()}:{user_input[CONF_PORT]}"
                    )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=device_name or user_input[CONF_HOST],
                        data={**user_input, CONF_CHANNEL: channel.channel_id,
                              CONF_CODEC: channel.codec},
                    )
            except AudioTransportError as exc:
                if isinstance(exc.__cause__, httpx.HTTPStatusError) and (
                    exc.__cause__.response.status_code in (401, 403)
                ):
                    errors["base"] = "invalid_auth"
                else:
                    _LOGGER.warning("Door station audio discovery failed: %s", exc)
                    errors["base"] = "cannot_connect"
            finally:
                await client.close()
        schema = vol.Schema({
            vol.Required(CONF_HOST): str,
            vol.Required(CONF_PORT, default=80): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required(CONF_USERNAME, default="admin"): str,
            vol.Required(CONF_PASSWORD): str,
            vol.Required(CONF_HTTPS, default=False): bool,
            vol.Required(CONF_PIPELINE): self._pipeline_selector(),
            vol.Required(CONF_GREETING, default=DEFAULT_GREETING): vol.All(str, vol.Length(max=255)),
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Change the pipeline and greeting without recreating the device."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            if any(p.id == user_input[CONF_PIPELINE] for p in async_get_pipelines(self.hass)):
                return self.async_update_reload_and_abort(
                    entry, data={**entry.data, **user_input}
                )
            errors["base"] = "invalid_pipeline"
        schema = vol.Schema({
            vol.Required(CONF_PIPELINE, default=entry.data[CONF_PIPELINE]): self._pipeline_selector(),
            vol.Required(CONF_GREETING, default=entry.data[CONF_GREETING]): vol.All(
                str, vol.Length(max=255)
            ),
        })
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)
