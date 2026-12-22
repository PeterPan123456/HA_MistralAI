"""Voice commands survive short trouble instead of failing."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm

from custom_components.mistral_conversation import conversation as module

from .fake_mistral import FakeMistral
from .test_activity_log import _API, _ask, _Tool
from .test_realtime import mistral, setup  # noqa: F401 - fixtures


@pytest.mark.parametrize(("failures", "works"), [(1, True), (2, False)])
async def test_a_server_error_is_tried_again_once(
    hass: HomeAssistant, setup, mistral: FakeMistral, failures: int, works: bool  # noqa: F811
) -> None:
    await setup()
    mistral.server_errors = failures
    assert ("light is on" in await _ask(hass)) is works


async def test_a_broken_connection_is_tried_again(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    entry = await setup()
    client = entry.runtime_data.client
    real = client._session.request
    calls = []

    def flaky(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise aiohttp.ServerDisconnectedError
        return real(*args, **kwargs)

    with patch.object(client, "_session", SimpleNamespace(request=flaky)):
        assert "light is on" in await _ask(hass)
    assert len(calls) == 2


async def test_broken_arguments_never_run_a_tool(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    tool = _Tool()
    llm.async_register_api(hass, _API(hass, tool))
    mistral.raw_arguments = '{"name": "Kitch'
    mistral.replies = [("play", {})]
    with patch.object(_Tool, "async_call") as call:
        result = await conversation.async_converse(
            hass, "x", None, Context(), "en", agent_id="conversation.mistral_ai_conversation"
        )
    call.assert_not_called()
    assert result.response.response_type.value == "error"


async def test_an_empty_answer_is_asked_for_again(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool()))
    mistral.replies = [("play", {}), "", "Playing."]
    assert await _ask(hass) == "Playing."


async def test_the_last_round_has_to_answer(
    hass: HomeAssistant, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool()))
    mistral.replies = [("play", {}), ("play", {}), "Done."]
    with patch.object(module, "MAX_TOOL_ITERATIONS", 3):
        assert await _ask(hass) == "Done."
    assert [c["tool_choice"] for c in mistral.chats] == ["auto", "auto", "none"]


@pytest.mark.skipif(not hasattr(llm, "ToolResult"), reason="needs HA 2026.10")
@pytest.mark.parametrize(
    ("error", "noted"),
    [("Timeout when calling tool", True), ("Unknown player", False)],
)
async def test_a_timeout_is_not_a_failure(
    hass: HomeAssistant, setup, mistral: FakeMistral, error: str, noted: bool  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    llm.async_register_api(hass, _API(hass, _Tool(error=error)))
    mistral.replies = [("play", {}), "It takes a moment."]
    await _ask(hass)
    result = json.loads(mistral.chats[1]["messages"][-1]["content"])
    assert result["error"] is True
    assert ("note" in result) is noted
