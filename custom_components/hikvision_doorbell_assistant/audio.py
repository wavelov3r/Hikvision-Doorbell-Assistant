"""G.711 microphone conversion and bounded media decoding."""

import asyncio
from collections.abc import AsyncIterable, AsyncIterator
import struct

import aiohttp


class AudioError(Exception):
    """Audio could not be decoded or played."""


def _decode_mulaw(value: int) -> int:
    value ^= 0xFF
    sample = (((value & 0x0F) << 3) + 0x84) << ((value >> 4) & 7)
    return 0x84 - sample if value & 0x80 else sample - 0x84


def _decode_alaw(value: int) -> int:
    value ^= 0x55
    sample = (value & 0x0F) << 4
    segment = (value >> 4) & 7
    sample += 8 if segment == 0 else 0x108
    if segment > 1:
        sample <<= segment - 1
    return sample if value & 0x80 else -sample


async def microphone_pcm(
    chunks: AsyncIterable[bytes], codec: str
) -> AsyncIterator[bytes]:
    """Decode 8 kHz G.711 and linearly interpolate to 16 kHz PCM."""
    if codec not in ("G.711ulaw", "G.711alaw"):
        raise AudioError(f"Unsupported microphone codec: {codec}")
    table = tuple(
        (_decode_mulaw if codec == "G.711ulaw" else _decode_alaw)(i)
        for i in range(256)
    )
    previous = None
    async for chunk in chunks:
        samples = []
        for value in chunk:
            sample = table[value]
            if previous is not None:
                samples.extend((previous, (previous + sample) // 2))
            previous = sample
        if samples:
            yield struct.pack(f"<{len(samples)}h", *samples)


async def convert_media(
    session: aiohttp.ClientSession, url: str, ffmpeg: str, codec: str,
    *, source: AsyncIterable[bytes] | None = None,
) -> bytes:
    """Decode bounded media from an HTTP URL or a Home Assistant stream."""
    if codec not in ("G.711ulaw", "G.711alaw"):
        raise AudioError(f"Unsupported speaker codec: {codec}")

    async def download() -> AsyncIterator[bytes]:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as response:
            response.raise_for_status()
            async for chunk in response.content.iter_chunked(65536):
                yield chunk

    try:
        body = bytearray()
        async with asyncio.timeout(30):
            async for chunk in source if source is not None else download():
                body.extend(chunk)
                if len(body) > 10 * 1024 * 1024:
                    raise AudioError("Media exceeds 10 MiB")
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise AudioError("Could not retrieve announcement audio") from exc
    if not body:
        raise AudioError("Announcement audio is empty")
    fmt = "mulaw" if codec == "G.711ulaw" else "alaw"
    try:
        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-nostdin", "-v", "error", "-i", "pipe:0", "-vn",
            "-ac", "1", "-ar", "8000", "-t", "61", "-f", fmt, "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise AudioError("Could not start ffmpeg") from exc
    try:
        async with asyncio.timeout(30):
            output, error = await process.communicate(bytes(body))
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode or not output:
        raise AudioError(f"Audio conversion failed: {error.decode(errors='replace')[:300]}")
    if len(output) > 60 * 8000:
        raise AudioError("Media exceeds 60 seconds")
    return output
