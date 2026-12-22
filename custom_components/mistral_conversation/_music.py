"""Rooms for Music Assistant's MCP tools.

Music Assistant 2.11 offers its players as MCP tools, but it only knows players,
not rooms: "play jazz in the kitchen" or "play jazz" said to the satellite in the
kitchen leaves the model guessing. Home Assistant knows the rooms, and the unique
id of its Music Assistant entities is the player id those tools take. So when the
tools are there, this module

* tells the model which player is in which room and where the request comes from;
* turns a room, an entity name or an alias in a tool call into the player's id.

A room with several players has a default: the player named (or with an alias)
like the room, else one that is playing, else the first by name.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from ._library import MUSIC_ASSISTANT, MusicLibrary
from ._sources import KIND, PROVIDER, MusicSources, add_parameters
from ._trace import step

if TYPE_CHECKING:
    from homeassistant.components import conversation

# These three together are Music Assistant's own MCP server. Home Assistant puts
# the server's name in front: music-assistant__play.
_SIGNATURE = ("get_players", "play", "control_player")
# Home Assistant's own tools for finding and playing media. They do not reach Music
# Assistant's search, and next to its tools the model picks the wrong ones.
_REPLACED_TOOLS = (
    "media_player__search_media",
    "media_player__play_media",
    "HassMediaSearchAndPlay",
)
# How to deal with names that speech recognition got wrong.
_LISTENING = (
    "Music requests come from speech recognition, which often gets names wrong. When "
    "a name makes no sense, work out which well-known artist, title or station sounds "
    'like it and pass the correct name ("Bötnis Biers" is Britney Spears). When you '
    "cannot tell what is meant, ask instead of playing something. For an artist, set "
    "media_type to artist; for a station, to radio. When the tool started something "
    "that is clearly not what was asked for, look for the right one with the search "
    "tool and play that; if there is none, say so."
)
# Told once something was played, or the model likes to play it again.
_STARTED = (
    "You have already started the music for this request. Tell the user what is "
    "playing. Do not play it again; play something else only when the result is "
    "clearly not what was asked for."
)
_ACTIVE_STATES = ("playing", "paused", "buffering")


def music_tool_names(names: Iterable[str]) -> frozenset[str]:
    """The tools of Music Assistant's MCP server among *names*."""
    known = set(names)
    for name in known:
        prefix = name.removesuffix(_SIGNATURE[0])
        if prefix != name and all(prefix + tool in known for tool in _SIGNATURE):
            return frozenset(n for n in known if n.startswith(prefix)) if prefix else (
                frozenset(known)
            )
    return frozenset()


def replaced_by_music(name: str) -> bool:
    """True for a tool that Music Assistant's own tools replace."""
    return name.endswith(_REPLACED_TOOLS)


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


@dataclass
class Player:
    """One Music Assistant player as Home Assistant knows it."""

    player_id: str
    name: str
    names: set[str] = field(default_factory=set)
    area_id: str | None = None
    state: str = STATE_UNAVAILABLE

    @property
    def available(self) -> bool:
        return self.state != STATE_UNAVAILABLE


@dataclass
class MusicRooms:
    """Players, their rooms, and the room a request comes from."""

    tools: frozenset[str]
    players: list[Player]
    rooms: dict[str, str]  # area id -> name
    room_names: dict[str, str]  # any name or alias of a room -> area id
    here: str | None = None
    library: MusicLibrary = field(default_factory=MusicLibrary)
    # Which music service to use; None leaves it to Music Assistant.
    sources: MusicSources | None = None
    # What was played in this turn: player and address or name.
    _played: set[tuple[str, str]] = field(default_factory=set)

    def default(self, area_id: str) -> Player | None:
        """The player to use in a room."""
        room_keys = {key for key, room in self.room_names.items() if room == area_id}
        players = [p for p in self.players if p.area_id == area_id]
        if not players:
            return None
        return min(
            players,
            key=lambda player: (
                not player.available,
                not (player.names & room_keys),
                player.state not in _ACTIVE_STATES,
                player.name.casefold(),
            ),
        )

    def resolve(self, wanted: str) -> Player | None:
        """The player meant by a player's name, an alias, an id or a room."""
        key = _key(wanted)
        if not key:
            return self.default(self.here) if self.here else None
        for player in self.players:
            if wanted == player.player_id:
                return player
        # A player that is called like its room is the room's default anyway.
        if key in self.room_names and (
            in_room := self.default(self.room_names[key])
        ):
            return in_room
        named = [player for player in self.players if key in player.names]
        return min(named, key=lambda player: not player.available) if named else None

    def guide(self) -> str:
        """What stays the same for every request: how to find music."""
        return "\n\n".join(
            filter(
                None,
                (
                    _LISTENING,
                    self.sources.guide() if self.sources and self._chooses() else "",
                    self.library.prompt(),
                ),
            )
        )

    def prompt(self) -> str:
        """What the model needs to know about players and rooms."""
        intro = (
            "Music Assistant players by room. Use the Music Assistant tools to find "
            "and play music. As player, pass a name from this list exactly:"
        )
        lines = [intro]
        by_room: dict[str | None, list[Player]] = {}
        for player in self.players:
            by_room.setdefault(player.area_id, []).append(player)
        for area_id, players in sorted(
            by_room.items(), key=lambda item: self.rooms.get(item[0] or "", "\uffff")
        ):
            default = self.default(area_id) if area_id else None
            labels = []
            for player in sorted(players, key=lambda p: (p is not default, p.name)):
                notes = []
                if player is default and len(players) > 1:
                    notes.append("default")
                if not player.available:
                    notes.append("switched off")
                labels.append(player.name + (f" ({', '.join(notes)})" if notes else ""))
            room = self.rooms.get(area_id or "", "No room")
            lines.append(f"- {room}: {', '.join(labels)}")
        if self.here and (nearby := self.default(self.here)):
            lines.append(
                f"The user is in {self.rooms[self.here]}. When no room or player is "
                f"named, use {nearby.name}."
            )
        else:
            place = f"in {self.rooms[self.here]}, which has no player" if (
                self.here
            ) else "in an unknown room"
            lines.append(
                f"The user is {place}. When no room or player is named, use the "
                "player that is playing, or ask where to play."
            )
        return "\n".join(lines)

    def _tool(self, name: str) -> str | None:
        """Music Assistant's tool with this name, as Home Assistant calls it."""
        return next(
            (t for t in self.tools if t == name or t.endswith(f"__{name}")), None
        )

    def _chooses(self) -> bool:
        return self.sources is not None and self._tool("search_music") is not None

    def adapt(self, definition: dict[str, Any]) -> dict[str, Any]:
        """The definition of a tool as the model gets it."""
        if self._chooses() and definition["function"]["name"] == self._tool("play"):
            return add_parameters(definition)
        return definition

    def progress(self) -> str:
        """What the model has to know after it played something."""
        return _STARTED if self._played else ""

    async def async_fix_call(self, name: str, arguments: dict[str, Any]) -> str:
        """Replace rooms and names in the arguments of a tool call by ids.

        Returns the tool to run. That is another one when the model plays the same
        thing a second time in a turn: the music would start all over. It gets to
        see what is playing instead.
        """
        play = name == self._tool("play")
        if play:
            await self._fix_media(arguments)
        self._fix_players(arguments)
        if not play or arguments.get("mode", "replace") != "replace":
            return name
        what = (str(arguments.get("player")), str(arguments.get("media")))
        queue = self._tool("get_queue")
        if what in self._played and queue is not None:
            step("%s was already started; not starting it again", what[1])
            arguments.clear()
            arguments["player"] = what[0]
            return queue
        self._played.add(what)
        return name

    async def _fix_media(self, arguments: dict[str, Any]) -> None:
        # Our own parameters; Music Assistant would refuse them.
        kind = str(arguments.pop(KIND, None) or "") if self._chooses() else ""
        provider = str(arguments.pop(PROVIDER, None) or "") if self._chooses() else ""
        # Something saved is meant, unless the user wants it from elsewhere.
        if (
            isinstance(media := arguments.get("media"), str)
            and not provider
            and (saved := self.library.find(media, arguments.get("media_type")))
        ):
            step('"%s" is the saved %s %s', media, saved.kind, saved.uri)
            arguments["media"] = saved.uri
            return
        search = self._tool("search_music")
        if self.sources is not None and search is not None:
            await self.sources.async_choose(search, arguments, kind, provider)

    def _fix_players(self, arguments: dict[str, Any]) -> None:
        if isinstance(wanted := arguments.get("player"), str):
            arguments["player"] = self._fixed(wanted)
        if isinstance(members := arguments.get("members"), list):
            arguments["members"] = [
                self._fixed(member) if isinstance(member, str) else member
                for member in members
            ]

    def _fixed(self, wanted: str) -> str:
        player = self.resolve(wanted)
        if player is None:
            step('Music player "%s" is unknown here; passing it on as it is', wanted)
            return wanted
        if player.player_id != wanted:
            step(
                'Music player "%s" is %s (%s)', wanted, player.name, player.player_id
            )
        return player.player_id

    async def fix_calls(
        self, stream: AsyncIterator[conversation.AssistantContentDeltaDict]
    ) -> AsyncIterator[conversation.AssistantContentDeltaDict]:
        """Fix the player in every Music Assistant call of a model's answer."""
        async for delta in stream:
            for call in delta.get("tool_calls") or []:
                if call.tool_name in self.tools and isinstance(call.tool_args, dict):
                    call.tool_name = await self.async_fix_call(
                        call.tool_name, call.tool_args
                    )
            yield delta


@callback
def async_music_rooms(
    hass: HomeAssistant,
    tool_names: Iterable[str],
    device_id: str | None,
    *,
    room: str | None = None,
    library: MusicLibrary | None = None,
    sources: MusicSources | None = None,
) -> MusicRooms | None:
    """Players and rooms for this request; None without tools or players.

    *room* is the name of the user's room when there is no device to tell it.
    """
    if not (tools := music_tool_names(tool_names)):
        return None
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    areas = ar.async_get(hass)

    players = []
    for entry in entities.entities.values():
        if (
            entry.platform != MUSIC_ASSISTANT
            or entry.domain != "media_player"
            or entry.disabled_by is not None
            or entry.hidden_by is not None
        ):
            continue
        device = devices.async_get(entry.device_id) if entry.device_id else None
        state = hass.states.get(entry.entity_id)
        names = [
            entry.name,
            state.name if state else None,
            getattr(device, "name_by_user", None),
            getattr(device, "name", None),
            # Aliases can hold a marker that stands for the entity's own name.
            *entry.aliases,
        ]
        usable = [name for name in names if isinstance(name, str) and name.strip()]
        if not usable:
            continue
        players.append(
            Player(
                player_id=str(entry.unique_id),
                name=usable[0],
                names={_key(name) for name in usable},
                area_id=entry.area_id or getattr(device, "area_id", None),
                state=state.state if state else STATE_UNAVAILABLE,
            )
        )
    if not players:
        step("Music Assistant's tools are there, but Home Assistant has no players")
        return None

    rooms: dict[str, str] = {}
    room_names: dict[str, str] = {}
    for area in areas.async_list_areas():
        rooms[area.id] = area.name
        for name in (area.name, *area.aliases):
            room_names.setdefault(_key(name), area.id)
    request_device = devices.async_get(device_id) if device_id else None
    here = getattr(request_device, "area_id", None)
    if here is None and room:
        here = room_names.get(_key(room))
    found = MusicRooms(
        tools,
        players,
        rooms,
        room_names,
        here if here in rooms else None,
        library or MusicLibrary(),
        sources,
    )
    step(
        "Music: %d players in %d rooms, request from %s",
        len(players),
        len({p.area_id for p in players if p.area_id}),
        rooms.get(found.here or "", "an unknown room"),
    )
    return found
