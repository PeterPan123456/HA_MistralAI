"""The music service is chosen before anything plays."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mistral_conversation._sources import MusicSources
from custom_components.mistral_conversation.config_flow import MistralOptionsFlow

from .fake_mistral import FakeMistral
from .test_activity_log import _API, _ask, _Tool
from .test_config_flow import _options
from .test_music import home  # noqa: F401 - fixture
from .test_realtime import mistral, setup  # noqa: F401 - fixtures


def _item(uri: str, name: str, artist: str = "", seconds: int = 200) -> dict[str, Any]:
    return {
        "uri": uri,
        "name": name,
        "media_type": uri.split("/")[2],
        "artists": [artist] if artist else [],
        "duration": seconds,
    }


SONGS = [
    _item("soundcloud://track/1", "Toxic (Techno Remix)", "dj99"),
    _item("soundcloud://track/2", "Toxic", "Britney Spears"),
    _item("tidal--x9://track/3", "Toxic", "Britney Spears"),
    _item("spotify--c4://track/4", "Toxic (Remix)", "Britney Spears"),
    _item("spotify--c4://track/5", "Toxic", "Britney Spears"),
]
SETS = [
    _item("spotify--c4://track/6", "Fusion Set", "Jazz Trio"),
    _item("soundcloud://track/7", "Fusion Set", "Someone", 180),
    _item("soundcloud://track/8", "Fusion Festival 2024 Set", "DJ", 5400),
    _item("soundcloud://playlist/9", "Fusion sets"),
]


def _sources(items: list[dict[str, Any]] | Exception, calls: list[Any]) -> MusicSources:
    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        calls.append(arguments)
        if isinstance(items, Exception):
            raise items
        return {"structuredContent": {"items": items}, "isError": False}

    return MusicSources(("spotify", "tidal"), ("soundcloud",), call_tool)


@pytest.mark.parametrize(
    ("items", "media", "kind", "provider", "uri"),
    [
        (SONGS, "Toxic Britney Spears", "music", "", "spotify--c4://track/5"),
        (SONGS, "Toxic Britney Spears", "", "", "spotify--c4://track/5"),
        # The next service of the list, when the first one has nothing.
        (SONGS[:3], "Toxic Britney Spears", "music", "", "tidal--x9://track/3"),
        # Better from elsewhere than nothing, and still no remix.
        (SONGS[:2], "Toxic Britney Spears", "music", "", "soundcloud://track/2"),
        (SONGS, "Toxic remix Britney Spears", "music", "", "spotify--c4://track/4"),
        # The user names a service.
        (SONGS, "Toxic Britney Spears", "music", "SoundCloud", "soundcloud://track/2"),
        # A service that is not there counts as not named.
        (SONGS, "Toxic Britney Spears", "music", "deezer", "spotify--c4://track/5"),
        # A set is long, and from the services for sets.
        (SETS, "Fusion", "dj_set", "", "soundcloud://track/8"),
        ([SETS[1], SETS[3]], "Fusion", "dj_set", "", "soundcloud://playlist/9"),
        ([], "Fusion", "dj_set", "", "Fusion"),
        (HomeAssistantError("gone"), "Fusion", "dj_set", "", "Fusion"),
    ],
)
async def test_choice(
    items: Any, media: str, kind: str, provider: str, uri: str
) -> None:
    calls: list[Any] = []
    arguments = {"media": media, "media_type": "track"}
    await _sources(items, calls).async_choose("search", arguments, kind, provider)
    assert arguments["media"] == uri
    assert len(calls) == 1
    if kind == "dj_set":
        assert calls[0]["query"] == "Fusion set"
        assert calls[0]["media_type"] == "any"


@pytest.mark.parametrize(
    "arguments",
    [
        {"media": "library://radio/1"},
        {"media": "radioeins", "media_type": "radio"},
        {"media": ""},
        {},
    ],
)
async def test_nothing_to_choose(arguments: dict[str, Any]) -> None:
    calls: list[Any] = []
    before = dict(arguments)
    await _sources(SONGS, calls).async_choose("search", arguments, "music", "")
    assert (arguments, calls) == (before, [])


async def test_results_as_text_of_newer_and_older_home_assistant() -> None:
    content = {"content": [{"type": "text", "text": json.dumps({"items": SONGS})}]}
    for result in (content, SimpleNamespace(data=content)):

        async def call_tool(_name, _arguments, result=result):
            return result

        arguments = {"media": "Toxic Britney Spears"}
        await MusicSources(("tidal",), (), call_tool).async_choose(
            "search", arguments, "music", ""
        )
        assert arguments == {"media": "tidal--x9://track/3", "media_type": "track"}


def _result(data: dict[str, Any]) -> Any:
    """A tool result as this Home Assistant version wants it."""
    return llm.ToolResult(data=data) if hasattr(llm, "ToolResult") else data


def _music_api(hass: HomeAssistant) -> _API:
    tools = []
    for name in ("get_players", "play", "control_player", "search_music"):
        tool = _Tool()
        tool.name = f"music-assistant__{name}"
        tools.append(tool)
    return _API(hass, *tools)


@pytest.mark.parametrize("chosen", [True, False])
async def test_the_model_only_says_what_to_play(
    hass: HomeAssistant, home, setup, mistral: FakeMistral, chosen: bool  # noqa: F811
) -> None:
    options = {"music_providers": ["tidal"]} if chosen else {}
    await setup(llm_hass_api=["music"], **options)
    llm.async_register_api(hass, _music_api(hass))
    call = {"player": "Küche", "media": "Toxic"} | ({"kind": "music"} if chosen else {})
    mistral.replies = [("music-assistant__play", call), "Läuft."]
    ran = []

    async def run(self, _hass, tool_input, _context):
        ran.append((tool_input.tool_name, dict(tool_input.tool_args)))
        return _result({"items": SONGS})

    with patch.object(_Tool, "async_call", run):
        await _ask(hass)
    played = [arguments for name, arguments in ran if name.endswith("__play")]
    media = {"media": "tidal--x9://track/3", "media_type": "track"}
    assert played == [
        {"player": "ma-echo", **(media if chosen else {"media": "Toxic"})}
    ]
    play = next(
        tool["function"]["parameters"]
        for tool in mistral.chats[0]["tools"]
        if tool["function"]["name"].endswith("__play")
    )
    assert ("kind" in play.get("properties", {})) is chosen
    assert ("kind" in play.get("required", [])) is chosen


async def test_the_options_need_music_assistant(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    entry = setup_integration
    chosen = {"music_providers": ["spotify", "tidal"], "music_set_providers": ["my_own"]}
    there = patch.object(MistralOptionsFlow, "_has_music", return_value=True)

    with there:
        await _options(hass, entry, "ministral-8b-latest", chosen)
        await hass.async_block_till_done()
    assert {key: entry.options[key] for key in chosen} == chosen

    # Hidden without Music Assistant, but not forgotten.
    await _options(hass, entry, "ministral-8b-latest", {})
    await hass.async_block_till_done()
    assert {key: entry.options[key] for key in chosen} == chosen

    # They can be emptied again.
    with there:
        await _options(hass, entry, "ministral-8b-latest", {})
        await hass.async_block_till_done()
    assert not entry.options.get("music_providers")


async def test_the_same_music_is_not_started_twice(
    hass: HomeAssistant, home, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    await setup(llm_hass_api=["music"])
    api = _music_api(hass)
    queue = _Tool()
    queue.name = "music-assistant__get_queue"
    _API.tools.append(queue)
    llm.async_register_api(hass, api)
    toxic = {"player": "Küche", "media": "Toxic"}
    mistral.replies = [
        ("music-assistant__play", toxic),
        ("music-assistant__play", {**toxic, "player": "Echo Kueche"}),
        # Something else, and more for the queue, are fine.
        ("music-assistant__play", {**toxic, "media": "Lucky"}),
        ("music-assistant__play", {**toxic, "mode": "add"}),
        "Läuft.",
    ]
    ran = []

    async def run(self, _hass, tool_input, _context):
        ran.append((tool_input.tool_name.rpartition("__")[2], tool_input.tool_args))
        return _result({"ok": True})

    with patch.object(_Tool, "async_call", run):
        await _ask(hass)
    assert ran == [
        ("play", {"player": "ma-echo", "media": "Toxic"}),
        ("get_queue", {"player": "ma-echo"}),
        ("play", {"player": "ma-echo", "media": "Lucky"}),
        ("play", {"player": "ma-echo", "media": "Toxic", "mode": "add"}),
    ]
    told = [
        any("already started" in str(m["content"]) for m in chat["messages"])
        for chat in mistral.chats
    ]
    assert told == [False, True, True, True, True]
