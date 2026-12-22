"""Read-only chats that follow Claude sessions started outside wrong-number.

Every Claude Code session running on this computer (in a terminal, with
Remote Control, or in the background) gets a chat of its own that shows what
it says and does, from the moment it is seen. Typing into such a chat can't
reach a session wrong-number didn't start, so the chat offers ``!take``: it
turns the chat into a normal wrong-number chat that carries on that
conversation (as a copy while the original still runs, so the two never write
into one session at once).

Sessions are found with ``claude agents --json``; what they do is read from
their transcript files under ``~/.claude/projects``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import registry, render, titles
from .config import Chat, Mirror
from .render import EXIT_WORDS, tool_summary

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge

log = logging.getLogger(__name__)

KEEP_ENDED = 24 * 3600  # an ended session's chat is left this long after it stopped
MAX_STEP_LINES = 12
RECENT_WRITE = 60  # seconds: a session whose transcript changed this recently may be running (is_running)


def project_folder(cwd: str) -> str:
    """Claude Code's folder name under ~/.claude/projects: every non-alphanumeric character of the cwd becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def transcript_path(projects: Path, cwd: str, session_id: str) -> Path | None:
    guess = projects / project_folder(cwd) / f"{session_id}.jsonl"
    if guess.exists():
        return guess
    found = next(iter(projects.glob(f"*/{session_id}.jsonl")), None)
    return found


def read_new(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    """Whole new lines of a transcript from offset. A half-written last line waits."""
    try:
        size = path.stat().st_size
        if size < offset:
            offset = 0  # rewritten
        if size == offset:
            return [], offset
        with path.open("rb") as fh:
            fh.seek(offset)
            data = fh.read(min(size - offset, 8 * 1024 * 1024))
    except OSError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        if len(data) >= 8 * 1024 * 1024:
            return [], offset + len(data)  # one huge line: skip it (its rest won't parse)
        return [], offset
    events = []
    for line in data[: end + 1].splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events, offset + end + 1


def title_of(event: dict[str, Any]) -> tuple[str, str] | None:
    """The session's name from a transcript event: ("custom", name) for one you gave it with /rename,
    ("ai", name) for the one Claude made up."""
    kind = event.get("type")
    key = {"custom-title": "customTitle", "ai-title": "aiTitle"}.get(kind or "")
    value = event.get(key) if key else None
    if not isinstance(value, str):
        return None
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value).strip()[:100]
    return ("custom" if kind == "custom-title" else "ai", value) if value else None


def last_title(path: Path) -> tuple[str, str] | None:
    """The newest name in a transcript, a /rename one before Claude's own. Claude writes the
    name again every turn, so the end of the file is enough."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 4 * 1024 * 1024))
            data = fh.read()
    except OSError:
        return None
    found: dict[str, str] = {}
    for line in data.splitlines():
        if b"-title" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        title = title_of(event) if isinstance(event, dict) else None
        if title:
            found[title[0]] = title[1]
    if "custom" in found:
        return "custom", found["custom"]
    return ("ai", found["ai"]) if "ai" in found else None


def shown(event: dict[str, Any]) -> list[tuple[str, str]]:
    """What a transcript event shows in the chat: ("text" | "you" | "step", text)."""
    if any(event.get(k) for k in ("isSidechain", "isMeta", "isCompactSummary", "isVisibleInTranscriptOnly")):
        return []  # subagents' own steps, internal notes, and the summary written when a long chat is shortened
    kind = event.get("type")
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    content = message.get("content")
    out: list[tuple[str, str]] = []
    if kind == "user" and isinstance(content, str):
        text = content.strip()
        if text and not text.startswith("<"):  # skip command echoes and system notes
            out.append(("you", text))
    elif kind == "assistant" and isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text", "").strip():
                out.append(("text", block["text"].strip()))
            elif block.get("type") == "tool_use":
                out.append(("step", "→ " + tool_summary(block.get("name", "?"), block.get("input") or {}, 120)))
    return out


class Mirrors:
    def __init__(self, bridge: "Bridge", command: list[str], projects: Path | None = None,
                 sessions: Path | None = None):
        self.bridge = bridge
        self.command = command
        self.projects = projects or Path.home() / ".claude" / "projects"
        self.sessions = sessions or registry.sessions_dir()  # Claude Code's <pid>.json files
        self.status: dict[str, dict[str, str]] = {}  # each session's last status and waitingFor, for `status`
        self._steps: dict[str, list[str]] = {}
        self._titled: set[str] = set()  # sessions whose name was checked since the start
        self._seen: set[str] = set()
        self._listed: set[str] = set()  # what the last poll saw running, and when
        self._listed_at = 0.0

    @property
    def state(self):
        return self.bridge.state

    def by_room(self, room_id: str) -> Mirror | None:
        return next((m for m in self.state.mirrors.values() if m.room_id == room_id and not m.taken), None)

    async def list_sessions(self, timeout: float = 30) -> list[dict[str, Any]] | None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command, "agents", "--json",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
            data = json.loads(out or b"[]")
        except (OSError, ValueError, asyncio.TimeoutError):
            log.debug("claude agents --json failed", exc_info=True)
            return None
        return [s for s in data if isinstance(s, dict) and s.get("sessionId")] if isinstance(data, list) else None

    def _ours(self) -> tuple[set[str], set[int]]:
        # A chat that will fork has no process on its ID: the copy gets its own one when it starts, so the
        # original stays followed meanwhile (and after the chat closes unused).
        ids = {c.session_id for c in self.state.chats.values() if c.session_id and not c.fork}
        pids = set()
        for live in self.bridge.live.values():
            s = live.session
            if s is not None:
                ids.add(s.session_id)
                if s.proc is not None:
                    pids.add(s.proc.pid)
        return ids, pids

    async def poll(self) -> None:
        sessions = await self.list_sessions()
        if sessions is None:
            return
        ours, our_pids = self._ours()
        listed = {s["sessionId"] for s in sessions}  # everything Claude lists, ours or not
        self._listed, self._listed_at = listed, time.monotonic()
        running = {}
        now = time.time()
        changed = False
        for s in sessions:
            if s["sessionId"] in ours or s.get("pid") in our_pids:
                continue
            if titles.is_workdir(s.get("cwd") or ""):
                continue  # a chat-title request of ours, not a session to follow
            if s["sessionId"] in self.state.dismissed and s["sessionId"] not in self.state.mirrors:
                # You closed its chat while it ran: no new one. Remembered until it hasn't run for a day.
                # The time it was last seen is moved on (and saved) every 10 minutes, not every poll
                if now - self.state.dismissed[s["sessionId"]] > 600:
                    self.state.dismissed[s["sessionId"]] = now
                    changed = True
                continue
            running[s["sessionId"]] = s
        changed = self.state.prune_dismissed(now) or changed
        # A new session is followed from its second sighting (10 s later): by then a
        # session wrong-number itself just started has reported its ID.
        seen_before, self._seen = self._seen, set(running)
        for sid, s in running.items():
            mirror = self.state.mirrors.get(sid)
            if mirror is not None and mirror.taken:
                continue
            if mirror is None and sid not in seen_before:
                continue
            if mirror is None:
                mirror = await self._open(s)
                changed = changed or mirror is not None
                if mirror is None:
                    continue
            elif mirror.ended_at:
                mirror.ended_at = 0.0
                changed = True
                await self._say(mirror, "▶ The session is running again on the computer.")
            before = mirror.offset
            await self._follow(mirror)
            changed = changed or mirror.offset != before  # saved, so nothing is posted twice after a restart
            changed = await self._check_waiting(mirror, s) or changed
        for sid, mirror in list(self.state.mirrors.items()):
            if mirror.taken:
                if sid not in listed:
                    self.state.mirrors.pop(sid, None)  # the original has stopped: nothing left to skip
                    changed = True
                continue
            if sid in running or sid in listed:
                # Listed but not in running: a chat of ours holds this ID until its copy gets its own (a fork
                # or a resume of a live session), so it hasn't stopped.
                continue
            if not mirror.ended_at:
                await self._follow(mirror)
                await self._flush(mirror)
                await self._end_wait(mirror)
                self.status.pop(sid, None)
                mirror.ended_at = now
                changed = True
                await self._say(mirror, "■ This session stopped on the computer. Send `!take` to carry on the "
                                "conversation here, or `!close` to close this chat.")
            elif now - mirror.ended_at > KEEP_ENDED:
                await self._remove(mirror, "This session stopped a day ago, so I'm closing its chat.", archive=True)
                changed = True
        if changed:
            self.bridge._save()

    async def _open(self, s: dict[str, Any]) -> Mirror | None:
        sid, cwd = s["sessionId"], s.get("cwd") or ""
        path = transcript_path(self.projects, cwd, sid)
        title = await asyncio.to_thread(last_title, path) if path else None
        name = (title[1] if title else "") or s.get("name") or Path(cwd).name or sid[:8]
        try:
            room = await self.bridge.t.create_room(f"🖥 {name}", f"Read-only view of a Claude session running on your "
                                                   f"computer in {cwd}. Send !take to carry it on here.")
        except Exception:
            log.exception("creating a mirror chat failed")
            return None
        offset = path.stat().st_size if path else 0  # from now on, not the whole history
        entry = await asyncio.to_thread(registry.read, self.sessions, s.get("pid"), sid)
        mirror = Mirror(session_id=sid, room_id=room, name=name, cwd=cwd, transcript=str(path or ""), offset=offset,
                        title_kind=title[0] if title else "", remote_id=registry.remote_id(entry))
        self._titled.add(sid)
        self.state.mirrors[sid] = mirror
        await self.bridge.dress(room, name, mirror)
        await self._say(mirror, f"Following **{render.plain(name, 80)}**, a Claude session running on your computer "
                        f"({s.get('kind') or 'session'}, in `{cwd}`). What it says and does shows here from now on. "
                        "This chat is read-only: send `!take` to carry the conversation on here. "
                        "When it waits for you, I'll say so here.\n\n" + self._remote_text(mirror))
        return mirror

    async def _follow(self, mirror: Mirror) -> None:
        path = Path(mirror.transcript) if mirror.transcript else transcript_path(self.projects, mirror.cwd, mirror.session_id)
        if path is None or not path.exists():
            return
        if str(path) != mirror.transcript:
            mirror.transcript = str(path)
        if mirror.session_id not in self._titled:  # once per start, for chats from before
            self._titled.add(mirror.session_id)
            title = await asyncio.to_thread(last_title, path)
            if title:
                await self._retitle(mirror, *title)
        events, mirror.offset = await asyncio.to_thread(read_new, path, mirror.offset)
        for event in events:
            title = title_of(event)
            if title:
                await self._retitle(mirror, *title)
                continue
            for kind, text in shown(event):
                if kind == "step":
                    steps = self._steps.setdefault(mirror.session_id, [])
                    steps.append(text)
                    continue
                await self._flush(mirror)
                if kind == "you":
                    await self._say(mirror, f"💻 **You, on the computer:** {render.plain(text, 2000)}")
                else:
                    for part in render.split_message(text):
                        await self._say(mirror, part)
        await self._flush(mirror)

    async def _retitle(self, mirror: Mirror, kind: str, name: str) -> None:
        """The session got a name (/rename, or Claude's own): the chat takes it."""
        if kind == "ai" and mirror.title_kind == "custom":
            return  # a name you gave wins over Claude's
        mirror.title_kind = kind
        if name == mirror.name:
            return
        mirror.name = name
        self.bridge._save()
        rename = getattr(self.bridge.t, "rename_room", None)
        try:
            if rename is not None:
                await rename(mirror.room_id, f"🖥 {name}")
        except Exception:
            log.exception("renaming a mirror chat failed")
        await self.bridge.dress(mirror.room_id, name, mirror)

    async def _flush(self, mirror: Mirror) -> None:
        steps = self._steps.pop(mirror.session_id, [])
        if steps and self.bridge.shows_steps(mirror):
            dropped = len(steps) - MAX_STEP_LINES
            lines = ([f"… {dropped} more steps"] if dropped > 0 else []) + steps[-MAX_STEP_LINES:]
            await self._say(mirror, "\n".join(render.reveal(line) for line in lines))

    async def _say(self, mirror: Mirror, text: str) -> None:
        try:
            await self.bridge.t.send(mirror.room_id, text, notice=True)
        except Exception:
            log.debug("posting to a mirror chat failed", exc_info=True)

    async def _remove(self, mirror: Mirror, why: str, archive: bool = False) -> None:
        self.state.mirrors.pop(mirror.session_id, None)
        self._steps.pop(mirror.session_id, None)
        await self._say(mirror, why + (f" {self.bridge._closing_note()}" if archive else ""))
        if archive:
            await self.bridge.archive_room(mirror.room_id)
            return
        try:
            await self.bridge.t.leave(mirror.room_id)
        except Exception:
            log.debug("leaving a mirror chat failed", exc_info=True)

    async def close_ended(self) -> int:
        """Lobby `close idle`: close the mirror chats whose session stopped, without waiting the day."""
        ended = [m for m in self.state.mirrors.values() if m.ended_at and not m.taken]
        for mirror in ended:
            await self._remove(mirror, "This session stopped, so I'm closing its chat (`close idle`).", archive=True)
        if ended:
            self.bridge._save()
        return len(ended)

    # waiting for you, and Remote Control

    def _remote_text(self, mirror: Mirror) -> str:
        link = registry.remote_link(mirror.remote_id)
        if link:
            return (f"📱 Remote Control is on for this session: {link} opens it in the Claude app, where you can "
                    "type to it and answer its questions.")
        return ("Remote Control is off for this session, so its questions can only be answered on the computer. "
                "`!take` carries the conversation on in a chat here instead (as a copy while it still runs).")

    async def _check_waiting(self, mirror: Mirror, s: dict[str, Any]) -> bool:
        """Say once when the session starts waiting for you. Returns True when the mirror changed."""
        entry = await asyncio.to_thread(registry.read, self.sessions, s.get("pid"), mirror.session_id)
        # `claude agents --json` has status and waitingFor too, read just now: it wins over the file
        info = {"status": s.get("status", entry.get("status")),
                "waitingFor": s.get("waitingFor", entry.get("waitingFor") if "status" not in s else None)}
        why = registry.waiting_for(info)
        self.status[mirror.session_id] = {"status": str(info["status"] or ""), "waitingFor": why or ""}
        changed = False
        rid = registry.remote_id(entry) if entry else mirror.remote_id  # no file: keep what we knew
        if rid != mirror.remote_id:
            mirror.remote_id = rid
            changed = True
            if rid:
                await self._say(mirror, self._remote_text(mirror))
        if why is None:
            return await self._end_wait(mirror) or changed
        stamp = entry.get("statusUpdatedAt") or s.get("statusUpdatedAt")
        if stamp:
            wait = f"{stamp}|{why}"
            same = mirror.waiting_key == wait
        else:
            # No time to tell waits apart: one that is still up (same reason) is the same wait, and a new
            # one gets its own key from the clock, so two waits never share one.
            wait = f"~{time.time_ns()}|{why}"
            same = mirror.waiting_key.startswith("~") and mirror.waiting_key.endswith(f"|{why}")
        if same:
            return changed  # the same wait: said already (or the message couldn't be sent; no retry every poll)
        await self._end_wait(mirror)
        what = registry.describe_wait(why)
        text = "⏳ **Waiting for you on the computer**" + (f": {render.plain(what, 120)}" if what else "")
        link = registry.remote_link(mirror.remote_id)
        text += (f"\nAnswer it in the Claude app: {link}" if link
                 else "\nRemote Control is off, so answer it on the computer.")
        buzz = self.bridge.buzzes(mirror, "question")
        try:
            mirror.waiting_event = await self.bridge.t.send(mirror.room_id, text, notice=not buzz) or ""
        except Exception:
            log.debug("posting a waiting alert failed", exc_info=True)
            mirror.waiting_event = ""
        mirror.waiting_key = wait
        return True

    async def _end_wait(self, mirror: Mirror) -> bool:
        """The wait is over: the alert is edited to say so, which never buzzes."""
        if not mirror.waiting_event and not mirror.waiting_key:
            return False
        event, mirror.waiting_event, mirror.waiting_key = mirror.waiting_event, "", ""
        if event:
            try:
                await self.bridge.t.edit(mirror.room_id, event, "⏳ Waited for you on the computer.\n"
                                         "**→ No longer waiting.**", notice=True)
            except Exception:
                log.debug("marking a waiting alert failed", exc_info=True)
        return True

    # the owner typing in a mirror chat

    async def on_message(self, room_id: str, text: str) -> bool:
        """Handle a message in a mirror chat. Returns False when the room isn't one."""
        mirror = self.by_room(room_id)
        if mirror is None:
            return False
        word = text.strip().casefold()
        parts = word[1:].split() if word.startswith("!") else []
        if word.startswith(("/btw", "!btw")) and render.btw_question(text) is not None:
            await self._say(mirror, "Side questions (`/btw`) can't reach a session running on the computer: "
                            "wrong-number has no way to send it requests. Ask there, or `!take` this chat.")
        elif word == "!take":
            await self.take(mirror)
        elif word == "!link":
            await self._say(mirror, self._remote_text(mirror))
        elif parts and parts[0] in ("mute", "unmute"):
            # Only the "waiting for you" alerts ever buzz here, so `!mute` silences them as `!mute all` does
            await self._say(mirror, self.bridge.set_mute(mirror, ["all"], unmute=parts[0] == "unmute"))
        elif parts and parts[0] == "steps":
            await self._say(mirror, self.bridge.set_steps(mirror, parts[1:]))
        elif word == "!close" or word in EXIT_WORDS:
            self.state.dismiss(mirror.session_id)  # or the next poll would open a new chat for it
            await self._remove(mirror, "Closed. The session itself carries on on the computer, and it won't get "
                               "a chat here again.", archive=True)
            self.bridge._save()
        else:
            await self._say(mirror, "This chat only shows a session running on your computer: messages here can't "
                            "reach it. Send `!take` to carry the conversation on here, or `!close` to close this chat. "
                            "`!link` shows how to open it in the Claude app, `!mute all` stops its alerts buzzing and `!steps off` hides "
                            "the steps.")
        return True

    async def on_left(self, room_id: str) -> bool:
        """You left (or someone else joined) a mirror chat: stop following there."""
        mirror = self.by_room(room_id)
        if mirror is None:
            return False
        self.state.mirrors.pop(mirror.session_id, None)
        self.state.dismiss(mirror.session_id)  # you left it, or someone else came in: no new chat for it
        self._steps.pop(mirror.session_id, None)
        try:
            await self.bridge.t.leave(room_id)
        except Exception:
            pass
        self.bridge._save()
        return True

    async def is_running(self, sid: str, cwd: str = "") -> bool:
        """Might this session be running on the computer? True when unsure: a copy of a stopped session is harmless.
        A session whose transcript changed in the last minute counts as running: one started a moment ago may be
        missing from the last `claude agents` list."""
        path = transcript_path(self.projects, cwd, sid) if sid and "/" not in sid and "\\" not in sid else None
        try:
            if path is not None and time.time() - path.stat().st_mtime < RECENT_WRITE:
                return True
        except OSError:
            pass
        if time.monotonic() - self._listed_at < 30:
            return sid in self._listed
        sessions = await self.list_sessions(timeout=3)
        if sessions is None:
            return True
        return any(x["sessionId"] == sid for x in sessions)

    async def take(self, mirror: Mirror) -> None:
        import os

        still_running = not mirror.ended_at

        cwd = mirror.cwd if mirror.cwd and os.path.isdir(mirror.cwd) else ""
        if not cwd:
            await self._say(mirror, f"The session's folder `{mirror.cwd}` is gone, so this can't carry it on.")
            return
        await self._end_wait(mirror)  # the alert would stay open in what is now a normal chat
        chat = Chat(room_id=mirror.room_id, name=self.bridge._unique_name(mirror.name, mirror.room_id),
                    cwd=cwd, session_id=mirror.session_id, fork=still_running, picture=mirror.picture,
                    last_used=time.time())
        if still_running:
            mirror.taken = True  # remembered, so the original isn't given a new mirror chat
        else:
            self.state.mirrors.pop(mirror.session_id, None)
        self._steps.pop(mirror.session_id, None)
        self.state.chats[mirror.room_id] = chat
        self.bridge._save()
        how = ("as a copy, because it is still running on the computer (the two carry on separately)"
               if still_running else "where it stopped")
        await self._say(mirror, f"This is now a normal chat that continues that conversation, {how}. "
                        "Your next message goes to Claude.")
