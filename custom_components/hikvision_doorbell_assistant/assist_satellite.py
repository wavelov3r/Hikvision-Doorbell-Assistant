"""Assist satellite for a Hikvision door station."""

import asyncio
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import replace
import logging

from yarl import URL

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
    SatelliteBusyError,
)
from homeassistant.components.assist_satellite.entity import AssistSatelliteState
from homeassistant.components.assist_satellite.const import PREANNOUNCE_URL
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.network import (
    NoURLAvailableError, get_supervisor_network_url, get_url, is_hass_url,
)

from . import RuntimeData
from .audio import AudioError, convert_media, microphone_pcm
from .audio_transport import AudioSession, AudioTransportError
from .const import (
    CONF_APPLY_START_CONVERSATION, CONF_CHANNEL, CONF_CODEC, CONF_GREETING,
    CONF_GREETING_ENABLED, CONF_PIPELINE, CONF_WAKE_SOUND, DOMAIN,
)
from .entity_ids import suggested_entity_id

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the satellite."""
    satellite = DoorbellSatellite(entry)
    entry.runtime_data.satellite = satellite
    async_add_entities([satellite])


class DoorbellSatellite(AssistSatelliteEntity):
    """Run a single half-duplex Assist turn on the door station."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        AssistSatelliteEntityFeature.ANNOUNCE
        | AssistSatelliteEntityFeature.START_CONVERSATION
    )

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._runtime: RuntimeData = entry.runtime_data
        self._attr_unique_id = entry.entry_id
        self.entity_id = suggested_entity_id("assist_satellite", entry.title, entry.entry_id)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"Hikvision Doorbell Assistant {entry.title}",
            manufacturer="Hikvision",
            model="DS-KD8003",
        )
        self._operation: asyncio.Task | None = None
        self._tts_url: str | None = None
        self._tts_token: str | None = None
        self._pipeline_error: str | None = None
        self._tts_started = False
        self._controlled_start: ContextVar[bool] = ContextVar(
            f"hikassist_controlled_start_{entry.entry_id}", default=False
        )

    @callback
    def _resolve_pipeline(self) -> str:
        return self._entry.data[CONF_PIPELINE]

    @property
    def pipeline_entity_id(self) -> str | None:
        """Return the registered pipeline selector, including user renames."""
        return er.async_get(self.hass).async_get_entity_id(
            "select", DOMAIN, f"{self._entry.entry_id}-pipeline"
        )

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        return AssistSatelliteConfiguration([], [], 0)

    async def async_set_configuration(self, config: AssistSatelliteConfiguration) -> None:
        if config.active_wake_words:
            raise HomeAssistantError("Wake words are not supported")

    @callback
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        if event.type == PipelineEventType.TTS_START:
            self._tts_started = True
        elif event.type == PipelineEventType.TTS_END and event.data:
            output = event.data.get("tts_output")
            if output:
                self._tts_url = output.get("url")
                self._tts_token = output.get("token")
        elif event.type == PipelineEventType.ERROR and event.data:
            self._pipeline_error = event.data.get("message", "Assist pipeline failed")

    async def async_will_remove_from_hass(self) -> None:
        if self._operation is not None:
            self._operation.cancel()
            try:
                await self._operation
            except asyncio.CancelledError:
                pass
        self._runtime.satellite = None
        await super().async_will_remove_from_hass()

    def _local_media_url(self, url: str, *, local_hint: bool = False) -> str:
        """Use HA's internal address only for URLs targeting this instance."""
        parsed = URL(url)
        if parsed.is_absolute() and not local_hint and not is_hass_url(self.hass, url):
            return url
        if not parsed.is_absolute() and (parsed.host or not url.startswith("/")):
            raise AudioError("Invalid media URL")
        base = get_supervisor_network_url(self.hass)
        if base is None:
            try:
                base = get_url(self.hass, allow_external=False, allow_cloud=False)
            except NoURLAvailableError as exc:
                raise AudioError("No internal Home Assistant URL is available") from exc
        path = parsed.relative() if parsed.is_absolute() else parsed
        return str(URL(base).join(path))

    async def _play(
        self,
        session: AudioSession,
        url: str,
        *,
        tts_token: str | None = None,
        local_hint: bool = False,
    ) -> None:
        source = None
        if tts_token:
            stream = tts.async_get_stream(self.hass, tts_token)
            if stream is None:
                raise AudioError("Home Assistant TTS stream is no longer available")
            source = stream.async_stream_result()
        else:
            url = self._local_media_url(url, local_hint=local_hint)
        pcm = await convert_media(
            async_get_clientsession(self.hass), url,
            get_ffmpeg_manager(self.hass).binary, self._entry.data[CONF_CODEC],
            source=source,
        )
        if not session.speaker_open:
            await session.open_speaker()
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        for offset in range(0, len(pcm), 160):
            chunk = pcm[offset:offset + 160]
            await session.write_audio(chunk)
            deadline += len(chunk) / 8000
            await asyncio.sleep(max(0, deadline - loop.time()))

    async def _play_announcement(
        self, session: AudioSession, announcement: AssistSatelliteAnnouncement
    ) -> None:
        if announcement.preannounce_media_id:
            await self._play(session, announcement.preannounce_media_id)
        if announcement.media_id:
            original = URL(announcement.original_media_id)
            local_hint = not original.is_absolute() and not original.host and (
                announcement.original_media_id.startswith("/")
            )
            await self._play(
                session,
                announcement.media_id,
                tts_token=announcement.tts_token,
                local_hint=local_hint,
            )

    async def _run(
        self, announcement: AssistSatelliteAnnouncement, *, listen: bool
    ) -> None:
        if self._operation is not None:
            raise SatelliteBusyError("Door station audio is busy")
        self._operation = asyncio.current_task()
        try:
            if listen:
                self._set_state(AssistSatelliteState.RESPONDING)
            async with self._runtime.client.session(self._entry.data[CONF_CHANNEL]) as session:
                await self._play_announcement(session, announcement)
                if not listen:
                    return
                self._tts_url = None
                self._tts_token = None
                self._pipeline_error = None
                self._tts_started = False
                async with asyncio.timeout(45), aclosing(session.microphone()) as microphone:
                    await self.async_accept_pipeline_from_satellite(
                        microphone_pcm(microphone, self._entry.data[CONF_CODEC]),
                        context=self._context,
                    )
                if self._pipeline_error:
                    raise AudioError(self._pipeline_error)
                if self._tts_started and not self._tts_url:
                    raise AudioError("Assist returned no response audio")
            if self._tts_url:
                async with self._runtime.client.session(self._entry.data[CONF_CHANNEL]) as session:
                    await self._play(
                        session, self._tts_url, tts_token=self._tts_token
                    )
        except (AudioError, AudioTransportError, TimeoutError) as exc:
            _LOGGER.error("Door station audio operation failed: %s", exc)
            raise HomeAssistantError(f"Door station audio operation failed: {exc}") from exc
        finally:
            self._operation = None
            if listen:
                self.tts_response_finished()

    async def async_announce(self, announcement: AssistSatelliteAnnouncement) -> None:
        await self._run(announcement, listen=False)

    async def async_start_conversation(
        self, start_announcement: AssistSatelliteAnnouncement
    ) -> None:
        await self._run(start_announcement, listen=True)

    async def _resolve_announcement_media_id(
        self, message: str, media_id: str | None, preannounce_media_id: str | None = None
    ) -> AssistSatelliteAnnouncement:
        if self._controlled_start.get():
            if not message and media_id is None:
                return AssistSatelliteAnnouncement(
                    message="", media_id="", original_media_id="", tts_token=None,
                    media_id_source="url", preannounce_media_id=preannounce_media_id,
                )
            announcement = await super()._resolve_announcement_media_id(message, media_id)
            return replace(announcement, preannounce_media_id=preannounce_media_id)
        return await super()._resolve_announcement_media_id(
            message, media_id, preannounce_media_id=preannounce_media_id
        )

    async def async_internal_start_conversation(
        self,
        start_message: str | None = None,
        start_media_id: str | None = None,
        extra_system_prompt: str | None = None,
        preannounce: bool = True,
        preannounce_media_id: str = PREANNOUNCE_URL,
    ) -> None:
        """Optionally apply the button greeting to start_conversation only."""
        apply = self._entry.data.get(CONF_APPLY_START_CONVERSATION, False)
        if apply:
            start_message = (
                self._entry.data[CONF_GREETING]
                if self._entry.data.get(CONF_GREETING_ENABLED, True) else ""
            )
            start_media_id = None
            preannounce = self._entry.data.get(CONF_WAKE_SOUND, False)
            preannounce_media_id = PREANNOUNCE_URL
        token = self._controlled_start.set(apply)
        try:
            await super().async_internal_start_conversation(
                start_message=start_message,
                start_media_id=start_media_id,
                extra_system_prompt=extra_system_prompt,
                preannounce=preannounce,
                preannounce_media_id=preannounce_media_id,
            )
        finally:
            self._controlled_start.reset(token)

    async def async_start_local(self) -> None:
        """Start a turn directly, including for the built-in HA agent."""
        greeting = (
            self._entry.data[CONF_GREETING]
            if self._entry.data.get(CONF_GREETING_ENABLED, True) else ""
        )
        token = self._controlled_start.set(True)
        try:
            announcement = await self._resolve_announcement_media_id(greeting, None)
        finally:
            self._controlled_start.reset(token)
        if self._entry.data.get(CONF_WAKE_SOUND, False):
            announcement = replace(announcement, preannounce_media_id=PREANNOUNCE_URL)
        await self._run(announcement, listen=True)
