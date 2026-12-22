"""Choose the music service before Music Assistant plays something.

Music Assistant searches all services at once and plays the best match by name.
With SoundCloud next to Spotify, "Britney Spears" can be a remix. The options say
which services to use for normal music and which for DJ sets and mixes. So the
model only says what to play and which of the two it is; this module searches, picks
a result from the right service and passes on its address.

An address starts with the service: ``spotify--cTmKAG5F://track/5u7Q``.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from ._trace import step
from .api import describe_error
from .const import CONF_MUSIC_PROVIDERS, CONF_MUSIC_SET_PROVIDERS

# Runs one of Music Assistant's tools and returns its result.
type CallTool = Callable[[str, dict[str, Any]], Awaitable[Any]]

KIND = "kind"
PROVIDER = "provider"
DJ_SET = "dj_set"
# What the model can tell about a request; Music Assistant never sees these.
_EXTRA_PARAMETERS: dict[str, Any] = {
    KIND: {
        "type": "string",
        "enum": ["music", DJ_SET],
        "description": (
            "dj_set for a DJ set, a mix or a recording from a club or festival "
            '("ein Set von der Fusion"); music for everything else.'
        ),
    },
    PROVIDER: {
        "type": "string",
        "description": (
            "Only when the user names a music service: its name, such as spotify "
            "or soundcloud."
        ),
    },
}
_GUIDE = (
    "To play something, call the play tool once, directly with its name, without "
    "searching first: the right music service is chosen automatically. For a song or "
    'an album, put the artist into the name too ("Toxic Britney Spears"). For a DJ '
    'set, describe it ("Fusion Festival set").'
)
_SEARCHED = (None, "any", "track", "album", "artist", "playlist")
_SEARCH_LIMIT = 25
# Shorter tracks are songs, not sets.
_SET_SECONDS = 1200
# Versions nobody means unless they say so.
_ALTERED = ("remix", "bootleg", "karaoke", "cover", "tribute", "nightcore", "sped")
_SET_WORDS = ("set", "mix", "mixtape", "liveset")
_SAME = {"youtube": "ytmusic", "youtubemusic": "ytmusic"}


def _plain(text: str) -> str:
    return "".join(char for char in text.casefold() if char.isalnum())


def _words(text: str) -> set[str]:
    return set(
        "".join(c if c.isalnum() else " " for c in text.casefold()).split()
    )


def service_of(uri: str) -> str:
    """The service an address belongs to."""
    return uri.partition("://")[0].partition("--")[0]


def _is_from(uri: str, provider: str) -> bool:
    wanted = _SAME.get(_plain(provider), _plain(provider))
    service = _plain(service_of(uri))
    return bool(wanted) and bool(service) and (wanted in service or service in wanted)


@dataclass(frozen=True)
class MusicSources:
    """The services to use, from the options."""

    music: tuple[str, ...]
    sets: tuple[str, ...]
    call_tool: CallTool

    def guide(self) -> str:
        """How the model should ask for music."""
        return _GUIDE

    async def async_choose(
        self, search_tool: str, arguments: dict[str, Any], kind: str, provider: str
    ) -> None:
        """Replace the name in the arguments of the play tool by an address."""
        media = arguments.get("media")
        media_type = arguments.get("media_type")
        if not isinstance(media, str) or "://" in media or not media.strip():
            return
        is_set = kind == DJ_SET
        if not is_set and media_type not in _SEARCHED:
            return
        preferred = self.sets if is_set else self.music
        if not provider and not preferred:
            return
        query = media
        if is_set:
            media_type = "any"
            if not _words(media) & set(_SET_WORDS):
                query = f"{media} set"
        try:
            result = await self.call_tool(
                search_tool,
                {
                    "query": query,
                    "media_type": media_type or "any",
                    "limit": _SEARCH_LIMIT,
                },
            )
        except (HomeAssistantError, vol.Invalid) as err:
            step("Choosing a music service failed: %s", describe_error(err))
            return
        items = _items(result)
        if not items:
            return
        # What the user named, then the options, then anything at all.
        providers: tuple[str, ...] = ()
        fitting = items
        for wanted in ((provider,) if provider else (), preferred):
            if not wanted:
                continue
            found = [i for i in items if any(_is_from(i["uri"], p) for p in wanted)]
            if found:
                providers, fitting = wanted, found
                break
            step('Nothing for "%s" on %s', query, ", ".join(wanted))
        chosen = min(
            enumerate(fitting),
            key=lambda pair: (
                *(_set_rank if is_set else _music_rank)(pair[1], query),
                _provider_rank(pair[1]["uri"], providers),
                pair[0],
            ),
        )[1]
        step(
            'Chose "%s" from %s for "%s"',
            chosen.get("name"),
            service_of(chosen["uri"]),
            media,
        )
        arguments["media"] = chosen["uri"]
        if chosen.get("media_type"):
            arguments["media_type"] = chosen["media_type"]


def _provider_rank(uri: str, providers: tuple[str, ...]) -> int:
    return next(
        (n for n, provider in enumerate(providers) if _is_from(uri, provider)),
        len(providers),
    )


def _missing(item: Mapping[str, Any], query: str) -> int:
    """How many words of the request the result does not have."""
    artists = item.get("artists")
    text = " ".join(
        [str(item.get("name") or ""), *map(str, artists or [])]
    )
    return len(_words(query) - _words(text))


def _music_rank(item: Mapping[str, Any], query: str) -> tuple[Any, ...]:
    name = str(item.get("name") or "")
    altered = (_words(name) - _words(query)) & set(_ALTERED)
    return _missing(item, query), bool(altered), _plain(name) != _plain(query)


def _set_rank(item: Mapping[str, Any], query: str) -> tuple[Any, ...]:
    duration = item.get("duration")
    long = isinstance(duration, int | float) and duration >= _SET_SECONDS
    order = 0 if long else 1 if item.get("media_type") == "playlist" else 2
    return order, _missing(item, query)


def _items(result: Any) -> list[dict[str, Any]]:
    """The results in the answer of the search tool."""
    data = getattr(result, "data", result)
    if not isinstance(data, dict):
        return []
    found = data.get("structuredContent") or data
    if "items" not in found:
        for part in data.get("content") or []:
            try:
                parsed = json.loads(part["text"])
            except (KeyError, TypeError, ValueError):
                continue
            if isinstance(parsed, dict) and "items" in parsed:
                found = parsed
                break
    items = found.get("items")
    return [
        item
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict) and "://" in str(item.get("uri") or "")
    ]


def music_sources(
    options: Mapping[str, Any], api: llm.APIInstance
) -> MusicSources | None:
    """The choice made in the options; None when there is none."""
    music = tuple(options.get(CONF_MUSIC_PROVIDERS) or ())
    sets = tuple(options.get(CONF_MUSIC_SET_PROVIDERS) or ())
    if not music and not sets:
        return None

    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        return await api.async_call_tool(
            llm.ToolInput(tool_name=name, tool_args=arguments)
        )

    return MusicSources(music, sets, call_tool)


def add_parameters(definition: dict[str, Any]) -> dict[str, Any]:
    """The definition of the play tool with our own parameters."""
    function = definition["function"]
    parameters = function["parameters"]
    return {
        **definition,
        "function": {
            **function,
            "parameters": {
                **parameters,
                "properties": {**parameters.get("properties", {}), **_EXTRA_PARAMETERS},
                "required": [*parameters.get("required", []), KIND],
            },
        },
    }
