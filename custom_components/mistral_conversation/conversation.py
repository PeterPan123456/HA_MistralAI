"""Conversation platform for Mistral AI."""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from typing import Any, Literal

import aiohttp
from homeassistant.components import conversation
from homeassistant.components.conversation import (
    ConversationEntity,
    ConversationEntityFeature,
    ConversationInput,
    ConversationResult,
)
from homeassistant.const import CONF_LLM_HASS_API, MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import intent, llm
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import MistralConfigEntry
from ._chat import chat_settings
from ._music import MusicRooms, async_music_rooms, replaced_by_music
from ._sources import music_sources
from ._trace import SLOW_TOOL_SECONDS, current, shorten, step
from ._web_search import build_conversation_payload
from .api import (
    async_spoken_error,
    describe_error,
    is_unrecoverable,
    mistral_error,
    read_json,
    translate_stream,
)
from .const import (
    CONF_MODEL,
    CONF_PROMPT,
    CONF_WEB_SEARCH,
    CONF_WEB_SEARCH_MODE,
    CONF_WEB_SEARCH_TRIGGER,
    DEFAULT_MODEL,
    DEFAULT_WEB_SEARCH,
    DEFAULT_WEB_SEARCH_MODE,
    DEFAULT_WEB_SEARCH_TRIGGER,
    DOMAIN,
    MAX_TOOL_ITERATIONS,
    WEB_SEARCH_MODE_ALWAYS,
    WEB_SEARCH_TOOL_NAME,
    supports_web_search,
)
from .entity import CONVERSATION_DEVICE, MistralEntity

_LOGGER = logging.getLogger(__name__)

# Cloud service: nothing polls, calls may run in parallel.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MistralConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the conversation entity, and the realtime agent where HA has it."""
    # Imported here: live.py builds on this module.
    from .live import MistralRealtimeEntity, supports_audio_agents

    entities: list[MistralConversationEntity] = [
        MistralConversationEntity(config_entry)
    ]
    if supports_audio_agents():
        entities.append(MistralRealtimeEntity(config_entry))
    async_add_entities(entities)


# ---------------------------------------------------------------------------
# Payload sanitizer
# ---------------------------------------------------------------------------

def _sanitize(obj: Any) -> Any:
    """Recursively make obj fully JSON-serializable."""
    if isinstance(obj, dict):
        return {str(k): _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize(i) for i in obj]
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    return repr(obj)


# ---------------------------------------------------------------------------
# Tool helpers
# ---------------------------------------------------------------------------

def _schema_to_openapi(
    schema: Any,
    custom_serializer: Any = None,
    *,
    log_context: str = "schema",
) -> dict[str, Any]:
    """Convert a voluptuous/HA-selector schema to an OpenAPI/JSON-Schema dict.

    HA core 2026.9+ serializes schemas with ``probatio`` instead of
    ``voluptuous_openapi``. HA's own custom_serializer (``llm.selector_serializer``,
    what ``chat_log.llm_api.custom_serializer`` hands us) now returns
    ``probatio.UNSUPPORTED`` for any node it doesn't recognize as a
    selector. ``voluptuous_openapi.convert()`` checks a serializer's return
    value against its *own* ``UNSUPPORTED`` sentinel first — a different
    object — so it takes ``probatio.UNSUPPORTED`` as a valid serialized
    value instead of falling back to its normal conversion. Because the
    custom_serializer runs on every node including the top-level schema
    itself, this doesn't corrupt one odd field: it replaces the *entire*
    schema with the bare sentinel for every tool that isn't itself a single
    selector (i.e. nearly all of them) — see #36's follow-up report.
    ``probatio.to_openapi()`` checks against probatio's own sentinel
    correctly and is tried first; ``voluptuous_openapi.convert()`` remains
    the fallback for HA versions that never shipped probatio.

    The result is always sanitized — a leftover non-JSON object anywhere
    inside it degrades to a harmless string instead of reaching aiohttp's
    JSON encoder unresolved (the original #36 crash) — and is always a
    dict: if serialization still produces something else (a bare sentinel,
    an unexpected type), ``empty_schema`` is returned instead of shipping a
    schema Mistral will silently reject with a 422 that never surfaces in
    the HA log as an exception.
    """
    empty_schema: dict[str, Any] = {"type": "object", "properties": {}}

    try:
        convert: Callable[..., Any]
        try:
            import probatio

            convert = probatio.to_openapi
        except ImportError:
            import voluptuous_openapi

            convert = voluptuous_openapi.convert
        result = convert(schema, custom_serializer=custom_serializer)
    except Exception:  # noqa: BLE001 - schema conversion may fail in many ways; fall back to empty schema
        _LOGGER.debug("Could not serialize %s, using empty schema", log_context)
        return empty_schema

    result = _sanitize(result)
    if not isinstance(result, dict):
        _LOGGER.warning(
            "%s serialized to a non-dict (%r) instead of a JSON schema object "
            "— using empty schema",
            log_context,
            result,
        )
        return empty_schema
    return result


def _format_tool(tool: llm.Tool, custom_serializer: Any = None) -> dict[str, Any]:
    """Convert an HA LLM tool to Mistral function-calling format."""
    parameters = _schema_to_openapi(
        tool.parameters,
        custom_serializer,
        log_context=f"tool parameters for '{tool.name}'",
    )
    return {
        "type": "function",
        "function": {
            "name": str(tool.name),
            "description": str(tool.description or ""),
            "parameters": parameters,
        },
    }


def _to_mistral_id(ha_id: str) -> str:
    """Convert an HA tool_call ID to a Mistral-compatible 9-char alphanumeric ID.

    The hash only shortens the ID; ``usedforsecurity=False`` keeps it working
    on FIPS-enabled systems, where a plain ``hashlib.md5()`` raises.
    """
    return hashlib.md5(ha_id.encode(), usedforsecurity=False).hexdigest()[:9]


def _web_search_tool_def() -> dict[str, Any]:
    """Return the synthetic ``web_search`` function tool offered to the model.

    Mistral's built-in ``{"type": "web_search"}`` tool is rejected by
    /v1/chat/completions, so web search is advertised as a normal function and
    serviced by us against the Conversations API. The description is what steers the
    model, so it states both when to use it and when not to — without it the
    model reaches for search on questions it can answer locally.
    """
    return {
        "type": "function",
        "function": {
            "name": WEB_SEARCH_TOOL_NAME,
            "description": (
                "Search the public web for information you do not already know: "
                "current events, news, sports results, prices, opening hours, or "
                "facts that change over time. Do NOT use this to control or query "
                "devices in this home, and do not use it for general knowledge you "
                "can already answer."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "The search query. Make it self-contained — resolve any "
                            "pronouns or context from the conversation first."
                        ),
                    }
                },
                "required": ["query"],
            },
        },
    }


def _resolve_trigger(text: str, trigger: str) -> tuple[bool, str]:
    """Match ``text`` against comma-separated trigger phrases.

    Returns ``(matched, query)``. When matched, ``query`` is ``text`` with the
    trigger phrase removed (a leading ``:`` or whitespace after it is stripped
    too). If several phrases match, the LONGEST wins so that "zoek online"
    beats a bare "zoek". Matching is case-insensitive and ignores surrounding
    whitespace. An empty ``trigger`` never matches.

    A stripped query can come back empty (utterance was only the phrase, e.g.
    just "google"); callers must treat that as "no usable query".
    """
    phrases = [p.strip().lower() for p in (trigger or "").split(",") if p.strip()]
    if not phrases:
        return False, text

    stripped = text.strip()
    lowered = stripped.lower()
    matches = [p for p in phrases if lowered.startswith(p)]
    if not matches:
        return False, text

    matched = max(matches, key=len)
    return True, stripped[len(matched):].lstrip(" :").strip()


# A tool that ran out of time often did its job anyway, such as music that starts
# a few seconds later. Models otherwise report a failure, or do it twice.
TIMEOUT_NOTE = (
    "The tool did not answer in time. The action may still be carried out. Do not "
    "repeat it and do not say that it failed; say that it is taking longer."
)


def _is_timeout(data: Any) -> bool:
    """True when the error of a tool is about time."""
    text = json.dumps(_sanitize(data)).casefold()
    return "timeout" in text or "timed out" in text


def _tool_result_to_json(res: conversation.ToolResultContent) -> str:
    """Serialize a tool result for the ``content`` of a Mistral ``tool`` message.

    HA 2026.10 replaced ``ToolResultContent.tool_result`` (plain JSON) with
    ``ToolResultContent.result``, an ``llm.ToolResult`` holding ``data`` and an
    ``error`` flag. The old attribute is a deprecated shim that logs a warning
    on every access and is removed in HA 2027.11, so it is only read on older
    HA versions that have no ``result`` (the minimum in hacs.json is 2025.10).

    On 2026.10+ the result is sent as ``{"data": ..., "error": ...}``, the same
    shape HA core's own chat-completions integrations (Ollama, OpenRouter) use,
    so the model can tell a failed tool call from a successful one.
    """
    result = getattr(res, "result", None)
    if result is not None and hasattr(result, "data"):
        answer = {
            "data": result.data,
            "error": bool(getattr(result, "error", False)),
        }
        if answer["error"] and _is_timeout(result.data):
            answer["note"] = TIMEOUT_NOTE
        return json.dumps(_sanitize(answer))

    # HA < 2026.10: the result is plain JSON on ``tool_result``. _sanitize
    # leaves JSON values unchanged and turns anything else into a string
    # instead of crashing json.dumps.
    return json.dumps(_sanitize(getattr(res, "tool_result", None)))


def _convert_chat_log_to_messages(
    chat_log: conversation.ChatLog,
) -> list[dict[str, Any]]:
    """Convert HA ChatLog content into Mistral chat completions messages."""
    messages: list[dict[str, Any]] = []

    tool_results: dict[str, conversation.ToolResultContent] = {
        c.tool_call_id: c
        for c in chat_log.content
        if isinstance(c, conversation.ToolResultContent)
    }

    for content in chat_log.content:
        if isinstance(content, conversation.SystemContent):
            messages.append({"role": "system", "content": str(content.content)})

        elif isinstance(content, conversation.UserContent):
            messages.append({"role": "user", "content": str(content.content)})

        elif isinstance(content, conversation.AssistantContent):
            # Skip turns that carry neither text nor tool calls. Mistral rejects
            # those with "Assistant message must have either content or
            # tool_calls, but not none." (HTTP 400, code 3240). A turn like this
            # occurs when the only tool call in it was intercepted by us (see
            # the web_search interception in _async_handle_message).
            if not content.content and not content.tool_calls:
                continue

            if content.tool_calls:
                all_have_results = all(tc.id in tool_results for tc in content.tool_calls)
                if not all_have_results:
                    if content.content:
                        messages.append({
                            "role": "assistant",
                            "content": _assistant_content(
                                str(content.content), content.native
                            ),
                        })
                    continue

                msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": _assistant_content("", content.native),
                    "tool_calls": [
                        {
                            "id": _to_mistral_id(str(tc.id)),
                            "type": "function",
                            "function": {
                                "name": str(tc.tool_name),
                                "arguments": json.dumps(
                                    _sanitize(tc.tool_args) if isinstance(tc.tool_args, dict)
                                    else tc.tool_args
                                ),
                            },
                        }
                        for tc in content.tool_calls
                    ],
                }
                messages.append(msg)

                for tc in content.tool_calls:
                    if res := tool_results.get(tc.id):
                        messages.append({
                            "role": "tool",
                            "tool_call_id": _to_mistral_id(str(res.tool_call_id)),
                            "name": str(res.tool_name),
                            "content": _tool_result_to_json(res),
                        })
            else:
                messages.append({
                    "role": "assistant",
                    "content": _assistant_content(
                        str(content.content or ""), content.native
                    ),
                })

    return messages


# ---------------------------------------------------------------------------
# SSE stream parser
#
# HA 2026.4 chat_log.async_add_delta_content_stream does:
#   if "role" not in delta: ...
# which means it ALWAYS expects dicts, never plain str/ToolInput.
#
# The first delta of every assistant turn MUST be {"role": "assistant"}.
# HA's pipeline (assist_pipeline/pipeline.py chat_log_delta_listener) gates
# all forwarding to tts_input_stream on chat_log_role == "assistant". Without
# the role yield, content deltas are silently dropped by the pipeline,
# tts_start_streaming never fires, and TTS streaming is dead. The tool-call
# loop in _async_handle_message calls _stream_and_collect once per round, so
# a fresh role yield per call correctly signals each new assistant message.
#
# Each subsequent delta carries exactly one of:
#   {"content": "text string"}      — text delta
#   {"tool_calls": [ToolInput(...)]} — completed tool call
# Never combined in one dict — that previously caused
# "can only concatenate str (not list)" inside chat_log.
# ---------------------------------------------------------------------------

def _split_content(content: Any) -> tuple[str, str]:
    """Split a streamed ``delta.content`` into ``(answer, reasoning)`` text.

    Usually a string. A model that reasons (for example Mistral Large 4) sends
    a list of chunks instead: ``{"type": "thinking", ...}`` holds the reasoning
    and ``{"type": "text", "text": ...}`` the answer. Only the answer is shown
    and spoken; the reasoning is kept apart (see ``_reasoning_chunk``).
    """
    if isinstance(content, str):
        return content, ""
    answer: list[str] = []
    reasoning: list[str] = []
    if isinstance(content, list):
        for chunk in content:
            if not isinstance(chunk, dict):
                continue
            if chunk.get("type") == "text" and isinstance(chunk.get("text"), str):
                answer.append(chunk["text"])
            elif chunk.get("type") == "thinking":
                inner = chunk.get("thinking")
                if isinstance(inner, str):
                    reasoning.append(inner)
                elif isinstance(inner, list):
                    reasoning.extend(
                        part["text"]
                        for part in inner
                        if isinstance(part, dict) and isinstance(part.get("text"), str)
                    )
    return "".join(answer), "".join(reasoning)


def _reasoning_chunk(text: str) -> dict[str, Any]:
    """The reasoning as one Mistral ``thinking`` chunk, as it is replayed."""
    return {
        "type": "thinking",
        "thinking": [{"type": "text", "text": text}],
        "closed": True,
    }


def _assistant_content(text: str, native: Any) -> str | list[dict[str, Any]]:
    """The ``content`` of an assistant message, with its reasoning replayed.

    Mistral wants the reasoning of an earlier turn back in the history: dropping
    it degrades the model's answers. ``native`` is the chunk stored on the chat
    log entry by ``_async_stream_delta``; anything else means a plain string.
    """
    if (
        isinstance(native, dict)
        and native.get("type") == "thinking"
        and isinstance(native.get("thinking"), list)
    ):
        chunks: list[dict[str, Any]] = [native]
        if text:
            chunks.append({"type": "text", "text": text})
        return chunks
    return text


async def _async_stream_delta(
    resp: aiohttp.ClientResponse,
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Parse SSE stream from Mistral and yield delta dicts for HA's chat_log.

    Yields, in order:
      {"role": "assistant"}           — start of a new assistant message
      {"native": dict}                — the reasoning of a thinking model, at
                                        most once, before the first content
                                        or tool call (see _assistant_content)
      {"content": str}                — text content delta (zero or more)
      {"tool_calls": [llm.ToolInput]} — one completed tool call per yield
                                        (zero or more, after content)

    HA 2026.4 does `if "role" not in delta` on each item, so plain
    str/ToolInput objects will raise TypeError — dicts are required.
    """
    buffer = b""
    current_tool_calls: dict[int, dict] = {}
    # Reasoning of a thinking model, kept so the next request can replay it.
    thinking_parts: list[str] = []
    native_sent = False

    # Required first delta — see module-level note above.
    yield {"role": "assistant"}

    def _native_delta() -> conversation.AssistantContentDeltaDict | None:
        """The collected reasoning as a ``native`` delta, at most once.

        HA raises when ``native`` is set twice for one message.
        """
        nonlocal native_sent
        if native_sent or not thinking_parts:
            return None
        native_sent = True
        return {"native": _reasoning_chunk("".join(thinking_parts))}

    async def _flush() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
        """Yield the reasoning and each buffered tool call, each as its own dict."""
        if (native := _native_delta()) is not None:
            yield native
        for tc in current_tool_calls.values():
            try:
                args = json.loads(tc["arguments"]) if tc["arguments"] else {}
            except json.JSONDecodeError:
                args = None
            if not isinstance(args, dict):
                # Never run a tool with made-up or missing arguments: "turn off"
                # without a name could mean everything.
                step(
                    "Unreadable arguments for %s: %s",
                    tc["name"],
                    shorten(tc["arguments"]),
                    level=logging.WARNING,
                )
                raise mistral_error("invalid_response")
            yield {
                "tool_calls": [
                    llm.ToolInput(
                        id=tc["id"],
                        tool_name=tc["name"],
                        tool_args=args,
                    )
                ]
            }
        current_tool_calls.clear()

    async for raw_chunk in resp.content.iter_any():
        buffer += raw_chunk
        while b"\n\n" in buffer:
            frame, buffer = buffer.split(b"\n\n", 1)
            for line in frame.split(b"\n"):
                line_str = line.decode("utf-8", errors="replace")
                if not line_str.startswith("data: "):
                    continue
                data_str = line_str[6:]
                if data_str.strip() == "[DONE]":
                    async for item in _flush():
                        yield item
                    return
                try:
                    data = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if isinstance(usage := data.get("usage"), dict):
                    step(
                        "Tokens: %s in (%s cached), %s out",
                        usage.get("prompt_tokens"),
                        (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                        or 0,
                        usage.get("completion_tokens"),
                    )

                choice = (data.get("choices") or [{}])[0]
                delta = choice.get("delta", {})
                if (reason := choice.get("finish_reason")) not in (
                    None,
                    "stop",
                    "tool_calls",
                ):
                    step(
                        "The model stopped early: %s", reason, level=logging.WARNING
                    )

                # Yield text delta — always a separate dict, never mixed with tool_calls
                text, thought = _split_content(delta.get("content"))
                if thought:
                    thinking_parts.append(thought)
                if text:
                    if (native := _native_delta()) is not None:
                        yield native
                    yield {"content": text}

                # Accumulate streaming tool call fragments
                if delta.get("tool_calls"):
                    for tc_delta in delta["tool_calls"]:
                        idx = tc_delta.get("index", 0)
                        if idx not in current_tool_calls:
                            current_tool_calls[idx] = {
                                "id": tc_delta.get("id", ""),
                                "name": tc_delta.get("function", {}).get("name", ""),
                                "arguments": "",
                            }
                        else:
                            if tc_delta.get("id"):
                                current_tool_calls[idx]["id"] = tc_delta["id"]
                            if tc_delta.get("function", {}).get("name"):
                                current_tool_calls[idx]["name"] = tc_delta["function"]["name"]
                        if tc_delta.get("function", {}).get("arguments"):
                            current_tool_calls[idx]["arguments"] += tc_delta["function"]["arguments"]

                # Flush each completed tool call as its own dict
                if choice.get("finish_reason") in ("tool_calls", "stop") and current_tool_calls:
                    async for item in _flush():
                        yield item

    # The stream ended without [DONE]: still hand over the reasoning.
    if (native := _native_delta()) is not None:
        yield native


async def _filter_intercepted_tool(
    stream: AsyncIterator[conversation.AssistantContentDeltaDict],
    tool_name: str,
    collected: list[str],
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Strip calls to ``tool_name`` from a delta stream, collecting their queries.

    The named tool is one we service ourselves (web search via the Conversations API),
    so HA must never see it — it isn't in HA's LLM API and executing it would
    raise. Each intercepted call's ``query`` argument is appended to
    ``collected``; a call with no usable query is dropped silently.

    Deltas that end up with an empty ``tool_calls`` list are suppressed entirely,
    since chat_log treats an empty list as a malformed delta.
    """
    async for delta in stream:
        tool_calls = delta.get("tool_calls")
        if not tool_calls:
            yield delta
            continue

        kept = []
        for tc in tool_calls:
            if getattr(tc, "tool_name", None) != tool_name:
                kept.append(tc)
                continue
            args = getattr(tc, "tool_args", None) or {}
            query = args.get("query") if isinstance(args, dict) else None
            if isinstance(query, str) and query.strip():
                collected.append(query.strip())
            else:
                _LOGGER.debug("Ignoring %s call without a usable query", tool_name)

        if kept:
            yield {**delta, "tool_calls": kept}


# ---------------------------------------------------------------------------
# Entity
# ---------------------------------------------------------------------------

# Home Assistant's tool for the time. The model does not need it, see _time_prompt.
DATE_TIME_TOOL = "GetDateTime"


def tool_is_needed(name: str, music: MusicRooms | None) -> bool:
    """False for tools whose job is done in a better way."""
    if name.endswith(DATE_TIME_TOOL):
        return False
    return music is None or not replaced_by_music(name)


def situation_prompt(music: MusicRooms | None) -> str:
    """What changes from request to request: players, room and time."""
    return "\n\n".join(filter(None, (music.prompt() if music else "", _time_prompt())))


def add_situation(
    messages: list[dict[str, Any]], situation: str
) -> list[dict[str, Any]]:
    """Add *situation* right before the last thing the user said.

    Not to the instructions at the top: Mistral reuses what it has already read up
    to the first change, and the tools come after the instructions. With the time
    in there, the first command of every minute took over a second longer.
    """
    for index in range(len(messages) - 1, -1, -1):
        if messages[index]["role"] == "user":
            messages.insert(index, {"role": "system", "content": situation})
            return messages
    return _add_instructions(messages, situation)


def _time_prompt() -> str:
    """The date and time, for the instructions."""
    return dt_util.now().strftime(
        "It is now %H:%M on %A, %Y-%m-%d (time zone %Z). "
        "This is the current local time; answer questions about it directly."
    )


def _add_instructions(
    messages: list[dict[str, Any]], instructions: str
) -> list[dict[str, Any]]:
    """Add *instructions* to the system message."""
    if instructions:
        if messages and messages[0]["role"] == "system":
            messages[0]["content"] += f"\n\n{instructions}"
        else:
            messages.insert(0, {"role": "system", "content": instructions})
    return messages


def _origin(hass: HomeAssistant, user_input: ConversationInput) -> str:
    """Where a request comes from: the device and its area."""
    device_id = getattr(user_input, "device_id", None)
    if device_id is None or (device := dr.async_get(hass).async_get(device_id)) is None:
        return ""
    area = ar.async_get(hass).async_get_area(device.area_id) if device.area_id else None
    name = getattr(device, "name_by_user", None) or device.name
    return f" from {name} ({area.name if area else 'no area'})"


class _RequestWatch:
    """Follow one model request and the tools it calls."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._activity = current()
        self._started = time.monotonic()
        self._first_word = False
        self._calls: dict[str, tuple[str, float]] = {}
        self._tools_started: float | None = None
        self._tools_ended: float | None = None
        step(
            "Asking %s: %d messages, %d tools%s%s",
            payload.get("model"),
            len(payload.get("messages") or []),
            len(payload.get("tools") or []),
            f", temperature {payload['temperature']}" if "temperature" in payload else "",
            f", reasoning {payload['reasoning_effort']}"
            if "reasoning_effort" in payload
            else "",
        )

    async def deltas(
        self, stream: AsyncIterator[conversation.AssistantContentDeltaDict]
    ) -> AsyncIterator[conversation.AssistantContentDeltaDict]:
        """Pass the model's answer through and note its pace."""
        async for delta in stream:
            now = time.monotonic()
            if delta.get("content") and not self._first_word:
                self._first_word = True
                step("First word after %.2f s", now - self._started)
            for call in delta.get("tool_calls") or []:
                self._calls[call.id] = (call.tool_name, now)
                self._tools_started = self._tools_started or now
                step(
                    "Tool call %s %s (%.2f s after asking)",
                    call.tool_name,
                    shorten(call.tool_args),
                    now - self._started,
                )
            yield delta
        spent = time.monotonic() - self._started
        step("The model is done after %.2f s", spent)
        if self._activity is not None:
            self._activity.add_time("model", spent)

    def content(self, content: Any) -> None:
        """Note the result of a tool."""
        if not isinstance(content, conversation.ToolResultContent):
            return
        now = time.monotonic()
        name, started = self._calls.get(
            content.tool_call_id, (content.tool_name, now)
        )
        self._tools_ended = now
        seconds = now - started
        result = _tool_result_to_json(content)
        failed = _tool_failed(content)
        if failed:
            step(
                "Tool %s failed after %.2f s: %s",
                name,
                seconds,
                shorten(result),
                level=logging.WARNING,
            )
        elif seconds >= SLOW_TOOL_SECONDS:
            step(
                "Tool %s took %.1f s. The assistant can only answer when all tools "
                "are done. Result: %s",
                name,
                seconds,
                shorten(result),
                level=logging.WARNING,
            )
        else:
            step("Tool %s answered after %.2f s: %s", name, seconds, shorten(result))

    def finish(self) -> None:
        """Count the time the tools took; calls in one answer run together."""
        if (
            self._activity is not None
            and self._tools_started is not None
            and self._tools_ended is not None
        ):
            self._activity.add_time("tools", self._tools_ended - self._tools_started)


def _tool_failed(content: conversation.ToolResultContent) -> bool:
    """True when a tool reported an error, on any Home Assistant version."""
    result = getattr(content, "result", None)
    if result is not None and hasattr(result, "error"):
        return bool(result.error)
    old = getattr(content, "tool_result", None)
    return isinstance(old, dict) and "error" in old and bool(old["error"])


async def _single_reply_stream(
    text: str,
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Delta stream for a reply that arrived in one piece (role first)."""
    yield {"role": "assistant"}
    yield {"content": text}


class MistralConversationEntity(MistralEntity, ConversationEntity):
    """Mistral AI conversation agent entity."""

    _device = CONVERSATION_DEVICE
    _attr_name = None
    _attr_supports_streaming = True

    def __init__(self, entry: MistralConfigEntry) -> None:
        super().__init__(entry, "conversation")
        if entry.options.get(CONF_LLM_HASS_API):
            self._attr_supported_features = ConversationEntityFeature.CONTROL

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    def _device_model(self) -> str:
        return self._entry.options.get(CONF_MODEL, DEFAULT_MODEL)

    async def _async_handle_message(
        self,
        user_input: ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> ConversationResult:
        """Process a conversation turn; a failure is spoken, not raised.

        Returning an error IntentResponse (instead of raising) lets the voice
        satellite speak a short message in the user's language. Because HA
        then saves the chat log, the turn's partial content (tool calls and
        tool results without a final reply) is replaced by the error message
        first; otherwise Mistral would reject every later turn in this
        conversation with HTTP 400.
        """
        recorder = self._runtime.recorder
        with recorder.record("conversation") as activity:
            activity.text = user_input.text
            activity.step(
                "Request in %s%s: %s",
                user_input.language or "?",
                _origin(self.hass, user_input),
                shorten(user_input.text),
            )
            recorder.link(activity)
            result = await self._async_answer(user_input, chat_log)
            response = getattr(result, "response", None)
            plain = (getattr(response, "speech", None) or {}).get("plain") or {}
            activity.reply = str(plain.get("speech") or "")
            activity.step(
                "Reply%s: %s",
                " (and keep listening)"
                if getattr(result, "continue_conversation", False)
                else "",
                shorten(activity.reply),
            )
            return result

    async def _async_answer(
        self,
        user_input: ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> ConversationResult:
        """Answer; a failure becomes an error message (see above)."""
        turn_start = len(chat_log.content)
        try:
            return await self._async_converse(user_input, chat_log)
        except HomeAssistantError as err:
            _LOGGER.warning("Mistral conversation turn failed: %s", describe_error(err))
            failure: Exception = err
        except Exception as err:
            _LOGGER.exception("Unexpected error in Mistral conversation")
            failure = err

        if (activity := current()) is not None:
            activity.fail(describe_error(failure))
        message = await async_spoken_error(self.hass, failure, user_input.language)
        del chat_log.content[turn_start:]
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=message)
        )
        intent_response = intent.IntentResponse(language=user_input.language)
        intent_response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, message)
        return ConversationResult(
            response=intent_response,
            conversation_id=chat_log.conversation_id,
        )

    async def _async_converse(
        self,
        user_input: ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> ConversationResult:
        """Process a conversation turn using HA's ChatLog and LLM API."""
        opts = self._entry.options
        prepared = time.monotonic()

        try:
            await chat_log.async_provide_llm_data(
                user_input.as_llm_context(DOMAIN),
                opts.get(CONF_LLM_HASS_API),
                opts.get(CONF_PROMPT),
                user_input.extra_system_prompt,
            )
        except conversation.ConverseError as err:
            return err.as_conversation_result()

        tools: list[dict[str, Any]] | None = None
        if chat_log.llm_api:
            tools = [
                _format_tool(tool, chat_log.llm_api.custom_serializer)
                for tool in chat_log.llm_api.tools
            ]
        step(
            "Prepared in %.2f s: %d earlier messages, %d characters of instructions, "
            "%d tools%s",
            time.monotonic() - prepared,
            max(0, len(chat_log.content) - 2),
            len(str(getattr(chat_log.content[0], "content", "")))
            if chat_log.content
            else 0,
            len(tools or []),
            f" ({shorten(', '.join(t['function']['name'] for t in tools), 2000)})"
            if tools
            else "",
        )

        model = opts.get(CONF_MODEL, DEFAULT_MODEL)
        settings = chat_settings(self._entry)
        music = (
            async_music_rooms(
                self.hass,
                [tool.name for tool in chat_log.llm_api.tools],
                user_input.device_id,
                library=self._runtime.music_library,
                sources=music_sources(opts, chat_log.llm_api),
            )
            if chat_log.llm_api
            else None
        )
        if music:
            music.library.async_refresh_if_old(self.hass, self._entry)
        guide = music.guide() if music else ""
        # The time is part of the request, so asking for it takes one request to
        # Mistral instead of two.
        situation = situation_prompt(music)
        if tools:
            tools = [
                music.adapt(tool) if music else tool
                for tool in tools
                if tool_is_needed(tool["function"]["name"], music)
            ] or None
        web_search = opts.get(CONF_WEB_SEARCH, DEFAULT_WEB_SEARCH)
        web_search_mode = opts.get(CONF_WEB_SEARCH_MODE, DEFAULT_WEB_SEARCH_MODE)
        web_search_trigger = opts.get(
            CONF_WEB_SEARCH_TRIGGER, DEFAULT_WEB_SEARCH_TRIGGER
        )

        # Web search needs an agent-capable model — it is only reachable through
        # the Conversations API.
        web_search_available = web_search and supports_web_search(
            model, self._runtime.client.region
        )

        # Trigger phrases, when configured, are leading: a match goes straight to
        # the Conversations API and a non-match skips web search for this turn. An empty
        # trigger list (the default) leaves the decision to web_search_mode.
        trigger_matched, trigger_query = _resolve_trigger(
            user_input.text, web_search_trigger if web_search_available else ""
        )
        has_trigger = bool((web_search_trigger or "").strip()) and web_search_available

        # Offer web search as a tool only when the model is the one deciding.
        offer_web_search_tool = (
            web_search_available
            and not has_trigger
            and web_search_mode != WEB_SEARCH_MODE_ALWAYS
        )
        if offer_web_search_tool:
            tools = (tools or []) + [_web_search_tool_def()]

        # --- Direct web search path: Conversations API -------------
        # Used when a trigger phrase matched, or in legacy "always" mode. This
        # path carries no HA tools, so device control cannot happen on it.
        use_direct_web_search = web_search_available and (
            trigger_matched
            or (not has_trigger and web_search_mode == WEB_SEARCH_MODE_ALWAYS)
        )
        if use_direct_web_search:
            # A trigger-only utterance ("google") leaves nothing to search for;
            # fall through to the normal path rather than querying for "".
            search_text = trigger_query if trigger_matched else user_input.text
            if not search_text.strip():
                _LOGGER.debug(
                    "Web search trigger matched but query was empty; "
                    "falling through to chat completions"
                )
            else:
                try:
                    ws_reply = await self._conversations_chat(
                        model=model,
                        user_text=search_text,
                        language=user_input.language,
                        conv_id=chat_log.conversation_id,
                    )
                except HomeAssistantError as err:
                    # A bad key or a rate limit fails the chat call too (after
                    # its own retries); report it now instead of waiting twice.
                    if is_unrecoverable(err):
                        raise
                    # The user asked for a search: say it failed instead of
                    # answering from memory.
                    _LOGGER.warning("Web search failed: %s", describe_error(err))
                    raise mistral_error("web_search_unavailable") from err

                if ws_reply:
                    # Add the answer to the chat log like any other reply, so
                    # a follow-up question has it as context and TTS streams it.
                    async for _content in chat_log.async_add_delta_content_stream(
                        user_input.agent_id,
                        self._observe_reply(
                            user_input, _single_reply_stream(ws_reply)
                        ),
                    ):
                        pass
                    return conversation.async_get_result_from_chat_log(
                        user_input, chat_log
                    )

        # --- Standard path: chat completions with tool-call loop ---------
        # Synthetic messages holding web-search results. They live only in the
        # outgoing payload, never in chat_log, so conversation history stays a
        # clean user/assistant transcript.
        injected: list[dict[str, Any]] = []
        # Queries the model asked us to search for, captured from the stream.
        captured_searches: list[str] = []

        asked_again = False
        for iteration in range(MAX_TOOL_ITERATIONS):
            raw_payload: dict[str, Any] = {
                **settings,
                "messages": add_situation(
                    _add_instructions(_convert_chat_log_to_messages(chat_log), guide),
                    "\n\n".join(
                        filter(None, (situation, music.progress() if music else ""))
                    ),
                )
                + injected,
                "stream": True,
            }
            if tools:
                raw_payload["tools"] = tools
                # The last round has to be an answer, not one more tool call.
                last = iteration == MAX_TOOL_ITERATIONS - 1
                raw_payload["tool_choice"] = "none" if last else "auto"
            # Sanitize AFTER tools are attached. Tool parameter schemas come
            # from voluptuous_openapi.convert() via HA's LLM API and can
            # contain HA-internal sentinel objects (e.g. a schema-conversion
            # placeholder for a selector type _sanitize has never seen) for
            # constructs voluptuous_openapi doesn't know how to represent.
            # Sanitizing before attaching tools let such objects reach
            # aiohttp's JSON encoder untouched, crashing every turn that
            # exposed that tool (#36). Sanitizing the whole payload in one
            # pass, after tools are in it, is the same defense already
            # applied to messages/tool results elsewhere in this file.
            payload: dict[str, Any] = _sanitize(raw_payload)

            captured_searches.clear()
            await self._stream_and_collect(
                payload,
                chat_log,
                user_input,
                intercept_tool=(
                    WEB_SEARCH_TOOL_NAME if offer_web_search_tool else None
                ),
                intercepted=captured_searches,
                **({"music": music} if music else {}),
            )

            # The model asked for a web search: service it against the
            # Conversations API and hand the result back on the next round. Checked before
            # unresponded_tool_results, because an intercepted call leaves no
            # pending tool result behind.
            if captured_searches:
                query = captured_searches[0]
                _LOGGER.debug("Model requested web search: %s", query)
                results: str | None
                try:
                    results = await self._conversations_chat(
                        model=model,
                        user_text=query,
                        language=user_input.language,
                        # Stateless: the chat log already holds the history and
                        # the model writes a self-contained query.
                        conv_id=None,
                    )
                except HomeAssistantError as err:
                    if is_unrecoverable(err):
                        raise
                    _LOGGER.warning(
                        "Web search lookup failed: %s", describe_error(err)
                    )
                    results = None

                if results is None:
                    content = (
                        f'The web search for "{query}" is unavailable right now. '
                        "Tell me briefly that you could not look this up. "
                        "Do not answer the question from memory."
                    )
                else:
                    content = (
                        f'Web search results for "{query}":\n'
                        f"{results or 'No results were returned.'}\n\n"
                        "Using these results, answer my original question directly. "
                        "Do not mention that you performed a search."
                    )
                injected.append({"role": "user", "content": content})
                # Withdraw the tool so a turn can trigger at most one search and
                # cannot loop on it.
                tools = [
                    t
                    for t in (tools or [])
                    if t.get("function", {}).get("name") != WEB_SEARCH_TOOL_NAME
                ] or None
                offer_web_search_tool = False
                continue

            if chat_log.unresponded_tool_results:
                continue
            if (
                not asked_again
                and iteration < MAX_TOOL_ITERATIONS - 1
                and chat_log.content
                and not isinstance(
                    chat_log.content[-1], conversation.AssistantContent
                )
            ):
                # Nothing at all came back. Without an answer Home Assistant
                # reports an error, although the tools may have done their job.
                asked_again = True
                step("The model answered nothing; asking again")
                continue
            break

        # HA core decides continue_conversation from the chat log (reply ends in
        # a question mark), so the result is returned unchanged.
        return conversation.async_get_result_from_chat_log(user_input, chat_log)

    def _observe_reply(
        self,
        user_input: ConversationInput,
        stream: AsyncIterator[conversation.AssistantContentDeltaDict],
    ) -> AsyncIterator[conversation.AssistantContentDeltaDict]:
        """Hook: every reply passes here while it is written (see live.py)."""
        return stream

    # ------------------------------------------------------------------
    # Conversations API for web search
    # ------------------------------------------------------------------
    async def _conversations_chat(
        self,
        model: str,
        user_text: str,
        language: str | None,
        conv_id: str | None,
    ) -> str:
        """Answer ``user_text`` with the Conversations API and web search.

        ``conv_id`` is the HA conversation id on the direct route, where the
        Mistral conversation is kept briefly so follow-ups have context. ``None``
        means a stateless one-off (nothing stored, nothing remembered).
        """
        runtime = self._runtime
        convs = runtime.web_search_convs
        self._delete_mistral_conversations(convs.pop_expired())

        stateful = conv_id is not None
        mistral_conv_id = convs.get(conv_id) if conv_id is not None else None
        if mistral_conv_id:
            request = runtime.client.append_conversation(
                mistral_conv_id,
                _sanitize({"inputs": user_text, "store": True}),
                model=model,
            )
        else:
            request = runtime.client.start_conversation(
                _sanitize(
                    build_conversation_payload(
                        model, user_text, language, store=stateful
                    )
                ),
                model=model,
            )

        async with request as resp:
            data = await read_json(resp)

        new_conv_id = data.get("conversation_id") or data.get("id")
        if conv_id is not None and new_conv_id:
            self._delete_mistral_conversations(convs.set(conv_id, new_conv_id))

        parts: list[str] = []
        outputs = data.get("outputs")
        self._check_search_ran(data, outputs, model)
        for output in outputs if isinstance(outputs, list) else []:
            if not isinstance(output, dict) or output.get("type") == "tool.execution":
                continue
            content = output.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                for chunk in content:
                    if isinstance(chunk, dict) and chunk.get("type") == "text":
                        parts.append(chunk.get("text", ""))
        message = data.get("message")
        return "".join(parts).strip() or (message if isinstance(message, str) else "")

    def _check_search_ran(self, data: dict[str, Any], outputs: Any, model: str) -> None:
        """Warn when Mistral answered without running its web search (#88).

        Only the log and the diagnostics are touched; the answer is unchanged.
        """
        searched = isinstance(outputs, list) and any(
            isinstance(output, dict)
            and output.get("type") == "tool.execution"
            and output.get("name", "web_search") == "web_search"
            for output in outputs
        )
        if not searched:
            _LOGGER.warning(
                "Mistral answered without running a web search (model=%s)", model
            )
            self._runtime.client.record_note("conversation", "web_search_not_run", 200)
        usage = data.get("usage")
        connectors = usage.get("connectors") if isinstance(usage, dict) else None
        if isinstance(connectors, dict) and "web_search" in connectors:
            _LOGGER.debug(
                "Mistral web search calls billed for this answer: %s",
                connectors["web_search"],
            )

    def _delete_mistral_conversations(self, ids: list[str]) -> None:
        """Delete Mistral conversations in the background; failures are only logged."""
        for mistral_id in ids:
            self._entry.async_create_background_task(
                self.hass,
                self._delete_mistral_conversation(mistral_id),
                "mistral_delete_web_search_conversation",
            )

    async def _delete_mistral_conversation(self, mistral_id: str) -> None:
        """Best-effort cleanup; a failure is only logged at debug level."""
        try:
            async with self._runtime.client.delete_conversation(mistral_id):
                pass
        except HomeAssistantError as err:
            _LOGGER.debug(
                "Could not delete Mistral conversation %s: %s",
                mistral_id,
                describe_error(err),
            )

    # ------------------------------------------------------------------
    # Streaming HTTP + chat_log delta integration
    # ------------------------------------------------------------------
    async def _stream_and_collect(
        self,
        payload: dict[str, Any],
        chat_log: conversation.ChatLog,
        user_input: ConversationInput,
        intercept_tool: str | None = None,
        intercepted: list[str] | None = None,
        music: MusicRooms | None = None,
    ) -> None:
        """POST to Mistral, stream deltas into chat_log.

        When ``intercept_tool`` is set, calls to that tool are removed from the
        delta stream before chat_log sees them and their ``query`` argument is
        appended to ``intercepted``. HA would otherwise try to execute a tool
        that isn't in its LLM API and raise.
        """
        watch = _RequestWatch(payload)
        async with self._runtime.client.chat_completions(
            payload, source="conversation", impatient=True
        ) as resp:
            # Only reading Mistral's stream is translated; errors from HA tools
            # that run while the reply streams pass through unchanged.
            stream = translate_stream(_async_stream_delta(resp))
            if music is not None:
                stream = music.fix_calls(stream)
            stream = watch.deltas(stream)
            if intercept_tool is not None:
                stream = _filter_intercepted_tool(
                    stream, intercept_tool, intercepted if intercepted is not None else []
                )

            async for content in chat_log.async_add_delta_content_stream(
                user_input.agent_id,
                self._observe_reply(user_input, stream),
            ):
                watch.content(content)
        watch.finish()
