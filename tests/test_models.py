"""Model lists, "auto" and reasoning levels in ``_models.py``."""
from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.mistral_conversation import _bias, _models
from custom_components.mistral_conversation.const import (
    CHAT_MODELS,
    DOMAIN,
    fixed_temperature,
    supports_web_search,
)

from .conftest import BASE
from .fake_mistral import MODELS, STT_OFFLINE, STT_REALTIME, TTS


@pytest.mark.parametrize(
    ("configured", "models", "expected"),
    [
        ("auto", MODELS, (STT_OFFLINE, False)),
        ("auto_realtime", MODELS, (STT_REALTIME, True)),
        ("auto", None, ("voxtral-mini-transcribe-3-0", False)),
        ("auto_realtime", [], ("voxtral-mini-transcribe-realtime-3-0", True)),
        ("voxtral-small-transcribe-3-1", MODELS, ("voxtral-small-transcribe-3-1", False)),
        (STT_REALTIME, MODELS, (STT_REALTIME, True)),
        (STT_REALTIME, None, (STT_REALTIME, True)),
        ("typed-by-hand", MODELS, ("typed-by-hand", False)),
    ],
)
def test_resolve_stt_model(configured, models, expected) -> None:
    assert _models.resolve_stt_model(configured, models) == expected


def test_auto_follows_new_versions() -> None:
    newer = [
        *MODELS,
        {"id": "voxtral-mini-transcribe-3-10"},
        {"id": "voxtral-mini-transcribe-4"},
        # Dated ids are the older naming, not version 2602.
        {"id": "voxtral-mini-2602"},
    ]
    assert _models.resolve_stt_model("auto", newer[:-2])[0].endswith("3-10")
    assert _models.resolve_stt_model("auto", newer)[0] == "voxtral-mini-transcribe-4"
    # An alias without the minor version does not win over the full id.
    models = [{"id": "voxtral-mini-tts-3"}, {"id": "voxtral-mini-tts-3-1"}]
    assert _models.resolve_tts_model("auto", models) == TTS
    assert _models.resolve_tts_model("mine", models) == "mine"


def test_speech_modes_without_capabilities() -> None:
    def modes(model: str, kind: str) -> set[str]:
        return _models.speech_modes({"id": model}, kind)

    assert modes("voxtral-mini-transcribe-9", "stt") == {"offline"}
    assert modes("voxtral-mini-transcribe-realtime-9", "stt") == {"realtime"}
    assert modes("voxtral-mini-tts-9", "tts") == {"offline", "realtime"}
    assert modes("voxtral-small-latest", "stt") == set()
    assert modes("voxtral-mini-transcribe-9", "tts") == set()
    assert modes("ministral-8b-latest", "stt") == set()


def test_chat_options() -> None:
    assert _models.chat_model_options(None, CHAT_MODELS[0]) == CHAT_MODELS
    chat = {"completion_chat": True, "function_calling": True}
    models = [
        {"id": "mistral-5-0-nano", "aliases": ["mistral-5-nano"], "capabilities": chat},
        {"id": "mistral-5-nano", "aliases": ["mistral-5-0-nano"], "capabilities": chat},
        {"id": "new-model-2701", "aliases": ["new-model-latest"], "capabilities": chat},
        {"id": "new-model-latest", "aliases": ["new-model-2701"], "capabilities": chat},
        {"id": "old", "aliases": [], "capabilities": chat, "archived": True},
        {"id": "embed", "aliases": None, "capabilities": {"completion_chat": False}},
    ]
    assert _models.chat_model_options(models, "gone") == [
        "gone",
        "mistral-5-nano",
        "new-model-latest",
    ]


def test_speech_options() -> None:
    models = [*MODELS, {"id": "voxtral-mini-tts-latest"}]
    assert _models.speech_model_options("tts", models, "mine") == [
        "auto",
        TTS,
        "voxtral-mini-tts-latest",
        "mine",
    ]
    options = _models.speech_model_options("stt", models, "auto")
    assert options[:3] == ["auto", "auto_realtime", STT_OFFLINE]


@pytest.mark.parametrize(
    ("configured", "levels", "expected"),
    [
        ("default", ["low", "high"], None),
        ("lowest", ["low", "high", "max"], "low"),
        ("lowest", ["none", "high"], "none"),
        ("medium", ["none", "high"], "high"),
        ("high", ["none", "low"], "low"),
        ("high", ["low", "high"], "high"),
        ("lowest", None, None),
        ("lowest", ["odd"], None),
    ],
)
def test_reasoning_effort(configured, levels, expected) -> None:
    models = [{"id": "m", "reasoning_efforts": levels}]
    assert _models.reasoning_effort(configured, "m", models) == expected
    assert _models.reasoning_effort(configured, "other", models) is None


def test_mistral_generations() -> None:
    for model in ("mistral-5-nano", "mistral-6-flash"):
        assert supports_web_search(model)
        assert fixed_temperature(model)
    assert not fixed_temperature("mistral-small-latest")


def test_a_language_is_only_sent_to_models_that_take_it() -> None:
    def model(languages) -> list[dict]:
        return [{"id": "m", "audio_transcription_capabilities": {"languages": languages}}]

    assert _models.stt_language("m", model(["de", "en"]), "de") == "de"
    # voxtral-mini-transcribe-realtime-2602 refuses the request otherwise.
    assert _models.stt_language("m", model([]), "de") is None
    assert _models.stt_language("m", None, "de") == "de"
    assert _models.stt_language("m", None, "") is None


def test_bias_terms() -> None:
    names = ["Küche", "küche ", object(), "x" * 61, "123", "Hue  Go", "Bad"]
    assert _bias.pick_terms(names) == ["Küche", "Hue Go", "Bad"]
    assert _bias.pick_terms(names, limit=2) == ["Küche", "Hue Go"]


async def test_retired_speech_model_creates_an_issue(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = setup_integration
    hass.config_entries.async_update_entry(
        entry, options={"stt_model": "voxtral-mini-transcribe-realtime-2-0"}
    )
    await hass.async_block_till_done()
    await _models.async_check_model(hass, entry)
    issue_id = _models.issue_id(entry.entry_id, "stt_model")
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.data["replacement"] == "auto_realtime"
    assert issue.data["option"] == "stt_model"

    hass.config_entries.async_update_entry(entry, options={"stt_model": "auto"})
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_options_save_speech_models(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = setup_integration
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {"model": "typed-by-hand", "stt_model": "auto_realtime", "tts_model": "auto"},
    )
    assert flow["step_id"] == "settings"
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done()
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["model"] == "typed-by-hand"
    assert entry.options["stt_model"] == "auto_realtime"
    assert entry.options["tts_model"] == "auto"
    assert entry.options["realtime_voice"] == "auto"


async def test_a_saved_voice_survives_a_missing_list(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    entry = setup_integration
    hass.config_entries.async_update_entry(entry, options={"realtime_voice": "mine"})
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["realtime_voice"] == "mine"


async def test_options_without_a_connection(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The last known list is used; without one, the recommended models."""
    entry = setup_integration
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}/models", exc=TimeoutError)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["step_id"] == "init"
    entry.runtime_data.models = None
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["step_id"] == "init"


async def test_options_of_an_entry_that_is_not_loaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    flow = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    assert flow["step_id"] == "settings"
