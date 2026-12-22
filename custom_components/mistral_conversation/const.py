"""Constants for the Mistral AI Conversation integration."""

import re

DOMAIN = "mistral_conversation"

# ---------------------------------------------------------------------------
# Config keys
# ---------------------------------------------------------------------------
CONF_MODEL = "model"
CONF_PROMPT = "prompt"
CONF_MAX_TOKENS = "max_tokens"
CONF_TEMPERATURE = "temperature"
CONF_WEB_SEARCH = "web_search"
CONF_WEB_SEARCH_MODE = "web_search_mode"
CONF_WEB_SEARCH_TRIGGER = "web_search_trigger"
CONF_TTS_MODE = "tts_mode"
# Lives in entry.data (next to the API key), not in the options: it decides which
# host validates the key.
CONF_API_REGION = "api_region"

CONF_TTS_GAIN_DB = "tts_gain_db"
# Speech models: a model id, or one of the AUTO values below.
CONF_STT_MODEL = "stt_model"
CONF_TTS_MODEL = "tts_model"
# Send the names of exposed entities, areas and floors as a spelling hint.
CONF_STT_USE_HOME_NAMES = "stt_use_home_names"
# How long a reasoning model may think before it answers.
CONF_REASONING_EFFORT = "reasoning_effort"
# Voice of the realtime agent and the kiosk relay (they have no TTS picker).
CONF_REALTIME_VOICE = "realtime_voice"
# Note: device control uses HA's native CONF_LLM_HASS_API from homeassistant.const

# tts_mode values
TTS_MODE_STREAM = "stream"
TTS_MODE_BATCH = "batch"
#   realtime — text goes over a WebSocket while the model is still writing it:
#              one intonation for the whole reply, but a slightly later start.
#              Falls back to "stream" when the socket fails before any audio.
TTS_MODE_REALTIME = "realtime"
TTS_MODES = [TTS_MODE_STREAM, TTS_MODE_REALTIME, TTS_MODE_BATCH]

# Speech model values that follow Mistral's releases instead of naming a model.
MODEL_AUTO = "auto"
MODEL_AUTO_REALTIME = "auto_realtime"

# Reasoning effort: "lowest" is the least the chosen model accepts.
REASONING_DEFAULT = "default"
REASONING_LOWEST = "lowest"
REASONING_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
REASONING_EFFORTS = [REASONING_LOWEST, REASONING_DEFAULT, "low", "medium", "high"]

VOICE_AUTO = "auto"

# web_search_mode values
#   model  — the model decides per turn by calling a `web_search` tool. Keeps
#            HA tools available, so one turn can both search and control devices.
#   always — legacy behaviour: every turn goes to the Conversations API (no HA tools).
WEB_SEARCH_MODE_MODEL = "model"
WEB_SEARCH_MODE_ALWAYS = "always"
WEB_SEARCH_MODES = [WEB_SEARCH_MODE_MODEL, WEB_SEARCH_MODE_ALWAYS]

# Name of the synthetic function tool the model calls to request a web search.
# Mistral's built-in {"type": "web_search"} tool is NOT accepted by
# /v1/chat/completions (HTTP 400 "WebSearchTool connector is not supported",
# code 1800) even though the API reference lists it in the `tools` union — it is
# only honoured on /v1/agents and /v1/conversations. So we expose web search as
# an ordinary function tool and service the call ourselves via the Conversations API.
WEB_SEARCH_TOOL_NAME = "web_search"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
DEFAULT_MODEL = "ministral-8b-latest"
DEFAULT_MAX_TOKENS = 1024
DEFAULT_TEMPERATURE = 0.7  # Mistral range: 0.0–1.0
DEFAULT_WEB_SEARCH = False
DEFAULT_WEB_SEARCH_MODE = WEB_SEARCH_MODE_MODEL
# Optional comma-separated trigger phrases. When non-empty they are LEADING:
# an utterance starting with one of them is sent straight to the Conversations API
# (phrase stripped), and anything else skips web search entirely. Empty (the
# default) leaves routing to `web_search_mode`. Opt-in by design — trigger
# phrases are language-specific, so shipping a list would only fit some users.
DEFAULT_WEB_SEARCH_TRIGGER = ""
DEFAULT_TTS_VOICE = "en_paul_neutral"
DEFAULT_TTS_MODE = TTS_MODE_STREAM
# Volume boost for spoken replies, in dB. Mistral's /v1/audio/speech has no
# volume parameter, so the integration scales the audio itself. 0 = unchanged.
DEFAULT_TTS_GAIN_DB = 0
TTS_GAIN_DB_MAX = 12
DEFAULT_STT_MODEL = MODEL_AUTO
DEFAULT_TTS_MODEL = MODEL_AUTO
DEFAULT_STT_USE_HOME_NAMES = True
DEFAULT_REASONING_EFFORT = REASONING_LOWEST
DEFAULT_REALTIME_VOICE = VOICE_AUTO

DEFAULT_PROMPT = (
    "You are a helpful voice assistant for a smart home called {{ ha_name }}.\n"
    "Answer in the same language the user speaks.\n"
    "Be concise and friendly.\n"
    "For straightforward home control commands, briefly confirm the action "
    "taken without asking follow-up questions.\n"
    "Your responses are read aloud by text-to-speech, so reply in plain text.\n"
    "Do not use markdown formatting that cannot be read aloud, such as "
    "asterisks for bold, underscores for italics, backticks, bullet lists, emojis, "
    "or headers.\n"
    "Today is {{ now().strftime('%A, %B %d, %Y') }}."
)

# ---------------------------------------------------------------------------
# Available chat models
# Ordered by suitability for home automation (fast + instruction-following first)
#
# Status verified against Mistral's model lifecycle docs, September 2026
# (Mistral 5 added December 2026):
#   - "-latest" aliases always resolve to Mistral's current model for that
#     name, so they track new releases automatically (e.g. mistral-large-latest
#     now serves Mistral Large 3, ministral-8b-latest now serves the Ministral 3
#     generation). Only dated/pinned model IDs (e.g. mistral-medium-2505) go
#     stale — avoid pinning those in this list.
#   - "open-mistral-nemo" (Mistral Nemo 12B) is deprecated & retired per
#     Mistral's model lifecycle table and has been removed from this list.
#     Existing configs still set to it should switch to ministral-8b-latest
#     or ministral-3b-latest.
#   - "ministral-14b-latest" (Ministral 3 14B, released December 2025) is new:
#     the largest model in the Ministral 3 edge family, comparable in quality
#     to the old Mistral Small 3.2 but still cheap and fast.
#   - Free/"Experiment" tier API keys get rate-limited trial access to all
#     models per Mistral's own docs, but Mistral does not publish which
#     models get throttled or blocked first, or exactly how hard. In
#     practice the pricier models (Medium, Large) are the ones most likely
#     to hit those limits on a free-tier key — see the model dropdown in the
#     options dialog for a per-model note.
#   - "mistral-5-nano" / "mistral-5-flash" (Mistral 5, 2026-12-17, public
#     preview) added 2026-12-18 — function-calling and agents-conversations
#     per docs.mistral.ai; plain IDs track 5.x, mistral-5-0-* is the pinned alias.
# ---------------------------------------------------------------------------
CHAT_MODELS = [
    "ministral-8b-latest",  # Best for HA: fast, great instruction following, low cost
    "ministral-3b-latest",  # Ultra-fast, lightweight, simple commands
    "ministral-14b-latest",  # New (Ministral 3, Dec 2025): strongest small/edge model
    "mistral-5-nano",  # Mistral 5 Nano (Dec 2026): fast & cheap MoE, 1M context
    "mistral-small-latest",  # Balanced: speed + quality (Mistral Small 4)
    "mistral-5-flash",  # Mistral 5 Flash (Dec 2026): frontier reasoning, agentic
    "mistral-medium-latest",  # Web search capable via Conversations API; pricier — often rate-limited on free-tier keys
    "mistral-large-latest",  # Most capable, best for complex reasoning; pricier — often rate-limited on free-tier keys
]

# Models that support the Agents/Conversations API (required for web search)
AGENT_CAPABLE_MODELS = [
    "mistral-small-latest",
    "mistral-medium-latest",
    "mistral-large-latest",
    "mistral-5-nano",
    "mistral-5-flash",
]


# Mistral 5 and later name their generalist models mistral-<generation>-<size>;
# a new generation then has web search without an update here.
_NUMBERED_GENERALIST = re.compile(r"^mistral-\d+-")


def fixed_temperature(model: str) -> bool:
    """True for models that refuse any temperature but their own (Mistral 5).

    Mistral answers HTTP 400: "temperature is controlled by reasoning_effort
    for this model". The client also learns this per model (see api.py).
    """
    return _NUMBERED_GENERALIST.match(model) is not None


def supports_web_search(model: str, region: str | None = None) -> bool:
    """True when *model* can use web search (Agents/Conversations API).

    Web search is treated as unavailable on the regional endpoints until
    ``POST /v1/conversations`` has been verified there: Mistral's docs say
    nothing about it, and sending it to the global host instead would defeat
    the point of choosing a region.
    """
    if region not in (None, REGION_GLOBAL):
        return False
    return _NUMBERED_GENERALIST.match(model) is not None or any(
        model.startswith(m) for m in AGENT_CAPABLE_MODELS
    )

# ---------------------------------------------------------------------------
# STT
# ---------------------------------------------------------------------------
# Used for "auto" only while the account's model list is unknown (see _models.py).
# Explicit Voxtral 3 IDs: older aliases can still resolve to Voxtral 2.
STT_MODEL = "voxtral-mini-transcribe-3-0"
STT_REALTIME_MODEL = "voxtral-mini-transcribe-realtime-3-0"
# Most names sent as a spelling hint; Mistral shares its context window with them.
STT_MAX_BIAS_TERMS = 100

# Music services by preference, for normal music and for DJ sets; empty means that
# Music Assistant decides. The values are the starts of Music Assistant's addresses.
CONF_MUSIC_PROVIDERS = "music_providers"
CONF_MUSIC_SET_PROVIDERS = "music_set_providers"
MUSIC_PROVIDERS = {
    "spotify": "Spotify",
    "tidal": "Tidal",
    "apple_music": "Apple Music",
    "qobuz": "Qobuz",
    "deezer": "Deezer",
    "ytmusic": "YouTube Music",
    "soundcloud": "SoundCloud",
}

# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------
TTS_MODEL = "voxtral-mini-tts-3-0"
# Mistral generates speech as 16-bit mono PCM at this rate.
TTS_SAMPLE_RATE = 24_000

# Native Voxtral 3 preset per language, for the "auto" realtime voice.
# https://docs.mistral.ai/studio/audio/voice-agents/configuration
DEFAULT_LANGUAGE_VOICES = {
    "ar": "voice_479",
    "ca": "voice_3143",
    "de": "voice_481",
    "en": "voice_447",
    "es": "voice_483",
    "fr": "voice_592",
    "hi": "voice_3139",
    "hu": "voice_3146",
    "it": "voice_482",
    "ja": "voice_3133",
    "ko": "voice_3136",
    "nb": "voice_3134",
    "nl": "voice_3145",
    "no": "voice_3134",
    "pl": "voice_3154",
    "pt": "voice_480",
    "ro": "voice_3155",
    "ru": "voice_3132",
    "tr": "voice_3138",
    "uk": "voice_3140",
    "vi": "voice_3144",
    "zh": "voice_3142",
}

# Preserve the existing TTS language choices. Voices have their own accents;
# the account's presets and custom voices are fetched separately (see
# _voices.py and MistralTTSEntity.async_refresh_voices).
TTS_LANGUAGES = ["en", "fr", "es", "pt", "it", "nl", "de", "hi", "ar"]

# --- Streaming ----------------------------------------------------------
# Cap on concurrently in-flight Mistral TTS requests (one per sentence).
# Bounds memory and outbound concurrency if the LLM emits many sentences in
# a burst.
TTS_MAX_INFLIGHT_SENTENCES = 2

# Don't fire TTS for sentences shorter than this — avoids spamming the API
# on stray "OK." or single-word fragments and waiting on TTFB for nothing.
TTS_MIN_SENTENCE_CHARS = 12

# Standard PCM-WAV header size for Mistral's streaming WAV: RIFF(8) + WAVE(4)
# + fmt subchunk(24) + data subchunk header(8) = 44 bytes. Verified
# empirically against api.mistral.ai with response_format=wav, stream=true.
TTS_WAV_HEADER_SIZE = 44

# Silence (zero PCM samples) inserted between sentences in streaming mode to
# give natural pauses at sentence boundaries. Without it, the per-sentence
# requests concatenate with no audible gap because each Mistral call ends
# right at the last phoneme. Mistral's streaming WAV is 24 kHz × 16-bit ×
# mono = 48000 bytes / second, so 14400 bytes ≈ 300 ms of silence — within
# the natural 200–400 ms range of a human inter-sentence pause.
TTS_INTER_SENTENCE_SILENCE_BYTES = 14_400

# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
MISTRAL_API_BASE = "https://api.mistral.ai/v1"

# Regional inference (https://docs.mistral.ai/inference/regional-inference):
# 1.1x the list price, only models hosted in that region, and no Agents, Batch
# or Files API.
REGION_GLOBAL = "global"
REGION_EU = "eu"
REGION_US = "us"
API_REGIONS = [REGION_GLOBAL, REGION_EU, REGION_US]
DEFAULT_API_REGION = REGION_GLOBAL
REGION_BASES = {
    REGION_GLOBAL: MISTRAL_API_BASE,
    REGION_EU: "https://api.eu.mistral.ai/v1",
    REGION_US: "https://api.us.mistral.ai/v1",
}


def api_base(region: str | None) -> str:
    """Base URL for *region*; a missing or unknown region means global."""
    return REGION_BASES.get(region or DEFAULT_API_REGION, MISTRAL_API_BASE)

# Max tool-call round-trips to prevent infinite loops
MAX_TOOL_ITERATIONS = 10
