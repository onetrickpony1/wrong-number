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

from . import render
from .config import Chat, Mirror
from .render import tool_summary

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge

log = logging.getLogger(__name__)

KEEP_ENDED = 24 * 3600  # an ended session's chat is left this long after it stopped
MAX_STEP_LINES = 12


def transcript_path(projects: Path, cwd: str, session_id: str) -> Path | None:
    guess = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{session_id}.jsonl"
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
    def __init__(self, bridge: "Bridge", command: list[str], projects: Path | None = None):
        self.bridge = bridge
        self.command = command
        self.projects = projects or Path.home() / ".claude" / "projects"
        self._steps: dict[str, list[str]] = {}
        self._seen: set[str] = set()

    @property
    def state(self):
        return self.bridge.state

    def by_room(self, room_id: str) -> Mirror | None:
        return next((m for m in self.state.mirrors.values() if m.room_id == room_id and not m.taken), None)

    async def list_sessions(self) -> list[dict[str, Any]] | None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command, "agents", "--json",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
            data = json.loads(out or b"[]")
        except (OSError, ValueError, asyncio.TimeoutError):
            log.debug("claude agents --json failed", exc_info=True)
            return None
        return [s for s in data if isinstance(s, dict) and s.get("sessionId")] if isinstance(data, list) else None

    def _ours(self) -> tuple[set[str], set[int]]:
        ids = {c.session_id for c in self.state.chats.values() if c.session_id}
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
        running = {}
        for s in sessions:
            if s["sessionId"] in ours or s.get("pid") in our_pids:
                continue
            running[s["sessionId"]] = s
        changed = False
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
        now = time.time()
        for sid, mirror in list(self.state.mirrors.items()):
            if sid in running:
                continue
            if mirror.taken:
                self.state.mirrors.pop(sid, None)  # the original has stopped: nothing left to skip
                changed = True
                continue
            if not mirror.ended_at:
                await self._follow(mirror)
                await self._flush(mirror)
                mirror.ended_at = now
                changed = True
                await self._say(mirror, "■ This session stopped on the computer. Send `!take` to carry on the "
                                "conversation here, or `!close` to remove this chat.")
            elif now - mirror.ended_at > KEEP_ENDED:
                await self._remove(mirror, "This session stopped a day ago, so I'm closing its chat.")
                changed = True
        if changed:
            self.bridge._save()

    async def _open(self, s: dict[str, Any]) -> Mirror | None:
        sid, cwd = s["sessionId"], s.get("cwd") or ""
        name = s.get("name") or Path(cwd).name or sid[:8]
        path = transcript_path(self.projects, cwd, sid)
        try:
            room = await self.bridge.t.create_room(f"🖥 {name}", f"Read-only view of a Claude session running on your "
                                                   f"computer in {cwd}. Send !take to carry it on here.")
        except Exception:
            log.exception("creating a mirror chat failed")
            return None
        offset = path.stat().st_size if path else 0  # from now on, not the whole history
        mirror = Mirror(session_id=sid, room_id=room, name=name, cwd=cwd, transcript=str(path or ""), offset=offset)
        self.state.mirrors[sid] = mirror
        await self.bridge.dress(room, name, mirror)
        await self._say(mirror, f"Following **{render.plain(name, 80)}**, a Claude session running on your computer "
                        f"({s.get('kind') or 'session'}, in `{cwd}`). What it says and does shows here from now on. "
                        "This chat is read-only: send `!take` to carry the conversation on here.")
        return mirror

    async def _follow(self, mirror: Mirror) -> None:
        path = Path(mirror.transcript) if mirror.transcript else transcript_path(self.projects, mirror.cwd, mirror.session_id)
        if path is None or not path.exists():
            return
        if str(path) != mirror.transcript:
            mirror.transcript = str(path)
        events, mirror.offset = await asyncio.to_thread(read_new, path, mirror.offset)
        for event in events:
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

    async def _flush(self, mirror: Mirror) -> None:
        steps = self._steps.pop(mirror.session_id, [])
        if steps:
            dropped = len(steps) - MAX_STEP_LINES
            lines = ([f"… {dropped} more steps"] if dropped > 0 else []) + steps[-MAX_STEP_LINES:]
            await self._say(mirror, "\n".join(render.reveal(line) for line in lines))

    async def _say(self, mirror: Mirror, text: str) -> None:
        try:
            await self.bridge.t.send(mirror.room_id, text, notice=True)
        except Exception:
            log.debug("posting to a mirror chat failed", exc_info=True)

    async def _remove(self, mirror: Mirror, why: str) -> None:
        self.state.mirrors.pop(mirror.session_id, None)
        self._steps.pop(mirror.session_id, None)
        await self._say(mirror, why)
        try:
            await self.bridge.t.leave(mirror.room_id)
        except Exception:
            log.debug("leaving a mirror chat failed", exc_info=True)

    # the owner typing in a mirror chat

    async def on_message(self, room_id: str, text: str) -> bool:
        """Handle a message in a mirror chat. Returns False when the room isn't one."""
        mirror = self.by_room(room_id)
        if mirror is None:
            return False
        word = text.strip().casefold()
        if word == "!take":
            await self.take(mirror)
        elif word == "!close":
            await self._remove(mirror, "Closed. The session itself carries on on the computer.")
            self.bridge._save()
        else:
            await self._say(mirror, "This chat only shows a session running on your computer: messages here can't "
                            "reach it. Send `!take` to carry the conversation on here, or `!close` to remove this chat.")
        return True

    async def on_left(self, room_id: str) -> bool:
        """You left (or someone else joined) a mirror chat: stop following there."""
        mirror = self.by_room(room_id)
        if mirror is None:
            return False
        self.state.mirrors.pop(mirror.session_id, None)
        self._steps.pop(mirror.session_id, None)
        try:
            await self.bridge.t.leave(room_id)
        except Exception:
            pass
        self.bridge._save()
        return True

    async def take(self, mirror: Mirror) -> None:
        import os

        still_running = not mirror.ended_at

        cwd = mirror.cwd if mirror.cwd and os.path.isdir(mirror.cwd) else ""
        if not cwd:
            await self._say(mirror, f"The session's folder `{mirror.cwd}` is gone, so this can't carry it on.")
            return
        chat = Chat(room_id=mirror.room_id, name=self.bridge._unique_name(mirror.name, mirror.room_id),
                    cwd=cwd, session_id=mirror.session_id, fork=still_running, picture=mirror.picture)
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
