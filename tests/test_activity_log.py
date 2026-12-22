"""The step-by-step log of voice commands."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from custom_components.mistral_conversation import _trace
from custom_components.mistral_conversation import conversation as conversation_module
from custom_components.mistral_conversation._trace import Recorder, shorten
from custom_components.mistral_conversation.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .fake_mistral import FakeMistral
from .test_realtime import _speak, _transcribe, mistral, setup  # noqa: F401 - fixtures

AGENT = "conversation.mistral_ai_conversation"
LOGGER = "custom_components.mistral_conversation"


async def _ask(hass: HomeAssistant, text: str = "Play something") -> str:
    result = await conversation.async_converse(
        hass, text, None, Context(), "en", agent_id=AGENT
    )
    return result.response.speech["plain"]["speech"]


def _messages(activity: _trace.Activity) -> str:
    return "\n".join(step["message"] for step in activity.steps)


class _Tool(llm.Tool):
    """A tool that takes its time, or fails."""

    name = "play"
    description = "Play music"
    integration = "test"

    def __init__(self, seconds: float = 0, error: str = "") -> None:
        self.seconds = seconds
        self.error = error

    async def async_call(self, hass, tool_input, llm_context) -> Any:
        await asyncio.sleep(self.seconds)
        if self.error:
            raise HomeAssistantError(self.error)
        if hasattr(llm, "ToolResult"):
            return llm.ToolResult(data={"playing": "Queen"})
        return {"playing": "Queen"}


class _API(llm.API):
    def __init__(self, hass: HomeAssistant, *tools: llm.Tool) -> None:
        super().__init__(hass=hass, id="music", name="Music")
        # Not on the instance: the base class has slots on some versions.
        _API.tools = list(tools)

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(self, "", llm_context, list(_API.tools))


async def test_a_turn_is_logged_with_its_times(
    hass: HomeAssistant, setup, mistral: FakeMistral, caplog  # noqa: F811
) -> None:
    entry = await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool(seconds=0.2)))
    mistral.replies = [("play", {"media": "Queen"}), "Playing Queen."]
    with caplog.at_level(logging.DEBUG, LOGGER):
        assert await _ask(hass) == "Playing Queen."

    turn = entry.runtime_data.recorder.activities[-1]
    assert (turn.kind, turn.text, turn.reply) == (
        "conversation",
        "Play something",
        "Playing Queen.",
    )
    assert turn.times["tools"] >= 0.2
    assert turn.times["model"] < turn.seconds
    log = _messages(turn)
    for expected in (
        "Request in en: Play something",
        "1 tools (play)",
        "Asking ministral-8b-latest: 3 messages, 1 tools, temperature 0.7",
        "Mistral POST /chat/completions (model=ministral-8b-latest): HTTP 200",
        'Tool call play {"media": "Queen"}',
        "Tool play answered after 0.2",
        '"playing": "Queen"',
        "First word after",
        "Reply: Playing Queen.",
        "Finished conversation in",
    ):
        assert expected in log
    # The same lines are in Home Assistant's log, with the id of the turn.
    assert f"[{turn.id} +" in caplog.text
    assert "Tool play answered" in caplog.text


async def test_a_failing_tool_is_a_warning(
    hass: HomeAssistant, setup, mistral: FakeMistral, caplog  # noqa: F811
) -> None:
    """Without debug logging too: the model only says that it did not work."""
    entry = await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool(error="Player does not shuffle")))
    mistral.replies = [("play", {}), "That did not work."]
    caplog.set_level(logging.WARNING, LOGGER)
    await _ask(hass)
    warning = next(r for r in caplog.records if "Tool play failed" in r.message)
    assert warning.levelno == logging.WARNING
    assert "Player does not shuffle" in warning.message
    assert "Player does not shuffle" in _messages(
        entry.runtime_data.recorder.activities[-1]
    )


async def test_a_slow_tool_is_a_warning(
    hass: HomeAssistant, setup, mistral: FakeMistral, caplog  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool(seconds=0.05)))
    mistral.replies = [("play", {}), "Playing."]
    caplog.set_level(logging.WARNING, LOGGER)
    with patch.object(conversation_module, "SLOW_TOOL_SECONDS", 0.01):
        await _ask(hass)
    assert "can only answer when all tools are done" in caplog.text


async def test_the_parts_of_a_voice_command_are_linked(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    entry = await setup(stt_model="auto_realtime", stt_use_home_names=False)
    heard = (await _transcribe(hass)).text
    reply = await _ask(hass, heard)
    await _speak(hass, [reply])

    stt, turn, tts = entry.runtime_data.recorder.activities
    assert [a.kind for a in (stt, turn, tts)] == ["stt", "conversation", "tts"]
    assert stt.belongs_to == tts.belongs_to == turn.id
    assert "Transcribing with voxtral-mini-transcribe-realtime-3-1" in _messages(stt)
    assert "Realtime connection to /audio/transcriptions/realtime" in _messages(stt)
    assert "Recording complete: 0.6 s of audio" in _messages(stt)
    assert "Understood: Turn on the light." in _messages(stt)
    assert {"recording", "waiting"} <= set(stt.times)
    assert "Sentence 1" in _messages(tts)
    assert "First sound" in _messages(tts)
    assert tts.seconds is not None


async def test_a_failed_request_names_the_reason(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.refuse_speech = "Hallo"
    entry = await setup()
    with pytest.raises(HomeAssistantError):
        await _speak(hass, ["Hallo zusammen."])
    activity = entry.runtime_data.recorder.activities[-1]
    assert "HTTP 400" in _messages(activity)
    assert activity.error


async def test_the_log_is_for_admins_and_diagnostics_hold_no_text(
    hass: HomeAssistant, setup, mistral: FakeMistral, hass_ws_client, hass_admin_user  # noqa: F811
) -> None:
    entry = await setup()
    await _ask(hass, "My secret question")
    client = await hass_ws_client()
    await client.send_json_auto_id({"type": "mistral_conversation/log"})
    newest = (await client.receive_json())["result"][0]
    assert newest["text"] == "My secret question"
    assert newest["steps"][0]["at"] >= 0

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["recent_activities"][-1]["kind"] == "conversation"
    assert "secret" not in json.dumps(diagnostics["recent_activities"])
    assert "light is on" not in json.dumps(diagnostics["recent_activities"])

    hass_admin_user.groups = []
    await client.send_json_auto_id({"type": "mistral_conversation/log"})
    assert (await client.receive_json())["error"]["code"] == "unauthorized"


async def test_the_key_is_never_logged(
    hass: HomeAssistant, setup, mistral: FakeMistral, caplog  # noqa: F811
) -> None:
    entry = await setup(stt_model="auto_realtime", tts_mode="realtime")
    with caplog.at_level(logging.DEBUG, LOGGER):
        mistral.fail_stt = mistral.fail_tts = True
        await _transcribe(hass)
        await _speak(hass, ["Hello there."])
        await _ask(hass)
    kept = json.dumps(
        [a.as_dict(private=True) for a in entry.runtime_data.recorder.activities]
    )
    ours = "".join(r.getMessage() for r in caplog.records if r.name.startswith(LOGGER))
    assert "sk-test-key" not in kept + ours


def test_shorten() -> None:
    assert shorten("a\n  b") == "a b"
    assert shorten({"ü": 1}) == '{"ü": 1}'
    assert shorten("x" * 20, 5) == "xxxxx… (20 characters)"


def test_a_bad_log_line_breaks_nothing() -> None:
    activity = Recorder().start("conversation")
    activity.step("%d apples", "many")
    assert "many" in activity.steps[0]["message"]


async def test_activities_do_not_leak_into_each_other() -> None:
    recorder = Recorder()

    async def source():
        for _ in range(2):
            _trace.step("inside")
            yield 1

    speech = recorder.start("tts")
    with recorder.record("conversation") as turn:
        async for _item in _trace.under(speech, source()):
            _trace.step("outside")
        # The realtime agent and the normal one share a turn.
        with recorder.record("conversation") as same:
            assert same is turn
    assert [s["message"] for s in speech.steps] == ["inside"] * 2
    assert [s["message"] for s in turn.steps][:2] == ["outside"] * 2
    assert _trace.current() is None

