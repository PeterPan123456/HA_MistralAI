"""Realtime speech, the voice agent and the kiosk relay against a fake Mistral."""
from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncGenerator, AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestServer
from homeassistant.components import conversation, stt, tts
from homeassistant.const import CONF_API_KEY
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mistral_conversation import _realtime, api, const
from custom_components.mistral_conversation._streaming import apply_gain
from custom_components.mistral_conversation.const import DOMAIN
from custom_components.mistral_conversation.live import supports_audio_agents
from custom_components.mistral_conversation.relay import RELAY_URL

from .fake_mistral import STT_OFFLINE, STT_REALTIME, TTS, FakeMistral

STT_ENTITY = "stt.mistral_ai_stt_mistral_ai_stt_voxtral"
TTS_ENTITY = "tts.mistral_ai_tts_mistral_ai_tts"
CHUNK = b"\x01\x00" * 160  # 10 ms at 16 kHz, like the Assist pipeline
COMMAND = [CHUNK] * 60
SPEECH = b"\x10\x00" * 240  # what the fake sends per piece of text

needs_audio_agents = pytest.mark.skipif(
    not supports_audio_agents(), reason="needs Home Assistant 2027.1"
)


@pytest.fixture
async def mistral(socket_enabled: None) -> AsyncIterator[FakeMistral]:
    """A fake Mistral that the integration talks to instead of the real one."""
    fake = FakeMistral()
    server = TestServer(fake.app(), host="127.0.0.1")
    await server.start_server()
    base = str(server.make_url("/v1"))
    with (
        patch.dict(const.REGION_BASES, {"global": base}),
        patch.object(api, "REALTIME_HEARTBEAT", None),
    ):
        yield fake
    await server.close()


@pytest.fixture
async def setup(hass: HomeAssistant, mistral: FakeMistral):
    """Return a function that sets the integration up with some options."""

    async def _setup(**options: Any) -> MockConfigEntry:
        assert await async_setup_component(hass, "homeassistant", {})
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_API_KEY: "sk-test-key"},
            options=options,
            unique_id=DOMAIN,
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        # The model list is fetched in the background.
        async with asyncio.timeout(5):
            while entry.runtime_data.models is None:
                await asyncio.sleep(0.01)
        await hass.async_block_till_done()
        return entry

    return _setup


async def _stream(chunks: list[Any]) -> AsyncGenerator[Any]:
    for chunk in chunks:
        yield chunk


# ---------------------------------------------------------------------------
# Speech-to-text
# ---------------------------------------------------------------------------


async def _transcribe(hass: HomeAssistant, language: str = "de") -> stt.SpeechResult:
    entity = stt.async_get_speech_to_text_entity(hass, STT_ENTITY)
    assert entity is not None
    return await entity.async_process_audio_stream(
        stt.SpeechMetadata(
            language=language,
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        _stream(COMMAND),
    )


async def test_stt_auto_uses_the_newest_offline_model(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    await setup(stt_use_home_names=False)
    result = await _transcribe(hass)
    assert result.text == f"batch {STT_OFFLINE}"
    assert not mistral.stt_sessions


async def test_stt_realtime_sends_audio_while_it_is_recorded(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    await setup(stt_model="auto_realtime", stt_use_home_names=False)
    result = await _transcribe(hass)
    assert result.result is stt.SpeechResultState.SUCCESS
    assert result.text == "Turn on the light."
    assert mistral.stt_audio == b"".join(COMMAND)
    assert mistral.transcriptions == 0
    session = mistral.stt_sessions[0]
    assert session["model"] == STT_REALTIME
    assert session["language"] == "de"
    assert session["audio_format"] == {"encoding": "pcm_s16le", "sample_rate": 16000}
    # Home Assistant ends the command here, not Mistral.
    assert "turn_detection" not in session


async def test_stt_realtime_falls_back_to_the_recording(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    mistral.fail_stt = True
    await setup(stt_model="auto_realtime", stt_use_home_names=False)
    assert (await _transcribe(hass)).text == f"batch {STT_OFFLINE}"


async def test_stt_sends_exposed_names(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    entry = await setup()
    hass.states.async_set("light.a", "on", {"friendly_name": "Hue Go"})
    hass.states.async_set("light.b", "on", {"friendly_name": "Secret lamp"})
    with patch(
        "custom_components.mistral_conversation._bias.async_should_expose",
        side_effect=lambda _hass, _assistant, entity_id: entity_id == "light.a",
    ):
        assert (await _transcribe(hass)).text == f"batch {STT_OFFLINE} Hue Go"
    assert entry.runtime_data.bias_terms is not None


async def test_stt_offers_the_languages_mistral_reports(
    hass: HomeAssistant, setup
) -> None:
    await setup()
    entity = stt.async_get_speech_to_text_entity(hass, STT_ENTITY)
    assert "sv" in entity.supported_languages
    assert entity.supported_languages.count("de") == 1


async def test_devices_show_the_model_auto_stands_for(
    hass: HomeAssistant, setup
) -> None:
    entry = await setup()
    models = {
        device.name: device.model
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
    }
    assert models["Mistral AI STT"] == STT_OFFLINE
    assert models["Mistral AI TTS"] == TTS


# ---------------------------------------------------------------------------
# Text-to-speech
# ---------------------------------------------------------------------------


async def _speak(hass: HomeAssistant, words: list[str]) -> bytes:
    entity = hass.data["tts"].get_entity(TTS_ENTITY)
    response = await entity.async_stream_tts_audio(
        tts.TTSAudioRequest(
            language="de", options={"voice": "voice_481"}, message_gen=_stream(words)
        )
    )
    assert response.extension == "wav"
    return b"".join([chunk async for chunk in response.data_gen])


async def test_tts_realtime_speaks_word_by_word(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    await setup(tts_mode="realtime")
    audio = await _speak(hass, ["Das ", "Licht ", "ist an."])
    assert audio == _realtime.wav_stream_header() + SPEECH * 3
    assert mistral.tts_text == ["Das Licht ist an."]
    assert mistral.tts_sessions[0]["voice"] == "voice_481"
    assert mistral.tts_sessions[0]["model"] == TTS


async def test_tts_realtime_applies_the_volume_boost(
    hass: HomeAssistant, setup
) -> None:
    await setup(tts_mode="realtime", tts_gain_db=6)
    audio = await _speak(hass, ["Hallo."])
    assert audio[44:] == apply_gain(SPEECH, 6)


async def test_tts_realtime_falls_back_to_sentences(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    mistral.fail_tts = True
    await setup(tts_mode="realtime")
    audio = await _speak(hass, ["Das Licht ", "ist jetzt an."])
    assert audio[:4] == b"RIFF"
    assert [r["input"] for r in mistral.speech_requests] == ["Das Licht ist jetzt an."]


async def test_tts_realtime_does_not_repeat_itself(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    mistral.break_tts_after = 1
    await setup(tts_mode="realtime")
    with pytest.raises(HomeAssistantError):
        await _speak(hass, ["Das ", "Licht ", "ist an."])
    assert not mistral.speech_requests


async def test_tts_realtime_with_nothing_to_say(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    await setup(tts_mode="realtime")
    assert await _speak(hass, ["🌿", " ✨"]) == b""
    assert not mistral.speech_requests


async def _speak_sentences(entry: MockConfigEntry, *words: str) -> bytes:
    return b"".join(
        [
            pcm
            async for pcm in _realtime.speak_sentences(
                entry.runtime_data.client, TTS, "voice_481", _stream(list(words))
            )
        ]
    )


async def test_sentences_are_spoken_in_order_with_a_pause(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    entry = await setup()
    audio = await _speak_sentences(entry, "Der erste Satz. Der ", "zweite Satz. 🌿")
    piece = b"\x01\x00" * 50
    assert audio == piece + bytes(const.TTS_INTER_SENTENCE_SILENCE_BYTES) + piece
    assert sorted(r["input"] for r in mistral.speech_requests) == [
        "Der erste Satz.",
        "Der zweite Satz.",
    ]


async def test_a_failing_sentence_is_left_out(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    entry = await setup()
    mistral.refuse_speech = "erste"
    assert await _speak_sentences(entry, "Der erste Satz. Der zweite Satz.")
    with pytest.raises(HomeAssistantError):
        await _speak_sentences(entry, "Nur der erste Satz.")


async def test_replay_stream_can_start_again() -> None:
    replay = _realtime.ReplayStream(_stream([1, 2, 3]))
    assert [i async for i in replay] == [1, 2, 3]
    assert [i async for i in replay] == [1, 2, 3]
    await replay.aclose()


async def test_replay_stream_passes_errors_on() -> None:
    async def broken() -> AsyncGenerator[int]:
        yield 1
        raise ValueError("source")

    replay = _realtime.ReplayStream(broken())
    seen = []
    with pytest.raises(ValueError, match="source"):
        async for item in replay:
            seen.append(item)
    assert seen == [1]
    await replay.aclose()


# ---------------------------------------------------------------------------
# Chat settings
# ---------------------------------------------------------------------------


async def test_a_model_that_refuses_our_temperature_is_remembered(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    mistral.refuse_temperature = True
    await setup()
    for _ in range(2):
        result = await conversation.async_converse(
            hass, "hi", None, Context(), agent_id="conversation.mistral_ai_conversation"
        )
        assert result.response.speech["plain"]["speech"]
    # Refused once, asked again without it, and not sent the next time.
    assert ["temperature" in chat for chat in mistral.chats] == [True, False, False]


async def test_mistral_5_gets_no_temperature_and_little_reasoning(
    hass: HomeAssistant, setup, mistral: FakeMistral
) -> None:
    await setup(model="mistral-5-nano")
    await conversation.async_converse(
        hass, "hi", None, Context(), agent_id="conversation.mistral_ai_conversation"
    )
    assert "temperature" not in mistral.chats[0]
    assert mistral.chats[0]["reasoning_effort"] == "low"


# ---------------------------------------------------------------------------
# Realtime agent
# ---------------------------------------------------------------------------


def _realtime_agent(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "conversation", DOMAIN, f"{entry.entry_id}_realtime"
    )
    assert entity_id is not None
    return entity_id


async def _run_pipeline(
    hass: HomeAssistant, agent: str, chunks: list[bytes], conversation_id=None
) -> tuple[list[Any], bytes]:
    """Run the real Assist pipeline with the agent hearing and speaking."""
    from homeassistant.components import assist_pipeline
    from homeassistant.helpers import chat_session

    events: list[Any] = []
    listening = asyncio.Event()

    @callback_(events, listening)
    def on_event(event: Any) -> None:
        """Collected by the decorator."""

    async def microphone() -> AsyncGenerator[bytes]:
        for chunk in chunks:
            yield chunk
            await asyncio.sleep(0)
        # A satellite sends silence until it is told to stop.
        while not listening.is_set():
            yield bytes(320)
            await asyncio.sleep(0.005)

    audio = b""
    with chat_session.async_get_chat_session(
        hass, conversation_id, context=Context()
    ) as session:
        async with asyncio.timeout(10):
            await assist_pipeline.async_pipeline_from_audio_stream(
                hass,
                context=Context(),
                event_callback=on_event,
                stt_metadata=stt.SpeechMetadata(
                    language="",
                    format=stt.AudioFormats.WAV,
                    codec=stt.AudioCodecs.PCM,
                    bit_rate=stt.AudioBitRates.BITRATE_16,
                    sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                    channel=stt.AudioChannels.CHANNEL_MONO,
                ),
                stt_stream=microphone(),
                pipeline_id=agent,
                conversation_id=session.conversation_id,
                tts_audio_output="wav",
            )
    start = next(e for e in events if e.type == "run-start")
    if output := start.data.get("tts_output"):
        stream = tts.async_get_stream(hass, output["token"])
        if stream is not None and any(e.type == "tts-end" for e in events):
            audio = b"".join([chunk async for chunk in stream.async_stream_result()])
    return events, audio


def callback_(events: list[Any], listening: asyncio.Event):
    from homeassistant.core import callback

    def wrap(_function: Any):
        @callback
        def collect(event: Any) -> None:
            events.append(event)
            if event.type in ("stt-vad-end", "error", "run-end"):
                listening.set()

        return collect

    return wrap


@pytest.fixture
async def assist(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "assist_pipeline", {})


@needs_audio_agents
async def test_agent_hears_and_speaks(
    hass: HomeAssistant, assist: None, setup, mistral: FakeMistral
) -> None:
    entry = await setup()
    events, audio = await _run_pipeline(hass, _realtime_agent(hass, entry), COMMAND)

    types = [str(event.type) for event in events]
    assert "error" not in types
    stt_end = next(e for e in events if e.type == "stt-end")
    assert stt_end.data["stt_output"]["text"] == "Turn on the light."
    assert mistral.chats[0]["messages"][-1] == {
        "role": "user",
        "content": "Turn on the light.",
    }
    assert [r["input"] for r in mistral.speech_requests] == ["The light is on."]
    assert audio[:4] == b"RIFF"
    assert len(audio) > 44
    session = mistral.stt_sessions[0]
    assert session["model"] == STT_REALTIME
    assert session["turn_detection"] == {}


@needs_audio_agents
async def test_agent_reports_silence_as_no_text(
    hass: HomeAssistant, assist: None, setup, mistral: FakeMistral
) -> None:
    entry = await setup()
    with patch("custom_components.mistral_conversation.live.NO_SPEECH_TIMEOUT", 0.1):
        events, _ = await _run_pipeline(hass, _realtime_agent(hass, entry), [])
    error = next(e for e in events if e.type == "error")
    assert error.data["code"] == "stt-no-text-recognized"
    assert not mistral.chats


@needs_audio_agents
async def test_agent_keeps_the_conversation(
    hass: HomeAssistant, assist: None, setup, mistral: FakeMistral
) -> None:
    from homeassistant.helpers import chat_session

    entry = await setup()
    mistral.replies = ["Which light?", "Done."]
    agent = _realtime_agent(hass, entry)
    with chat_session.async_get_chat_session(hass, context=Context()) as session:
        conversation_id = session.conversation_id
    await _run_pipeline(hass, agent, COMMAND, conversation_id)
    await _run_pipeline(hass, agent, COMMAND, conversation_id)
    assert [m["role"] for m in mistral.chats[1]["messages"]] == [
        "system",
        "user",
        "assistant",
        "system",
        "user",
    ]


@needs_audio_agents
async def test_agent_speaks_over_http_when_the_socket_fails(
    hass: HomeAssistant, assist: None, setup, mistral: FakeMistral
) -> None:
    """The HTTP API speaks when the socket fails."""
    entry = await setup(tts_mode="realtime")
    mistral.fail_tts = True
    _, audio = await _run_pipeline(hass, _realtime_agent(hass, entry), COMMAND)
    assert len(audio) > 44
    assert mistral.speech_requests[0]["input"] == "The light is on."


@needs_audio_agents
async def test_agent_reports_a_failed_connection(
    hass: HomeAssistant, assist: None, setup, mistral: FakeMistral
) -> None:
    entry = await setup()
    mistral.fail_stt = True
    events, _ = await _run_pipeline(hass, _realtime_agent(hass, entry), COMMAND)
    end = next(e for e in events if e.type == "intent-end")
    assert end.data["intent_output"]["response"]["response_type"] == "error"


@pytest.mark.skipif(supports_audio_agents(), reason="older Home Assistant only")
async def test_no_realtime_agent_on_older_home_assistant(
    hass: HomeAssistant, setup
) -> None:
    entry = await setup()
    assert not er.async_get(hass).async_get_entity_id(
        "conversation", DOMAIN, f"{entry.entry_id}_realtime"
    )


# ---------------------------------------------------------------------------
# Kiosk relay
# ---------------------------------------------------------------------------


class Kiosk:
    """Behaves like Kiosk Satellite's OpenAI Realtime client."""

    def __init__(self, ws: Any) -> None:
        self.ws = ws
        self.events: list[dict[str, Any]] = []

    async def send(self, kind: str, **fields: Any) -> None:
        await self.ws.send_str(json.dumps({"type": kind, **fields}))

    async def until(self, kind: str) -> dict[str, Any]:
        async with asyncio.timeout(5):
            while True:
                event = json.loads((await self.ws.receive()).data)
                self.events.append(event)
                if event["type"] == kind:
                    return event

    async def configure(self, *tools: str, **turn_detection: Any) -> None:
        await self.send(
            "session.update",
            session={
                "type": "realtime",
                "model": "gpt-realtime-2",
                "instructions": "Be brief.",
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "transcription": {"model": "x", "language": "de"},
                        "turn_detection": {
                            "type": "server_vad",
                            "create_response": False,
                            "interrupt_response": False,
                            **turn_detection,
                        },
                    },
                    "output": {"voice": "marin"},
                },
                "tools": [
                    {"type": "function", "name": name, "parameters": {}}
                    for name in tools
                ],
            },
        )
        await self.until("session.updated")

    async def talk(self) -> None:
        for _ in range(20):
            await self.send(
                "input_audio_buffer.append",
                audio=base64.b64encode(b"\x01\x00" * 480).decode(),
            )

    def kinds(self) -> list[str]:
        return [event["type"] for event in self.events]


@pytest.fixture
async def kiosk(
    hass: HomeAssistant, setup, mistral: FakeMistral, hass_client
) -> AsyncIterator[Kiosk]:
    # What Kiosk.talk sends is one turn.
    mistral.turn_after = 20 * 960
    await setup(stt_use_home_names=False)
    client = await hass_client()
    async with client.ws_connect(f"{RELAY_URL}?model=gpt-realtime-2") as ws:
        kiosk = Kiosk(ws)
        await kiosk.until("session.created")
        yield kiosk


async def test_relay_needs_a_token(
    hass: HomeAssistant, setup, hass_client_no_auth
) -> None:
    await setup()
    client = await hass_client_no_auth()
    assert (await client.get(RELAY_URL)).status == 401


async def test_relay_refuses_plain_requests(
    hass: HomeAssistant, setup, hass_client
) -> None:
    entry = await setup()
    client = await hass_client()
    assert (await client.get(RELAY_URL)).status == 400
    await hass.config_entries.async_unload(entry.entry_id)
    assert (await client.get(RELAY_URL)).status == 503


async def test_relay_conversation(kiosk: Kiosk, mistral: FakeMistral) -> None:
    await kiosk.configure()
    await kiosk.talk()
    started = await kiosk.until("input_audio_buffer.speech_started")
    stopped = await kiosk.until("input_audio_buffer.speech_stopped")
    assert started["item_id"] == stopped["item_id"]
    # The client decides whether the turn is answered; it may ask before the
    # last words are there.
    await kiosk.send("response.create", event_id="turn_1")
    done = await kiosk.until("response.done")
    assert done["response"]["status"] == "completed"

    transcript = next(
        e
        for e in kiosk.events
        if e["type"] == "conversation.item.input_audio_transcription.completed"
    )
    assert transcript["transcript"] == "Turn on the light."
    answer = next(
        e for e in kiosk.events if e["type"] == "response.output_audio_transcript.done"
    )
    assert answer["transcript"] == "The light is on."
    audio = [
        base64.b64decode(e["delta"])
        for e in kiosk.events
        if e["type"] == "response.output_audio.delta"
    ]
    assert audio == [b"\x01\x00" * 50]
    top, situation, question = mistral.chats[0]["messages"]
    assert top == {"role": "system", "content": "Be brief."}
    assert situation["role"] == "system"
    assert "It is now" in situation["content"]
    assert question == {"role": "user", "content": "Turn on the light."}
    assert mistral.chats[0]["model"] == const.DEFAULT_MODEL
    # "marin" is not a Mistral voice; German has a native one.
    assert mistral.speech_requests[0]["voice_id"] == "voice_481"
    session = mistral.stt_sessions[0]
    assert session["audio_format"]["sample_rate"] == 24000
    assert session["language"] == "de"


async def test_relay_answers_by_itself_when_asked_to(
    kiosk: Kiosk, mistral: FakeMistral
) -> None:
    await kiosk.configure(create_response=True, interrupt_response=True)
    await kiosk.talk()
    assert (await kiosk.until("response.done"))["response"]["status"] == "completed"


async def test_relay_passes_tool_calls_on(kiosk: Kiosk, mistral: FakeMistral) -> None:
    mistral.replies = [("HassTurnOn", {"name": "Lamp"}), "Done."]
    await kiosk.configure("HassTurnOn")
    await kiosk.send(
        "conversation.item.create",
        item={
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Lamp on"}],
        },
    )
    await kiosk.send("response.create")
    call = await kiosk.until("response.function_call_arguments.done")
    assert call["name"] == "HassTurnOn"
    assert json.loads(call["arguments"]) == {"name": "Lamp"}
    await kiosk.until("response.done")
    await kiosk.send(
        "conversation.item.create",
        item={"type": "function_call_output", "call_id": call["call_id"], "output": "ok"},
    )
    await kiosk.send("response.create")
    await kiosk.until("response.done")
    assert mistral.chats[0]["tools"][0]["function"]["name"] == "HassTurnOn"
    roles = [m["role"] for m in mistral.chats[1]["messages"]]
    assert roles == ["system", "system", "user", "assistant", "tool"]
    assert mistral.chats[1]["messages"][-1]["content"] == "ok"


async def test_relay_answer_can_be_interrupted(
    kiosk: Kiosk, mistral: FakeMistral
) -> None:
    mistral.replies = ["First sentence here. two three four five six eight", "Yes?"]
    mistral.reply_delay = 0.05
    await kiosk.configure()
    await kiosk.talk()
    await kiosk.until("input_audio_buffer.speech_stopped")
    await kiosk.send("response.create")
    audio = await kiosk.until("response.output_audio.delta")
    await kiosk.send("response.cancel")
    done = await kiosk.until("response.done")
    assert done["response"]["status"] == "cancelled"
    # Almost nothing was heard.
    await kiosk.send(
        "conversation.item.truncate", item_id=audio["item_id"], audio_end_ms=1
    )
    await kiosk.until("conversation.item.truncated")

    await kiosk.talk()
    await kiosk.until("input_audio_buffer.speech_stopped")
    await kiosk.send("response.create")
    await kiosk.until("response.done")
    messages = mistral.chats[1]["messages"]
    assert messages[-1]["role"] == "user"
    assert "eight" not in json.dumps(messages)


async def test_relay_user_can_talk_over_the_answer(
    kiosk: Kiosk, mistral: FakeMistral
) -> None:
    """With interrupt_response the relay stops the answer itself."""
    mistral.replies = ["First sentence here. two three four five six eight", "Yes?"]
    mistral.reply_delay = 0.1
    await kiosk.configure(create_response=True, interrupt_response=True)
    await kiosk.talk()
    await kiosk.until("response.output_audio.delta")
    await kiosk.talk()
    assert (await kiosk.until("response.done"))["response"]["status"] == "cancelled"
    assert (await kiosk.until("response.done"))["response"]["status"] == "completed"


async def test_relay_errors_the_kiosk_knows(kiosk: Kiosk, mistral: FakeMistral) -> None:
    await kiosk.configure()
    await kiosk.send("response.cancel")
    assert (await kiosk.until("error"))["error"]["code"] == "response_cancel_not_active"

    mistral.reply_delay = 0.1
    await kiosk.send(
        "response.create", response={"instructions": "Say hello."}, event_id="a"
    )
    await kiosk.until("response.created")
    await kiosk.send("response.create", event_id="b")
    error = (await kiosk.until("error"))["error"]
    assert error["code"] == "conversation_already_has_active_response"
    assert error["event_id"] == "b"
    await kiosk.until("response.done")
    assert mistral.chats[0]["messages"][-1]["content"] == "Say hello."


async def test_relay_with_nothing_to_answer(kiosk: Kiosk, mistral: FakeMistral) -> None:
    await kiosk.configure()
    await kiosk.send("response.create")
    assert (await kiosk.until("response.done"))["response"]["status"] == "completed"
    assert not mistral.chats


async def test_relay_dropped_speech_is_not_sent(
    kiosk: Kiosk, mistral: FakeMistral
) -> None:
    await kiosk.configure()
    await kiosk.talk()
    stopped = await kiosk.until("input_audio_buffer.speech_stopped")
    await kiosk.send("conversation.item.delete", item_id=stopped["item_id"])
    await kiosk.until("conversation.item.deleted")
    await kiosk.send("response.create")
    await kiosk.until("response.done")
    assert not mistral.chats


async def test_relay_client_ends_the_turn(kiosk: Kiosk, mistral: FakeMistral) -> None:
    await kiosk.send("session.update", session={"audio": {"input": {"turn_detection": None}}})
    await kiosk.until("session.updated")
    await kiosk.talk()
    await kiosk.send("input_audio_buffer.commit")
    await kiosk.send("response.create")
    assert (await kiosk.until("response.done"))["response"]["status"] == "completed"
    assert "turn_detection" not in mistral.stt_sessions[0]
    assert mistral.chats[0]["messages"][-1]["content"] == "Turn on the light."


async def test_relay_hears_after_the_buffer_was_cleared(
    kiosk: Kiosk, mistral: FakeMistral
) -> None:
    await kiosk.configure()
    await kiosk.talk()
    await kiosk.until("conversation.item.input_audio_transcription.completed")
    await kiosk.send("input_audio_buffer.clear")
    await kiosk.talk()
    await kiosk.until("conversation.item.input_audio_transcription.completed")


async def test_relay_survives_bad_messages(kiosk: Kiosk) -> None:
    await kiosk.ws.send_str("[]")
    await kiosk.until("error")
    await kiosk.send("input_audio_buffer.append", audio="%%%")
    await kiosk.until("error")
    await kiosk.send("something.else")
    await kiosk.until("error")
    await kiosk.configure()


async def test_relay_gives_up_when_mistral_cannot_listen(
    kiosk: Kiosk, mistral: FakeMistral
) -> None:
    mistral.fail_stt = True
    await kiosk.configure()
    await kiosk.talk()
    error = await kiosk.until("error")
    assert "503" in error["error"]["message"]


def test_realtime_voice_follows_the_language() -> None:
    from custom_components.mistral_conversation.live import realtime_voice

    entry = SimpleNamespace(options={})
    assert realtime_voice(entry, "de-DE") == "voice_481"
    assert realtime_voice(entry, "xx") == const.DEFAULT_TTS_VOICE
    entry.options["realtime_voice"] = "mine"
    assert realtime_voice(entry, "de") == "mine"
