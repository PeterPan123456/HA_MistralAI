"""A small stand-in for Mistral's API on 127.0.0.1, for the realtime tests.

The order and shape of the events were recorded from the real API in December
2026 (voxtral-mini-transcribe-realtime-3-1 and voxtral-mini-tts-3-1).
"""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from aiohttp import WSMsgType, web

from custom_components.mistral_conversation._realtime import wav_stream_header

STT_REALTIME = "voxtral-mini-transcribe-realtime-3-1"
STT_OFFLINE = "voxtral-mini-transcribe-3-1"
TTS = "voxtral-mini-tts-3-1"


def _stt(model: str, *modes: str) -> dict[str, Any]:
    return {
        "id": model,
        "aliases": [],
        "capabilities": {"completion_chat": False},
        "audio_transcription_capabilities": {
            "modes": list(modes),
            "context_bias": True,
            "languages": ["de", "en", "sv"],
        },
    }


def _chat(model: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": model,
        "aliases": [],
        "capabilities": {"completion_chat": True, "function_calling": True},
        **extra,
    }


MODELS = [
    _chat("ministral-8b-latest"),
    _chat("mistral-5-nano", reasoning_efforts=["low", "high", "max"]),
    _stt("voxtral-mini-transcribe-3-0", "offline"),
    _stt(STT_OFFLINE, "offline"),
    _stt("voxtral-small-transcribe-3-1", "offline"),
    _stt("voxtral-mini-transcribe-realtime-3-0", "realtime"),
    _stt(STT_REALTIME, "realtime"),
    {
        "id": TTS,
        "aliases": [],
        "audio_speech_capabilities": {"modes": ["offline", "realtime"]},
    },
]


class FakeMistral:
    """Behaviour is set through attributes; requests are kept for assertions."""

    def __init__(self) -> None:
        # What the user says, and whether Voxtral finds the end of the turn
        # after this many bytes of audio.
        self.words = ["Turn", " on", " the", " light."]
        self.turn_after = 6400
        # One entry per chat request: a text, a tool call (name, arguments), or
        # a list of tool calls.
        self.replies: list[Any] = ["The light is on."]
        self.reply_delay = 0.0
        self.fail_stt = False
        self.fail_tts = False
        self.break_tts_after: int | None = None
        self.refuse_temperature = False
        self.refuse_speech = ""
        self.server_errors = 0
        # Seconds before each chat request gets its headers; then no wait.
        self.chat_waits: list[float] = []
        # Called with the payload to choose the reply, instead of `replies`.
        self.choose_reply: Any = None
        self.raw_arguments: str | None = None

        self.stt_sessions: list[dict[str, Any]] = []
        self.stt_audio = b""
        self.tts_text: list[str] = []
        self.tts_sessions: list[dict[str, Any]] = []
        self.chats: list[dict[str, Any]] = []
        self.speech_requests: list[dict[str, Any]] = []
        self.transcriptions = 0

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1/models", self._models)
        app.router.add_get("/v2/audio/voices", self._voices)
        app.router.add_post("/v1/chat/completions", self._completions)
        app.router.add_post("/v1/audio/speech", self._speech)
        app.router.add_post("/v1/audio/transcriptions", self._transcribe)
        app.router.add_get("/v1/audio/transcriptions/realtime", self._stt)
        app.router.add_get("/v1/audio/speech/realtime", self._tts)
        return app

    async def _models(self, _request: web.Request) -> web.Response:
        return web.json_response({"data": MODELS})

    async def _voices(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "data": [
                    {"id": "voice_481", "name": "Heidi", "type": "preset",
                     "languages": ["de"]},
                ],
                "next_page_token": None,
            }
        )  # fmt: skip

    async def _completions(self, request: web.Request) -> web.StreamResponse:
        payload = await request.json()
        if self.server_errors:
            self.server_errors -= 1
            return web.json_response({"message": "oops"}, status=503)
        self.chats.append(payload)
        if self.refuse_temperature and "temperature" in payload:
            return web.json_response(
                {"message": "temperature is controlled by reasoning_effort for "
                 "this model; omit it or use 1.0.", "code": "3051"},
                status=400,
            )  # fmt: skip
        if self.chat_waits:
            await asyncio.sleep(self.chat_waits.pop(0))
        if self.choose_reply:
            reply = self.choose_reply(payload)
        else:
            reply = self.replies.pop(0) if self.replies else "OK."
        response = web.StreamResponse()
        await response.prepare(request)
        if isinstance(reply, str):
            deltas = [{"content": w} for w in reply.split(" ")]
            deltas = [
                {"content": d["content"] + (" " if i < len(deltas) - 1 else "")}
                for i, d in enumerate(deltas)
            ]
            finish = "stop"
        else:
            calls = [
                {
                    "index": index,
                    "id": f"call{len(self.chats):04d}{index}",
                    "function": {
                        "name": name,
                        "arguments": self.raw_arguments or json.dumps(arguments),
                    },
                }
                for index, (name, arguments) in enumerate(
                    reply if isinstance(reply, list) else [reply]
                )
            ]
            deltas, finish = [{"tool_calls": calls}], "tool_calls"
        for index, delta in enumerate(deltas):
            choice: dict[str, Any] = {"index": 0, "delta": delta}
            if index == len(deltas) - 1:
                choice["finish_reason"] = finish
            await response.write(
                f"data: {json.dumps({'choices': [choice]})}\n\n".encode()
            )
            await asyncio.sleep(self.reply_delay)
        await response.write(b"data: [DONE]\n\n")
        return response

    async def _speech(self, request: web.Request) -> web.StreamResponse:
        payload = await request.json()
        self.speech_requests.append(payload)
        if self.refuse_speech and self.refuse_speech in payload["input"]:
            return web.json_response({"message": "no"}, status=400)
        response = web.StreamResponse()
        await response.prepare(request)
        audio = base64.b64encode(wav_stream_header() + b"\x01\x00" * 50).decode()
        await response.write(
            b"event: speech.audio.delta\ndata: "
            + json.dumps({"audio_data": audio}).encode()
            + b"\n\nevent: speech.audio.done\ndata: {}\n\n"
        )
        return response

    async def _transcribe(self, request: web.Request) -> web.Response:
        form = await request.post()
        self.transcriptions += 1
        return web.json_response(
            {"text": f"batch {form['model']} {','.join(form.getall('context_bias', []))}"}
        )

    async def _stt(self, request: web.Request) -> web.StreamResponse:
        if self.fail_stt:
            return web.json_response({"message": "no"}, status=503)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "session.created", "session": {}})
        session: dict[str, Any] = {}
        received = 0
        in_turn = False
        sent = 0

        async def words() -> str:
            for word in self.words:
                await ws.send_json({"type": "transcription.text.delta", "text": word})
            return "".join(self.words)

        async for message in ws:
            if message.type is not WSMsgType.TEXT:
                break
            event = json.loads(message.data)
            kind = event["type"]
            if kind == "session.update":
                session = {"model": request.query["model"], **event["session"]}
                self.stt_sessions.append(session)
                await ws.send_json({"type": "session.updated", "session": session})
            elif kind == "input_audio.append":
                pcm = base64.b64decode(event["audio"])
                self.stt_audio += pcm
                if "turn_detection" not in session or not any(pcm):
                    continue
                if not in_turn:
                    in_turn = True
                    received = 0
                    await ws.send_json({"type": "turn.start", "time_s": 0.0})
                received += len(pcm)
                if received >= self.turn_after:
                    in_turn = False
                    sent += 1
                    await ws.send_json(
                        {"type": "turn.end", "time_s": 1.5, "end_reason": "threshold"}
                    )
            elif kind == "input_audio.flush_now":
                await words()
                await ws.send_json({"type": "transcription.flush_done"})
            elif kind == "input_audio.end":
                await ws.send_json({"type": "transcription.done", "text": await words()})
        return ws

    async def _tts(self, request: web.Request) -> web.StreamResponse:
        if self.fail_tts:
            return web.json_response({"message": "no"}, status=503)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "session.created", "session": {}})
        text = ""
        chunks = 0
        async for message in ws:
            if message.type is not WSMsgType.TEXT:
                break
            event = json.loads(message.data)
            if event["type"] == "session.update":
                self.tts_sessions.append(
                    {"model": request.query["model"], **event["session"]}
                )
                await ws.send_json({"type": "session.updated", "session": {}})
            elif event["type"] == "input_text.append":
                text += event["text"]
                audio = b"\x10\x00" * 240
                if chunks == 0:
                    audio = wav_stream_header() + audio
                chunks += 1
                if self.break_tts_after is not None and chunks > self.break_tts_after:
                    await ws.send_json(
                        {"type": "error", "error": {"message": "boom", "code": "x"}}
                    )
                    break
                await ws.send_json(
                    {
                        "type": "speech.audio.delta",
                        "audio_data": base64.b64encode(audio).decode(),
                    }
                )
            elif event["type"] == "input_text.end":
                self.tts_text.append(text)
                await ws.send_json({"type": "speech.audio.done", "usage": {}})
                await ws.close()
        return ws
