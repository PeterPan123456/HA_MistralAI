"""Model settings that every chat request of a config entry shares."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._models import reasoning_effort
from .const import (
    CONF_MAX_TOKENS,
    CONF_MODEL,
    CONF_REASONING_EFFORT,
    CONF_TEMPERATURE,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_TEMPERATURE,
    fixed_temperature,
)

if TYPE_CHECKING:
    from . import MistralConfigEntry


def chat_settings(
    entry: MistralConfigEntry, *, model: str | None = None, spoken: bool = True
) -> dict[str, Any]:
    """Model, length, temperature and reasoning effort from the options.

    Reasoning delays the first word, so the option applies to conversations
    (*spoken*). AI Tasks keep the model's own default.
    """
    opts = entry.options
    model = model or opts.get(CONF_MODEL, DEFAULT_MODEL)
    settings: dict[str, Any] = {
        "model": model,
        "max_tokens": int(opts.get(CONF_MAX_TOKENS, DEFAULT_MAX_TOKENS)),
    }
    if not fixed_temperature(model):
        temperature = float(opts.get(CONF_TEMPERATURE, DEFAULT_TEMPERATURE))
        settings["temperature"] = max(0.0, min(1.0, temperature))
    if spoken:
        effort = reasoning_effort(
            opts.get(CONF_REASONING_EFFORT, DEFAULT_REASONING_EFFORT),
            model,
            entry.runtime_data.models,
        )
        if effort is not None:
            settings["reasoning_effort"] = effort
    return settings
