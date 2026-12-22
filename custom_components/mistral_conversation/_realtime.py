"""Mistral's realtime speech APIs: listen and speak over a WebSocket.

* :class:`Transcriber` — ``/v1/audio/transcriptions/realtime``: audio in while
  the user talks, text out, with optional end-of-turn detection.
* :func:`speak_realtime` — ``/v1/audio/speech/realtime``: text in while the model
  still writes it, 16-bit 24 kHz mono PCM out.
* :func:`speak_sentences` — the same with one HTTP request per sentence. It is
  the default: measured in December 2026, the first sound came 0.5 s after the
  first word, against 0.7 s (open connection) to 1.0 s over the WebSocket. The
  WebSocket gives one intonation across sentences instead.

All of them use only aiohttp. Mistral's Voice Agents SDK offers the same chain ready
made, but it needs LiveKit and PyAudio, which have no wheels for the Alpine
image Home Assistant OS runs on, and it would move the tool calls out of Home
Assistant's LLM API.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import struct
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.exceptions import HomeAssistantError

from ._streaming import (
    has_speakable_content,
    iter_sse_audio_chunks,
    pop_complete_sentences,
    wav_is_pcm16,
)
from ._trace import step
from .api import describe_error, is_unrecoverable, mistral_error, translate_stream
from .const import (
    TTS_INTER_SENTENCE_SILENCE_BYTES,
    TTS_MAX_INFLIGHT_SENTENCES,
    TTS_MIN_SENTENCE_CHARS,
    TTS_SAMPLE_RATE,
    TTS_WAV_HEADER_SIZE,
)

if TYPE_CHECKING:
    from .api import MistralClient

_LOGGER = logging.getLogger(__name__)

STT_PATH = "/audio/transcriptions/realtime"
TTS_PATH = "/audio/speech/realtime"

# Seconds to wait for the session to open, and for the next answer once Mistral
# has everything it needs.
OPEN_TIMEOUT = 10
ANSWER_TIMEOUT = 15
# Seconds for the last words after a turn has ended.
FLUSH_TIMEOUT = 3
# Seconds to wait for the user to start talking, and how long they may talk.
NO_SPEECH_TIMEOUT = 8
COMMAND_TIMEOUT = 60
# Audio is sent in pieces of this length; the pipeline delivers 10 ms ones.
AUDIO_CHUNK_MS = 80


def wav_stream_header(sample_rate: int = TTS_SAMPLE_RATE) -> bytes:
    """A 16-bit mono WAV header for a stream of unknown length."""
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 0xFFFFFFFF, b"WAVE", b"fmt ", 16, 1, 1,
        sample_rate, sample_rate * 2, 2, 16, b"data", 0xFFFFFFFF,
    )  # fmt: skip


class ReplayStream[T]:
    """Read a stream once, in its own task, and iterate it any number of times.

    The realtime APIs can fail after part of the input was already read. The
    fallback then starts again from the beginning of the same input.
    """

    def __init__(self, source: AsyncIterable[T]) -> None:
        self._source = source
        self._items: list[T] = []
        self._ended = False
        self._error: Exception | None = None
        self._changed = asyncio.Event()
        self._task = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for item in self._source:
                self._items.append(item)
                self._wake()
        except Exception as err:  # noqa: BLE001 - handed to whoever iterates
            self._error = err
        finally:
            self._ended = True
            self._wake()

    def _wake(self) -> None:
        # Everyone waiting holds the old event; later waiters get a new one.
        self._changed.set()
        self._changed = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[T]:
        index = 0
        while True:
            changed = self._changed
            while index < len(self._items):
                yield self._items[index]
                index += 1
            if self._ended:
                if index < len(self._items):
                    continue
                if self._error is not None:
                    raise self._error
                return
            if changed is self._changed:
                await changed.wait()

    async def aclose(self) -> None:
        """Stop reading the source."""
        await cancel_and_wait(self._task)


async def cancel_and_wait(task: asyncio.Task[Any]) -> None:
    """Cancel *task* and wait until it has cleaned up; its errors are dropped."""
    task.cancel()
    await asyncio.wait([task])
    if not task.cancelled() and (err := task.exception()) is not None:
        _LOGGER.debug("Realtime task ended with: %s", describe_error(err))


class RealtimeSocket:
    """JSON messages over one WebSocket to Mistral."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws

    async def send(self, message_type: str, **fields: Any) -> None:
        """Send one message; a broken connection becomes ``cannot_connect``."""
        try:
            await self._ws.send_str(json.dumps({"type": message_type, **fields}))
        except (aiohttp.ClientError, ConnectionError, RuntimeError) as err:
            raise mistral_error("cannot_connect") from err

    async def receive(self, timeout: float | None = None) -> dict[str, Any] | None:
        """The next message, or None once Mistral has closed the connection.

        An ``error`` message is logged and raised. ``TimeoutError`` is left to
        the caller, for whom silence can be normal.
        """
        while True:
            async with asyncio.timeout(timeout):
                message = await self._ws.receive()
            if message.type is aiohttp.WSMsgType.ERROR:
                raise mistral_error("cannot_connect")
            if message.type is not aiohttp.WSMsgType.TEXT:
                if self._ws.closed or message.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.CLOSED,
                ):
                    return None
                continue
            try:
                event = json.loads(message.data)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "error":
                raise _event_error(event)
            return event

    async def close(self) -> None:
        """Close the connection."""
        await self._ws.close()


def _event_error(event: dict[str, Any]) -> HomeAssistantError:
    detail = event.get("error")
    detail = detail if isinstance(detail, dict) else {}
    message = detail.get("message")
    if not isinstance(message, str):
        message = json.dumps(message, default=str)
    step(
        "Mistral realtime error: code=%s message=%.200s",
        detail.get("code"),
        message,
        level=logging.WARNING,
    )
    err = mistral_error("realtime_error")
    err.mistral_message = message[:200]
    return err


@asynccontextmanager
async def _open_session(
    client: MistralClient, path: str, model: str, source: str, session: dict[str, Any]
) -> AsyncIterator[RealtimeSocket]:
    """Connect, wait for ``session.created`` and send the settings."""
    async with client.realtime(path, model=model, source=source) as socket:
        try:
            created = await socket.receive(OPEN_TIMEOUT)
        except TimeoutError as err:
            raise mistral_error("cannot_connect") from err
        if created is None:
            raise mistral_error("cannot_connect")
        await socket.send("session.update", session=session)
        yield socket


# ---------------------------------------------------------------------------
# Listening
# ---------------------------------------------------------------------------


class Transcriber:
    """One realtime transcription session. Open it with :meth:`open`."""

    def __init__(self, socket: RealtimeSocket, sample_rate: int) -> None:
        self._socket = socket
        self._chunk_bytes = sample_rate * 2 * AUDIO_CHUNK_MS // 1000
        self._buffer = bytearray()

    @classmethod
    @asynccontextmanager
    async def open(
        cls,
        client: MistralClient,
        model: str,
        *,
        sample_rate: int,
        language: str | None = None,
        context_bias: list[str] | None = None,
        turn_detection: bool = False,
    ) -> AsyncIterator[Transcriber]:
        """Connect to Mistral and configure the session."""
        session: dict[str, Any] = {
            "audio_format": {"encoding": "pcm_s16le", "sample_rate": sample_rate}
        }
        if language:
            session["language"] = language
        if context_bias:
            session["context_bias"] = context_bias
        if turn_detection:
            session["turn_detection"] = {}
        async with _open_session(client, STT_PATH, model, "stt", session) as socket:
            yield cls(socket, sample_rate)

    async def send_audio(self, pcm: bytes) -> None:
        """Send 16-bit mono PCM, in chunks of a useful size."""
        self._buffer += pcm
        while len(self._buffer) >= self._chunk_bytes:
            chunk = bytes(self._buffer[: self._chunk_bytes])
            del self._buffer[: self._chunk_bytes]
            await self._append(chunk)

    async def _append(self, chunk: bytes) -> None:
        await self._socket.send(
            "input_audio.append", audio=base64.b64encode(chunk).decode()
        )

    async def _send_rest(self) -> None:
        if self._buffer:
            chunk = bytes(self._buffer)
            self._buffer.clear()
            await self._append(chunk)

    async def flush(self) -> None:
        """Ask for the words of everything sent so far."""
        await self._send_rest()
        await self._socket.send("input_audio.flush_now")

    async def end(self) -> None:
        """Say that no more audio follows."""
        await self._send_rest()
        await self._socket.send("input_audio.end")

    async def receive(self, timeout: float | None = None) -> dict[str, Any] | None:
        """The next event; see :meth:`RealtimeSocket.receive`."""
        return await self._socket.receive(timeout)


async def transcribe(
    client: MistralClient,
    model: str,
    audio: AsyncIterable[bytes],
    *,
    sample_rate: int,
    language: str | None = None,
    context_bias: list[str] | None = None,
) -> str:
    """Transcribe *audio* while it is still being recorded.

    The stream decides when the command is over (voice activity detection of
    the Assist pipeline). The text is there shortly after that.
    """
    async with Transcriber.open(
        client,
        model,
        sample_rate=sample_rate,
        language=language,
        context_bias=context_bias,
    ) as transcriber:

        async def send() -> None:
            async for chunk in audio:
                await transcriber.send_audio(chunk)
            await transcriber.end()

        sender = asyncio.create_task(send())
        try:
            text = ""
            while True:
                event = await _receive_while_sending(transcriber, sender)
                if event is None:
                    raise mistral_error("cannot_connect")
                kind = event.get("type")
                if kind == "transcription.text.delta":
                    text += str(event.get("text") or "")
                elif kind == "transcription.done":
                    return str(event.get("text") or text).strip()
        finally:
            await cancel_and_wait(sender)


async def _receive_while_sending(
    transcriber: Transcriber, sender: asyncio.Task[None]
) -> dict[str, Any] | None:
    """The next event. No time limit while audio is sent, one after that."""
    receiver = asyncio.create_task(transcriber.receive())
    try:
        if not sender.done():
            await asyncio.wait(
                (receiver, sender), return_when=asyncio.FIRST_COMPLETED
            )
        if receiver.done():
            return receiver.result()
        sender.result()  # raises what went wrong while sending
        await asyncio.wait((receiver,), timeout=ANSWER_TIMEOUT)
        if not receiver.done():
            _LOGGER.warning("Mistral realtime transcription did not finish in time")
            raise mistral_error("cannot_connect")
        return receiver.result()
    finally:
        if not receiver.done():
            await cancel_and_wait(receiver)


# ---------------------------------------------------------------------------
# Speaking
# ---------------------------------------------------------------------------


class _HeaderStripper:
    """Remove the WAV header from the start of streamed audio."""

    def __init__(self) -> None:
        self._head: bytes | None = b""

    def feed(self, audio: bytes) -> bytes:
        if self._head is None:
            return audio
        self._head += audio
        if len(self._head) < TTS_WAV_HEADER_SIZE:
            return b""
        header, rest = (
            self._head[:TTS_WAV_HEADER_SIZE],
            self._head[TTS_WAV_HEADER_SIZE:],
        )
        self._head = None
        if not wav_is_pcm16(header):
            _LOGGER.error("Mistral speech is not 16-bit PCM WAV")
            raise mistral_error("invalid_response")
        return rest


async def speak_realtime(
    client: MistralClient, model: str, voice: str, text: AsyncIterable[str]
) -> AsyncGenerator[bytes]:
    """Speak *text* while it is being written; yields 24 kHz 16-bit mono PCM.

    Text without anything to pronounce (an emoji) yields no audio.
    """
    session = {
        "voice": voice,
        "streaming_mode": "responsive",
        "response_format": "wav",
    }
    async with _open_session(client, TTS_PATH, model, "tts", session) as socket:
        silent = False

        async def send() -> None:
            nonlocal silent
            held = ""
            speaking = False
            async for part in text:
                if speaking:
                    if part:
                        await socket.send("input_text.append", text=part)
                    continue
                held += part
                if has_speakable_content(held):
                    speaking = True
                    await socket.send("input_text.append", text=held.lstrip())
            if speaking:
                await socket.send("input_text.end")
            else:
                silent = True
                await socket.close()

        sender = asyncio.create_task(send())
        header = _HeaderStripper()
        try:
            while True:
                receiver = asyncio.create_task(socket.receive())
                try:
                    if not sender.done():
                        await asyncio.wait(
                            (receiver, sender), return_when=asyncio.FIRST_COMPLETED
                        )
                    if not receiver.done():
                        sender.result()
                        await asyncio.wait((receiver,), timeout=ANSWER_TIMEOUT)
                        if not receiver.done():
                            _LOGGER.warning("Mistral realtime speech stopped")
                            raise mistral_error("cannot_connect")
                    event = receiver.result()
                finally:
                    if not receiver.done():
                        await cancel_and_wait(receiver)
                if event is None:
                    if sender.done():
                        sender.result()
                    if silent:
                        return
                    raise mistral_error("cannot_connect")
                if event.get("type") == "speech.audio.done":
                    return
                if event.get("type") != "speech.audio.delta":
                    continue
                encoded = event.get("audio_data")
                if isinstance(encoded, str) and (
                    pcm := header.feed(base64.b64decode(encoded))
                ):
                    yield pcm
        finally:
            await cancel_and_wait(sender)


async def speak_http(
    client: MistralClient, model: str, voice: str, text: str
) -> AsyncGenerator[bytes]:
    """Speak complete *text* with one streamed HTTP request; yields PCM."""
    payload = {
        "model": model,
        "input": text,
        "voice_id": voice,
        "response_format": "wav",
        "stream": True,
    }
    header = _HeaderStripper()
    async with client.speech(payload, voice=voice, timeout=60) as resp:
        async for audio in translate_stream(iter_sse_audio_chunks(resp)):
            if pcm := header.feed(audio):
                yield pcm


async def _sentences(text: AsyncIterable[str]) -> AsyncGenerator[str]:
    """Complete sentences of *text*, each as soon as it is there."""
    buffer = ""
    async for part in text:
        buffer += part
        sentences, buffer = pop_complete_sentences(buffer, TTS_MIN_SENTENCE_CHARS)
        for sentence in sentences:
            yield sentence
    if has_speakable_content(buffer):
        yield buffer.strip()


async def speak_sentences(
    client: MistralClient, model: str, voice: str, text: AsyncIterable[str]
) -> AsyncGenerator[bytes]:
    """Speak *text* sentence by sentence; yields 24 kHz 16-bit mono PCM.

    The next sentence is requested while the current one plays. A sentence that
    fails is left out, unless every other one would fail as well.
    """
    # One queue per sentence, in order; None ends the audio and the text.
    order: asyncio.Queue[asyncio.Queue[bytes | Exception | None] | None] = (
        asyncio.Queue()
    )
    slots = asyncio.Semaphore(TTS_MAX_INFLIGHT_SENTENCES)
    requests: list[asyncio.Task[None]] = []

    async def request(
        sentence: str, audio: asyncio.Queue[bytes | Exception | None]
    ) -> None:
        try:
            async with slots:
                step("Sentence of %d characters requested", len(sentence))
                async for pcm in speak_http(client, model, voice, sentence):
                    audio.put_nowait(pcm)
        except HomeAssistantError as err:
            audio.put_nowait(err)
        finally:
            audio.put_nowait(None)

    async def split() -> None:
        try:
            async for sentence in _sentences(text):
                audio: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
                requests.append(asyncio.create_task(request(sentence, audio)))
                order.put_nowait(audio)
        finally:
            order.put_nowait(None)

    splitter = asyncio.create_task(split())
    spoke = False
    failure: Exception | None = None
    try:
        while (sentence_audio := await order.get()) is not None:
            first = True
            while (item := await sentence_audio.get()) is not None:
                if isinstance(item, Exception):
                    failure = item
                    if isinstance(item, HomeAssistantError) and is_unrecoverable(item):
                        raise item
                    step(
                        "Skipping a sentence: %s",
                        describe_error(item),
                        level=logging.WARNING,
                    )
                    break
                if first and spoke:
                    yield bytes(TTS_INTER_SENTENCE_SILENCE_BYTES)
                first = False
                spoke = True
                yield item
        splitter.result()  # raises what went wrong while the text was written
        if failure is not None and not spoke:
            raise failure
    finally:
        for task in (splitter, *requests):
            await cancel_and_wait(task)


async def speak(
    client: MistralClient, model: str, voice: str, text: AsyncIterable[str]
) -> AsyncGenerator[bytes]:
    """Like :func:`speak_realtime`, but over HTTP if the socket fails at once.

    Once audio was played there is no second try: it would repeat itself.
    """
    replay = ReplayStream(text)
    started = False
    try:
        try:
            async for pcm in speak_realtime(client, model, voice, replay):
                started = True
                yield pcm
            return
        except HomeAssistantError as err:
            if started or is_unrecoverable(err):
                raise
            step(
                "Realtime speech failed (%s); using the HTTP API",
                describe_error(err),
                level=logging.WARNING,
            )
        complete = "".join([part async for part in replay]).strip()
        if has_speakable_content(complete):
            async for pcm in speak_http(client, model, voice, complete):
                yield pcm
    finally:
        with suppress(asyncio.CancelledError):
            await replay.aclose()
