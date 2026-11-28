"""`!trust`: permission prompts in one chat are allowed by themselves for a while.

Trust is kept in memory only, so a restart of wrong-number ends it. It ends by
itself when its time runs out, with `!trust off`, or when the chat is closed.
A chat going to sleep keeps it: the time limit is what you agreed to.

Some requests are always asked, even while a chat is trusted: plan approval
(ExitPlanMode), Claude's questions (AskUserQuestion), and anything the prompt
would show with a ⚠ warning (running outside the sandbox, replacing every
occurrence, an odd path) or with hidden characters in it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import render
from .session import Decision

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge, Live

log = logging.getLogger(__name__)

DEFAULT_MINUTES = 10
MAX_MINUTES = 120
OFF_WORDS = {"off", "stop", "end", "no", "0"}
NEVER_TRUSTED = {"ExitPlanMode", "AskUserQuestion"}

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)?$")


def parse_minutes(args: list[str]) -> float | None:
    """Minutes from `!trust` arguments: 10 with none, 0 for off, None when unreadable."""
    text = " ".join(args).strip().casefold()
    if not text:
        return DEFAULT_MINUTES
    if text in OFF_WORDS:
        return 0
    m = _DURATION.match(text)
    if not m:
        return None
    number = float(m.group(1))
    if number <= 0:
        return 0
    return number * 60 if (m.group(2) or "m").startswith("h") else number


def _hidden(value: Any) -> bool:
    if isinstance(value, str):
        return bool(render._HIDDEN.search(value))
    if isinstance(value, dict):
        return any(_hidden(k) or _hidden(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_hidden(v) for v in value)
    return False


def needs_asking(name: str, tool_input: dict[str, Any]) -> bool:
    """True for a request that trust never allows by itself."""
    if name in NEVER_TRUSTED:
        return True
    warned = [key for key, text in render.WARNINGS.items() if "⚠" in text]
    if any(tool_input.get(key) for key in warned):
        return True
    edits = tool_input.get("edits")
    if isinstance(edits, list) and any(isinstance(e, dict) and e.get("replace_all") for e in edits):
        return True
    for key in ("file_path", "notebook_path", "path"):
        path = tool_input.get(key)
        if isinstance(path, str) and "⚠" in render._path_line(path):
            return True
    if _hidden(tool_input):
        return True
    if name == "Bash" and render.command_view(str(tool_input.get("command", "")))[1]:
        return True  # padded with blank lines or spaces, or too long for the phone: worth a look
    return False


def clock(when: float) -> str:
    return datetime.fromtimestamp(when).strftime("%H:%M")


def left(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours, rest = divmod(minutes, 60)
    text = f"{hours} hour{'s' if hours != 1 else ''}"
    return text + (f" {rest} minute{'s' if rest != 1 else ''}" if rest else "")


class Trust:
    """Which chats are trusted, and until when (wall-clock time, so a sleeping computer counts)."""

    tick = 30.0  # seconds between checks of the clock while trust runs

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.until: dict[str, float] = {}  # room -> time.time() when trust ends
        self._timers: dict[str, asyncio.Task] = {}

    def active(self, room: str) -> float:
        """When trust in this chat ends, or 0 when it isn't trusted."""
        end = self.until.get(room, 0.0)
        return end if end > time.time() else 0.0

    def status(self, room: str) -> str:
        """A line for !status and !help, or "" when the chat isn't trusted."""
        end = self.active(room)
        if not end:
            return ""
        return (f"Trusted: permission prompts are allowed by themselves for {left(end - time.time())} more "
                f"(until {clock(end)}). `!trust off` ends it.")

    def allows(self, room: str, name: str, tool_input: dict[str, Any]) -> bool:
        return bool(self.active(room)) and not needs_asking(name, tool_input)

    async def record(self, live: "Live", name: str, tool_input: dict[str, Any]) -> Decision:
        """Allow a request by trust, posting it quietly with a mark, so there is a record."""
        room = live.chat.room_id
        diff = None
        if name in ("Edit", "Write", "MultiEdit"):
            diff = await asyncio.to_thread(render.edit_diff, name, tool_input)
        prompt = render.permission_prompt(name, tool_input, diff)
        body = prompt.split("\n\nTap 👍", 1)[0]  # the how-to-answer line doesn't apply
        mark = f"→ Allowed (trusted until {clock(self.active(room) or time.time())})"
        try:
            await self.bridge.t.send(room, f"{body}\n\n**{mark}**", notice=True, quiet=True)
        except Exception:
            log.debug("posting a trusted request failed", exc_info=True)
        return Decision(True)

    async def command(self, live: "Live", args: list[str]) -> None:
        room = live.chat.room_id
        minutes = parse_minutes(args)
        if minutes is None:
            await self.bridge.t.send(room, "Use `!trust 10m`, `!trust 1h` or `!trust 30` (minutes), up to 2 hours. "
                                     "`!trust off` ends it.", notice=True)
            return
        if minutes == 0:
            was = bool(self.active(room))
            self.end(room)
            await self.bridge.t.send(room, "Trust is off. Permission prompts are asked again." if was
                                     else "This chat isn't trusted, so prompts are asked as usual.", notice=True)
            return
        capped = minutes > MAX_MINUTES
        minutes = min(minutes, MAX_MINUTES)
        end = time.time() + minutes * 60
        self.until[room] = end
        self._start_timer(room)
        text = (f"Trusted for {left(minutes * 60)}, until {clock(end)}: permission prompts in this chat are allowed "
                "by themselves and posted quietly as a record. Plans, Claude's questions and prompts with a ⚠ "
                "warning are still asked. `!trust off` ends it.")
        if capped:
            text = "That's longer than 2 hours, so it's 2 hours. " + text
        if live.waiting:
            text += "\n\nThe question already waiting above still needs your answer."
        await self.bridge.t.send(room, text, notice=True)

    def end(self, room: str) -> None:
        """End trust in a chat without a message (off, closed, shut down)."""
        self.until.pop(room, None)
        timer = self._timers.pop(room, None)
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()

    def end_all(self) -> None:
        for room in list(self.until):
            self.end(room)

    def _start_timer(self, room: str) -> None:
        old = self._timers.pop(room, None)
        if old is not None:
            old.cancel()
        self._timers[room] = asyncio.create_task(self._run_out(room))

    async def _run_out(self, room: str) -> None:
        # Short sleeps against the wall clock: a computer that was asleep wakes with trust already over
        while True:
            end = self.until.get(room)
            if end is None:
                return
            rest = end - time.time()
            if rest <= 0:
                break
            await asyncio.sleep(min(rest, self.tick))
        self.until.pop(room, None)
        self._timers.pop(room, None)
        chat = self.bridge.state.chats.get(room)
        if chat is None or chat.closed:
            return
        try:
            await self.bridge.t.send(room, "Trust ran out. Permission prompts are asked again.", notice=True)
        except Exception:
            log.debug("posting the end of trust failed", exc_info=True)
