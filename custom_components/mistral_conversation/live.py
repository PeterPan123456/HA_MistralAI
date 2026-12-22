"""Realtime voice agent: hears the user and speaks itself (HA 2027.1+).

Home Assistant 2027.1 lets a conversation agent take the audio of the user and
return its own (``ConversationEntityFeature.AUDIO_INPUT`` / ``AUDIO_OUTPUT``).
An assistant with such an agent has no speech-to-text or text-to-speech engine.

Mistral has no single speech-to-speech model; its own Voice Agents are a chain
of realtime transcription, a chat model and streamed speech. This agent runs
that chain itself, with everything overlapping:

1. The audio goes to Voxtral Realtime while the user talks. Voxtral, not Home
   Assistant's voice activity detection, decides when the command is over.
2. The text goes through the normal Mistral agent: same model, prompt, tools of
   Home Assistant's LLM API and web search.
3. Every sentence goes to Voxtral TTS as soon as the model has written it, and
   the audio straight to the satellite.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator
from typing import TYPE_CHECKING, Any

from homeassistant.components import conversation, tts
from homeassistant.components.conversation import (
    ConversationEntityFeature,
    ConversationInput,
    ConversationResult,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent

from ._bias import async_context_bias
from ._models import (
    REALTIME,
    STT,
    newest_speech_model,
    resolve_stt_model,
    resolve_tts_model,
    stt_language,
)
from ._realtime import (
    COMMAND_TIMEOUT,
    FLUSH_TIMEOUT,
    NO_SPEECH_TIMEOUT,
    Transcriber,
    cancel_and_wait,
    speak,
    speak_sentences,
)
from ._streaming import PcmGain
from ._trace import current, shorten, step, under, watch_audio, watch_text
from .api import async_spoken_error, describe_error, mistral_error
from .const import (
    CONF_REALTIME_VOICE,
    CONF_STT_MODEL,
    CONF_TTS_GAIN_DB,
    CONF_TTS_MODE,
    CONF_TTS_MODEL,
    DEFAULT_LANGUAGE_VOICES,
    DEFAULT_REALTIME_VOICE,
    DEFAULT_STT_MODEL,
    DEFAULT_TTS_GAIN_DB,
    DEFAULT_TTS_MODE,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_VOICE,
    TTS_MODE_REALTIME,
    TTS_SAMPLE_RATE,
    VOICE_AUTO,
)
from .conversation import MistralConversationEntity
from .entity import REALTIME_DEVICE

if TYPE_CHECKING:
    from . import MistralConfigEntry

_LOGGER = logging.getLogger(__name__)


def supports_audio_agents() -> bool:
    """True when this Home Assistant has agents that hear and speak."""
    return hasattr(ConversationEntityFeature, "AUDIO_INPUT")


def realtime_stt_model(entry: MistralConfigEntry) -> str:
    """The configured model if it is a realtime one, else the newest."""
    models = entry.runtime_data.models
    model, realtime = resolve_stt_model(
        entry.options.get(CONF_STT_MODEL, DEFAULT_STT_MODEL), models
    )
    return model if realtime else newest_speech_model(STT, REALTIME, models)


def realtime_voice(entry: MistralConfigEntry, language: str | None) -> str:
    """The configured voice, or a native one for *language*."""
    voice = entry.options.get(CONF_REALTIME_VOICE, DEFAULT_REALTIME_VOICE)
    if voice and voice != VOICE_AUTO:
        return voice
    primary = (language or "").replace("_", "-").split("-")[0].lower()
    return DEFAULT_LANGUAGE_VOICES.get(primary, DEFAULT_TTS_VOICE)


def entry_speech(
    entry: MistralConfigEntry, voice: str, text: AsyncIterator[str]
) -> AsyncGenerator[bytes]:
    """Speak *text* with the entry's model and volume boost; yields PCM."""
    model = resolve_tts_model(
        entry.options.get(CONF_TTS_MODEL, DEFAULT_TTS_MODEL),
        entry.runtime_data.models,
    )
    gain = PcmGain(float(entry.options.get(CONF_TTS_GAIN_DB, DEFAULT_TTS_GAIN_DB)))

    mode = entry.options.get(CONF_TTS_MODE, DEFAULT_TTS_MODE)
    engine = speak if mode == TTS_MODE_REALTIME else speak_sentences

    async def boosted() -> AsyncGenerator[bytes]:
        activity = entry.runtime_data.recorder.start("tts")
        activity.step("Speaking with %s, voice %s, %s mode", model, voice, mode)
        try:
            spoken = engine(
                entry.runtime_data.client, model, voice, watch_text(activity, text)
            )
            async for pcm in watch_audio(
                activity, under(activity, spoken), bytes_per_second=TTS_SAMPLE_RATE * 2
            ):
                if audio := gain.process(pcm):
                    yield audio
        finally:
            entry.runtime_data.recorder.link(activity)
            activity.finish()

    return boosted()


class SpokenReply:
    """Speak text while it is being written.

    Subclasses decide where the audio goes with :meth:`_on_audio`.
    """

    def __init__(self, entry: MistralConfigEntry, voice: str) -> None:
        self._text: asyncio.Queue[str | None] = asyncio.Queue()
        self._entry = entry
        self._voice = voice
        self.has_audio = False
        self._task = asyncio.create_task(self._run())

    def add(self, text: str) -> None:
        """Add text the model just wrote."""
        self._text.put_nowait(text)

    async def finish(self) -> None:
        """Say that the text is complete and wait for the rest of the audio."""
        self._text.put_nowait(None)
        await asyncio.shield(self._task)

    async def cancel(self) -> None:
        """Stop speaking."""
        await cancel_and_wait(self._task)

    async def _words(self) -> AsyncIterator[str]:
        while (text := await self._text.get()) is not None:
            yield text

    async def _run(self) -> None:
        try:
            async for pcm in entry_speech(self._entry, self._voice, self._words()):
                self.has_audio = True
                await self._on_audio(pcm)
        except HomeAssistantError as err:
            # The text is still there: HA speaks it with the default engine
            # when there was no audio at all.
            _LOGGER.warning("Speaking the reply failed: %s", describe_error(err))
        finally:
            self._on_end()

    async def _on_audio(self, pcm: bytes) -> None:
        raise NotImplementedError

    def _on_end(self) -> None:
        """No more audio follows."""


class _PipelineReply(SpokenReply):
    """Send the spoken reply to the satellite of the pipeline run."""

    def __init__(
        self, entry: MistralConfigEntry, voice: str, output: Any
    ) -> None:
        self._output = output
        self._audio: asyncio.Queue[bytes | None] | None = None
        super().__init__(entry, voice)

    async def _on_audio(self, pcm: bytes) -> None:
        if self._audio is None:
            # Only once there is audio: without it, HA speaks the text.
            self._audio = asyncio.Queue()
            self._output.async_set_response_audio_stream(
                # HA 2027.1+, like everything else in this class.
                tts.PcmFormat(  # type: ignore[attr-defined]
                    sample_rate=TTS_SAMPLE_RATE, sample_width=2, channels=1
                ),
                self._stream(self._audio),
            )
        self._audio.put_nowait(pcm)

    def _on_end(self) -> None:
        if self._audio is not None:
            self._audio.put_nowait(None)

    @staticmethod
    async def _stream(audio: asyncio.Queue[bytes | None]) -> AsyncGenerator[bytes]:
        while (pcm := await audio.get()) is not None:
            yield pcm


async def listen(
    entry: MistralConfigEntry,
    audio: Any,
    *,
    language: str | None,
    context_bias: list[str],
) -> str:
    """The words of one spoken command; empty when the user said nothing."""
    ended = False
    model = realtime_stt_model(entry)

    async with Transcriber.open(
        entry.runtime_data.client,
        model,
        sample_rate=audio.pcm_format.sample_rate,
        language=stt_language(model, entry.runtime_data.models, language),
        context_bias=context_bias,
        turn_detection=True,
    ) as transcriber:

        async def send() -> None:
            async for chunk in audio.stream:
                if ended:
                    return
                await transcriber.send_audio(chunk)
            if not ended:
                # The satellite stopped before Voxtral found the end.
                await transcriber.end()

        sender = asyncio.create_task(send())
        text = ""
        started = False
        try:
            while True:
                if ended or sender.done():
                    timeout = FLUSH_TIMEOUT
                elif started:
                    timeout = COMMAND_TIMEOUT
                else:
                    timeout = NO_SPEECH_TIMEOUT
                try:
                    event = await transcriber.receive(timeout)
                except TimeoutError:
                    if sender.done() and not sender.cancelled():
                        sender.result()
                    return text.strip()
                kind = event.get("type") if event is not None else None
                if event is None:
                    if text.strip():
                        return text.strip()
                    raise mistral_error("cannot_connect")
                if kind == "turn.start":
                    started = True
                    step("The user starts to talk")
                elif kind == "transcription.text.delta":
                    started = True
                    text += str(event.get("text") or "")
                elif kind == "turn.end" and not ended:
                    ended = True
                    step("The user is done (%s)", event.get("end_reason"))
                    audio.async_end_input()
                    await transcriber.flush()
                elif kind == "transcription.flush_done":
                    return text.strip()
                elif kind == "transcription.done":
                    return str(event.get("text") or text).strip()
        finally:
            await cancel_and_wait(sender)


class MistralRealtimeEntity(MistralConversationEntity):
    """Mistral agent that hears and speaks itself."""

    _device = REALTIME_DEVICE

    def __init__(self, entry: MistralConfigEntry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_realtime"
        self._attr_supported_features |= (
            ConversationEntityFeature.AUDIO_INPUT  # type: ignore[attr-defined]
            | ConversationEntityFeature.AUDIO_OUTPUT  # type: ignore[attr-defined]
        )
        # Replies being spoken, by the id of the turn's input object.
        self._replies: dict[int, SpokenReply] = {}

    async def _async_handle_message(
        self,
        user_input: ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> ConversationResult:
        """Listen if there is audio, then answer like the normal agent."""
        with self._runtime.recorder.record("conversation"):
            return await self._async_hear_and_answer(user_input, chat_log)

    async def _async_hear_and_answer(
        self,
        user_input: ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> ConversationResult:
        audio = getattr(user_input, "audio", None)
        output = getattr(user_input, "audio_output", None)
        if audio is not None:
            listening = time.monotonic()
            step("Listening with %s", realtime_stt_model(self._entry))
            try:
                text = await listen(
                    self._entry,
                    audio,
                    language=_primary_language(user_input.language),
                    context_bias=async_context_bias(self.hass, self._entry),
                )
            except HomeAssistantError as err:
                step(
                    "Listening failed: %s", describe_error(err), level=logging.WARNING
                )
                if (activity := current()) is not None:
                    activity.fail(describe_error(err))
                return await self._async_error(user_input, chat_log, err)
            if (activity := current()) is not None:
                activity.add_time("listening", time.monotonic() - listening)
            step("Heard: %s", shorten(text) or "nothing")
            if not text:
                # Without a transcript the pipeline reports that no text was
                # recognized, which satellites treat as silence.
                return ConversationResult(
                    response=intent.IntentResponse(language=user_input.language),
                    conversation_id=chat_log.conversation_id,
                )
            chat_log.async_add_user_content(conversation.UserContent(content=text))
            user_input = dataclasses.replace(
                user_input,
                text=text,
                audio=None,  # type: ignore[call-arg]
            )

        if output is None:
            return await super()._async_handle_message(user_input, chat_log)

        reply = _PipelineReply(
            self._entry, realtime_voice(self._entry, user_input.language), output
        )
        self._replies[id(user_input)] = reply
        try:
            result = await super()._async_handle_message(user_input, chat_log)
            if result.response.response_type is not intent.IntentResponseType.ERROR:
                await reply.finish()
            return result
        finally:
            del self._replies[id(user_input)]
            await reply.cancel()

    async def _async_error(
        self,
        user_input: ConversationInput,
        chat_log: conversation.ChatLog,
        err: HomeAssistantError,
    ) -> ConversationResult:
        message = await async_spoken_error(self.hass, err, user_input.language)
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, message)
        return ConversationResult(
            response=response, conversation_id=chat_log.conversation_id
        )

    async def _observe_reply(
        self,
        user_input: ConversationInput,
        stream: AsyncIterator[conversation.AssistantContentDeltaDict],
    ) -> AsyncIterator[conversation.AssistantContentDeltaDict]:
        """Speak the reply while the chat log collects it."""
        reply = self._replies.get(id(user_input))
        spoke = False
        async for delta in stream:
            if reply is not None and (content := delta.get("content")):
                spoke = True
                reply.add(content)
            yield delta
        if spoke and reply is not None:
            # Text before and after a tool call are separate messages.
            reply.add(" ")


def _primary_language(language: str | None) -> str | None:
    """``de-DE`` -> ``de``; None lets Voxtral detect the language."""
    primary = (language or "").replace("_", "-").split("-")[0].lower()
    return primary if len(primary) in (2, 3) else None
