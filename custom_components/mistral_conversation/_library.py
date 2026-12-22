"""The user's own stations, playlists and artists from Music Assistant.

Speech recognition does not know that "radioeins" is a station, and Music
Assistant searches the whole world for "Radio 1". The names saved in Music
Assistant help twice: as a spelling hint for speech recognition, and as a list
from which the model picks what the user means. Something on the list is played by
its address, without a search.

They are read in the background, so a voice command never waits for them.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .api import describe_error

if TYPE_CHECKING:
    from . import MistralConfigEntry

_LOGGER = logging.getLogger(__name__)

MUSIC_ASSISTANT = "music_assistant"
MAX_AGE = 1800
# Try again sooner while there is nothing: Music Assistant may still be starting.
RETRY_AFTER = 60
# What to read, the most important first: media type and arguments.
_QUERIES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("radio", {"favorite": True, "limit": 40}),
    ("artist", {"favorite": True, "limit": 40}),
    ("playlist", {"favorite": True, "limit": 20}),
    ("radio", {"limit": 40}),
    ("playlist", {"limit": 20}),
    ("artist", {"limit": 30, "order_by": "play_count_desc"}),
)
_HEADINGS = {"radio": "Radio stations", "playlist": "Playlists", "artist": "Artists"}
_MAX_NAME = 60


def _key(name: str) -> str:
    """Compare names without case, spaces and punctuation."""
    return "".join(char for char in name.casefold() if char.isalnum())


@dataclass(frozen=True)
class SavedMedia:
    """A station, playlist or artist."""

    kind: str
    name: str
    uri: str


class MusicLibrary:
    """What the user saved in Music Assistant."""

    def __init__(self) -> None:
        self.items: list[SavedMedia] = []
        self._read_at: float | None = None

    def names(self) -> list[str]:
        """All names, the most important first."""
        return [item.name for item in self.items]

    def find(self, name: str, kind: str | None = None) -> SavedMedia | None:
        """The saved item with this name; radio stations win over the rest."""
        if not (key := _key(name)):
            return None
        return next(
            (
                item
                for item in self.items
                if _key(item.name) == key and kind in (None, "any", item.kind)
            ),
            None,
        )

    def prompt(self) -> str:
        """The list for the model; empty when nothing is saved."""
        lines = [
            f"- {heading}: {'; '.join(names)}"
            for kind, heading in _HEADINGS.items()
            if (names := [item.name for item in self.items if item.kind == kind])
        ]
        if not lines:
            return ""
        intro = (
            "Saved in the user's Music Assistant. When the user means one of these, "
            'even if it is heard or written a little differently ("Radio 1" for '
            '"radioeins"), pass its name from this list exactly:'
        )
        return "\n".join([intro, *lines])

    @callback
    def async_refresh_if_old(
        self, hass: HomeAssistant, entry: MistralConfigEntry
    ) -> None:
        """Read the names again in the background when they are old."""
        age = None if self._read_at is None else time.monotonic() - self._read_at
        if age is not None and age < (MAX_AGE if self.items else RETRY_AFTER):
            return
        if not hass.services.has_service(MUSIC_ASSISTANT, "get_library"):
            return
        self._read_at = time.monotonic()
        entry.async_create_background_task(
            hass, self.async_refresh(hass), "mistral_music_library"
        )

    async def async_refresh(self, hass: HomeAssistant) -> None:
        """Read the names from every Music Assistant server."""
        self._read_at = time.monotonic()
        found: dict[str, SavedMedia] = {}
        failed = False
        for server in hass.config_entries.async_entries(MUSIC_ASSISTANT):
            if server.state is not ConfigEntryState.LOADED:
                continue
            for kind, arguments in _QUERIES:
                try:
                    response = await hass.services.async_call(
                        MUSIC_ASSISTANT,
                        "get_library",
                        {
                            "config_entry_id": server.entry_id,
                            "media_type": kind,
                            **arguments,
                        },
                        blocking=True,
                        return_response=True,
                    )
                except Exception as err:  # noqa: BLE001 - only a help, never a failure
                    failed = True
                    _LOGGER.debug(
                        "Reading %s from Music Assistant failed: %s",
                        kind,
                        describe_error(err),
                    )
                    continue
                for item in _saved(kind, (response or {}).get("items")):
                    found.setdefault(item.uri, item)
        if found or not failed:
            self.items = list(found.values())
        _LOGGER.debug("Music Assistant: %d saved names", len(self.items))


def _saved(kind: str, items: Any) -> Iterable[SavedMedia]:
    for item in items if isinstance(items, list) else []:
        name = " ".join(str(item.get("name") or "").split())
        uri = item.get("uri")
        if name and uri and len(name) <= _MAX_NAME:
            yield SavedMedia(kind, name, str(uri))
