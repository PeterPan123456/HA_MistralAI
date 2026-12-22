"""Music Assistant's tools for a client that brings its own tools.

Kiosk Satellite gets its tools from Home Assistant's MCP server, which knows
Assist but not Music Assistant's MCP server. When that server is selected in this
integration's options, the relay offers its tools as well and runs them here.
"""
from __future__ import annotations

import logging
import re
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from ._music import MusicRooms, async_music_rooms
from ._sources import music_sources
from ._trace import SLOW_TOOL_SECONDS, shorten, step
from .api import describe_error
from .const import DOMAIN
from .conversation import _format_tool, _tool_result_to_json

if TYPE_CHECKING:
    from . import MistralConfigEntry

# Kiosk Satellite puts this sentence into its instructions.
_ROOM = re.compile(r"The device is in the (.+?) area\.")
# Commands of Music Assistant's control_player after which music plays.
_PLAYING_COMMANDS = ("play", "play_pause", "next", "previous")


def _starts_music(name: str, arguments: dict[str, Any]) -> bool:
    """True for a tool call after which the user wants to hear music."""
    tool = name.rpartition("__")[2]
    return tool == "play" or (
        tool == "control_player" and arguments.get("command") in _PLAYING_COMMANDS
    )


class OwnTools:
    """The tools this integration runs itself, for one answer."""

    def __init__(self, api: llm.APIInstance, music: MusicRooms) -> None:
        self._api = api
        self.music = music
        self.started_music = False
        self.definitions = [
            music.adapt(_format_tool(tool, api.custom_serializer))
            for tool in api.tools
            if tool.name in music.tools
        ]

    def __contains__(self, name: object) -> bool:
        return name in self.music.tools

    async def async_call(self, call_id: str, name: str, arguments: Any) -> str:
        """Run a tool and return its result, or its error, for the model."""
        arguments = dict(arguments) if isinstance(arguments, dict) else {}
        name = await self.music.async_fix_call(name, arguments)
        step("Tool call %s %s", name, shorten(arguments))
        started = time.monotonic()
        failed = False
        try:
            result: Any = await self._api.async_call_tool(
                llm.ToolInput(tool_name=name, tool_args=arguments, id=call_id)
            )
        except (HomeAssistantError, vol.Invalid) as err:
            failed = True
            result = SimpleNamespace(
                data={"error": type(err).__name__, "error_text": describe_error(err)},
                error=True,
            )
        content: Any = (
            SimpleNamespace(result=result)
            if hasattr(result, "data")
            else SimpleNamespace(tool_result=result)
        )
        text = _tool_result_to_json(content)
        seconds = time.monotonic() - started
        data = getattr(result, "data", result)
        failed = (
            failed
            or bool(getattr(result, "error", False))
            or (isinstance(data, dict) and bool(data.get("isError")))
        )
        if not failed and _starts_music(name, arguments):
            self.started_music = True
        step(
            "Tool %s %s after %.2f s: %s",
            name,
            "failed" if failed else "answered",
            seconds,
            shorten(text),
            level=logging.WARNING
            if failed or seconds >= SLOW_TOOL_SECONDS
            else logging.DEBUG,
        )
        return text


async def async_own_tools(
    hass: HomeAssistant,
    entry: MistralConfigEntry,
    instructions: str,
    language: str | None,
) -> OwnTools | None:
    """Music Assistant's tools from the options; None when they are not selected."""
    if not (selected := entry.options.get(CONF_LLM_HASS_API)):
        return None
    try:
        api = await llm.async_get_api(
            hass,
            selected,
            llm.LLMContext(
                platform=DOMAIN,
                context=Context(),
                language=language,
                assistant="conversation",
                device_id=None,
            ),
        )
    except HomeAssistantError as err:
        step("Music Assistant's tools are not available: %s", describe_error(err))
        return None
    library = entry.runtime_data.music_library
    library.async_refresh_if_old(hass, entry)
    room = _ROOM.search(instructions)
    music = async_music_rooms(
        hass,
        [tool.name for tool in api.tools],
        None,
        room=room.group(1) if room else None,
        library=library,
        sources=music_sources(entry.options, api),
    )
    return OwnTools(api, music) if music else None
