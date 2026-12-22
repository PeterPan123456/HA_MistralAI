"""Realtime conversations for devices that speak OpenAI's realtime protocol.

``/api/mistral_conversation/realtime`` is a WebSocket on Home Assistant itself.
A client that can use OpenAI Realtime with its own endpoint — Kiosk Satellite on
an Echo Show, Echo Dot or tablet — connects to it and gets a full duplex
conversation: the microphone stays open and the user can talk over the answer.

The client logs in with a Home Assistant access token in place of an OpenAI
key. The Mistral key never leaves Home Assistant.

Behind it runs the same chain as in live.py. The client brings the instructions
and the tools and runs the tools itself (Kiosk Satellite uses Home Assistant's
MCP server for that); this module only passes the calls on. The exception is
Music Assistant, which the client cannot reach: see _own_tools.py.

Only the part of the protocol such a client needs is implemented:
https://developers.openai.com/api/docs/guides/realtime
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aiohttp import WSMsgType, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.http import KEY_HASS
from homeassistant.util.ulid import ulid_now

from ._bias import async_context_bias
from ._chat import chat_settings
from ._models import stt_language
from ._own_tools import OwnTools, async_own_tools
from ._realtime import Transcriber, cancel_and_wait
from ._trace import shorten, step
from .api import (
    async_spoken_error,
    describe_error,
    mistral_error,
    translate_stream,
)
from .const import DOMAIN, TTS_SAMPLE_RATE
from .conversation import (
    _add_instructions,
    _async_stream_delta,
    _sanitize,
    add_situation,
    situation_prompt,
    tool_is_needed,
)
from .live import SpokenReply, realtime_stt_model, realtime_voice

if TYPE_CHECKING:
    from . import MistralConfigEntry

_LOGGER = logging.getLogger(__name__)

RELAY_URL = "/api/mistral_conversation/realtime"

# Seconds to wait for the last words of the user before answering without them.
TRANSCRIPT_TIMEOUT = 3
# A failing transcription session is opened again this many times in a row.
MAX_STT_FAILURES = 3
# A session Mistral closes within this many seconds counts as a failure.
SHORT_SESSION = 5
# Seconds without audio after which the transcription session is closed; the
# next audio opens a new one.
STT_IDLE_TIMEOUT = 30
# Audio waiting for a transcription session, in messages; older audio is dropped.
MAX_QUEUED_AUDIO = 500
# Exchanges sent to the model; a kiosk conversation lasts minutes, not hours.
MAX_ITEMS = 60
# Rounds of tools this module runs itself before the model has to answer.
MAX_OWN_ROUNDS = 5

# Kiosk Satellite's tool that ends the conversation once the answer was spoken.
END_TOOL = "end_conversation"
# Told only once music was started: known earlier, it makes the model play something
# when the user just wanted a recommendation.
_ENDS_WITH_MUSIC = (
    "You have just started music, and the conversation ends after your answer. "
    "Confirm in a few words what is playing, and do not ask or offer anything else. "
    "Ask a question only when the wrong thing or nothing is playing."
)
_SPOKEN = "Your answers are read aloud: plain text, no Markdown."

_BYTES_PER_MS = TTS_SAMPLE_RATE * 2 // 1000


@callback
def async_register_relay(hass: HomeAssistant) -> None:
    """Register the WebSocket once per Home Assistant run."""
    key = f"{DOMAIN}_relay"
    if key not in hass.data and getattr(hass, "http", None) is not None:
        hass.data[key] = True
        hass.http.register_view(MistralRelayView())


class MistralRelayView(HomeAssistantView):
    """The WebSocket endpoint; Home Assistant checks the access token."""

    url = RELAY_URL
    name = "api:mistral_conversation:realtime"

    async def get(self, request: web.Request) -> web.StreamResponse:
        """Run one conversation."""
        hass = request.app[KEY_HASS]
        entry = next(
            (
                entry
                for entry in hass.config_entries.async_entries(DOMAIN)
                if entry.state is ConfigEntryState.LOADED
            ),
            None,
        )
        if entry is None:
            return self.json_message("Mistral AI is not set up", 503)
        ws = web.WebSocketResponse(heartbeat=30)
        if not ws.can_prepare(request).ok:
            return self.json_message("This endpoint is a WebSocket", 400)
        await ws.prepare(request)
        await RelaySession(hass, entry, ws, request.query.get("model")).async_run()
        return ws


@dataclass
class _Item:
    """One entry of the conversation, in OpenAI's sense of an item."""

    id: str
    role: str  # user, assistant, system, tool
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    call_id: str = ""
    name: str = ""
    audio_bytes: int = 0
    # Set once the transcript of the user is complete.
    ready: asyncio.Event = field(default_factory=asyncio.Event)


class _RelayReply(SpokenReply):
    """Send the spoken reply to the client."""

    def __init__(
        self,
        session: RelaySession,
        voice: str,
        response_id: str,
        item: _Item,
    ) -> None:
        self._session = session
        self._response_id = response_id
        self._item = item
        super().__init__(session.entry, voice)

    async def _on_audio(self, pcm: bytes) -> None:
        self._item.audio_bytes += len(pcm)
        await self._session.send(
            "response.output_audio.delta",
            response_id=self._response_id,
            item_id=self._item.id,
            output_index=0,
            content_index=0,
            delta=base64.b64encode(pcm).decode(),
        )


class RelaySession:
    """One conversation of one client."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MistralConfigEntry,
        ws: web.WebSocketResponse,
        model: str | None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._ws = ws
        # Clients send a model of the provider they think they talk to.
        self._model = (
            model if model and model.startswith(("mistral-", "ministral-")) else None
        )
        self._instructions = ""
        self._voice: str | None = None
        self._language: str | None = None
        self._tools: list[dict[str, Any]] = []
        # The server finds the end of a turn; otherwise the client commits it.
        self._turn_detection = True
        # Answer a finished turn without being asked (OpenAI's default).
        self._create_response = True
        self._interrupt_response = True

        self._items: list[_Item] = []
        # The user's turn that is being spoken, and those waiting for their
        # last words.
        self._open_item: _Item | None = None
        self._flushing: deque[_Item] = deque()

        self._audio: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._transcriber: Transcriber | None = None
        self._listener: asyncio.Task[None] | None = None
        self._response: asyncio.Task[None] | None = None
        self._response_id = ""
        # Music was started and the answer about it is still to come.
        self._music_started = False

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------
    async def send(self, event_type: str, **fields: Any) -> None:
        """Send one event; a client that is gone is noticed by the reader."""
        with suppress(ConnectionError, RuntimeError):
            await self._ws.send_str(
                json.dumps(
                    {"type": event_type, "event_id": f"event_{ulid_now()}", **fields}
                )
            )

    async def _send_error(
        self, message: str, code: str | None = None, event_id: Any = None
    ) -> None:
        await self.send(
            "error",
            error={
                "type": "invalid_request_error",
                "code": code,
                "message": message,
                "event_id": event_id,
            },
        )

    async def async_run(self) -> None:
        """Handle the client's messages until it disconnects."""
        # Tasks started in here keep the activity, so their steps end up in it.
        with self.entry.runtime_data.recorder.record("relay") as activity:
            activity.step("A kiosk connected")
            await self._async_serve()
            activity.step("The kiosk disconnected")

    async def _async_serve(self) -> None:
        await self.send("session.created", session=self._session())
        try:
            async for message in self._ws:
                if message.type is not WSMsgType.TEXT:
                    continue
                try:
                    event = json.loads(message.data)
                except ValueError:
                    event = None
                if not isinstance(event, dict):
                    await self._send_error("The message is not a JSON object")
                    continue
                try:
                    await self._async_handle(event)
                except (TypeError, ValueError, AttributeError) as err:
                    _LOGGER.debug("Unusable realtime message: %s", describe_error(err))
                    await self._send_error(
                        f"Invalid {event.get('type')} message",
                        event_id=event.get("event_id"),
                    )
        finally:
            for task in (self._listener, self._response):
                if task is not None:
                    await cancel_and_wait(task)

    def _session(self) -> dict[str, Any]:
        return {
            "type": "realtime",
            "object": "realtime.session",
            "model": self._model or chat_settings(self.entry)["model"],
            "output_modalities": ["audio"],
            "instructions": self._instructions,
            "tools": self._tools,
        }

    async def _async_handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "input_audio_buffer.append":
            self._add_audio(event)
        elif kind == "session.update":
            await self._update(event.get("session") or {})
        elif kind == "input_audio_buffer.commit":
            await self._end_turn()
        elif kind == "input_audio_buffer.clear":
            # The same queue: the transcription session is waiting on it.
            while not self._audio.empty():
                self._audio.get_nowait()
        elif kind == "conversation.item.create":
            await self._create_item(event.get("item") or {})
        elif kind == "conversation.item.delete":
            item_id = event.get("item_id")
            self._items = [item for item in self._items if item.id != item_id]
            await self.send("conversation.item.deleted", item_id=item_id)
        elif kind == "conversation.item.truncate":
            await self._truncate(event)
        elif kind == "response.create":
            await self._start_response(event)
        elif kind == "response.cancel":
            if not await self._cancel_response():
                await self._send_error(
                    "Cancellation failed: no active response found",
                    "response_cancel_not_active",
                    event.get("event_id"),
                )
        else:
            await self._send_error(
                f"Unsupported message type {kind}", event_id=event.get("event_id")
            )

    async def _update(self, session: dict[str, Any]) -> None:
        """Take over the settings this relay knows; the rest is ignored."""
        if isinstance(session.get("instructions"), str):
            self._instructions = session["instructions"]
        if isinstance(session.get("tools"), list):
            self._tools = [
                tool
                for tool in session["tools"]
                if isinstance(tool, dict)
                and tool.get("type") == "function"
                and tool.get("name")
            ]
        # The current protocol nests audio settings, the older one did not.
        audio = session.get("audio") or {}
        source = audio.get("input") or {}
        voice = (audio.get("output") or {}).get("voice") or session.get("voice")
        if isinstance(voice, str):
            self._voice = voice
        for transcription in (
            source.get("transcription"),
            session.get("input_audio_transcription"),
        ):
            if isinstance(transcription, dict) and transcription.get("language"):
                self._language = str(transcription["language"])

        listening = self._turn_detection
        for settings in (source, session):
            if "turn_detection" not in settings:
                continue
            detection = settings["turn_detection"]
            self._turn_detection = detection is not None
            if isinstance(detection, dict):
                self._create_response = detection.get("create_response") is not False
                self._interrupt_response = (
                    detection.get("interrupt_response") is not False
                )
        if self._listener is not None and listening != self._turn_detection:
            # Voxtral's settings are fixed once audio was sent.
            await cancel_and_wait(self._listener)
            self._listener = None
        await self.send("session.updated", session=self._session())

    # ------------------------------------------------------------------
    # Listening
    # ------------------------------------------------------------------
    def _add_audio(self, event: dict[str, Any]) -> None:
        try:
            pcm = base64.b64decode(event["audio"], validate=True)
        except (KeyError, binascii.Error) as err:
            raise ValueError("audio is not base64") from err
        if self._audio.qsize() >= MAX_QUEUED_AUDIO:
            self._audio.get_nowait()
        self._audio.put_nowait(pcm)
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())

    async def _listen(self) -> None:
        """Keep a transcription session open while audio arrives."""
        failures = 0
        error: HomeAssistantError = mistral_error("cannot_connect")
        while failures < MAX_STT_FAILURES:
            started = time.monotonic()
            try:
                if await self._listen_once():
                    return
                # Mistral closed the session: normal after a while, a problem
                # when it happens at once.
                lasted = time.monotonic() - started
                failures = failures + 1 if lasted < SHORT_SESSION else 0
            except HomeAssistantError as err:
                failures += 1
                step(
                    "Listening failed: %s", describe_error(err), level=logging.WARNING
                )
                error = err
            finally:
                self._transcriber = None
                self._finish_transcripts()
        await self._send_error(
            await async_spoken_error(self.hass, error, self._language)
        )
        await self._ws.close()

    async def _listen_once(self) -> bool:
        """One transcription session. True when it ended for lack of audio."""
        runtime = self.entry.runtime_data
        model = realtime_stt_model(self.entry)
        async with Transcriber.open(
            runtime.client,
            model,
            sample_rate=TTS_SAMPLE_RATE,
            language=stt_language(model, runtime.models, self._language),
            context_bias=async_context_bias(self.hass, self.entry),
            turn_detection=self._turn_detection,
        ) as transcriber:
            self._transcriber = transcriber

            async def send() -> None:
                while True:
                    async with asyncio.timeout(STT_IDLE_TIMEOUT):
                        pcm = await self._audio.get()
                    if pcm is None:
                        await transcriber.flush()
                    else:
                        await transcriber.send_audio(pcm)

            sender = asyncio.create_task(send())
            receiver = asyncio.create_task(self._receive(transcriber))
            try:
                await asyncio.wait(
                    (sender, receiver), return_when=asyncio.FIRST_COMPLETED
                )
                if receiver.done():
                    receiver.result()
                    return False
                try:
                    sender.result()
                except TimeoutError:
                    return self._audio.empty()
                return False
            finally:
                await cancel_and_wait(sender)
                await cancel_and_wait(receiver)

    async def _receive(self, transcriber: Transcriber) -> None:
        while (event := await transcriber.receive()) is not None:
            kind = event.get("type")
            if kind == "turn.start":
                item = self._new_user_item()
                await self.send(
                    "input_audio_buffer.speech_started",
                    item_id=item.id,
                    audio_start_ms=_milliseconds(event),
                )
                if self._interrupt_response:
                    await self._cancel_response()
            elif kind == "turn.end":
                item = self._open_item or self._new_user_item()
                self._open_item = None
                self._flushing.append(item)
                step("The user is done (%s)", event.get("end_reason"))
                await transcriber.flush()
                await self.send(
                    "input_audio_buffer.speech_stopped",
                    item_id=item.id,
                    audio_end_ms=_milliseconds(event),
                )
                await self.send("input_audio_buffer.committed", item_id=item.id)
                if self._create_response:
                    await self._start_response({})
            elif kind == "transcription.text.delta":
                await self._add_words(str(event.get("text") or ""))
            elif kind == "transcription.flush_done" and self._flushing:
                await self._transcript_done(self._flushing.popleft())
            elif kind == "transcription.done":
                return

    def _new_user_item(self) -> _Item:
        item = _Item(id=f"item_{ulid_now()}", role="user")
        self._items.append(item)
        self._open_item = item
        return item

    async def _add_words(self, words: str) -> None:
        if self._flushing:
            item = self._flushing[0]
        elif self._open_item is not None:
            item = self._open_item
        elif self._turn_detection or not words.strip():
            # Words after the end of a turn, such as its last punctuation.
            return
        else:
            item = self._new_user_item()
        item.text += words
        await self.send(
            "conversation.item.input_audio_transcription.delta",
            item_id=item.id,
            content_index=0,
            delta=words,
        )

    async def _transcript_done(self, item: _Item) -> None:
        item.text = item.text.strip()
        item.ready.set()
        step("Heard: %s", shorten(item.text) or "nothing")
        await self.send(
            "conversation.item.input_audio_transcription.completed",
            item_id=item.id,
            content_index=0,
            transcript=item.text,
        )

    def _finish_transcripts(self) -> None:
        """Nobody should wait for words of a session that is gone."""
        for item in (*self._flushing, self._open_item):
            if item is not None:
                item.ready.set()
        self._flushing.clear()
        self._open_item = None

    async def _end_turn(self) -> None:
        """The client says the user's turn is over."""
        if self._turn_detection:
            return
        item = self._open_item or self._new_user_item()
        self._open_item = None
        if self._listener is None or self._listener.done():
            # There was no audio, so there are no words to wait for.
            item.ready.set()
        else:
            self._flushing.append(item)
            # In line with the audio, so everything before it is transcribed.
            self._audio.put_nowait(None)
        await self.send("input_audio_buffer.committed", item_id=item.id)

    # ------------------------------------------------------------------
    # The conversation
    # ------------------------------------------------------------------
    async def _create_item(self, data: dict[str, Any]) -> None:
        item = _Item(id=str(data.get("id") or f"item_{ulid_now()}"), role="user")
        if data.get("type") == "function_call_output":
            item.role = "tool"
            step("Tool result from the kiosk: %s", shorten(str(data.get("output") or "")))
            item.call_id = str(data.get("call_id") or "")
            item.text = str(data.get("output") or "")
        else:
            role = data.get("role")
            item.role = role if role in ("assistant", "system") else "user"
            item.text = "".join(
                str(part.get("text") or part.get("transcript") or "")
                for part in data.get("content") or []
                if isinstance(part, dict)
            )
        item.ready.set()
        self._items.append(item)
        await self.send("conversation.item.added", item={**data, "id": item.id})

    async def _truncate(self, event: dict[str, Any]) -> None:
        """Forget the part of an answer the user did not hear."""
        item = next((i for i in self._items if i.id == event.get("item_id")), None)
        played = int(event.get("audio_end_ms") or 0) * _BYTES_PER_MS
        if item is not None and item.audio_bytes and played < item.audio_bytes:
            # Speech runs at a fairly even pace: cut the text at the same share.
            heard = item.text[: len(item.text) * played // item.audio_bytes]
            item.text = heard.rsplit(" ", 1)[0] + "…" if " " in heard else ""
        await self.send(
            "conversation.item.truncated",
            item_id=event.get("item_id"),
            content_index=0,
            audio_end_ms=event.get("audio_end_ms"),
        )

    def _messages(self, request: str | None) -> list[dict[str, Any]]:
        """The conversation for the chat API; empty if there is nothing to answer."""
        items = [item for item in self._items if item.role != "system"][-MAX_ITEMS:]
        while items and items[0].role == "tool":
            items.pop(0)
        messages: list[dict[str, Any]] = []
        results = {item.call_id: item for item in items if item.role == "tool"}
        for item in items:
            if item.role == "tool":
                continue
            if item.role == "user":
                if not item.text.strip():
                    continue
                if messages and messages[-1]["role"] == "user":
                    messages[-1]["content"] += f"\n{item.text}"
                else:
                    messages.append({"role": "user", "content": item.text})
                continue
            if not item.text.strip() and not item.tool_calls:
                continue
            message: dict[str, Any] = {"role": "assistant", "content": item.text}
            messages.append(message)
            if item.tool_calls:
                message["tool_calls"] = item.tool_calls
            for call in item.tool_calls:
                result = results.get(call["id"])
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": call["function"]["name"],
                        # Mistral refuses a call without a result.
                        "content": result.text if result else "The call was cancelled.",
                    }
                )
        if request:
            messages.append({"role": "user", "content": request})
        if not messages or messages[-1]["role"] == "assistant":
            return []
        system = [self._instructions] + [
            item.text for item in self._items if item.role == "system"
        ]
        if prompt := "\n\n".join(text for text in system if text.strip()):
            messages.insert(0, {"role": "system", "content": prompt})
        return messages

    # ------------------------------------------------------------------
    # Answering
    # ------------------------------------------------------------------
    async def _start_response(self, event: dict[str, Any]) -> None:
        if self._response is not None and not self._response.done():
            await self._send_error(
                "Conversation already has an active response",
                "conversation_already_has_active_response",
                event.get("event_id"),
            )
            return
        settings = event.get("response") or {}
        self._response_id = f"resp_{ulid_now()}"
        self._response = asyncio.create_task(
            self._respond(self._response_id, settings.get("instructions"))
        )

    async def _cancel_response(self) -> bool:
        """Stop the answer; False if there is none."""
        task = self._response
        if task is None or task.done():
            return False
        await cancel_and_wait(task)
        self._music_started = False
        step("Answer interrupted")
        await self._response_done(self._response_id, "cancelled")
        return True

    async def _response_done(
        self, response_id: str, status: str, error: str | None = None
    ) -> None:
        details = {"type": status, "error": {"message": error}} if error else None
        await self.send(
            "response.done",
            response={
                "id": response_id,
                "object": "realtime.response",
                "status": status,
                "status_details": details,
            },
        )

    async def _respond(self, response_id: str, request: str | None) -> None:
        """Generate and speak one answer."""
        await self.send(
            "response.created", response={"id": response_id, "status": "in_progress"}
        )
        with suppress(TimeoutError):
            async with asyncio.timeout(TRANSCRIPT_TIMEOUT):
                for pending in list(self._flushing):
                    await pending.ready.wait()
        messages = self._messages(request)
        if not messages:
            await self._response_done(response_id, "completed")
            return

        started = time.monotonic()
        own = await async_own_tools(
            self.hass, self.entry, self._instructions, self._language
        )
        music = own.music if own else None
        if music:
            _add_instructions(messages, music.guide())
        add_situation(messages, f"{situation_prompt(music)}\n\n{_SPOKEN}")
        situation = next(m for m in reversed(messages) if m["role"] == "system")
        base = situation["content"]
        tools = self._offered_tools(own)
        step("Answering with %d messages, %d tools", len(messages), len(tools))
        item = _Item(id=f"item_{ulid_now()}", role="assistant")
        item.ready.set()
        self._items.append(item)
        reply = _RelayReply(self, self._reply_voice(), response_id, item)
        error: HomeAssistantError | None = None
        try:
            for left in range(MAX_OWN_ROUNDS, -1, -1):
                notes = [music.progress()] if music else []
                if self._music_started and self._can_end():
                    notes.append(_ENDS_WITH_MUSIC)
                situation["content"] = "\n\n".join([base, *filter(None, notes)])
                said = len(item.text)
                calls = await self._write_answer(
                    response_id, messages, item, reply, tools, may_call=left > 0
                )
                mine = [c for c in calls if own and c["function"]["name"] in own]
                item.tool_calls = [c for c in calls if c not in mine]
                if own is None or not mine:
                    break
                messages += await self._run_own(own, mine, item, item.text[said:])
                self._music_started = self._music_started or own.started_music
                if item.tool_calls:
                    # The client runs the others and then asks for an answer.
                    break
            await reply.finish()
        except HomeAssistantError as err:
            step("Answer failed: %s", describe_error(err), level=logging.WARNING)
            error = err
        finally:
            await reply.cancel()

        if error is not None:
            self._music_started = False
            message = await async_spoken_error(self.hass, error, self._language)
            await self._response_done(response_id, "failed", message)
            return
        step("Answer after %.2f s: %s", time.monotonic() - started, shorten(item.text))
        self._end_after_music(item)
        for call in item.tool_calls:
            step("Tool call for the kiosk: %s", shorten(call["function"]))
        ids = {"response_id": response_id, "item_id": item.id, "output_index": 0}
        if item.text:
            await self.send(
                "response.output_audio_transcript.done",
                **ids,
                content_index=0,
                transcript=item.text,
            )
            await self.send("response.output_audio.done", **ids, content_index=0)
        for call in item.tool_calls:
            await self.send(
                "response.function_call_arguments.done",
                **ids,
                call_id=call["id"],
                name=call["function"]["name"],
                arguments=call["function"]["arguments"],
            )
        await self._response_done(response_id, "completed")

    def _can_end(self) -> bool:
        return any(tool["name"] == END_TOOL for tool in self._tools)

    def _end_after_music(self, item: _Item) -> None:
        """Let the client stop listening once music plays.

        While it listens it keeps the music quiet. A question of the assistant
        still needs an answer, so then it goes on listening.
        """
        if not self._music_started or item.tool_calls:
            # Nothing to end, or the client still has tools to run.
            return
        self._music_started = False
        if not self._can_end():
            return
        if item.text.rstrip(" \n\"'“”*").endswith("?"):
            step("Music plays, but the answer is a question; listening on")
            return
        step("Music plays; ending the conversation")
        item.tool_calls.append(
            {
                "id": f"call_{ulid_now()}",
                "type": "function",
                "function": {"name": END_TOOL, "arguments": "{}"},
            }
        )

    async def _write_answer(
        self,
        response_id: str,
        messages: list[dict[str, Any]],
        item: _Item,
        reply: SpokenReply,
        tools: list[dict[str, Any]],
        *,
        may_call: bool,
    ) -> list[dict[str, Any]]:
        """Stream one answer of the model; return the tools it wants to call."""
        calls: list[dict[str, Any]] = []
        payload: dict[str, Any] = {
            **chat_settings(self.entry, model=self._model),
            "messages": messages,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto" if may_call else "none"
        client = self.entry.runtime_data.client
        async with client.chat_completions(
            _sanitize(payload), source="relay", impatient=True
        ) as resp:
            async for delta in translate_stream(_async_stream_delta(resp)):
                if content := delta.get("content"):
                    item.text += content
                    reply.add(content)
                    await self.send(
                        "response.output_audio_transcript.delta",
                        response_id=response_id,
                        item_id=item.id,
                        output_index=0,
                        content_index=0,
                        delta=content,
                    )
                for call in delta.get("tool_calls") or []:
                    calls.append(
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.tool_name,
                                "arguments": json.dumps(call.tool_args),
                            },
                        }
                    )

        return calls

    def _offered_tools(self, own: OwnTools | None) -> list[dict[str, Any]]:
        """The client's tools, and Music Assistant's."""
        music = own.music if own else None
        tools = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description") or "",
                    "parameters": tool.get("parameters")
                    or {"type": "object", "properties": {}},
                },
            }
            for tool in self._tools
            if tool_is_needed(tool["name"], music) and not (own and tool["name"] in own)
        ]
        return tools + (own.definitions if own else [])

    async def _run_own(
        self, own: OwnTools, calls: list[dict[str, Any]], item: _Item, said: str
    ) -> list[dict[str, Any]]:
        """Run tools here and return the messages about them.

        They also go into the conversation, before the answer they led to.
        """
        asked = _Item(id=f"item_{ulid_now()}", role="assistant", tool_calls=calls)
        results = []
        for call in calls:
            function = call["function"]
            text = await own.async_call(
                call["id"], function["name"], json.loads(function["arguments"])
            )
            results.append(
                _Item(
                    id=f"item_{ulid_now()}",
                    role="tool",
                    text=text,
                    call_id=call["id"],
                    name=function["name"],
                )
            )
        if item in self._items:
            position = self._items.index(item)
            self._items[position:position] = [asked, *results]
        return [
            {"role": "assistant", "content": said, "tool_calls": calls},
            *(
                {
                    "role": "tool",
                    "tool_call_id": result.call_id,
                    "name": result.name,
                    "content": result.text,
                }
                for result in results
            ),
        ]

    def _reply_voice(self) -> str:
        """A Mistral voice the client chose, else the one from the options."""
        if self._voice and self._voice.startswith("voice_"):
            return self._voice
        language = self._language or self.hass.config.language
        return realtime_voice(self.entry, language)


def _milliseconds(event: dict[str, Any]) -> int:
    seconds = event.get("time_s")
    return round(seconds * 1000) if isinstance(seconds, int | float) else 0
