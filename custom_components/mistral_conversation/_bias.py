"""Names from the home as a spelling hint for speech recognition (MA-18).

Voxtral takes a short list of terms it should expect. Areas, floors and the
entities exposed to Assist are the words people say most and the ones a general
model gets wrong most ("Hue Go", "Wintergarten").
"""
from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr

from .const import (
    CONF_STT_USE_HOME_NAMES,
    DEFAULT_STT_USE_HOME_NAMES,
    STT_MAX_BIAS_TERMS,
)

if TYPE_CHECKING:
    from . import MistralConfigEntry

# Going through all entities for every voice command would be wasteful.
_CACHE_SECONDS = 300
_MAX_TERM_CHARS = 60
# Things people name in a command come before sensors.
_SPOKEN_DOMAINS = (
    "light",
    "switch",
    "cover",
    "climate",
    "media_player",
    "scene",
    "script",
    "fan",
    "vacuum",
    "lock",
    "todo",
)


def pick_terms(names: Iterable[object], limit: int = STT_MAX_BIAS_TERMS) -> list[str]:
    """The first *limit* usable names, without duplicates."""
    terms: dict[str, str] = {}
    for name in names:
        # Aliases can hold a marker object that stands for the entity's own name.
        if not isinstance(name, str):
            continue
        term = " ".join(name.split())
        if len(term) > _MAX_TERM_CHARS or not any(c.isalpha() for c in term):
            continue
        terms.setdefault(term.casefold(), term)
        if len(terms) >= limit:
            break
    return list(terms.values())


@callback
def _home_names(hass: HomeAssistant) -> Iterator[object]:
    for area in ar.async_get(hass).async_list_areas():
        yield area.name
        yield from sorted(area.aliases)
    for floor in fr.async_get(hass).async_list_floors():
        yield floor.name
        yield from sorted(floor.aliases)

    registry = er.async_get(hass)
    exposed = [
        state
        for state in hass.states.async_all()
        if async_should_expose(hass, "conversation", state.entity_id)
    ]
    exposed.sort(
        key=lambda state: (
            _SPOKEN_DOMAINS.index(state.domain)
            if state.domain in _SPOKEN_DOMAINS
            else len(_SPOKEN_DOMAINS),
            state.entity_id,
        )
    )
    for state in exposed:
        yield state.name
        if (entry := registry.async_get(state.entity_id)) is not None:
            yield from sorted(a for a in entry.aliases if isinstance(a, str))


@callback
def async_context_bias(hass: HomeAssistant, entry: MistralConfigEntry) -> list[str]:
    """Terms to send with a transcription; empty when the option is off."""
    if not entry.options.get(CONF_STT_USE_HOME_NAMES, DEFAULT_STT_USE_HOME_NAMES):
        return []
    runtime = entry.runtime_data
    now = time.monotonic()
    if runtime.bias_terms is not None and now - runtime.bias_terms[0] < _CACHE_SECONDS:
        return runtime.bias_terms[1]
    try:
        terms = pick_terms(_home_names(hass))
    except KeyError:
        # Home Assistant's list of exposed entities is not loaded (yet).
        return []
    runtime.bias_terms = (now, terms)
    return terms
