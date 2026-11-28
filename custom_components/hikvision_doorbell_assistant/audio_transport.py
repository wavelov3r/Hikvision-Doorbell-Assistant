"""ISAPI two-way audio transport for Hikvision door stations."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from dataclasses import dataclass
import json
import logging
import re
from urllib.parse import quote
import xml.etree.ElementTree as ET

import httpx

_LOGGER = logging.getLogger(__name__)
_MAX_ERROR_BODY = 8192


class AudioTransportError(Exception):
    """The device rejected or interrupted an audio operation."""


class AudioBusyError(AudioTransportError):
    """Another operation already owns this client's audio session."""


@dataclass(frozen=True)
class AudioChannel:
    """A two-way audio channel advertised by the device."""

    channel_id: str
    codec: str


@dataclass(frozen=True)
class VolumeControl:
    """A device-advertised volume and its bounds."""

    key: str
    minimum: int
    maximum: int


_VOLUME_FIELDS = {
    "tts_media_volume": ("AudioOut", "audioOutput", "volume"),
    "call_volume": ("AudioOut", "audioOutput", "talkVolume"),
    "microphone_volume": ("AudioIn", "audioInput", "volume"),
}


def _text(element: ET.Element, name: str) -> str | None:
    for child in element:
        if child.tag.rsplit("}", 1)[-1] == name:
            return child.text.strip() if child.text else None
    return None


def _xml(data: bytes) -> ET.Element:
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise AudioTransportError("Invalid XML returned by the door station") from exc


def _volume_element(root: ET.Element, key: str) -> ET.Element | None:
    kind, expected_type, field = _VOLUME_FIELDS[key]
    if root.tag.rsplit("}", 1)[-1] != kind:
        raise AudioTransportError(f"Invalid {kind} response")
    entries = [
        item for item in root.iter()
        if item.tag.rsplit("}", 1)[-1] == f"{kind}Vlome"
        and _text(item, "type") == expected_type
    ]
    if len(entries) > 1:
        raise AudioTransportError(f"Ambiguous {kind} volume entries")
    if not entries:
        return None
    fields = [child for child in entries[0] if child.tag.rsplit("}", 1)[-1] == field]
    if len(fields) > 1:
        raise AudioTransportError(f"Ambiguous {kind} {field}")
    return fields[0] if fields else None


def _volume_value(root: ET.Element, key: str) -> int:
    element = _volume_element(root, key)
    if element is None or not element.text or not element.text.strip().isdecimal():
        raise AudioTransportError(f"Missing or invalid {key}")
    return int(element.text.strip())


def _volume_payload(root: ET.Element) -> bytes:
    """Keep device settings while using the unprefixed ISAPI audio XML form."""
    root = deepcopy(root)
    if root.tag.startswith("{"):
        namespace, _, _ = root.tag.partition("}")
        namespace += "}"
        if namespace not in (
            "{http://www.isapi.org/ver20/XMLSchema}",
            "{http://www.hikvision.com/ver20/XMLSchema}",
        ):
            raise AudioTransportError("Unsupported audio settings XML namespace")
        for element in root.iter():
            if element.tag.startswith(namespace):
                element.tag = element.tag[len(namespace):]
    return ET.tostring(root, encoding="utf-8")


def parse_channels(data: bytes) -> list[AudioChannel]:
    """Parse channel metadata without assuming an XML namespace."""
    root = _xml(data)
    result = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "TwoWayAudioChannel":
            continue
        channel_id = _text(element, "id")
        codec = _text(element, "audioCompressionType")
        if channel_id and channel_id.isdecimal() and codec:
            result.append(AudioChannel(channel_id, codec))
    return result


def _check_status(data: bytes) -> str | None:
    root = _xml(data)
    name = root.tag.rsplit("}", 1)[-1]
    if name == "TwoWayAudioSession":
        return _text(root, "sessionId")
    if name == "ResponseStatus" and _text(root, "statusCode") == "1":
        return None
    raise AudioTransportError(
        f"Door station rejected audio operation: {_text(root, 'statusString') or name}"
    )


def _error_status(data: bytes) -> str:
    if not data:
        return "empty body"
    if len(data) > _MAX_ERROR_BODY:
        return "body too large"
    try:
        if data.lstrip().startswith(b"{"):
            parsed = json.loads(data)
            if not isinstance(parsed, dict):
                return "unrecognized body"
            status = str(parsed.get("statusCode", ""))
            substatus = str(parsed.get("subStatusCode", ""))
        else:
            root = ET.fromstring(data)
            if root.tag.rsplit("}", 1)[-1] != "ResponseStatus":
                return "unrecognized body"
            status = _text(root, "statusCode") or ""
            substatus = _text(root, "subStatusCode") or ""
    except (ValueError, ET.ParseError):
        return "unrecognized body"
    status = status if re.fullmatch(r"[0-9]{1,6}", status) else "unavailable"
    substatus = (
        substatus if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", substatus)
        else "unavailable"
    )
    return f"statusCode={status}; subStatusCode={substatus}"


def _auth_diagnostics(
    headers: httpx.Headers, authorization_sent: bool, history: list[httpx.Response]
) -> str:
    challenges = headers.get_list("www-authenticate")
    schemes = sorted({
        match.group(1).lower() for value in challenges
        if (match := re.match(r"\s*(digest|basic)\b", value, re.I))
    })
    stale = any(re.search(r'\bstale\s*=\s*"?true"?', value, re.I) for value in challenges)
    prior_stale = any(
        re.search(r'\bstale\s*=\s*"?true"?', value, re.I)
        for item in history for value in item.headers.get_list("www-authenticate")
    )
    return (
        f"prior statuses={[item.status_code for item in history]}; "
        f"authorization sent={authorization_sent}; challenges={schemes}; "
        f"stale={stale}; prior stale={prior_stale}"
    )


async def _raise_for_status(response: httpx.Response, operation: str) -> None:
    if response.is_success:
        return
    data = bytearray()
    body_status = ""
    try:
        async with asyncio.timeout(2):
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > _MAX_ERROR_BODY:
                    body_status = "body too large"
                    break
                data.extend(chunk)
    except (TimeoutError, httpx.HTTPError):
        body_status = "body unavailable"
    details = _auth_diagnostics(
        response.headers, "authorization" in response.request.headers,
        response.history,
    )
    raise AudioTransportError(
        f"{operation} on {response.request.url.host}: HTTP {response.status_code} "
        f"({details}; {body_status or _error_status(bytes(data))})"
    )


async def _speaker_exchange(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host: str,
    port: int,
    path: str,
    authorization: str | None,
) -> tuple[int, httpx.Headers, str, bool]:
    """Send one speaker request; return status, headers, safe details and reusability."""
    request = [
        f"PUT {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Content-Type: application/octet-stream",
        "Content-Length: 0",
        "Connection: keep-alive",
    ]
    if authorization:
        request.append(f"Authorization: {authorization}")
    writer.write(("\r\n".join(request) + "\r\n\r\n").encode("ascii"))
    await writer.drain()
    header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
    lines = header.split(b"\r\n")
    status = lines[0].split(b" ", 2)
    if len(status) < 2 or not re.fullmatch(rb"[0-9]{3}", status[1]):
        raise AudioTransportError("Invalid speaker response status")
    parsed_headers: list[tuple[bytes, bytes]] = []
    for line in lines[1:]:
        name, separator, value = line.partition(b":")
        if separator:
            parsed_headers.append((name, value.strip()))
    headers = httpx.Headers(parsed_headers)
    code = int(status[1])
    if code == 200:
        return code, headers, "", True
    details = "body unavailable"
    reusable = False
    length = headers.get("content-length", "")
    if length.isdecimal():
        if int(length) > _MAX_ERROR_BODY:
            details = "body too large"
        else:
            try:
                body = await asyncio.wait_for(reader.readexactly(int(length)), 2)
                details = _error_status(body)
                reusable = "close" not in headers.get("connection", "").lower()
            except (TimeoutError, asyncio.IncompleteReadError):
                pass
    return code, headers, details, reusable


class DoorbellAudioClient:
    """Manage a single client's ISAPI connection; never pre-close other sessions."""

    def __init__(
        self, host: str, port: int, username: str, password: str, *, https: bool = False
    ) -> None:
        self._base = httpx.URL(
            scheme="https" if https else "http", host=host, port=port
        )
        self._credentials = (username, password)
        self._http = httpx.AsyncClient(base_url=self._base, timeout=httpx.Timeout(10.0))
        self._lock = asyncio.Lock()
        self._volume_lock = asyncio.Lock()

    def _new_auth(self) -> httpx.DigestAuth:
        """Return a Digest context for exactly one request.

        Avoid reusing a previous challenge when starting a new request.
        """
        return httpx.DigestAuth(*self._credentials)

    async def close(self) -> None:
        await self._http.aclose()

    async def device_name(self) -> str | None:
        """Read the device name from ISAPI device information."""
        try:
            response = await self._http.get(
                "/ISAPI/System/deviceInfo", auth=self._new_auth()
            )
            await _raise_for_status(response, "Could not retrieve device information")
        except httpx.HTTPError as exc:
            raise AudioTransportError("Could not retrieve device information") from exc
        root = _xml(response.content)
        if root.tag.rsplit("}", 1)[-1] != "DeviceInfo":
            raise AudioTransportError("Invalid device information returned by the door station")
        return _text(root, "deviceName") or None

    async def channels(self) -> list[AudioChannel]:
        try:
            response = await self._http.get(
                "/ISAPI/System/TwoWayAudio/channels", auth=self._new_auth()
            )
            await _raise_for_status(response, "Could not retrieve two-way audio channels")
            return parse_channels(response.content)
        except httpx.HTTPError as exc:
            raise AudioTransportError("Could not retrieve two-way audio channels") from exc

    async def volume_controls(self) -> list[VolumeControl]:
        """Discover only controls and bounds advertised by the device."""
        controls = []
        for kind in ("AudioOut", "AudioIn"):
            path = f"/ISAPI/System/Audio/{kind}/channels/1/capabilities"
            try:
                response = await self._http.get(path, auth=self._new_auth())
                if response.status_code in (404, 405):
                    _LOGGER.info("%s volume capabilities not supported", kind)
                    continue
                await _raise_for_status(response, f"Could not retrieve {kind} capabilities")
            except httpx.HTTPError as exc:
                raise AudioTransportError(f"Could not retrieve {kind} capabilities") from exc
            root = _xml(response.content)
            for key, (field_kind, _, _) in _VOLUME_FIELDS.items():
                if field_kind != kind:
                    continue
                element = _volume_element(root, key)
                if element is None:
                    continue
                minimum, maximum = element.get("min", ""), element.get("max", "")
                if not minimum.isdecimal() or not maximum.isdecimal() or int(minimum) > int(maximum):
                    raise AudioTransportError(f"Invalid advertised bounds for {key}")
                controls.append(VolumeControl(key, int(minimum), int(maximum)))
        return controls

    async def _read_volume_xml(self, key: str) -> ET.Element:
        kind = _VOLUME_FIELDS[key][0]
        try:
            response = await self._http.get(
                f"/ISAPI/System/Audio/{kind}/channels/1", auth=self._new_auth()
            )
            await _raise_for_status(response, f"Could not read {key}")
        except httpx.HTTPError as exc:
            raise AudioTransportError(f"Could not read {key}") from exc
        return _xml(response.content)

    async def volume(self, key: str) -> int:
        async with self._volume_lock:
            return _volume_value(await self._read_volume_xml(key), key)

    async def set_volume(self, control: VolumeControl, value: int) -> int:
        """Read-modify-write the full current settings and verify the result."""
        if not control.minimum <= value <= control.maximum:
            raise AudioTransportError(f"Value outside advertised bounds for {control.key}")
        async with self._volume_lock:
            root = await self._read_volume_xml(control.key)
            element = _volume_element(root, control.key)
            if element is None:
                raise AudioTransportError(f"Missing {control.key}")
            element.text = str(value)
            kind = _VOLUME_FIELDS[control.key][0]
            try:
                response = await self._http.put(
                    f"/ISAPI/System/Audio/{kind}/channels/1",
                    content=_volume_payload(root),
                    headers={"Content-Type": "application/xml"},
                    auth=self._new_auth(),
                )
                await _raise_for_status(response, f"Could not set {control.key}")
                _check_status(response.content)
            except httpx.HTTPError as exc:
                raise AudioTransportError(f"Could not set {control.key}") from exc
            actual = _volume_value(await self._read_volume_xml(control.key), control.key)
            if actual != value:
                raise AudioTransportError(
                    f"Device did not apply {control.key}: requested {value}, read back {actual}"
                )
            return actual

    @asynccontextmanager
    async def session(self, channel_id: str) -> AsyncGenerator[AudioSession]:
        """Open only if available, and close only after our own successful open."""
        if not channel_id.isdecimal():
            raise ValueError("Channel ID must be numeric")
        if self._lock.locked():
            raise AudioBusyError("Audio session already active")
        async with self._lock:
            session = AudioSession(self, channel_id)
            await session.open()
            try:
                yield session
            except BaseException:
                try:
                    await session.close()
                except Exception as exc:
                    if isinstance(exc, AudioTransportError):
                        _LOGGER.error("Audio channel cleanup failed: %s", exc)
                    else:
                        _LOGGER.error("Audio channel cleanup failed: %s", type(exc).__name__)
                raise
            else:
                await session.close()


class AudioSession:
    """One opened channel, with independent microphone and speaker streams."""

    def __init__(self, client: DoorbellAudioClient, channel_id: str) -> None:
        self._client = client
        self._path = f"/ISAPI/System/TwoWayAudio/channels/{channel_id}"
        self._session_id: str | None = None
        self._opened = False
        self._writer: asyncio.StreamWriter | None = None

    @property
    def speaker_open(self) -> bool:
        """Return whether the speaker connection was established."""
        return self._writer is not None

    async def open(self) -> None:
        try:
            response = await self._client._http.put(
                self._path + "/open", auth=self._client._new_auth()
            )
            await _raise_for_status(response, "Could not open the two-way audio channel")
            self._session_id = _check_status(response.content)
            self._opened = True
        except httpx.HTTPError as exc:
            raise AudioTransportError("Could not open the two-way audio channel") from exc

    async def close(self) -> None:
        try:
            if self._writer is not None:
                writer, self._writer = self._writer, None
                with suppress(BrokenPipeError, ConnectionResetError):
                    writer.close()
                    await writer.wait_closed()
        finally:
            if self._opened:
                self._opened = False
                try:
                    response = await self._client._http.put(
                        self._path + "/close", auth=self._client._new_auth()
                    )
                    await _raise_for_status(response, "Could not close the two-way audio channel")
                    _check_status(response.content)
                except httpx.HTTPError as exc:
                    raise AudioTransportError(
                        "Could not close the two-way audio channel"
                    ) from exc

    async def microphone(self) -> AsyncIterator[bytes]:
        if not self._opened:
            raise AudioTransportError("Audio channel is not open")
        path = self._path + "/audioData"
        if self._session_id:
            path += "?sessionId=" + quote(self._session_id, safe="")
        try:
            async with self._client._http.stream(
                "GET", path, auth=self._client._new_auth(),
                timeout=httpx.Timeout(10.0, read=15.0),
            ) as response:
                await _raise_for_status(response, "Microphone stream failed")
                async for chunk in response.aiter_bytes():
                    if chunk:
                        yield chunk
        except httpx.HTTPError as exc:
            raise AudioTransportError("Microphone stream failed") from exc

    async def open_speaker(self) -> None:
        """Establish Hikvision's unframed audio connection after its HTTP response."""
        if not self._opened or self._writer is not None:
            raise AudioTransportError("Audio channel is closed or speaker is already open")
        base = self._client._base
        path = self._path + "/audioData"
        host = base.host
        port = base.port or (443 if base.scheme == "https" else 80)
        request = httpx.Request("PUT", base.join(path))
        flow = self._client._new_auth().auth_flow(request)
        next(flow)
        writer: asyncio.StreamWriter | None = None

        async def connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            return await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=base.scheme == "https"), 10
            )

        try:
            reader, writer = await connect()
            status, headers, details, reusable = await _speaker_exchange(
                reader, writer, host, port, path, None
            )
            authorization = None
            if status == 401:
                try:
                    authenticated = flow.send(
                        httpx.Response(401, headers=headers, request=request)
                    )
                except StopIteration:
                    authenticated = None
                if authenticated is not None:
                    authorization = authenticated.headers["Authorization"]
                    if not reusable:
                        writer.close()
                        await writer.wait_closed()
                        reader, writer = await connect()
                    status, headers, details, _ = await _speaker_exchange(
                        reader, writer, host, port, path, authorization
                    )
            if status != 200:
                diagnostics = _auth_diagnostics(headers, authorization is not None, [])
                raise AudioTransportError(
                    f"Door station rejected speaker stream on {host}: "
                    f"HTTP {status} ({diagnostics}; {details})"
                )
            self._writer = writer
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            raise AudioTransportError("Could not establish speaker stream") from exc
        finally:
            flow.close()
            if writer is not None and writer is not self._writer:
                writer.close()
                await writer.wait_closed()

    async def write_audio(self, data: bytes) -> None:
        if self._writer is None:
            raise AudioTransportError("Speaker stream is not open")
        try:
            self._writer.write(data)
            await asyncio.wait_for(self._writer.drain(), 10)
        except (OSError, TimeoutError) as exc:
            raise AudioTransportError("Speaker stream failed") from exc
