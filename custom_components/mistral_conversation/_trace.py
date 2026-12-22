"""What happened during a voice command, step by step and with times.

Every conversation turn, transcription, spoken reply, AI Task and kiosk
conversation is an :class:`Activity`. Its steps go to the debug log, each line
with the activity's id and the time since it began::

    [3f2a +0.412s] Model request 1: ministral-8b-latest, 4 messages, 21 tools
    [3f2a +1.018s] Tool call music-assistant__play {"player": "Kitchen", ...}
    [3f2a +4.920s] Tool music-assistant__play answered after 3.90 s: {...}

The last activities are also kept in memory, for the log tab of the model test
page and (without any text) for the diagnostics file. Nothing here ever sees an
API key: it is only in request headers, which are not logged.

Stdlib only. The running activity is in a context variable, so code deep in the
API client can add a step without passing it along.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from collections import deque
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

_LOGGER = logging.getLogger(__package__ or __name__)

MAX_ACTIVITIES = 60
MAX_STEPS = 200
# Tool arguments and results are cut to this length.
MAX_DETAIL = 600
# A tool that takes longer is worth a warning even without debug logging: the
# assistant cannot answer before every tool is done.
SLOW_TOOL_SECONDS = 8.0
# How far apart a transcription and its conversation turn, or a turn and its
# spoken reply, can be and still belong together.
_LINK_SECONDS = 120

_current: ContextVar[Activity | None] = ContextVar("mistral_activity", default=None)


def shorten(value: Any, limit: int = MAX_DETAIL) -> str:
    """*value* as one line of limited length."""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            value = str(value)
    text = " ".join(value.split())
    return text if len(text) <= limit else f"{text[:limit]}… ({len(text)} characters)"


@dataclass
class Activity:
    """One thing the integration did, with its steps."""

    kind: str  # conversation, stt, tts, ai_task, relay
    id: str = field(default_factory=lambda: secrets.token_hex(2))
    began: datetime = field(default_factory=lambda: datetime.now(UTC))
    steps: list[dict[str, Any]] = field(default_factory=list)
    # Seconds per part, such as {"model": 1.2, "tools": 3.9}.
    times: dict[str, float] = field(default_factory=dict)
    # What was said and answered.
    text: str = ""
    reply: str = ""
    error: str = ""
    seconds: float | None = None
    # The conversation turn this transcription or reply belongs to.
    belongs_to: str | None = None
    _start: float = field(default_factory=time.monotonic)

    def elapsed(self) -> float:
        """Seconds since the activity began."""
        return time.monotonic() - self._start

    def step(self, message: str, *args: Any, level: int = logging.DEBUG) -> None:
        """Add a step and log it."""
        at = self.elapsed()
        if args:
            try:
                message = message % args
            except (TypeError, ValueError):
                # A log line must never break a voice command.
                message = f"{message} {args}"
        if len(self.steps) < MAX_STEPS:
            self.steps.append(
                {"at": round(at, 3), "message": message, "level": level}
            )
        _LOGGER.log(level, "[%s +%.3fs] %s", self.id, at, message)

    def add_time(self, part: str, seconds: float) -> None:
        """Count *seconds* towards one part of the activity."""
        self.times[part] = self.times.get(part, 0.0) + seconds

    def fail(self, error: str) -> None:
        """Remember why it failed; the first reason counts."""
        self.error = self.error or shorten(error)

    def finish(self) -> None:
        """Log the summary: where did the time go?"""
        if self.seconds is not None:
            return
        self.seconds = self.elapsed()
        parts = ", ".join(f"{part} {spent:.2f} s" for part, spent in self.times.items())
        self.step(
            "Finished %s in %.2f s%s%s",
            self.kind,
            self.seconds,
            f" ({parts})" if parts else "",
            f" with an error: {self.error}" if self.error else "",
        )

    def as_dict(self, *, private: bool) -> dict[str, Any]:
        """For the log page (*private*), or without any text for diagnostics."""
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "began": self.began.isoformat(),
            "seconds": self.seconds,
            "times": {part: round(spent, 3) for part, spent in self.times.items()},
            "belongs_to": self.belongs_to,
            "failed": bool(self.error),
        }
        if private:
            data |= {
                "text": self.text,
                "reply": self.reply,
                "error": self.error,
                "steps": list(self.steps),
            }
        return data


class Recorder:
    """The latest activities of one config entry."""

    def __init__(self) -> None:
        self.activities: deque[Activity] = deque(maxlen=MAX_ACTIVITIES)

    @contextmanager
    def record(self, kind: str) -> Iterator[Activity]:
        """Make a new activity the current one until the block ends.

        Inside a running activity of the same kind, that one is continued: the
        realtime agent starts a turn before the normal agent takes over.
        """
        running = _current.get()
        if running is not None and running.kind == kind and running.seconds is None:
            yield running
            return
        activity = self.start(kind)
        token = _current.set(activity)
        try:
            yield activity
        except BaseException as err:
            activity.fail(type(err).__name__)
            raise
        finally:
            activity.finish()
            _current.reset(token)

    def start(self, kind: str) -> Activity:
        """A new activity whose end the caller reports itself."""
        activity = Activity(kind)
        self.activities.append(activity)
        return activity

    def link(self, activity: Activity) -> None:
        """Connect transcription, turn and spoken reply by their text.

        Home Assistant runs them separately and passes on nothing but the text.
        """
        for other in reversed(self.activities):
            if other is activity or other._start < activity._start - _LINK_SECONDS:
                continue
            if (
                activity.kind == "conversation"
                and other.kind == "stt"
                and other.belongs_to is None
                and other.text
                and other.text == activity.text
            ):
                other.belongs_to = activity.id
                activity.step(
                    "The words come from transcription %s (%.2f s after the recording)",
                    other.id,
                    other.times.get("waiting", 0.0),
                )
                return
            if (
                activity.kind == "tts"
                and other.kind == "conversation"
                and _same_words(other.reply, activity.text)
            ):
                activity.belongs_to = other.id
                activity.step("This is the reply of conversation turn %s", other.id)
                return


async def under[T](
    activity: Activity, source: AsyncIterable[T]
) -> AsyncIterator[T]:
    """Pass *source* through with *activity* as the current one inside it.

    A generator runs in the context of whoever reads it, so the activity is set
    for each item only and never leaks out. Tasks the source starts keep it.
    """
    items = aiter(source)
    try:
        while True:
            token = _current.set(activity)
            try:
                item = await anext(items)
            except StopAsyncIteration:
                return
            finally:
                _current.reset(token)
            yield item
    finally:
        if (close := getattr(items, "aclose", None)) is not None:
            await close()


def _same_words(one: str, other: str) -> bool:
    left = [w for w in one.split() if any(c.isalnum() for c in w)]
    right = [w for w in other.split() if any(c.isalnum() for c in w)]
    return bool(left) and left == right


def current() -> Activity | None:
    """The running activity, or None."""
    return _current.get()


def step(message: str, *args: Any, level: int = logging.DEBUG) -> None:
    """Add a step to the running activity; just log it when there is none."""
    if (activity := _current.get()) is not None:
        activity.step(message, *args, level=level)
    else:
        _LOGGER.log(level, message, *args)


async def watch_text(
    activity: Activity, text: AsyncIterable[str]
) -> AsyncIterator[str]:
    """Pass *text* through and note when it begins and ends."""
    async for part in text:
        if part and not activity.text:
            activity.step("First words to speak: %s", shorten(part, 80))
            activity.times.setdefault("waiting for text", activity.elapsed())
        activity.text += part
        yield part
    activity.step("Text complete: %d characters", len(activity.text))


async def watch_audio(
    activity: Activity, audio: AsyncIterable[bytes], *, bytes_per_second: int
) -> AsyncIterator[bytes]:
    """Pass *audio* through and note the first sound, the length and the end."""
    size = 0
    try:
        async for chunk in audio:
            if chunk and not size:
                at = activity.elapsed()
                activity.step("First sound")
                activity.times["first sound"] = at - activity.times.get(
                    "waiting for text", 0.0
                )
            size += len(chunk)
            yield chunk
    except Exception as err:
        activity.fail(str(err) or type(err).__name__)
        raise
    finally:
        activity.step("%.1f s of audio", size / bytes_per_second)
