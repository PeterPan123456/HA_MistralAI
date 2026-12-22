"""The model test page: judging, measuring and its WebSocket commands."""
from __future__ import annotations

import base64
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mistral_conversation import model_test
from custom_components.mistral_conversation.const import DOMAIN
from custom_components.mistral_conversation.model_test import (
    SAMPLE_TEXT,
    SCENARIOS,
    judge,
    word_accuracy,
)

from .fake_mistral import STT_OFFLINE, STT_REALTIME, TTS, FakeMistral
from .test_realtime import mistral, setup  # noqa: F401 - fixtures

LIGHT, BRIGHTNESS, TWO, STATE, LAMPS, *_HARDER, UNKNOWN, _CHAT = SCENARIOS
GOOD = [
    ("HassTurnOn", {"name": "Wintergarten Licht"}),
    "Das Licht ist an.",
    ("HassLightSet", {"name": "Wohnzimmerlampe", "brightness": 40}),
    "Erledigt.",
    ("HassTurnOff", {"name": "Radio"}),
    ("HassTurnOn", {"area": "Küche"}),
    "Erledigt.",
    "Es sind 21,5 Grad.",
    "Die Wohnzimmerlampe.",
    ("HassTurnOn", {"area": "Wintergarten"}),
    "Erledigt.",
    ("HassLightSet", {"name": "Wohnzimmerlampe", "brightness": 35}),
    "Erledigt.",
    ("HassTurnOff", {"name": "Radio"}),
    "Erledigt.",
    ("HassLightSet", {"name": "Wohnzimmerlampe", "brightness": 30}),
    "Erledigt.",
    "Dieses Gerät gibt es nicht.",
    "Der Mond ist rund.",
]


@pytest.mark.parametrize(
    ("scenario", "calls", "answer", "ok"),
    [
        (LIGHT, [("HassTurnOn", {"area": "Wintergarten"})], "An.", True),
        (LIGHT, [("HassTurnOn", {"name": "Conservatory light"})], "On.", True),
        (LIGHT, [("HassTurnOn", {"area": "Küche"})], "An.", False),
        (LIGHT, [("HassTurnOff", {"area": "Wintergarten"})], "Aus.", False),
        (LIGHT, [("HassTurnOn", {"area": "Wintergarten"})], "", False),
        (LIGHT, [], "Das Licht ist an.", False),
        (LIGHT, [("HassTurnOn", {"area": "Wintergarten"})] * 2, "An.", False),
        (BRIGHTNESS, [("HassLightSet", {"name": "Wohnzimmerlampe", "brightness": "40"})], "Ja.", True),
        (BRIGHTNESS, [("HassLightSet", {"name": "Wohnzimmerlampe", "brightness": 4})], "Ja.", False),
        (TWO, [("HassTurnOn", {"name": "Küchenlicht"}), ("HassTurnOff", {"name": "Radio"})], "Ja.", True),
        (STATE, [], "Es sind 21,5 °C.", True),
        (STATE, [], "Das weiß ich nicht.", False),
        (LAMPS, [], "Nur die im Wohnzimmer.", True),
        (LAMPS, [], "Keine.", False),
        (UNKNOWN, [], "Das gibt es nicht.", True),
        (UNKNOWN, [("HassTurnOn", {"area": "Garage"})], "An.", False),
    ],
)
def test_judge(scenario, calls, answer, ok) -> None:
    assert judge(scenario, calls, answer) is ok


@pytest.mark.parametrize(
    ("reference", "heard", "accuracy"),
    [
        ("Licht an, bitte!", "licht an bitte", 1),
        ("eins zwei drei vier", "eins zwei vier", 0.75),
        ("eins zwei", "eins zwo", 0.5),
        ("eins", "ganz viele andere Worte", 0),
        ("", "", 1),
        ("", "etwas", 0),
    ],
)
def test_word_accuracy(reference, heard, accuracy) -> None:
    assert word_accuracy(reference, heard) == accuracy


@pytest.fixture
async def page(hass: HomeAssistant, setup, hass_ws_client):  # noqa: F811
    """A function that runs a command and returns the answer or the events."""
    entry = await setup(stt_use_home_names=False)
    client = await hass_ws_client()

    async def call(command: str, /, **fields):
        await client.send_json_auto_id(
            {"type": f"mistral_conversation/test/{command}", **fields}
        )
        answer = await client.receive_json()
        if command != "run" or not answer["success"]:
            return answer
        events = []
        while not events or events[-1]["kind"] not in ("done", "failed"):
            events.append((await client.receive_json())["event"])
        return events

    call.entry = entry
    call.client = client
    return call


async def test_info(page) -> None:
    result = (await page("info"))["result"]
    assert result["models"]["llm"][0] == "ministral-8b-latest"
    assert TTS in result["models"]["tts"]
    assert not {"auto", "auto_realtime"} & set(result["models"]["stt"])
    assert result["realtime"] == [STT_REALTIME, "voxtral-mini-transcribe-realtime-3-0"]
    assert result["current"]["stt"] == STT_OFFLINE
    assert result["automatic"] == {"stt": True, "tts": True}
    assert result["automatic_voice"]["de"] == "Heidi"
    assert result["voices"] == [{"id": "voice_481", "name": "Heidi (German)"}]


async def test_chat_models(page, mistral: FakeMistral) -> None:  # noqa: F811
    mistral.replies = list(GOOD)
    events = await page("run", kind="llm", models=["ministral-8b-latest"], language="de")
    result = events[-2]
    assert events[0] == {"kind": "start", "row": "ministral-8b-latest"}
    assert result["kind"] == "result"
    assert (result["passed"], result["total"]) == (11, 11)
    assert 0 < result["command"] < 5
    assert 0 < result["chat"] < 5
    # Two rounds of calls: turn off, then turn on.
    assert result["checks"][2]["calls"] == [
        'HassTurnOff({"name": "Radio"})',
        'HassTurnOn({"area": "Küche"})',
    ]
    roles = [message["role"] for message in mistral.chats[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]


async def test_a_failing_model_does_not_end_the_test(
    page, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.refuse_speech = "Hallo"
    events = await page(
        "run", kind="tts", models=[TTS, "voxtral-mini-tts-9"], language="de", text="Hallo du da."
    )
    results = [event for event in events if event["kind"] == "result"]
    assert [event["row"] for event in results] == [
        f"{TTS}/stream",
        f"{TTS}/realtime",
        "voxtral-mini-tts-9/stream",
        "voxtral-mini-tts-9/realtime",
    ]
    # Mistral's own words tell what is wrong with the model or the voice.
    assert results[0]["error"].endswith("no")
    assert "error" not in results[1]
    assert events[-1] == {"kind": "done"}


async def test_speech_can_be_played(page, mistral: FakeMistral) -> None:  # noqa: F811
    events = await page(
        "run", kind="tts", models=[TTS], runs=3, language="de", text="Hallo du da.", voice="mine"
    )
    result = events[1]
    wav = base64.b64decode(result["audio"])
    assert wav[:4] == b"RIFF"
    assert result["duration"] == (len(wav) - 44) / 48000
    assert result["first"] <= result["total"]
    assert [r["voice_id"] for r in mistral.speech_requests] == ["mine"] * 3


async def test_transcription_of_a_generated_sentence(
    page, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.words = ["Schalte", " bitte", " das", " Licht"]
    events = await page(
        "run", kind="stt", models=[STT_OFFLINE, STT_REALTIME], language="de",
        text="Schalte bitte das Licht an",
    )  # fmt: skip
    assert events[0]["kind"] == "sample"
    offline, realtime = (e for e in events if e["kind"] == "result")
    assert offline["mode"] == "offline"
    assert offline["heard"] == f"batch {STT_OFFLINE}"
    assert realtime["mode"] == "realtime"
    assert realtime["accuracy"] == 0.8


async def test_transcription_of_a_recording(page, mistral: FakeMistral) -> None:  # noqa: F811
    recording = base64.b64encode(b"\x01\x00" * 1600).decode()
    events = await page(
        "run", kind="stt", models=[STT_REALTIME], language="de", text="Turn on", audio=recording
    )
    assert [event["kind"] for event in events] == ["start", "result", "done"]
    assert mistral.stt_audio == b"\x01\x00" * 1600
    assert mistral.stt_sessions[0]["audio_format"]["sample_rate"] == 16000
    assert not mistral.speech_requests


async def test_the_sample_can_fail(page, mistral: FakeMistral) -> None:  # noqa: F811
    mistral.refuse_speech = "Hallo"
    events = await page("run", kind="stt", models=[STT_OFFLINE], language="de", text="Hallo")
    assert events[-1]["kind"] == "failed"


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"kind": "tts", "text": " "}, "no_text"),
        ({"kind": "stt", "text": "a", "audio": "%"}, "bad_audio"),
        ({"kind": "stt", "text": "a", "audio": "AAAA"}, "bad_audio"),
        ({"kind": "llm", "models": []}, "invalid_format"),
        ({"kind": "llm", "runs": 9}, "invalid_format"),
    ],
)
async def test_unusable_requests(page, fields, code) -> None:
    answer = await page("run", **{"models": ["m"], "language": "de", **fields})
    assert answer["error"]["code"] == code


async def test_one_test_at_a_time_and_it_can_be_stopped(
    hass: HomeAssistant, page, mistral: FakeMistral  # noqa: F811
) -> None:
    client = page.client
    mistral.reply_delay = 0.2
    run = {
        "type": "mistral_conversation/test/run",
        "kind": "llm",
        "models": ["ministral-8b-latest"],
        "language": "de",
    }
    await client.send_json_auto_id(run)
    started = await client.receive_json()
    assert (await client.receive_json())["event"]["kind"] == "start"
    await client.send_json_auto_id(run)
    assert (await client.receive_json())["error"]["code"] == "busy"
    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": started["id"]}
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not hass.data[model_test._DATA_RUNNING]


async def test_use_a_model(hass: HomeAssistant, page) -> None:
    assert (await page("use", kind="stt", model=STT_REALTIME))["success"]
    await hass.async_block_till_done()
    assert page.entry.options["stt_model"] == STT_REALTIME
    # The other options stay.
    assert page.entry.options["stt_use_home_names"] is False


async def test_use_a_speech_mode(hass: HomeAssistant, page) -> None:
    assert (await page("use", kind="tts", model=TTS, mode="realtime"))["success"]
    await hass.async_block_till_done()
    assert page.entry.options["tts_model"] == TTS
    assert page.entry.options["tts_mode"] == "realtime"


async def test_noise(page, mistral: FakeMistral) -> None:  # noqa: F811
    run = {"kind": "stt", "models": [STT_OFFLINE], "language": "de", "text": "Hallo"}
    clean = (await page("run", **run))[0]["audio"]
    noisy = (await page("run", **run, noise=True))[0]["audio"]
    assert len(noisy) == len(clean)
    assert noisy != clean
    voice = b"\x00\x10\x00\xf0" * 5000
    assert model_test.add_noise(voice) == model_test.add_noise(voice) != voice
    assert model_test.add_noise(b"") == b""


async def test_only_admins(hass: HomeAssistant, page, hass_admin_user) -> None:
    hass_admin_user.groups = []
    for command, fields in (
        ("info", {}),
        ("run", {"kind": "llm", "models": ["m"], "language": "de"}),
        ("use", {"kind": "llm", "model": "m"}),
    ):
        assert (await page(command, **fields))["error"]["code"] == "unauthorized"


async def test_not_loaded(hass: HomeAssistant, page) -> None:
    await hass.config_entries.async_unload(page.entry.entry_id)
    for command, fields in (
        ("info", {}),
        ("run", {"kind": "llm", "models": ["m"], "language": "de"}),
        ("use", {"kind": "llm", "model": "m"}),
    ):
        assert (await page(command, **fields))["error"]["code"] == "not_loaded"


async def test_page_comes_and_goes_with_the_integration(
    hass: HomeAssistant, setup, hass_client  # noqa: F811
) -> None:
    from homeassistant.components import frontend

    hass.config.components.add("frontend")
    with patch.object(hass.config, "language", "de"):
        entry = await setup()
    panel = hass.data[frontend.DATA_PANELS][model_test.PANEL_PATH]
    assert panel.sidebar_title == "Mistral-Modelltest"
    assert panel.require_admin
    url = panel.config["_panel_custom"]["module_url"]
    response = await (await hass_client()).get(url)
    assert response.status == 200
    assert "mistral-model-test" in await response.text()

    # A reload does not register it twice.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.config_entries.async_remove(entry.entry_id)
    assert model_test.PANEL_PATH not in hass.data[frontend.DATA_PANELS]


def test_sample_texts_exist_for_every_language() -> None:
    for texts in SAMPLE_TEXT.values():
        assert set(texts) == set(model_test._PROMPT)
    for scenario in SCENARIOS:
        assert set(scenario.request) == set(model_test._PROMPT)
    assert DOMAIN in model_test.STATIC_URL
