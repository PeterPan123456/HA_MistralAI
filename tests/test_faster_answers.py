"""Answers start sooner: the time in the instructions, a second request."""
from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util

from custom_components.mistral_conversation import api

from .fake_mistral import FakeMistral
from .test_activity_log import _API, _ask, _Tool
from .test_realtime import mistral, setup  # noqa: F401 - fixtures


@pytest.fixture(autouse=True)
def short_patience(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "SECOND_REQUEST_AFTER", 0.1)


async def test_the_model_knows_the_time(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup()
    now = dt_util.now().replace(hour=20, minute=14)
    with patch.object(dt_util, "now", return_value=now):
        await _ask(hass)
    # Right before the question, so Mistral can reuse everything above it.
    top, system, question = mistral.chats[0]["messages"]
    assert [m["role"] for m in (top, system, question)] == ["system", "system", "user"]
    assert "It is now" not in top["content"]
    assert "It is now 20:14 on" in system["content"]
    assert now.strftime("%Y-%m-%d") in system["content"]


async def test_the_time_tool_is_not_offered(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    clock = _Tool()
    clock.name = "llm__GetDateTime"
    unique = _API(hass, _Tool())
    real = unique.async_get_api_instance

    async def with_clock(context):
        instance = await real(context)
        instance.tools = [*instance.tools, clock]
        return instance

    unique.async_get_api_instance = with_clock
    llm.async_register_api(hass, unique)
    await _ask(hass)
    names = [t["function"]["name"] for t in mistral.chats[0]["tools"]]
    assert names
    assert "llm__GetDateTime" not in names


async def test_a_fast_answer_is_asked_for_once(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup()
    assert await _ask(hass) == "The light is on."
    assert len(mistral.chats) == 1


async def test_the_second_request_wins_when_the_first_hangs(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    entry = await setup()
    mistral.chat_waits = [5, 0]
    started = time.monotonic()
    assert await _ask(hass) == "The light is on."
    assert time.monotonic() - started < 3
    assert len(mistral.chats) == 2
    steps = str([a.as_dict(private=True) for a in entry.runtime_data.recorder.activities])
    assert "The second request answered first" in steps


async def test_the_first_request_can_still_win(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup()
    mistral.chat_waits = [0.4, 5]
    started = time.monotonic()
    assert await _ask(hass) == "The light is on."
    assert time.monotonic() - started < 3
    assert len(mistral.chats) == 2


@pytest.mark.parametrize("wait", [0.09, 0.095, 0.1, 0.105, 0.11])
async def test_a_tool_runs_once_even_with_two_requests(
    hass: HomeAssistant, setup, mistral: FakeMistral, wait: float  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool()))
    # Both answer at nearly the same time, and both want to play.
    mistral.chat_waits = [0.2, wait, 0]
    mistral.choose_reply = lambda payload: (
        "Playing." if payload["messages"][-1]["role"] == "tool" else ("play", {})
    )
    ran = []
    real = _Tool.async_call

    async def count(self, *args):
        ran.append(1)
        return await real(self, *args)

    with patch.object(_Tool, "async_call", count):
        await _ask(hass)
    assert len(ran) == 1
    assert len(mistral.chats) == 3


async def test_no_second_request_after_a_rate_limit(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    entry = await setup()
    entry.runtime_data.client._last_rate_limit = time.monotonic()
    mistral.chat_waits = [0.3]
    assert await _ask(hass) == "The light is on."
    assert len(mistral.chats) == 1


async def test_errors_of_both_requests_are_reported(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    entry = await setup()
    client = entry.runtime_data.client
    calls = []

    @api.asynccontextmanager
    async def broken(payload, source):
        calls.append(source)
        await api.asyncio.sleep(0.2)
        raise api.mistral_error("cannot_connect")
        yield

    with patch.object(client, "_chat", broken), pytest.raises(api.MistralAPIError):
        async with client.chat_completions({"model": "x"}, source="t", impatient=True):
            pass
    assert len(calls) == 2


@pytest.mark.parametrize("extra", [{"impatient": False}, {"effort": "high"}])
async def test_only_quick_voice_requests_are_sent_twice(
    hass: HomeAssistant, setup, mistral: FakeMistral, extra: dict  # noqa: F811
) -> None:
    entry = await setup()
    mistral.chat_waits = [0.3]
    payload = {"model": "ministral-8b-latest", "messages": []}
    if effort := extra.get("effort"):
        payload["reasoning_effort"] = effort
    async with entry.runtime_data.client.chat_completions(
        payload, source="t", impatient=extra.get("impatient", True)
    ) as resp:
        await resp.read()
    assert len(mistral.chats) == 1
