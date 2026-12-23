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
- ``!buzz done`` in a chat: Claude's messages there arrive quietly and the
  end of every turn buzzes once, however short. Questions waiting for you
  still buzz, since Claude can't go on without your answer. ``!buzz all``:
  every reply buzzes, whatever ``buzz_after_seconds`` says. ``!buzz default``
  goes back to the config. Mute and quiet hours win over all three.

``!steps off [2h]`` hides the message with Claude's steps in one chat, until ``!steps on`` or for that long. Questions
and permission prompts still come.

When quiet hours end (or ``quiet off``), one message in the lobby that buzzes
sums up what happened in each chat meanwhile: turns finished, questions
waiting for you, chats closed, errors. It is kept in state.json until it is
posted, so a restart doesn't lose it; nothing is posted when nothing happened.

``NotifyControls`` is mixed into the Bridge, so these stay out of core.py.
"""

from __future__ import annotations

import re
import time
from urllib.parse import quote
from datetime import datetime
from typing import Any

from . import context, render
from .activity import _duration
from .posts import HOLD

MUTE_WORDS = {"": "", "replies": "replies", "all": "all", "everything": "all"}
NOTIFY_COMMANDS = {"mute", "unmute", "buzz", "steps"}
STEPS_WORDS = {"off": "off", "hide": "off", "on": "on", "show": "on", "unhide": "on"}
STEPS_USE = ("Use `!steps off` (hides Claude's steps in this chat), `!steps off 2h` (for a while: `30m`, `2h`, `3d`) or "
             "`!steps on`.")
STEPS_MOST = 365 * 86400  # seconds
_SPAN = re.compile(r"(\d+(?:\.\d+)?) ?(m|mins?|minutes?|h|hrs?|hours?|d|days?|w|weeks?)")
_UNIT = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
LOBBY_NOTIFY_COMMANDS = {"quiet", "status"}  # the lobby words lobby_more answers
BUZZ_WORDS = {"done": "done", "end": "done", "all": "all", "every": "all", "default": "", "reset": "", "off": ""}
AWAY_LINES = 8  # chats listed in the summary after quiet hours; the rest are counted
AWAY_CHATS = 100  # chats remembered in detail during one quiet stretch
LOBBY = "lobby"  # its place among those chats, whichever room is the lobby (`clear` makes a new one)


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


def parse_span(text: str) -> float | None:
    """Seconds in "30m", "2 hours" or "3d"; None when it isn't a length of time."""
    m = _SPAN.fullmatch(text.strip().casefold())
    seconds = float(m[1]) * _UNIT[m[2][0]] if m else 0
    return seconds if 0 < seconds <= STEPS_MOST else None


def _until(end: float) -> str:
    """"15:40", or "Fri 25 Dec 15:40" on another day."""
    at = datetime.fromtimestamp(end)
    return f"{at:%H:%M}" if at.date() == datetime.now().date() else f"{at:%a} {at.day} {at:%b} {at:%H:%M}"


def mute_words(mute: str) -> str:
    return {"replies": "🔕 replies muted (questions still buzz)", "all": "🔕 everything muted"}.get(mute, "")


def room_link(room_id: str) -> str:
    """A matrix.to link that opens the room in any Matrix app."""
    return "https://matrix.to/#/" + quote(room_id, safe="!:")


def _int0(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _n(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


class NotifyControls:
    """Mixed into Bridge: needs cfg, state, live, mirrors, t, _save and release_files."""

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

    def _ends_buzz(self, chat: Any) -> bool:
        """Whether Claude's replies in this chat arrive quietly and the end of the turn buzzes instead:
        `!buzz done`, or buzz_after_seconds without `!buzz all`."""
        mode = getattr(chat, "buzz", "")
        return mode == "done" or (mode != "all" and self.cfg.buzz_after_seconds > 0)

    def reply_notice(self, live: Any) -> bool:
        """Claude's text is sent as a notice (no buzz): muted, quiet hours, or only the end of the
        turn buzzes (`!buzz done`, buzz_after_seconds)."""
        return self._ends_buzz(live.chat) or not self.buzzes(live.chat, "reply")

    async def finish_note(self, live: Any, end: dict[str, Any]) -> tuple[str, str, bool] | None:
        """The end of a turn: "✓ Done." for a turn without text, and the buzz for a long one. Returns (event ID,
        text with context.MARK where the context figure goes, notice) when it posted a Done line that shows it."""
        room = live.chat.room_id
        self.note_away(live.chat, "done")
        if end.get("hushed"):
            return None  # a program has just posted what there is to say
        mode = getattr(live.chat, "buzz", "")
        at_end = self._ends_buzz(live.chat)
        after = 0 if mode == "all" else self.cfg.buzz_after_seconds
        took = time.monotonic() - end.get("started", time.monotonic())
        # Time spent waiting for your answer to a question doesn't make a turn long: you were there
        working = took - end.get("waited", 0.0)
        long_enough = mode == "done" or after <= 0 or working >= after
        # Context use and cost, unless the progress message's Done line already shows them
        extra = "" if end.get("show") and end.get("text") else end.get("context", "")
        if end["turn_text"]:
            if at_end and long_enough and self.buzzes(live.chat, "reply"):
                preview = context.clean(render.plain(end["turn_text"][-1], 150))
                line, notice = f"✓ Done after {_duration(took)}{extra}: {preview}", False
            else:
                return None
        elif end["tools"]:
            buzz = long_enough and self.buzzes(live.chat, "reply")
            line = f"✓ Done after {_duration(took)}{extra}." if at_end else f"✓ Done{extra}."
            notice = not buzz
        else:
            return None
        event_id = await self.t.send(room, context.fill(line, ""), notice=notice)
        return (event_id, line, notice) if extra else None

    # Claude's steps

    def shows_steps(self, holder: Any) -> bool:
        """Whether Claude's steps are shown in a chat: `!steps` there, else show_tools."""
        until = holder.steps_end
        if holder.steps not in ("on", "off") or (until and time.time() >= until):
            return self.cfg.show_tools
        return holder.steps == "on"

    def steps_line(self, holder: Any) -> str:
        """For !status and !help, "" when it is as the config says."""
        shown = self.shows_steps(holder)
        if shown == self.cfg.show_tools:
            return ""
        end = f" until {_until(holder.steps_end)}" if holder.steps_end else ""
        return (f"Claude's steps are {'shown' if shown else 'hidden'} here{end}. "
                f"`!steps {'off' if shown else 'on'}` {'hides' if shown else 'shows'} them.")

    def set_steps(self, holder: Any, args: list[str]) -> str:
        """!steps [on|off] [for how long] on a Chat or Mirror. Returns the reply."""
        words = [a.casefold() for a in args]
        if not words:
            return self.steps_line(holder) or (
                f"Claude's steps are {'shown' if self.cfg.show_tools else 'hidden'} here. " + STEPS_USE)
        level = STEPS_WORDS.get(words[0])
        span = " ".join(w for w in words[1:] if w != "for")
        seconds = parse_span(span) if span else 0.0
        if level is None or seconds is None:
            return STEPS_USE
        holder.steps, holder.steps_end = level, time.time() + seconds if seconds else 0.0
        self._save()
        how_long = f" until {_until(holder.steps_end)}" if seconds else ""
        if level == "on":
            return f"Claude's steps are shown here{how_long or ' again'}."
        return (f"Claude's steps are hidden here{how_long}. Replies and questions still come. "
                "`!steps on` shows them again.")

    def notify_line(self, holder: Any) -> str:
        """How notifications stand in a chat, for its help and !status."""
        parts = [mute_words(getattr(holder, "mute", "")) or "🔔 replies and questions buzz"]
        mode = getattr(holder, "buzz", "")
        if getattr(holder, "mute", "") != "all":
            if mode == "done":
                parts.append("only the end of each turn buzzes (`!buzz done`)")
            elif mode == "all":
                parts.append("every reply buzzes (`!buzz all`)")
            elif self.cfg.buzz_after_seconds > 0:
                parts.append(f"replies buzz only after turns over {_duration(self.cfg.buzz_after_seconds)}")
        if self.state.quiet:
            parts.append(f"quiet hours {self.state.quiet}" + (" (now: nothing buzzes)" if self.quiet_now() else ""))
        return ("Notifications: " + ", ".join(parts) + ". `!mute`, `!mute all`, `!unmute`"
                + (", `!buzz done|all|default`" if hasattr(holder, "buzz") else "") + " change it.")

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
            "all": "Muted completely: nothing here buzzes, questions included. A file from a program waits until you "
                   f"tap {HOLD} under it. `!unmute` undoes it.",
        }[level] + (f" (Quiet hours {self.state.quiet} still apply.)" if self.state.quiet and level != "all" else "")

    def set_buzz(self, chat: Any, args: list[str]) -> str:
        """!buzz [done|all|default] on a Chat. Returns the reply."""
        if not args:
            now = {"done": "only the end of each turn buzzes, and questions waiting for you",
                   "all": "every reply from Claude buzzes"}.get(chat.buzz, "")
            if not now:
                now = (f"replies arrive quietly and turns over {_duration(self.cfg.buzz_after_seconds)} end with one "
                       "buzz (the config's buzz_after_seconds)" if self.cfg.buzz_after_seconds > 0
                       else "every reply from Claude buzzes (the config's default)")
            return (f"Here {now}. `!buzz done`: only the end of each turn buzzes. `!buzz all`: every reply buzzes. "
                    "`!buzz default`: as the config says.")
        word = args[0].casefold()
        if word not in BUZZ_WORDS:
            return "Use `!buzz done` (only the end of each turn buzzes), `!buzz all` or `!buzz default`."
        chat.buzz = BUZZ_WORDS[word]
        self._save()
        msg = {
            "done": "Claude's messages here now arrive quietly, and the end of each turn buzzes once (✓ Done). "
                    "Questions waiting for you still buzz, since Claude can't go on without your answer.",
            "all": "Every reply from Claude here buzzes your phone now.",
            "": "Back to the default: " + (f"only turns over {_duration(self.cfg.buzz_after_seconds)} buzz, when "
                                          "they end." if self.cfg.buzz_after_seconds > 0 else "every reply buzzes."),
        }[chat.buzz]
        if chat.mute:
            msg += " (This chat is muted, which still wins: `!unmute` undoes it.)"
        elif self.state.quiet:
            msg += f" (Quiet hours {self.state.quiet} still apply.)"
        return msg

    async def notify_command(self, live: Any, cmd: str, args: list[str]) -> bool:
        """!mute, !unmute, !buzz and !steps in a chat. Returns False for other commands."""
        if cmd not in NOTIFY_COMMANDS:
            return False
        if cmd == "steps":
            await self.t.send(live.chat.room_id, self.set_steps(live.chat, args), notice=True)
            return True
        if cmd == "buzz":
            await self.t.send(live.chat.room_id, self.set_buzz(live.chat, args), notice=True)
            return True
        await self.t.send(live.chat.room_id, self.set_mute(live.chat, args, unmute=cmd == "unmute"), notice=True)
        await self.release_files()
        return True

    # what happened while it was quiet

    def note_away(self, chat: Any, kind: str) -> None:
        """Remember for the summary after quiet hours: kind is "done" (a turn ended), "asked" (a question waits
        for you), "closed", "error" or "notified" (a message from a program). chat: None for the lobby. Only during
        quiet hours, and not for a chat on `!mute all`."""
        if not self.quiet_now() or getattr(chat, "mute", "") == "all":
            return
        room = chat.room_id if chat is not None else LOBBY
        away = self.state.away
        away["on"] = True
        chats = away.get("chats")
        if not isinstance(chats, dict):
            chats = away["chats"] = {}
        entry = chats.get(room)
        if not isinstance(entry, dict):
            if len(chats) >= AWAY_CHATS and chat is not None:
                # Only counted, once per chat, so the summary stays bounded
                extra = away.get("extra")
                if not isinstance(extra, list):
                    extra = away["extra"] = []
                if chat.room_id not in extra and len(extra) < 10 * AWAY_CHATS:
                    extra.append(chat.room_id)
                    self._save()
                return
            entry = chats[room] = {}
        entry["name"] = chat.name if chat is not None else "Lobby"
        if kind == "closed":
            entry["closed"] = True
        else:
            entry[kind] = _int0(entry.get(kind)) + 1
        if kind == "asked":
            entry["asked_at"] = time.time()
        entry["last"] = time.time()
        self._save()

    def away_text(self) -> str:
        """The summary of what happened while it was quiet, or "" when nothing did."""
        chats = self.state.away.get("chats")
        chats = {room: e for room, e in chats.items() if isinstance(e, dict)} if isinstance(chats, dict) else {}
        # A question still waiting is listed even when it was asked before quiet hours began
        for chat in self.state.open_chats():
            live = self.live.get(chat.room_id)
            if chat.room_id not in chats and live is not None and live.waiting:
                chats[chat.room_id] = {"name": chat.name}
        rows = []
        for room, entry in chats.items():
            live = self.live.get(room)
            waiting = live is not None and live.waiting
            chat = self.state.chats.get(room)
            if chat is not None and chat.mute == "all":
                continue  # "nothing here buzzes"
            closed = bool(entry.get("closed")) or chat is None or chat.closed
            asked, done, errors, notified = (_int0(entry.get(k)) for k in ("asked", "done", "error", "notified"))
            bits = []
            if waiting:
                when = entry.get("asked_at")
                since = (f" since {datetime.fromtimestamp(when).strftime('%H:%M')}"
                         if asked and isinstance(when, (int, float)) else "")
                bits.append(f"❓ waiting for your answer{since}")
            elif asked:
                bits.append(_n(asked, "question") + " (no longer waiting)")
            if done:
                bits.append(_n(done, "turn") + " finished")
            if errors:
                bits.append("⚠ " + _n(errors, "error"))
            if notified:
                bits.append("📣 " + _n(notified, "message") + (" from a program" if notified == 1 else " from programs"))
            if entry.get("closed"):
                bits.append("closed")
            if not bits:
                continue
            name = render.plain(entry.get("name") or (chat.name if chat else "chat"), 60)
            label = "**In the lobby**" if room == LOBBY else f"**{name}**" if closed else f"[{name}]({room_link(room)})"
            last = entry.get("last")
            # The lobby next: `status`, which shows what doesn't fit here, doesn't have its messages
            rows.append((0 if waiting else 1 if room == LOBBY else 2, -(last if isinstance(last, (int, float)) else 0),
                         f"- {label}: " + ", ".join(bits)))
        if not rows:
            return ""
        rows.sort(key=lambda r: r[:2])  # waiting first, then the lobby, then the most recent
        lines = ["🌅 **While it was quiet:**"] + [r[2] for r in rows[:AWAY_LINES]]
        extra = self.state.away.get("extra")
        more = max(0, len(rows) - AWAY_LINES) + (len(extra) if isinstance(extra, list) else 0)
        if more:
            lines.append(f"- and {more} more. `status` shows every chat.")
        return "\n".join(lines)

    async def check_quiet(self) -> None:
        """Called every minute and when quiet hours change: once they have ended, post the summary of what
        happened meanwhile in the lobby, once, as a message that buzzes, and then the files that waited."""
        if self.quiet_now():
            if not self.state.away.get("on"):
                self.state.away = {"on": True, "chats": {}}  # a new quiet stretch starts empty
                self._save()
            return
        if self.state.away:
            text = self.away_text()
            self.state.away = {}  # first, so a failed send or a crash never posts it twice
            self._save()
            if text and self.state.lobby:
                await self.t.send(self.state.lobby, text)
        await self.release_files()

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
                              "nothing buzzes your phone, questions included. Messages still arrive, and a file from "
                              f"a program waits until they end or you tap {HOLD} under it. When they end, "
                              "one message here sums up what happened meanwhile.", notice=True)
        else:
            await self.t.send(lobby, "Quiet hours off.", notice=True)
        await self.check_quiet()  # if that ended them: what happened meanwhile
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
        if self.cfg.show_tools and not self.shows_steps(chat):
            bits.append("steps hidden")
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
        if self.cfg.show_tools and not self.shows_steps(mirror):
            bits.append("steps hidden")
        return f"🖥 **{render.plain(mirror.name, 60)}**: {state}" + "".join(f" · {b}" for b in bits)
