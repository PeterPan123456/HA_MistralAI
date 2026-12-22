"""Saved music as a help for hearing and choosing, also for a kiosk."""
from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from custom_components.mistral_conversation import _bias
from custom_components.mistral_conversation._library import MusicLibrary, SavedMedia
from custom_components.mistral_conversation.conversation import add_situation
from custom_components.mistral_conversation.relay import RELAY_URL

from .fake_mistral import FakeMistral
from .test_activity_log import _API, _ask, _Tool
from .test_music import home  # noqa: F401 - fixture
from .test_realtime import Kiosk, mistral, setup  # noqa: F401 - fixtures

LIBRARY = {
    "radio": [{"name": "radioeins", "uri": "library://radio/1"}],
    "artist": [{"name": "Britney Spears", "uri": "library://artist/7"}],
    "playlist": [{"name": "Kochen", "uri": "library://playlist/3"}],
}


@pytest.fixture
def server(hass: HomeAssistant, home) -> Iterator[list[dict[str, Any]]]:  # noqa: F811
    """Music Assistant with some saved media; returns the requests it got."""
    calls: list[dict[str, Any]] = []
    entry = hass.config_entries.async_entries("music_assistant")[0]
    entry.mock_state(hass, ConfigEntryState.LOADED)

    async def get_library(call) -> dict[str, Any]:
        calls.append(dict(call.data))
        return {"items": LIBRARY[call.data["media_type"]]}

    hass.services.async_register(
        "music_assistant",
        "get_library",
        get_library,
        supports_response=SupportsResponse.ONLY,
    )
    yield calls
    # There is no real integration that could be unloaded.
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


def _tools() -> tuple[_Tool, ...]:
    tools = []
    for name in ("get_players", "play", "control_player"):
        tool = _Tool()
        tool.name = f"music-assistant__{name}"
        tools.append(tool)
    for name in ("media_player__play_media", "HassTurnOn"):
        tool = _Tool()
        tool.name = name
        tools.append(tool)
    return tuple(tools)


def _library() -> MusicLibrary:
    library = MusicLibrary()
    library.items = [
        SavedMedia(kind, item["name"], item["uri"])
        for kind, items in LIBRARY.items()
        for item in items
    ]
    return library


async def test_saved_music_is_read_after_the_start(
    hass: HomeAssistant, setup, server  # noqa: F811
) -> None:
    entry = await setup()
    await hass.async_block_till_done(wait_background_tasks=True)
    library = entry.runtime_data.music_library
    assert library.names() == ["radioeins", "Britney Spears", "Kochen"]
    asked = len(server)
    library.async_refresh_if_old(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(server) == asked


async def test_a_failing_music_assistant_changes_nothing(
    hass: HomeAssistant, setup, server  # noqa: F811
) -> None:
    async def broken(call) -> None:
        raise HomeAssistantError("gone")

    entry = await setup()
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.services.async_register(
        "music_assistant", "get_library", broken,
        supports_response=SupportsResponse.ONLY,
    )  # fmt: skip
    await entry.runtime_data.music_library.async_refresh(hass)
    assert len(entry.runtime_data.music_library.items) == 3


async def test_saved_names_are_a_spelling_hint(
    hass: HomeAssistant, setup, server  # noqa: F811
) -> None:
    entry = await setup()
    await hass.async_block_till_done(wait_background_tasks=True)
    many = [f"Lampe {n}" for n in range(200)]
    with patch.object(_bias, "_home_names", return_value=iter(many)):
        terms = _bias.async_context_bias(hass, entry)
    assert len(terms) == 100
    assert {"radioeins", "Britney Spears", "Lampe 0"} <= set(terms)


@pytest.mark.parametrize(
    ("name", "kind", "uri"),
    [
        ("Radio Eins", "radio", "library://radio/1"),
        ("RADIOEINS", "any", "library://radio/1"),
        ("radioeins", None, "library://radio/1"),
        ("radioeins", "track", None),
        ("Radio Zwei", "radio", None),
        ("", None, None),
    ],
)
def test_saved_media_is_found(name: str, kind: str | None, uri: str | None) -> None:
    found = _library().find(name, kind)
    assert (found.uri if found else None) == uri


async def test_the_model_gets_the_list_and_plays_by_address(
    hass: HomeAssistant, setup, mistral: FakeMistral, server  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    await hass.async_block_till_done(wait_background_tasks=True)
    llm.async_register_api(hass, _API(hass, *_tools()))
    mistral.replies = [
        ("music-assistant__play", {"player": "Küche", "media": "radioeins"}),
        "Läuft.",
    ]
    ran = []

    async def play(self, _hass, tool_input, _context):
        ran.append(tool_input.tool_args)
        return {"ok": True}

    with patch.object(_Tool, "async_call", play):
        await _ask(hass)
    assert ran == [{"player": "ma-echo", "media": "library://radio/1"}]
    chat = mistral.chats[0]
    assert "- Radio stations: radioeins" in chat["messages"][0]["content"]
    assert "speech recognition" in chat["messages"][0]["content"]
    names = [tool["function"]["name"] for tool in chat["tools"]]
    # Home Assistant's own play tool would only get in the way.
    assert "media_player__play_media" not in names
    assert {"HassTurnOn", "music-assistant__play"} <= set(names)


def test_the_situation_stays_before_the_question_while_tools_run() -> None:
    messages = [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Play"},
        {"role": "assistant", "content": "", "tool_calls": []},
        {"role": "tool", "content": "ok"},
    ]
    roles = [m["role"] for m in add_situation(messages, "Now")]
    assert roles == ["system", "system", "user", "assistant", "tool"]


@pytest.fixture
async def kiosk(hass: HomeAssistant, setup, server, hass_client):  # noqa: F811
    await setup(llm_hass_api=["music"], stt_use_home_names=False)
    await hass.async_block_till_done(wait_background_tasks=True)
    llm.async_register_api(hass, _API(hass, *_tools()))
    client = await hass_client()
    async with client.ws_connect(RELAY_URL) as ws:
        kiosk = Kiosk(ws)
        await kiosk.until("session.created")
        await kiosk.configure("HassTurnOn", "media_player__play_media")
        await kiosk.send(
            "session.update",
            session={"instructions": "Be brief. The device is in the Küche area. When"},
        )
        await kiosk.until("session.updated")
        yield kiosk


async def _say(kiosk: Kiosk, text: str) -> None:
    await kiosk.send(
        "conversation.item.create",
        item={
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
        },
    )
    await kiosk.send("response.create")


async def test_a_kiosk_can_use_music_assistant(
    kiosk: Kiosk, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.replies = [
        ("music-assistant__play", {"player": "", "media": "Radio Eins"}),
        "Radioeins läuft.",
        "Gern.",
    ]
    ran = []

    async def play(self, _hass, tool_input, _context):
        ran.append(tool_input.tool_args)
        return {"ok": True}

    with patch.object(_Tool, "async_call", play):
        await _say(kiosk, "Spiel Radio 1")
        done = await kiosk.until("response.done")
    assert done["response"]["status"] == "completed"
    # The room of the kiosk decides on the player, and the kiosk ran nothing.
    assert ran == [{"player": "ma-echo", "media": "library://radio/1"}]
    assert "response.function_call_arguments.done" not in kiosk.kinds()
    first, second = mistral.chats
    assert "The user is in Küche" in first["messages"][1]["content"]
    names = [tool["function"]["name"] for tool in first["tools"]]
    assert "media_player__play_media" not in names
    assert names.count("HassTurnOn") == 1
    assert [m["role"] for m in second["messages"]][-3:] == ["user", "assistant", "tool"]

    # The next question still knows about the tool.
    await _say(kiosk, "Danke")
    await kiosk.until("response.done")
    roles = [m["role"] for m in mistral.chats[2]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "system", "user"]


async def test_the_kiosk_still_runs_its_own_tools(
    kiosk: Kiosk, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.replies = [("HassTurnOn", {"name": "Lamp"})]
    await _say(kiosk, "Lampe an")
    call = await kiosk.until("response.function_call_arguments.done")
    assert call["name"] == "HassTurnOn"


async def test_a_failing_tool_is_told_to_the_model(
    kiosk: Kiosk, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.replies = [("music-assistant__play", {"media": "x"}), "Das ging nicht."]

    async def broken(self, *_args):
        raise HomeAssistantError("No media found")

    with patch.object(_Tool, "async_call", broken):
        await _say(kiosk, "Spiel x")
        await kiosk.until("response.done")
    result = json.loads(mistral.chats[1]["messages"][-1]["content"])
    assert result["error"] is True
    assert "No media found" in result["data"]["error_text"]


async def test_a_model_that_only_calls_tools_has_to_stop(
    kiosk: Kiosk, mistral: FakeMistral  # noqa: F811
) -> None:
    mistral.choose_reply = lambda payload: (
        "Fertig." if payload["tool_choice"] == "none"
        else ("music-assistant__get_players", {})
    )  # fmt: skip
    await _say(kiosk, "Spiel")
    await kiosk.until("response.done")
    assert mistral.chats[-1]["tool_choice"] == "none"
    assert len(mistral.chats) == 6


def _ended(kiosk: Kiosk) -> bool:
    return any(
        event["type"] == "response.function_call_arguments.done"
        and event["name"] == "end_conversation"
        for event in kiosk.events
    )


PLAY = ("music-assistant__play", {"media": "radioeins"})


@pytest.mark.parametrize(
    ("tools", "call", "answer", "result", "ends"),
    [
        (["end_conversation"], PLAY, "Radioeins läuft.", {"ok": True}, True),
        (
            ["end_conversation"],
            ("music-assistant__control_player", {"command": "next"}),
            "Nächster Titel.",
            {"ok": True},
            True,
        ),
        # Nothing plays afterwards.
        (
            ["end_conversation"],
            ("music-assistant__control_player", {"command": "pause"}),
            "Pausiert.",
            {"ok": True},
            False,
        ),
        (["end_conversation"], PLAY, "Ging nicht.", {"isError": True}, False),
        # The user has to answer.
        (["end_conversation"], PLAY, "Meintest du radioeins?", {"ok": True}, False),
        # A client without this tool would not know it.
        (["HassTurnOn"], PLAY, "Radioeins läuft.", {"ok": True}, False),
    ],
)
async def test_the_kiosk_stops_listening_once_music_plays(
    kiosk: Kiosk,
    mistral: FakeMistral,  # noqa: F811
    tools: list[str],
    call: tuple[str, dict[str, Any]],
    answer: str,
    result: dict[str, Any],
    ends: bool,
) -> None:
    await kiosk.configure(*tools)
    mistral.replies = [call, answer]

    async def run(self, *_args):
        return result

    with patch.object(_Tool, "async_call", run):
        await _say(kiosk, "Musik")
        await kiosk.until("response.done")
    assert _ended(kiosk) is ends
    # The model hears about it only when there is music.
    first, second = (
        any("You have just started music" in str(m["content"]) for m in chat["messages"])
        for chat in mistral.chats
    )
    assert not first
    assert second is (ends or answer.endswith("?"))
    if ends:
        # After the whole answer: the kiosk speaks it and then closes.
        kinds = kiosk.kinds()
        assert kinds.index("response.output_audio.done") < kinds.index(
            "response.function_call_arguments.done"
        )


async def test_music_together_with_a_tool_of_the_kiosk(
    kiosk: Kiosk, mistral: FakeMistral  # noqa: F811
) -> None:
    await kiosk.configure("end_conversation", "HassTurnOn")
    mistral.replies = [[PLAY, ("HassTurnOn", {"name": "Lamp"})], "Licht und Musik an."]

    async def run(self, *_args):
        return {"ok": True}

    with patch.object(_Tool, "async_call", run):
        await _say(kiosk, "Licht und Musik an")
        call = await kiosk.until("response.function_call_arguments.done")
        await kiosk.until("response.done")
        assert call["name"] == "HassTurnOn"
        assert not _ended(kiosk)
        await kiosk.send(
            "conversation.item.create",
            item={
                "type": "function_call_output",
                "call_id": call["call_id"],
                "output": "ok",
            },
        )
        await kiosk.send("response.create")
        await kiosk.until("response.done")
    assert _ended(kiosk)
