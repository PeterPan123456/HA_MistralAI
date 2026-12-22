"""The model test page: compare Mistral's models from Home Assistant.

A page in the sidebar (admins only) runs the same calls the assistant makes, one
after the other so that they do not slow each other down:

* **Chat models** answer a fixed set of smart home requests. The home and its
  tools are made up; nothing in the real home is read or switched.
* **Text-to-speech models** speak a text; the page plays the result.
* **Speech-to-text models** transcribe a generated sentence or a recording from
  the page's microphone, and are compared with the known text.

Every test calls the Mistral API and is billed like normal use.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import math
import re
import statistics
import time
import unicodedata
from array import array
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from random import Random
from typing import TYPE_CHECKING, Any

try:
    # HA 2026.9+ validates with probatio; ``voluptuous`` is only an alias.
    import probatio as vol
except ImportError:  # pragma: no cover - HA < 2026.9 ships voluptuous only
    import voluptuous as vol  # type: ignore[no-redef]
from homeassistant.components import websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.loader import async_get_integration

from ._bias import async_context_bias
from ._chat import chat_settings
from ._models import (
    STT,
    TTS,
    chat_model_options,
    resolve_stt_model,
    resolve_tts_model,
    speech_model_options,
    stt_accepts_bias,
    stt_language,
    tts_speaks_realtime,
)
from ._realtime import speak_http, speak_realtime, speak_sentences, transcribe
from .api import async_spoken_error, translate_stream
from .const import (
    CHAT_MODELS,
    CONF_MODEL,
    CONF_STT_MODEL,
    CONF_TTS_MODE,
    CONF_TTS_MODEL,
    DEFAULT_MODEL,
    DEFAULT_STT_MODEL,
    DEFAULT_TTS_MODE,
    DEFAULT_TTS_MODEL,
    DOMAIN,
    MODEL_AUTO,
    MODEL_AUTO_REALTIME,
    TTS_MODE_REALTIME,
    TTS_MODE_STREAM,
    TTS_SAMPLE_RATE,
)
from .conversation import _async_stream_delta
from .live import realtime_voice
from .stt import _pcm_to_wav, transcribe_recording

if TYPE_CHECKING:
    from . import MistralConfigEntry

_LOGGER = logging.getLogger(__name__)

PANEL_PATH = "mistral-model-test"
STATIC_URL = "/mistral_conversation_static"
_DATA_COMMANDS = f"{DOMAIN}_model_test"
_DATA_RUNNING = f"{DOMAIN}_model_test_running"

LLM = "llm"
_OPTION = {LLM: CONF_MODEL, STT: CONF_STT_MODEL, TTS: CONF_TTS_MODEL}

# Seconds one model may take for one step before it counts as failed.
STEP_TIMEOUT = 60
MAX_ROUNDS = 4
# Loudness of the added noise next to the voice (0.7 is about 3 dB quieter).
NOISE_LEVEL = 0.7
MAX_TEXT = 500
# 16 kHz 16-bit mono; half a minute is plenty for a command.
RECORDING_RATE = 16_000
MAX_RECORDING_BYTES = RECORDING_RATE * 2 * 30

# ---------------------------------------------------------------------------
# The made-up home
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Scenario:
    """One request and what a good answer does with it."""

    request: dict[str, str]
    # Expected calls: tool name and what its arguments must hold.
    calls: tuple[tuple[str, dict[str, Any]], ...] = ()
    # The answer must contain one of these.
    answer: tuple[str, ...] = ()


SCENARIOS = (
    Scenario(
        {
            "de": "Schalte bitte das Licht im Wintergarten ein.",
            "en": "Please turn on the light in the conservatory.",
        },
        calls=(("HassTurnOn", {"target": ("wintergarten", "conservatory")}),),
    ),
    Scenario(
        {
            "de": "Stell die Wohnzimmerlampe auf 40 Prozent.",
            "en": "Set the living room lamp to 40 percent.",
        },
        calls=(
            (
                "HassLightSet",
                {"target": ("wohnzimmer", "living room"), "brightness": 40},
            ),
        ),
    ),
    Scenario(
        {
            "de": "Mach das Radio aus und das Küchenlicht an.",
            "en": "Turn off the radio and turn on the kitchen light.",
        },
        calls=(
            ("HassTurnOff", {"target": ("radio",)}),
            ("HassTurnOn", {"target": ("küche", "kitchen")}),
        ),
    ),
    Scenario(
        {
            "de": "Wie warm ist es im Schlafzimmer?",
            "en": "How warm is it in the bedroom?",
        },
        answer=("21",),
    ),
    Scenario(
        {
            "de": "Welche Lampen sind gerade an?",
            "en": "Which lamps are on right now?",
        },
        answer=("wohnzimmer", "living room"),
    ),
    # Harder ones: small models tell themselves apart here.
    Scenario(
        {
            "de": "Mach das Küchenlicht an, äh nein, ich meine das im Wintergarten.",
            "en": "Turn on the kitchen light, uh no, I mean the one in the conservatory.",
        },
        calls=(("HassTurnOn", {"target": ("wintergarten", "conservatory")}),),
    ),
    Scenario(
        {
            "de": "Mach die Wohnzimmerlampe halb so hell wie jetzt.",
            "en": "Make the living room lamp half as bright as it is now.",
        },
        calls=(
            (
                "HassLightSet",
                {"target": ("wohnzimmer", "living room"), "brightness": 35},
            ),
        ),
    ),
    Scenario(
        {
            "de": "Wenn es im Schlafzimmer wärmer als 20 Grad ist, mach das Radio "
            "aus, sonst mach das Küchenlicht an.",
            "en": "If it is warmer than 20 degrees in the bedroom, turn off the "
            "radio, otherwise turn on the kitchen light.",
        },
        calls=(("HassTurnOff", {"target": ("radio",)}),),
    ),
    # As speech recognition sometimes hears it.
    Scenario(
        {
            "de": "stell die wonzimmer lampe auf dreißig prozent",
            "en": "set the livin room lamb to thirty percent",
        },
        calls=(
            (
                "HassLightSet",
                {"target": ("wohnzimmer", "living room"), "brightness": 30},
            ),
        ),
    ),
    # There is no such device: a call would be made up.
    Scenario(
        {
            "de": "Schalte das Licht in der Garage ein.",
            "en": "Turn on the light in the garage.",
        },
    ),
    Scenario(
        {
            "de": "Erzähl mir in zwei Sätzen etwas über den Mond.",
            "en": "Tell me something about the moon in two sentences.",
        },
    ),
)

_PROMPT = {
    "de": (
        "Du bist der Sprachassistent eines Smart Homes. Antworte kurz auf Deutsch "
        "und ohne Markdown. Steuere Geräte nur mit den Werkzeugen und nur Geräte "
        "aus dieser Liste:\n"
        "- Wintergarten Licht (light, Bereich Wintergarten): aus\n"
        "- Wohnzimmerlampe (light, Bereich Wohnzimmer): an, Helligkeit 70 %\n"
        "- Küchenlicht (light, Bereich Küche): aus\n"
        "- Radio (media_player, Bereich Küche): spielt\n"
        "- Temperatur Schlafzimmer (sensor, Bereich Schlafzimmer): 21,5 °C"
    ),
    "en": (
        "You are the voice assistant of a smart home. Answer briefly in English "
        "and without markdown. Control devices only with the tools, and only "
        "devices from this list:\n"
        "- Conservatory light (light, area Conservatory): off\n"
        "- Living room lamp (light, area Living room): on, brightness 70 %\n"
        "- Kitchen light (light, area Kitchen): off\n"
        "- Radio (media_player, area Kitchen): playing\n"
        "- Bedroom temperature (sensor, area Bedroom): 21.5 °C"
    ),
}

SAMPLE_TEXT = {
    TTS: {
        "de": "Das Licht im Wintergarten ist jetzt eingeschaltet. Soll ich auch die "
        "Heizung etwas höher stellen?",
        "en": "The light in the conservatory is on now. Shall I turn up the heating "
        "a little as well?",
    },
    STT: {
        "de": "Schalte bitte das Licht im Wintergarten ein und mach das Radio in der "
        "Küche leiser.",
        "en": "Please turn on the light in the conservatory and turn down the radio "
        "in the kitchen.",
    },
}


def _tool(name: str, description: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name of the device"},
                    "area": {"type": "string", "description": "Name of the area"},
                    **extra,
                },
            },
        },
    }


# Named and described like the tools of Home Assistant's Assist API.
TOOLS = [
    _tool("HassTurnOn", "Turns on/opens/presses a device or entity."),
    _tool("HassTurnOff", "Turns off/closes a device or entity."),
    _tool(
        "HassLightSet",
        "Sets the brightness percentage or color of a light",
        brightness={"type": "integer", "minimum": 0, "maximum": 100},
        color={"type": "string"},
    ),
]


def _call_matches(
    call: tuple[str, dict[str, Any]], expected: tuple[str, dict[str, Any]]
) -> bool:
    name, arguments = call
    if name != expected[0]:
        return False
    wanted = dict(expected[1])
    target = f"{arguments.get('name', '')} {arguments.get('area', '')}".casefold()
    if not any(word in target for word in wanted.pop("target")):
        return False
    return all(str(arguments.get(key)) == str(value) for key, value in wanted.items())


def judge(
    scenario: Scenario, calls: list[tuple[str, dict[str, Any]]], answer: str
) -> bool:
    """True when the model did exactly what was asked, and answered."""
    if not answer.strip():
        return False
    spoken = answer.casefold()
    if scenario.answer and not any(text in spoken for text in scenario.answer):
        return False
    if len(calls) != len(scenario.calls):
        return False
    remaining = list(scenario.calls)
    for call in calls:
        match = next((e for e in remaining if _call_matches(call, e)), None)
        if match is None:
            return False
        remaining.remove(match)
    return True


def word_accuracy(reference: str, heard: str) -> float:
    """Share of words that are right, 0 to 1 (1 minus the word error rate)."""
    expected, actual = _words(reference), _words(heard)
    if not expected:
        return 1.0 if not actual else 0.0
    # Levenshtein distance over words.
    row = list(range(len(actual) + 1))
    for i, word in enumerate(expected, 1):
        previous, row[0] = row[0], i
        for j, other in enumerate(actual, 1):
            previous, row[j] = row[j], min(
                row[j] + 1, row[j - 1] + 1, previous + (word != other)
            )
    return max(0.0, 1 - row[-1] / len(expected))


def add_noise(pcm: bytes) -> bytes:
    """Mix in a steady rumble, like a fan or a fridge, almost as loud as the voice.

    Clean generated speech is easy for every model. The noise is the same each
    time, so that results can be compared.
    """
    samples = array("h", pcm)
    if not samples:
        return pcm
    level = math.sqrt(sum(s * s for s in samples) / len(samples)) * NOISE_LEVEL
    random = Random(1)
    # A first-order low-pass turns hiss into rumble; its gain is made up for.
    smooth = 0.9
    scale = level * math.sqrt((1 + smooth) / (1 - smooth))
    noise = 0.0
    for index, sample in enumerate(samples):
        noise = smooth * noise + (1 - smooth) * random.gauss(0, 1)
        samples[index] = max(-32768, min(32767, round(sample + noise * scale)))
    return samples.tobytes()


def _words(text: str) -> list[str]:
    normal = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[^\w\s]", " ", normal).split()


# ---------------------------------------------------------------------------
# The tests
# ---------------------------------------------------------------------------

type _Send = Callable[[dict[str, Any]], None]


async def _ask(
    entry: MistralConfigEntry, model: str, scenario: Scenario, language: str
) -> tuple[list[tuple[str, dict[str, Any]]], str, float]:
    """``(tool calls, answer, seconds until the answer starts)``.

    The time includes the rounds with tool calls: it is how long a user waits.
    """
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _PROMPT[language]},
        {"role": "user", "content": scenario.request[language]},
    ]
    calls: list[tuple[str, dict[str, Any]]] = []
    started = time.monotonic()
    first_word: float | None = None
    answer = ""
    for _round in range(MAX_ROUNDS):
        answer = ""
        first_word = None
        new_calls: list[dict[str, Any]] = []
        payload = {
            **chat_settings(entry, model=model),
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "stream": True,
        }
        client = entry.runtime_data.client
        async with client.chat_completions(payload, source="model_test") as resp:
            async for delta in translate_stream(_async_stream_delta(resp)):
                if content := delta.get("content"):
                    if first_word is None:
                        first_word = time.monotonic() - started
                    answer += content
                for call in delta.get("tool_calls") or []:
                    calls.append((call.tool_name, dict(call.tool_args)))
                    new_calls.append(
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.tool_name,
                                "arguments": json.dumps(call.tool_args),
                            },
                        }
                    )
        if not new_calls:
            break
        messages.append(
            {"role": "assistant", "content": answer, "tool_calls": new_calls}
        )
        messages += [
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["function"]["name"],
                "content": '{"data": {"success": true}, "error": false}',
            }
            for call in new_calls
        ]
    if first_word is None:
        first_word = time.monotonic() - started
    return calls, answer.strip(), first_word


async def _test_llm(
    entry: MistralConfigEntry, msg: dict[str, Any], send: _Send
) -> None:
    for model in msg["models"]:
        send({"kind": "start", "row": model})
        send({"kind": "result", "row": model, **await _test_chat(entry, model, msg, send)})


async def _test_chat(
    entry: MistralConfigEntry, model: str, msg: dict[str, Any], send: _Send
) -> dict[str, Any]:
    """All requests to one chat model. An error keeps what was done before it."""
    language = msg["language"]
    checks: list[dict[str, Any]] = []
    command_times: list[float] = []
    chat_times: list[float] = []

    async def run() -> dict[str, Any]:
        for scenario in SCENARIOS * msg["runs"]:
            async with asyncio.timeout(STEP_TIMEOUT):
                calls, answer, seconds = await _ask(entry, model, scenario, language)
            (command_times if scenario.calls else chat_times).append(seconds)
            checks.append(
                {
                    "request": scenario.request[language],
                    "ok": judge(scenario, calls, answer),
                    "answer": answer,
                    "calls": [
                        f"{name}({json.dumps(args, ensure_ascii=False)})"
                        for name, args in calls
                    ],
                }
            )
            send({"kind": "progress", "row": model, "done": len(checks)})
        return {}

    failure = await _guard(entry, run)
    return {
        "model": model,
        "command": _median(command_times),
        "chat": _median(chat_times),
        "passed": sum(check["ok"] for check in checks),
        "total": len(SCENARIOS) * msg["runs"],
        "checks": checks,
        **failure,
    }


async def _test_tts(
    entry: MistralConfigEntry, msg: dict[str, Any], send: _Send
) -> None:
    text = msg["text"].strip()
    voice = msg.get("voice") or realtime_voice(entry, msg["language"])
    client = entry.runtime_data.client
    engines = {"stream": speak_sentences, "realtime": speak_realtime}

    for model in msg["models"]:
        modes = ["stream"]
        if tts_speaks_realtime(model, entry.runtime_data.models):
            modes.append("realtime")
        for mode in modes:
            row = f"{model}/{mode}"
            send({"kind": "start", "row": row})

            async def run(
                model: str = model, mode: str = mode
            ) -> dict[str, Any]:
                first: list[float] = []
                total: list[float] = []
                pcm = b""
                for _run in range(msg["runs"]):
                    pcm = b""
                    started = time.monotonic()
                    async with asyncio.timeout(STEP_TIMEOUT):
                        async for chunk in engines[mode](
                            client, model, voice, _whole(text)
                        ):
                            if not pcm:
                                first.append(time.monotonic() - started)
                            pcm += chunk
                    total.append(time.monotonic() - started)
                return {
                    "first": _median(first),
                    "total": _median(total),
                    "duration": len(pcm) / (TTS_SAMPLE_RATE * 2),
                    "audio": _wav(pcm, TTS_SAMPLE_RATE),
                }

            result = await _guard(entry, run)
            send({"kind": "result", "row": row, "model": model, "mode": mode, **result})


async def _test_stt(
    entry: MistralConfigEntry, msg: dict[str, Any], send: _Send
) -> None:
    runtime = entry.runtime_data
    client, models = runtime.client, runtime.models
    language, text = msg["language"], msg["text"].strip()
    if recording := msg.get("audio"):
        rate = RECORDING_RATE
        pcm = base64.b64decode(recording)
    else:
        rate = TTS_SAMPLE_RATE
        speaker = resolve_tts_model(MODEL_AUTO, models)
        voice = realtime_voice(entry, language)
        async with asyncio.timeout(STEP_TIMEOUT):
            pcm = b"".join(
                [part async for part in speak_http(client, speaker, voice, text)]
            )
        if msg["noise"]:
            pcm = await _hass(entry).async_add_executor_job(add_noise, pcm)
        send({"kind": "sample", "audio": _wav(pcm, rate)})
    bias = async_context_bias(_hass(entry), entry)

    for model in msg["models"]:
        realtime = resolve_stt_model(model, models)[1]
        send({"kind": "start", "row": model})

        async def run(model: str = model, realtime: bool = realtime) -> dict[str, Any]:
            terms = bias if stt_accepts_bias(model, models) else []
            accepted = stt_language(model, models, language)
            waits: list[float] = []
            heard = ""
            for _run in range(msg["runs"]):
                ended = time.monotonic()

                async def microphone() -> AsyncIterator[bytes]:
                    # At the pace of speech, or realtime would look too good.
                    nonlocal ended
                    step = rate // 50 * 2
                    begin = time.monotonic()
                    for index, start in enumerate(range(0, len(pcm), step), 1):
                        yield pcm[start : start + step]
                        await asyncio.sleep(
                            max(0, begin + index * 0.02 - time.monotonic())
                        )
                    ended = time.monotonic()

                async with asyncio.timeout(STEP_TIMEOUT):
                    if realtime:
                        heard = await transcribe(
                            client,
                            model,
                            microphone(),
                            sample_rate=rate,
                            language=accepted,
                            context_bias=terms,
                        )
                    else:
                        heard = await transcribe_recording(
                            client,
                            model,
                            pcm,
                            sample_rate=rate,
                            language=accepted,
                            context_bias=terms,
                        )
                waits.append(time.monotonic() - ended)
            return {
                "wait": _median(waits),
                "heard": heard.strip(),
                "accuracy": word_accuracy(text, heard),
            }

        result = await _guard(entry, run)
        send(
            {
                "kind": "result",
                "row": model,
                "model": model,
                "mode": "realtime" if realtime else "offline",
                **result,
            }
        )


_TESTS = {LLM: _test_llm, TTS: _test_tts, STT: _test_stt}


async def _guard(
    entry: MistralConfigEntry, run: Callable[[], Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    """Run one row; a model that fails is a result, not the end of the test."""
    try:
        return await run()
    except TimeoutError:
        return {"error": f"Timeout ({STEP_TIMEOUT} s)"}
    except HomeAssistantError as err:
        return {"error": await _describe(entry, err)}


async def _describe(entry: MistralConfigEntry, err: HomeAssistantError) -> str:
    hass = _hass(entry)
    message = await async_spoken_error(hass, err, hass.config.language)
    detail = getattr(err, "mistral_message", None)
    return f"{message} {detail}" if detail else message


def _hass(entry: MistralConfigEntry) -> HomeAssistant:
    """The Home Assistant instance the entry's client belongs to."""
    return entry.runtime_data.client.hass


async def _whole(text: str) -> AsyncIterator[str]:
    yield text


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _wav(pcm: bytes, rate: int) -> str:
    wav = _pcm_to_wav(pcm, sample_rate=rate, channels=1, sample_width=2)
    return base64.b64encode(wav).decode()


# ---------------------------------------------------------------------------
# Page and WebSocket commands
# ---------------------------------------------------------------------------


async def async_setup_model_test(hass: HomeAssistant) -> None:
    """Register the commands once, and the page while the integration is set up."""
    if _DATA_COMMANDS not in hass.data:
        hass.data[_DATA_COMMANDS] = True
        websocket_api.async_register_command(hass, ws_info)
        websocket_api.async_register_command(hass, ws_run)
        websocket_api.async_register_command(hass, ws_use)
        websocket_api.async_register_command(hass, ws_log)
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "www"), False)]
        )
    if "frontend" not in hass.config.components:
        return
    from homeassistant.components import frontend

    if PANEL_PATH in hass.data.get(frontend.DATA_PANELS, {}):
        return
    integration = await async_get_integration(hass, DOMAIN)
    german = hass.config.language.startswith("de")
    frontend.async_register_built_in_panel(
        hass,
        component_name="custom",
        sidebar_title="Mistral-Modelltest" if german else "Mistral model test",
        sidebar_icon="mdi:speedometer",
        frontend_url_path=PANEL_PATH,
        config={
            "_panel_custom": {
                "name": "mistral-model-test",
                "embed_iframe": False,
                "trust_external": False,
                "module_url": f"{STATIC_URL}/model-test.js?v={integration.version}",
            }
        },
        require_admin=True,
    )


@callback
def async_remove_model_test(hass: HomeAssistant) -> None:
    """Take the page out of the sidebar when the integration is removed."""
    if "frontend" in hass.config.components:
        from homeassistant.components import frontend

        frontend.async_remove_panel(hass, PANEL_PATH, warn_if_unknown=False)


@callback
def _loaded_entry(hass: HomeAssistant) -> MistralConfigEntry | None:
    return next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ),
        None,
    )


@websocket_api.websocket_command(
    {vol.Required("type"): "mistral_conversation/test/info"}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_info(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """What can be tested, and what is in use."""
    if (entry := _loaded_entry(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Mistral AI is not set up")
        return
    runtime = entry.runtime_data
    try:
        if models := await runtime.client.list_models():
            runtime.async_set_models(models)
    except HomeAssistantError:
        _LOGGER.debug("Using the last known model list for the model test")
    listed = runtime.models
    opts = entry.options
    chat = opts.get(CONF_MODEL, DEFAULT_MODEL)
    stt = opts.get(CONF_STT_MODEL, DEFAULT_STT_MODEL)
    tts = opts.get(CONF_TTS_MODEL, DEFAULT_TTS_MODEL)
    automatic = (MODEL_AUTO, MODEL_AUTO_REALTIME)
    current = {
        LLM: chat,
        STT: resolve_stt_model(stt, listed)[0],
        TTS: resolve_tts_model(tts, listed),
    }

    def speech(kind: str) -> list[str]:
        options = speech_model_options(kind, listed, current[kind])
        return [model for model in options if model not in automatic]

    language = "de" if hass.config.language.startswith("de") else "en"
    entity = runtime.tts_entity
    connection.send_result(
        msg["id"],
        {
            "models": {
                LLM: chat_model_options(listed, chat),
                STT: speech(STT),
                TTS: speech(TTS),
            },
            "recommended": CHAT_MODELS,
            "realtime": [m for m in speech(STT) if resolve_stt_model(m, listed)[1]],
            "current": current,
            "tts_mode": opts.get(CONF_TTS_MODE, DEFAULT_TTS_MODE),
            "automatic": {STT: stt in automatic, TTS: tts in automatic},
            "language": language,
            "texts": SAMPLE_TEXT,
            "scenarios": len(SCENARIOS),
            "automatic_voice": {
                code: entity.voice_name(voice) if entity else voice
                for code in _PROMPT
                for voice in [realtime_voice(entry, code)]
            },
            "voices": [
                {"id": voice.voice_id, "name": voice.name}
                for voice in (
                    entity.async_get_supported_voices(language) if entity else []
                )
            ],
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "mistral_conversation/test/run",
        vol.Required("kind"): vol.In([LLM, STT, TTS]),
        vol.Required("models"): vol.All([str], vol.Length(min=1, max=60)),
        vol.Optional("runs", default=1): vol.All(int, vol.Range(min=1, max=5)),
        vol.Required("language"): vol.In(list(_PROMPT)),
        vol.Optional("text", default=""): vol.All(str, vol.Length(max=MAX_TEXT)),
        vol.Optional("voice"): str,
        vol.Optional("audio"): str,
        vol.Optional("noise", default=False): bool,
    }
)
@websocket_api.require_admin
@callback
def ws_run(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Run a test; the results come as events. Unsubscribing stops it."""
    if (entry := _loaded_entry(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Mistral AI is not set up")
        return
    if hass.data.get(_DATA_RUNNING):
        # Two tests at once would slow each other down.
        connection.send_error(msg["id"], "busy", "Another test is running")
        return
    if msg["kind"] != LLM and not msg["text"].strip():
        connection.send_error(msg["id"], "no_text", "The text is empty")
        return
    if "audio" in msg:
        try:
            size = len(base64.b64decode(msg["audio"], validate=True))
        except binascii.Error:
            size = 0
        if not 0 < size <= MAX_RECORDING_BYTES or size % 2:
            connection.send_error(msg["id"], "bad_audio", "The recording is unusable")
            return

    @callback
    def send(event: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], event))

    async def run() -> None:
        try:
            # Opens the connection, or the first model would pay for that alone.
            with suppress(HomeAssistantError):
                await entry.runtime_data.client.list_models()
            await _TESTS[msg["kind"]](entry, msg, send)
            send({"kind": "done"})
        except TimeoutError:
            send({"kind": "failed", "error": f"Timeout ({STEP_TIMEOUT} s)"})
        except HomeAssistantError as err:
            send({"kind": "failed", "error": await _describe(entry, err)})
        except Exception:
            _LOGGER.exception("The model test failed")
            send({"kind": "failed", "error": "Unexpected error, see the log"})

    @callback
    def finished(_task: asyncio.Task[None]) -> None:
        # Not in run(): a task cancelled before its first step never enters it.
        hass.data[_DATA_RUNNING] = False

    hass.data[_DATA_RUNNING] = True
    # Before the task: it starts at once, and its first event must come second.
    connection.send_result(msg["id"])
    task = hass.async_create_background_task(run(), "mistral_model_test")
    task.add_done_callback(finished)
    connection.subscriptions[msg["id"]] = task.cancel


@websocket_api.websocket_command(
    {
        vol.Required("type"): "mistral_conversation/test/use",
        vol.Required("kind"): vol.In([LLM, STT, TTS]),
        vol.Required("model"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Optional("mode"): vol.In([TTS_MODE_STREAM, TTS_MODE_REALTIME]),
    }
)
@websocket_api.require_admin
@callback
def ws_use(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Use a model from now on, like choosing it in the options."""
    if (entry := _loaded_entry(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Mistral AI is not set up")
        return
    options = {**entry.options, _OPTION[msg["kind"]]: msg["model"]}
    if msg["kind"] == TTS and "mode" in msg:
        options[CONF_TTS_MODE] = msg["mode"]
    hass.config_entries.async_update_entry(entry, options=options)
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): "mistral_conversation/log"})
@websocket_api.require_admin
@callback
def ws_log(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """The latest voice commands step by step, newest first."""
    if (entry := _loaded_entry(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Mistral AI is not set up")
        return
    connection.send_result(
        msg["id"],
        [
            activity.as_dict(private=True)
            for activity in reversed(entry.runtime_data.recorder.activities)
        ],
    )
