"""What buzzes your phone, and the lobby's status overview.

Matrix's default push rules don't notify for notices (m.notice) or edits, so a
message is sent as a notice whenever it shouldn't buzz. Three things decide:

- ``!mute`` in a chat: Claude's replies stop buzzing there, questions still do.
  ``!mute all``: nothing in that chat buzzes. ``!unmute`` undoes both.
- ``quiet HH-HH`` in the lobby: nothing buzzes anywhere during those hours on
  the computer's clock, questions included.
- ``buzz_after_seconds`` (config): when above 0, Claude's replies arrive
  quietly, and a turn that took at least that long ends with one short
  message that buzzes ("✓ Done after 4 min: ..."). Quick turns, which you are
  probably watching, don't buzz at all. Time spent waiting for your answer to
  a question doesn't count towards "long".

``NotifyControls`` is mixed into the Bridge, so these stay out of core.py.
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from . import context, render
from .activity import _duration

MUTE_WORDS = {"": "", "replies": "replies", "all": "all", "everything": "all"}
NOTIFY_COMMANDS = {"mute", "unmute"}
LOBBY_NOTIFY_COMMANDS = {"quiet", "status"}  # the lobby words lobby_more answers


def parse_quiet(text: str) -> str | None:
    """"23-08" or "22:30-07:00" as "23:00-08:00"; "off" as ""; None when it isn't either."""
    text = text.strip().casefold().replace(" ", "")
    if text in ("off", "none", "no", "0"):
        return ""
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(?:-|to|–)(\d{1,2})(?::(\d{2}))?", text)
    if not m:
        return None
    h1, m1, h2, m2 = int(m[1]), int(m[2] or 0), int(m[3]), int(m[4] or 0)
    if h1 == 24 and m1 == 0:
        h1 = 0
    if h2 == 24 and m2 == 0:
        h2 = 0
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59 or (h1, m1) == (h2, m2):
        return None
    return f"{h1:02}:{m1:02}-{h2:02}:{m2:02}"


def in_quiet(window: str, now: datetime | None = None) -> bool:
    """Whether the time falls in a quiet window. A window across midnight (23:00-08:00) works."""
    m = re.fullmatch(r"(\d{2}):(\d{2})-(\d{2}):(\d{2})", window or "")
    if not m:
        return False
    now = now or datetime.now()
    start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    t = now.hour * 60 + now.minute
    return start <= t < end if start < end else (t >= start or t < end)


def mute_words(mute: str) -> str:
    return {"replies": "🔕 replies muted (questions still buzz)", "all": "🔕 everything muted"}.get(mute, "")


class NotifyControls:
    """Mixed into Bridge: needs cfg, state, live, mirrors, t and _save."""

    cfg: Any
    state: Any
    live: dict
    mirrors: Any
    t: Any

    # deciding

    def quiet_now(self) -> bool:
        return in_quiet(self.state.quiet)

    def buzzes(self, holder: Any, kind: str = "reply") -> bool:
        """Whether a message of this kind ("reply" or "question") in a chat may buzz.
        holder: the Chat or Mirror, or None for the lobby."""
        if self.quiet_now():
            return False
        mute = getattr(holder, "mute", "") if holder is not None else ""
        if mute == "all":
            return False
        return kind == "question" or mute != "replies"

    def reply_notice(self, live: Any) -> bool:
        """Claude's text is sent as a notice (no buzz): muted, quiet hours, or long turns
        only (then the end of a long turn buzzes instead)."""
        return self.cfg.buzz_after_seconds > 0 or not self.buzzes(live.chat, "reply")

    async def finish_note(self, live: Any, end: dict[str, Any]) -> tuple[str, str, bool] | None:
        """The end of a turn: "✓ Done." for a turn without text, and the buzz for a long one. Returns (event ID,
        text with context.MARK where the context figure goes, notice) when it posted a Done line that shows it."""
        room = live.chat.room_id
        after = self.cfg.buzz_after_seconds
        took = time.monotonic() - end.get("started", time.monotonic())
        # Time spent waiting for your answer to a question doesn't make a turn long: you were there
        working = took - end.get("waited", 0.0)
        long_enough = after <= 0 or working >= after
        # Context use and cost, unless the progress message's Done line already shows them
        extra = "" if self.cfg.show_tools and end.get("text") else end.get("context", "")
        if end["turn_text"]:
            if after > 0 and long_enough and self.buzzes(live.chat, "reply"):
                preview = context.clean(render.plain(end["turn_text"][-1], 150))
                line, notice = f"✓ Done after {_duration(took)}{extra}: {preview}", False
            else:
                return None
        elif end["tools"]:
            buzz = long_enough and self.buzzes(live.chat, "reply")
            line = f"✓ Done{extra}." if after <= 0 else f"✓ Done after {_duration(took)}{extra}."
            notice = not buzz
        else:
            return None
        event_id = await self.t.send(room, context.fill(line, ""), notice=notice)
        return (event_id, line, notice) if extra else None

    def notify_line(self, holder: Any) -> str:
        """How notifications stand in a chat, for its help and !status."""
        parts = [mute_words(getattr(holder, "mute", "")) or "🔔 replies and questions buzz"]
        if self.cfg.buzz_after_seconds > 0 and getattr(holder, "mute", "") != "all":
            parts.append(f"replies buzz only after turns over {_duration(self.cfg.buzz_after_seconds)}")
        if self.state.quiet:
            parts.append(f"quiet hours {self.state.quiet}" + (" (now: nothing buzzes)" if self.quiet_now() else ""))
        return "Notifications: " + ", ".join(parts) + ". `!mute`, `!mute all`, `!unmute` change it."

    # commands

    def set_mute(self, holder: Any, args: list[str], unmute: bool = False) -> str:
        """!mute [all] / !unmute on a Chat or Mirror. Returns the reply."""
        if unmute:
            level = ""
        else:
            word = args[0].casefold() if args else "replies"
            if word not in MUTE_WORDS:
                return "Use `!mute` (Claude's replies stop buzzing), `!mute all` (nothing buzzes) or `!unmute`."
            level = MUTE_WORDS[word]
        holder.mute = level
        self._save()
        return {
            "": "Unmuted: replies and questions here buzz your phone again.",
            "replies": "Muted: replies here arrive without buzzing. Questions still buzz. `!mute all` silences those "
                       "too, `!unmute` undoes it.",
            "all": "Muted completely: nothing here buzzes, questions included. `!unmute` undoes it.",
        }[level] + (f" (Quiet hours {self.state.quiet} still apply.)" if self.state.quiet and level != "all" else "")

    async def notify_command(self, live: Any, cmd: str, args: list[str]) -> bool:
        """!mute and !unmute in a chat. Returns False for other commands."""
        if cmd not in NOTIFY_COMMANDS:
            return False
        await self.t.send(live.chat.room_id, self.set_mute(live.chat, args, unmute=cmd == "unmute"), notice=True)
        return True

    async def lobby_more(self, cmd: str, args: list[str]) -> bool:
        """`quiet` and `status` in the lobby. Returns False for other commands."""
        lobby = self.state.lobby
        if cmd == "status":
            await self.t.send(lobby, self.status_text(), notice=True)
            return True
        if cmd != "quiet":
            return False
        if not args:
            now = " It's quiet now." if self.quiet_now() else ""
            msg = (f"Quiet hours: {self.state.quiet}, on this computer's clock.{now} `quiet off` ends them."
                   if self.state.quiet else "No quiet hours. `quiet 23-08` keeps every chat from buzzing from 23:00 to 08:00.")
            await self.t.send(lobby, msg, notice=True)
            return True
        window = parse_quiet(" ".join(args))
        if window is None:
            await self.t.send(lobby, "Give the hours like `quiet 23-08` or `quiet 22:30-07:00`, or `quiet off`.", notice=True)
            return True
        self.state.quiet = window
        self._save()
        if window:
            clock = datetime.now().strftime("%H:%M")
            await self.t.send(lobby, f"Quiet hours set to {window} (it's {clock} on the computer now). During them "
                              "nothing buzzes your phone, questions included. Messages still arrive.", notice=True)
        else:
            await self.t.send(lobby, "Quiet hours off.", notice=True)
        return True

    # the overview

    def status_text(self) -> str:
        """Every open chat and mirror chat in one message, compact enough for a phone."""
        lines = ["**Status**"]
        if self.state.quiet:
            lines.append(f"🌙 Quiet hours {self.state.quiet}" + (", on now: nothing buzzes" if self.quiet_now() else ""))
        chats = self.state.open_chats()
        for chat in chats:
            lines.append("- " + self._chat_status(chat))
        mirrors = [m for m in self.state.mirrors.values() if not m.taken] if self.mirrors is not None else []
        for mirror in mirrors:
            lines.append("- " + self._mirror_status(mirror))
        if not chats and not mirrors:
            lines.append("No open chats. Send `new NAME` to open one.")
        return "\n".join(lines)

    def _chat_status(self, chat: Any) -> str:
        live = self.live.get(chat.room_id)
        s = live.session if live else None
        bits = []
        if live and live.waiting:
            state = "❓ waiting for your answer"
        elif s and s.running and s.busy:
            state = f"⏳ running a turn, {_duration(time.monotonic() - live.activity.turn_started)}"
            step = live.activity.lines[-1] if live.activity.lines else ""
            running = [a for a in live.activity.agents.values() if a.running]
            if not step and running:
                step = f"🤖 {running[-1].kind}: {running[-1].description}"
            if step:
                bits.append(render.plain(step, 70))
        elif s and s.running:
            state = "idle"
        else:
            state = "asleep"
        if chat.model:
            bits.append(f"model {render.plain(chat.model, 30)}")
        if chat.mode:
            bits.append(f"mode {render.plain(chat.mode, 20)}")
        if chat.mute:
            bits.append("🔕 muted" if chat.mute == "replies" else "🔕 all muted")
        return f"**{render.plain(chat.name, 60)}**: {state}" + "".join(f" · {b}" for b in bits)

    def _mirror_status(self, mirror: Any) -> str:
        info = self.mirrors.status.get(mirror.session_id, {}) if self.mirrors is not None else {}
        if mirror.ended_at:
            state = "stopped on the computer"
        else:
            why = info.get("waitingFor")
            status = info.get("status") or "running"
            if status == "waiting":
                state = "❓ waiting for you" + (f" ({render.plain(why, 40)})" if why else "")
            else:
                state = {"busy": "⏳ busy", "idle": "idle"}.get(status, render.plain(status, 20))
        bits = ["Remote Control on"] if mirror.remote_id else []
        if mirror.mute:
            bits.append("🔕 muted" if mirror.mute == "replies" else "🔕 all muted")
        return f"🖥 **{render.plain(mirror.name, 60)}**: {state}" + "".join(f" · {b}" for b in bits)
