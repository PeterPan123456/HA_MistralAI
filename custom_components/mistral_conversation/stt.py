"""Speech-to-Text platform for Mistral AI using Voxtral.

An offline model gets the whole recording after the user stopped talking. A
realtime model gets the audio while the user talks, so the text is there almost
at once; if that fails, the recording goes to the offline model instead.
"""
from __future__ import annotations

import io
import logging
import wave
from collections.abc import AsyncIterable, AsyncIterator

import aiohttp
from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResult,
    SpeechResultState,
    SpeechToTextEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MistralConfigEntry
from ._bias import async_context_bias
from ._models import (
    OFFLINE,
    STT,
    newest_speech_model,
    resolve_stt_model,
    stt_accepts_bias,
    stt_language,
    stt_languages,
)
from ._realtime import ReplayStream, transcribe
from ._trace import Activity, shorten
from .api import MistralClient, describe_error, is_unrecoverable, read_json
from .const import CONF_STT_MODEL, DEFAULT_STT_MODEL
from .entity import STT_DEVICE, MistralEntity

_LOGGER = logging.getLogger(__name__)

# Cloud service: nothing polls, calls may run in parallel.
PARALLEL_UPDATES = 0

# BCP-47 code → display name (exposed via supported_languages so HA can
# show a language picker in the Voice Assistants dialog). Keep the existing
# language choices when upgrading to Voxtral 3, which supports more languages.
LANGUAGE_OPTIONS: list[tuple[str, str]] = [
    ("ar", "Arabic"),
    ("de", "German"),
    ("en", "English"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("hi", "Hindi"),
    ("it", "Italian"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("nl", "Dutch"),
    ("pt", "Portuguese"),
    ("ru", "Russian"),
    ("zh", "Chinese"),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MistralConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Voxtral STT entity."""
    async_add_entities([MistralSTTEntity(config_entry)])


class MistralSTTEntity(MistralEntity, SpeechToTextEntity):
    """Mistral AI / Voxtral speech-to-text — separate device from conversation entity.

    Language selection is handled entirely by the HA Voice Assistants dialog
    (Settings → Voice Assistants → Speech-to-text language). HA passes the
    selected language via SpeechMetadata.language; no duplicate setting is
    needed in the integration options.

    If no language is selected in the voice assistant (metadata.language is
    empty), Voxtral uses automatic language detection.
    """

    _device = STT_DEVICE
    _attr_name = "Mistral AI STT (Voxtral)"

    def __init__(self, entry: MistralConfigEntry) -> None:
        super().__init__(entry, "stt")

    def _model(self) -> tuple[str, bool]:
        """``(model id, realtime)`` for the option, "auto" resolved."""
        runtime = getattr(self._entry, "runtime_data", None)
        return resolve_stt_model(
            self._entry.options.get(CONF_STT_MODEL, DEFAULT_STT_MODEL),
            runtime.models if runtime is not None else None,
        )

    def _device_model(self) -> str:
        return self._model()[0]

    @property
    def supported_languages(self) -> list[str]:
        """Languages for HA's picker: ours plus what Mistral reports."""
        codes = [code for code, _ in LANGUAGE_OPTIONS]
        runtime = getattr(self._entry, "runtime_data", None)
        if runtime is not None:
            codes += stt_languages(self._model()[0], runtime.models)
        return list(dict.fromkeys(codes))

    @property
    def supported_formats(self) -> list[AudioFormats]:
        return [AudioFormats.WAV]

    @property
    def supported_codecs(self) -> list[AudioCodecs]:
        return [AudioCodecs.PCM]

    @property
    def supported_bit_rates(self) -> list[AudioBitRates]:
        return [AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[AudioSampleRates]:
        return [AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[AudioChannels]:
        return [AudioChannels.CHANNEL_MONO]

    async def async_process_audio_stream(
        self,
        metadata: SpeechMetadata,
        stream: AsyncIterable[bytes],
    ) -> SpeechResult:
        """Transcribe the voice command and record how it went."""
        recorder = self._runtime.recorder
        with recorder.record("stt") as activity:
            recorded = 0
            ended = activity.elapsed()

            async def listened() -> AsyncIterator[bytes]:
                nonlocal recorded, ended
                async for chunk in stream:
                    recorded += len(chunk)
                    yield chunk
                ended = activity.elapsed()
                activity.times["recording"] = ended
                activity.step(
                    "Recording complete: %.1f s of audio",
                    recorded / (int(metadata.sample_rate) * int(metadata.bit_rate) // 8),
                )

            result = await self._async_transcribe(metadata, listened(), activity)
            activity.times["waiting"] = activity.elapsed() - ended
            activity.text = getattr(result, "text", None) or ""
            if activity.text:
                activity.step("Understood: %s", shorten(activity.text))
            else:
                activity.fail("nothing understood")
            return result

    async def _async_transcribe(
        self,
        metadata: SpeechMetadata,
        stream: AsyncIterable[bytes],
        activity: Activity,
    ) -> SpeechResult:
        """Transcribe the voice command via Voxtral.

        Language comes from metadata.language, which HA populates from the
        voice assistant pipeline language setting. If empty, Voxtral will
        automatically detect the spoken language.
        """
        # Language is set in the Voice Assistants dialog; empty = auto-detect
        lang_code = (metadata.language or "").strip()
        models = self._runtime.models
        model, realtime = self._model()
        bias = async_context_bias(self.hass, self._entry)
        activity.step(
            "Transcribing with %s (%s), language %s, %d names as a hint",
            model,
            "realtime" if realtime else "after the recording",
            lang_code or "automatic",
            len(bias),
        )

        replay = ReplayStream(stream)
        try:
            if realtime:
                try:
                    text = await transcribe(
                        self._client,
                        model,
                        replay,
                        sample_rate=int(metadata.sample_rate),
                        language=stt_language(model, models, lang_code),
                        context_bias=bias if stt_accepts_bias(model, models) else None,
                    )
                except HomeAssistantError as err:
                    if is_unrecoverable(err):
                        _LOGGER.error("Mistral STT failed: %s", describe_error(err))
                        return SpeechResult("", SpeechResultState.ERROR)
                    model = newest_speech_model(STT, OFFLINE, models)
                    activity.step(
                        "Realtime transcription failed (%s); using %s instead",
                        describe_error(err),
                        model,
                        level=logging.WARNING,
                    )
                else:
                    return self._result(text)

            pcm_data = b"".join([chunk async for chunk in replay])
        finally:
            await replay.aclose()

        if not pcm_data:
            _LOGGER.warning("STT: received empty audio stream")
            return SpeechResult("", SpeechResultState.ERROR)

        _LOGGER.debug(
            "STT: %d bytes PCM — rate=%s channels=%s bits=%s lang=%s model=%s",
            len(pcm_data),
            metadata.sample_rate,
            metadata.channel,
            metadata.bit_rate,
            lang_code or "auto",
            model,
        )

        try:
            text = await transcribe_recording(
                self._client,
                model,
                pcm_data,
                sample_rate=int(metadata.sample_rate),
                channels=int(metadata.channel),
                sample_width=int(metadata.bit_rate) // 8,
                language=stt_language(model, models, lang_code),
                context_bias=bias if stt_accepts_bias(model, models) else [],
            )
        except HomeAssistantError as err:
            # The STT API reports failure through the result state, not by
            # raising; the pipeline then tells the user it did not understand.
            _LOGGER.error("Mistral STT request failed: %s", describe_error(err))
            return SpeechResult("", SpeechResultState.ERROR)
        return self._result(text)

    @staticmethod
    def _result(text: str) -> SpeechResult:
        text = text.strip()
        if not text:
            _LOGGER.warning("Voxtral returned empty transcription")
            return SpeechResult("", SpeechResultState.ERROR)

        _LOGGER.debug("Voxtral transcription: %s", text)
        return SpeechResult(text, SpeechResultState.SUCCESS)


async def transcribe_recording(
    client: MistralClient,
    model: str,
    pcm: bytes,
    *,
    sample_rate: int,
    channels: int = 1,
    sample_width: int = 2,
    language: str | None = None,
    context_bias: list[str] | None = None,
) -> str:
    """Transcribe a complete recording with an offline model."""
    # HA always delivers raw PCM frames — always wrap in a proper WAV container
    wav_bytes = _pcm_to_wav(
        pcm, sample_rate=sample_rate, channels=channels, sample_width=sample_width
    )

    def build_form() -> aiohttp.FormData:
        # A FormData can only be sent once, so a 429 retry needs a new one.
        form = aiohttp.FormData()
        form.add_field(
            "file",
            wav_bytes,
            filename="audio.wav",
            content_type="application/octet-stream",
        )
        form.add_field("model", model)
        if language:
            form.add_field("language", language)
        for term in context_bias or []:
            form.add_field("context_bias", term)
        return form

    # Multipart: the client sends only the Authorization header.
    async with client.transcribe(build_form, model=model) as resp:
        result = await read_json(resp)
    transcript = result.get("text")
    return transcript if isinstance(transcript, str) else ""


def _pcm_to_wav(
    pcm_data: bytes, sample_rate: int, channels: int, sample_width: int
) -> bytes:
    """Wrap raw PCM bytes in a RIFF/WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    return buf.getvalue()
