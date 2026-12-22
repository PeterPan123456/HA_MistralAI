"""Which Mistral models exist, which to use, and what to do when one is retired.

The lists in the options dialog come from ``GET /v1/models``, so a new model can
be chosen on the day Mistral releases it. ``auto`` picks the newest speech model.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from .api import describe_error
from .const import (
    CHAT_MODELS,
    CONF_MODEL,
    CONF_STT_MODEL,
    CONF_TTS_MODEL,
    DEFAULT_MODEL,
    DOMAIN,
    MODEL_AUTO,
    MODEL_AUTO_REALTIME,
    REASONING_DEFAULT,
    REASONING_LEVELS,
    STT_MODEL,
    STT_REALTIME_MODEL,
    TTS_MODEL,
)

if TYPE_CHECKING:
    from . import MistralConfigEntry

_LOGGER = logging.getLogger(__name__)

# Mistral retires models without warning, and HA can run for weeks.
MODEL_CHECK_INTERVAL = timedelta(hours=24)
# A dated or -latest suffix: ministral-8b-2410, mistral-small-latest.
_VERSION_SUFFIX = re.compile(r"-(\d{4}|latest)$")


STT = "stt"
TTS = "tts"
OFFLINE = "offline"
REALTIME = "realtime"

_CAPABILITY_KEYS = {
    STT: "audio_transcription_capabilities",
    TTS: "audio_speech_capabilities",
}
# The version of a speech model: voxtral-mini-transcribe-realtime-3-1 -> (3, 1).
# Dated ids (voxtral-mini-2602) are the older naming and never match.
_SPEECH_VERSION = re.compile(r"-(\d{1,2})(?:-(\d{1,2}))?$")
# "auto" follows the cheap, fast size; Small Transcribe has to be chosen.
_AUTO_PREFIX = {
    (STT, OFFLINE): "voxtral-mini-transcribe",
    (STT, REALTIME): "voxtral-mini-transcribe-realtime",
    (TTS, OFFLINE): "voxtral-mini-tts",
    (TTS, REALTIME): "voxtral-mini-tts",
}
_AUTO_FALLBACK = {
    (STT, OFFLINE): STT_MODEL,
    (STT, REALTIME): STT_REALTIME_MODEL,
    (TTS, OFFLINE): TTS_MODEL,
    (TTS, REALTIME): TTS_MODEL,
}


def speech_modes(item: dict[str, Any], kind: str) -> set[str]:
    """The modes (offline, realtime) a listed model has for *kind*; empty if none.

    Mistral reports them per model. The id decides when the field is missing.
    """
    capabilities = item.get(_CAPABILITY_KEYS[kind])
    if isinstance(capabilities, dict) and isinstance(capabilities.get("modes"), list):
        return {mode for mode in capabilities["modes"] if mode in (OFFLINE, REALTIME)}
    model = str(item.get("id") or "")
    if not model.startswith("voxtral"):
        return set()
    if kind == TTS:
        return {OFFLINE, REALTIME} if "-tts" in model else set()
    if "transcribe" not in model:
        return set()
    return {REALTIME} if "realtime" in model else {OFFLINE}


def newest_speech_model(
    kind: str, mode: str, models: list[dict[str, Any]] | None
) -> str:
    """The newest listed speech model for *kind* and *mode*."""
    prefix = _AUTO_PREFIX[kind, mode]
    best: tuple[tuple[int, int], str] | None = None
    for item in models or []:
        model = str(item.get("id") or "")
        match = _SPEECH_VERSION.search(model)
        if match is None or model[: match.start()] != prefix:
            continue
        if mode not in speech_modes(item, kind):
            continue
        # voxtral-mini-tts-3 is an alias of some 3.x: prefer the full version.
        version = (int(match[1]), int(match[2]) if match[2] else -1)
        if best is None or version > best[0]:
            best = (version, model)
    return best[1] if best else _AUTO_FALLBACK[kind, mode]


def resolve_stt_model(
    configured: str, models: list[dict[str, Any]] | None
) -> tuple[str, bool]:
    """``(model id, uses the realtime API)`` for the speech-to-text option."""
    if configured == MODEL_AUTO:
        return newest_speech_model(STT, OFFLINE, models), False
    if configured == MODEL_AUTO_REALTIME:
        return newest_speech_model(STT, REALTIME, models), True
    for item in models or []:
        if model_available(configured, [item]):
            modes = speech_modes(item, STT)
            if modes:
                return configured, OFFLINE not in modes
    return configured, "realtime" in configured


def resolve_tts_model(configured: str, models: list[dict[str, Any]] | None) -> str:
    """The model id for the text-to-speech option."""
    if configured == MODEL_AUTO:
        return newest_speech_model(TTS, OFFLINE, models)
    return configured


def _capability(
    model: str, models: list[dict[str, Any]] | None, kind: str
) -> dict[str, Any]:
    for item in models or []:
        if model_available(model, [item]):
            capabilities = item.get(_CAPABILITY_KEYS[kind])
            return capabilities if isinstance(capabilities, dict) else {}
    return {}


def tts_speaks_realtime(model: str, models: list[dict[str, Any]] | None) -> bool:
    """False only when Mistral says this model has no realtime mode."""
    modes = _capability(model, models, TTS).get("modes")
    return not isinstance(modes, list) or REALTIME in modes


def stt_accepts_bias(model: str, models: list[dict[str, Any]] | None) -> bool:
    """False only when Mistral says this model takes no context bias."""
    return _capability(model, models, STT).get("context_bias") is not False


def stt_languages(model: str, models: list[dict[str, Any]] | None) -> list[str]:
    """The languages Mistral reports for this model; empty when unknown."""
    languages = _capability(model, models, STT).get("languages")
    if not isinstance(languages, list):
        return []
    return [code for code in languages if isinstance(code, str) and code]


def stt_language(
    model: str, models: list[dict[str, Any]] | None, language: str | None
) -> str | None:
    """*language* if this model takes it, else None: the model detects it.

    An older model without a language setting refuses the whole request.
    """
    if not language:
        return None
    languages = _capability(model, models, STT).get("languages")
    if isinstance(languages, list) and language not in languages:
        return None
    return language


def _without_aliases(
    items: list[dict[str, Any]], rank: Callable[[str], tuple[Any, ...]]
) -> list[str]:
    """One id per model: Mistral lists every alias as a model of its own."""
    ids = {item["id"] for item in items}
    chosen: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item["id"] in seen:
            continue
        aliases = item.get("aliases")
        names = {item["id"], *(aliases if isinstance(aliases, list) else [])} & ids
        seen |= names
        chosen.append(min(names, key=rank))
    return chosen


def chat_model_options(
    models: list[dict[str, Any]] | None, current: str
) -> list[str]:
    """Chat models for the options dialog: recommended ones first.

    Without a model list, the recommended models. The configured model is always
    offered, so saving the dialog never changes it by accident.
    """
    if not models:
        options = list(CHAT_MODELS)
    else:
        options = [m for m in CHAT_MODELS if model_available(m, models)]
        usable = []
        for item in models:
            capabilities = item.get("capabilities")
            if (
                isinstance(item.get("id"), str)
                and isinstance(capabilities, dict)
                and capabilities.get("completion_chat")
                and capabilities.get("function_calling")
                and not item.get("archived")
            ):
                usable.append(item)
        found = _without_aliases(
            usable,
            lambda m: (m not in CHAT_MODELS, not m.endswith("-latest"), len(m), m),
        )
        options += sorted(set(found) - set(options))
    if current not in options:
        options.insert(0, current)
    return options


def speech_model_options(
    kind: str, models: list[dict[str, Any]] | None, current: str
) -> list[str]:
    """Speech models for the options dialog: automatic choices, then newest first."""
    options = [MODEL_AUTO, MODEL_AUTO_REALTIME] if kind == STT else [MODEL_AUTO]

    def newest_first(model: str) -> tuple[int, int, str]:
        match = _SPEECH_VERSION.search(model)
        if match is None:
            return (0, 0, model)
        return (-int(match[1]), -int(match[2] or 0), model)

    found = _without_aliases(
        [
            item
            for item in models or []
            if isinstance(item.get("id"), str)
            and speech_modes(item, kind)
            and not item.get("archived")
        ],
        # The full version ("-3-0") says more than the short alias ("-3").
        lambda m: (_SPEECH_VERSION.search(m) is None, -len(m), m),
    )
    options += sorted(found, key=newest_first)
    if current not in options:
        options.append(current)
    return options


def reasoning_effort(
    configured: str, model: str, models: list[dict[str, Any]] | None
) -> str | None:
    """The ``reasoning_effort`` to send for *model*, or None to send nothing.

    Every model accepts other levels and refuses the rest with an error, so the
    setting is only sent when Mistral lists the model's levels.
    """
    if configured == REASONING_DEFAULT:
        return None
    for item in models or []:
        if model_available(model, [item]):
            levels = item.get("reasoning_efforts")
            if not isinstance(levels, list) or not levels:
                return None
            known = [level for level in REASONING_LEVELS if level in levels]
            if not known:
                return None
            if configured in known:
                return configured
            if configured not in REASONING_LEVELS:  # "lowest"
                return known[0]
            # The closest level that is not lower, else the highest one.
            wanted = REASONING_LEVELS.index(configured)
            return next(
                (v for v in known if REASONING_LEVELS.index(v) >= wanted), known[-1]
            )
    return None


def issue_id(entry_id: str, option: str = CONF_MODEL) -> str:
    """Repair issue id for the retired-model issue of one config entry."""
    if option == CONF_MODEL:
        return f"model_retired_{entry_id}"
    return f"model_retired_{option}_{entry_id}"


def configured_model(entry: MistralConfigEntry, option: str) -> str:
    default = DEFAULT_MODEL if option == CONF_MODEL else MODEL_AUTO
    return entry.options.get(option, default)


def model_available(model: str, models: list[dict[str, Any]]) -> bool:
    """True when *model* is an id or alias in a GET /v1/models list."""
    for item in models:
        aliases = item.get("aliases")
        if model == item.get("id") or (isinstance(aliases, list) and model in aliases):
            return True
    return False


def suggest_replacement(model: str, models: list[dict[str, Any]]) -> str:
    """The model to suggest instead of the retired *model*.

    1. The ``-latest`` alias of the same model name, if it exists.
    2. Else the first recommended model (``CHAT_MODELS``) of the same family,
       the text before the first ``-`` (``ministral``, ``mistral``).
    3. Else ``DEFAULT_MODEL``.
    """
    latest = f"{_VERSION_SUFFIX.sub('', model)}-latest"
    if latest != model and model_available(latest, models):
        return latest
    family = model.split("-")[0]
    for candidate in CHAT_MODELS:
        if candidate.split("-")[0] == family and model_available(candidate, models):
            return candidate
    return DEFAULT_MODEL


def async_clear_stale_issue(hass: HomeAssistant, entry: MistralConfigEntry) -> None:
    """Delete a retired-model issue that is about another model than now.

    The user may have picked a new model by hand while the next model check
    could not run (a rate-limited /models call leaves the issue as it was).
    """
    for option in (CONF_MODEL, CONF_STT_MODEL, CONF_TTS_MODEL):
        issue = ir.async_get(hass).async_get_issue(
            DOMAIN, issue_id(entry.entry_id, option)
        )
        if issue is None:
            continue
        if (issue.data or {}).get("model") != configured_model(entry, option):
            ir.async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id, option))


async def async_check_model(hass: HomeAssistant, entry: MistralConfigEntry) -> None:
    """Refresh the model list and the ``model_retired`` issues. Never raises itself.

    A failed or empty model list says nothing about the configured model, so
    it changes nothing (free-tier keys are often rate-limited).
    """
    try:
        models = await entry.runtime_data.client.list_models()
    except HomeAssistantError as err:
        _LOGGER.debug("Mistral model list unavailable: %s", describe_error(err))
        return
    if not models:
        _LOGGER.debug("Mistral model list empty; skipping the model check")
        return
    entry.runtime_data.async_set_models(models)

    for option in (CONF_MODEL, CONF_STT_MODEL, CONF_TTS_MODEL):
        model = configured_model(entry, option)
        if model in (MODEL_AUTO, MODEL_AUTO_REALTIME) or model_available(model, models):
            ir.async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id, option))
            continue
        if option == CONF_MODEL:
            replacement = suggest_replacement(model, models)
        elif option == CONF_STT_MODEL and "realtime" in model:
            replacement = MODEL_AUTO_REALTIME
        else:
            replacement = MODEL_AUTO
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id(entry.entry_id, option),
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="model_retired",
            translation_placeholders={"model": model, "replacement": replacement},
            data={
                "entry_id": entry.entry_id,
                "model": model,
                "replacement": replacement,
                "option": option,
            },
        )
