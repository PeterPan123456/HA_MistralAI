"""Rooms for Music Assistant's MCP tools."""
from __future__ import annotations

from typing import Any

import pytest
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mistral_conversation._music import (
    async_music_rooms,
    music_tool_names,
)

from .fake_mistral import FakeMistral
from .test_realtime import mistral, setup  # noqa: F401 - fixtures

TOOLS = [f"music-assistant__{name}" for name in ("get_players", "play", "control_player")]


@pytest.fixture
def home(hass: HomeAssistant) -> dict[str, Any]:
    """A kitchen with one player, a living room with two, and a satellite."""
    entry = MockConfigEntry(domain="music_assistant")
    entry.add_to_hass(hass)
    areas, devices, entities = ar.async_get(hass), dr.async_get(hass), er.async_get(hass)
    kitchen = areas.async_create("Küche", aliases={"Kochecke"})
    living = areas.async_create("Wohnzimmer")
    areas.async_create("Bad")

    def player(player_id: str, name: str, area, state: str = "idle", **entity: Any):
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={("music_assistant", player_id)},
            name=name,
        )
        if area is not None:
            devices.async_update_device(device.id, area_id=area.id)
        item = entities.async_get_or_create(
            "media_player", "music_assistant", player_id,
            config_entry=entry, device_id=device.id, original_name=name,
        )  # fmt: skip
        if entity:
            entities.async_update_entity(item.entity_id, **entity)
        hass.states.async_set(item.entity_id, state, {"friendly_name": name})
        return item.entity_id

    ids = {
        "echo": player("ma-echo", "Echo Kueche", kitchen),
        "soundbar": player("ma-soundbar", "Soundbar", living),
        "voice": player("ma-voice", "Assistant speaker", living),
        "box": player("ma-box", "Megablast", None, "unavailable"),
    }
    satellite = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("esphome", "sat")}, name="Voice PE"
    )
    devices.async_update_device(satellite.id, area_id=kitchen.id)
    return ids | {"satellite": satellite.id, "living": living}


def test_only_music_assistants_own_server_is_recognized() -> None:
    others = ["HassTurnOn", "media_player__play_media", "other__play"]
    assert music_tool_names([*others, *TOOLS]) == set(TOOLS)
    assert music_tool_names(others) == frozenset()
    assert music_tool_names(["get_players", "play", "control_player"])


@pytest.mark.parametrize(
    ("wanted", "player_id"),
    [
        ("Küche", "ma-echo"),
        (" küche ", "ma-echo"),
        ("Kochecke", "ma-echo"),
        ("Echo Kueche", "ma-echo"),
        ("ma-echo", "ma-echo"),
        ("Soundbar", "ma-soundbar"),
        ("Megablast", "ma-box"),
        ("", "ma-echo"),  # where the request comes from
    ],
)
def test_rooms_and_names_become_players(
    hass: HomeAssistant, home, wanted: str, player_id: str
) -> None:
    rooms = async_music_rooms(hass, TOOLS, home["satellite"])
    arguments = {"player": wanted, "media": "Queen"}
    rooms.fix_arguments(arguments)
    assert arguments == {"player": player_id, "media": "Queen"}


def test_unknown_players_are_left_to_music_assistant(hass: HomeAssistant, home) -> None:
    rooms = async_music_rooms(hass, TOOLS, None)
    arguments = {"player": "Bad", "members": ["Küche", "Garage", 7]}
    rooms.fix_arguments(arguments)
    assert arguments == {"player": "Bad", "members": ["ma-echo", "Garage", 7]}


def test_the_default_player_of_a_room(hass: HomeAssistant, home) -> None:
    def default() -> str:
        rooms = async_music_rooms(hass, TOOLS, None)
        return rooms.resolve("Wohnzimmer").player_id

    assert default() == "ma-voice"  # the first by name
    hass.states.async_set(home["soundbar"], "playing", {"friendly_name": "Soundbar"})
    assert default() == "ma-soundbar"
    hass.states.async_set(home["soundbar"], "idle", {"friendly_name": "Soundbar"})
    # The way to choose: an alias like the room.
    er.async_get(hass).async_update_entity(home["soundbar"], aliases={"Wohnzimmer"})
    hass.states.async_set(home["voice"], "playing")
    assert default() == "ma-soundbar"
    hass.states.async_set(home["soundbar"], "unavailable")
    assert default() == "ma-voice"


def test_the_prompt(hass: HomeAssistant, home) -> None:
    prompt = async_music_rooms(hass, TOOLS, home["satellite"]).prompt()
    assert "- Küche: Echo Kueche\n" in prompt
    assert "- Wohnzimmer: Assistant speaker (default), Soundbar\n" in prompt
    assert "- No room: Megablast (switched off)\n" in prompt
    assert "The user is in Küche. When no room or player is named, use Echo Kueche." in prompt
    assert "Bad" not in prompt

    prompt = async_music_rooms(hass, TOOLS, None).prompt()
    assert "The user is in an unknown room." in prompt
    bath = ar.async_get(hass).async_get_area_by_name("Bad")
    dr.async_get(hass).async_update_device(home["satellite"], area_id=bath.id)
    prompt = async_music_rooms(hass, TOOLS, home["satellite"]).prompt()
    assert "The user is in Bad, which has no player." in prompt


def test_hidden_and_disabled_players_are_left_out(hass: HomeAssistant, home) -> None:
    entities = er.async_get(hass)
    entities.async_update_entity(home["voice"], hidden_by=er.RegistryEntryHider.USER)
    entities.async_update_entity(home["box"], disabled_by=er.RegistryEntryDisabler.USER)
    rooms = async_music_rooms(hass, TOOLS, None)
    assert {p.player_id for p in rooms.players} == {"ma-echo", "ma-soundbar"}


def test_nothing_without_tools_or_players(hass: HomeAssistant, home) -> None:
    assert async_music_rooms(hass, ["HassTurnOn"], None) is None
    for entity in ("echo", "soundbar", "voice", "box"):
        er.async_get(hass).async_remove(home[entity])
    assert async_music_rooms(hass, TOOLS, None) is None


class _Tool(llm.Tool):
    description = "Music"
    integration = "mcp"

    def __init__(self, name: str, calls: list[tuple[str, dict]]) -> None:
        self.name = name
        self.calls = calls

    async def async_call(self, hass, tool_input, llm_context):
        self.calls.append((self.name, dict(tool_input.tool_args)))
        if hasattr(llm, "ToolResult"):
            return llm.ToolResult(data={"ok": True})
        return {"ok": True}


class _API(llm.API):
    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(self, "", llm_context, [_Tool(n, CALLS) for n in TOOLS])


CALLS: list[tuple[str, dict]] = []


async def test_a_request_from_the_kitchen(
    hass: HomeAssistant, home, setup, mistral: FakeMistral  # noqa: F811
) -> None:
    CALLS.clear()
    llm.async_register_api(hass, _API(hass=hass, id="music", name="Music"))
    entry = await setup(llm_hass_api=["music"])
    mistral.replies = [
        ("music-assistant__play", {"player": "Küche", "media": "Queen"}),
        "Queen spielt.",
    ]
    await conversation.async_converse(
        hass, "Spiel Queen", None, Context(), "de",
        agent_id="conversation.mistral_ai_conversation", device_id=home["satellite"],
    )  # fmt: skip
    assert CALLS == [("music-assistant__play", {"player": "ma-echo", "media": "Queen"})]
    # In both requests of the turn, and once each.
    for chat in mistral.chats:
        text = "\n".join(str(message["content"]) for message in chat["messages"])
        assert text.count("The user is in Küche") == 1
    log = [s["message"] for s in entry.runtime_data.recorder.activities[-1].steps]
    assert any('Music player "Küche" is Echo Kueche (ma-echo)' in line for line in log)
    assert any("from Voice PE (Küche)" in line for line in log)
