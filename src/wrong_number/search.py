"""`find TEXT` in the lobby: search what was said in every chat and mirror chat.

The Claude transcripts of the chats (open and closed ones that have a session)
and mirror chats are read line by line. Only what you typed and Claude's text
replies are searched, the same things a mirror chat shows: not tool output,
subagents' own steps, or Claude's internal notes. Transcripts can be hundreds
of megabytes, so each line is first checked for the text as bytes, lines over
8 MB are skipped, and the search stops after a time limit.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from . import render
from .mirror import shown, transcript_path

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge

MIN_LENGTH = 3
SHOW = 10
MAX_LINE = 8 * 1024 * 1024
TIME_LIMIT = 20.0  # seconds


@dataclass(order=True)
class Match:
    when: str  # ISO timestamp from the transcript, sorts by time
    chat: str
    who: str  # "you" or "Claude"
    snippet: str


@dataclass
class Result:
    matches: list[Match]  # newest first
    total: int
    unfinished: int  # transcripts not searched to the end because time ran out


def _lines(path: Path) -> Iterator[bytes]:
    """The lines of a file, skipping any longer than MAX_LINE without holding them in memory."""
    with path.open("rb") as fh:
        while True:
            line = fh.readline(MAX_LINE + 1)
            if not line:
                return
            if len(line) > MAX_LINE and not line.endswith(b"\n"):
                while True:  # the rest of the huge line
                    rest = fh.readline(MAX_LINE)
                    if not rest or rest.endswith(b"\n"):
                        break
                continue
            yield line


def _prefilter(needle: str) -> bytes:
    """A piece of the search text, as it appears in the JSON of a transcript line, to check for first.

    Only ASCII letters are lowered as bytes, so the longest ASCII stretch is used: a line without
    it (in any case) can't match."""
    encoded = json.dumps(needle, ensure_ascii=False)[1:-1].encode("utf-8").lower()
    pieces = re.split(rb"[\x80-\xff]+", encoded)
    return max(pieces, key=len)


def snippet(text: str, start: int, end: int, around: int = 70) -> str:
    """The match with some words either side, as plain chat text with the match in bold."""
    a, b = max(0, start - around), min(len(text), end + around)
    before, hit, after = text[a:start], text[start:end], text[end:b]

    def piece(s: str) -> str:
        out = render.plain(s, 400)
        if s[:1].isspace() and out:
            out = " " + out
        if s[-1:].isspace() and out:
            out += " "
        return out

    return ("…" if a else "") + piece(before) + "**" + render.plain(hit, 200) + "**" + piece(after) + ("…" if b < len(text) else "")


def search(sources: list[tuple[str, Path]], needle: str, show: int = SHOW,
           time_limit: float = TIME_LIMIT) -> Result:
    """Search transcripts. sources: (chat name, transcript path), searched newest file first."""
    pattern = re.compile(re.escape(needle), re.IGNORECASE)
    quick = _prefilter(needle)
    deadline = time.monotonic() + time_limit
    best: list[Match] = []  # a heap of the newest matches
    total = 0
    unfinished = 0

    def newest(item: tuple[str, Path]) -> float:
        try:
            return -item[1].stat().st_mtime
        except OSError:
            return 0.0

    ordered = sorted(sources, key=newest)
    for i, (name, path) in enumerate(ordered):
        if time.monotonic() > deadline:
            unfinished += len(ordered) - i
            break
        try:
            for line in _lines(path):
                if time.monotonic() > deadline:  # every line: one can take a while to read as JSON
                    unfinished += 1
                    break
                if quick and quick not in line.lower():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                for kind, text in shown(event):
                    if kind == "step":
                        continue
                    m = pattern.search(text)
                    if not m:
                        continue
                    total += 1
                    match = Match(str(event.get("timestamp") or ""), name, "you" if kind == "you" else "Claude",
                                  snippet(text, m.start(), m.end()))
                    if len(best) < show:
                        heapq.heappush(best, match)
                    elif match > best[0]:
                        heapq.heapreplace(best, match)
        except OSError:
            continue
    return Result(sorted(best, reverse=True), total, unfinished)


def sources(bridge: "Bridge", projects: Path) -> list[tuple[str, Path]]:
    """Every chat and mirror chat with a transcript on this computer. Closed chats are marked."""
    found: dict[Path, str] = {}
    chats = sorted(bridge.state.chats.values(), key=lambda c: c.closed)  # open chats name a shared file first
    for chat in chats:
        live = bridge.live.get(chat.room_id)
        sid = (live.session.session_id if live and live.session else "") or chat.session_id
        if not sid:
            continue
        path = transcript_path(projects, chat.cwd, sid)
        if path is not None:
            found.setdefault(path, chat.name + (" (closed)" if chat.closed else ""))
    for mirror in bridge.state.mirrors.values():
        if mirror.taken:
            continue
        path = Path(mirror.transcript) if mirror.transcript else transcript_path(projects, mirror.cwd, mirror.session_id)
        if path is not None and path.is_file():
            found.setdefault(path, "🖥 " + mirror.name)
    return [(name, path) for path, name in found.items()]


def when_text(stamp: str) -> str:
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return "unknown time"
    fmt = "%H:%M" if moment.date() == datetime.now().date() else "%a %d %b %Y %H:%M"
    return moment.strftime(fmt)


def reply(result: Result, needle: str) -> str:
    shown_needle = render.plain(needle, 80)
    if not result.matches:
        text = f"Nothing found for “{shown_needle}” in your chats."
    else:
        count = f"{result.total} matches" if result.total != 1 else "1 match"
        head = f"**{count} for “{shown_needle}”**"
        if result.total > len(result.matches):
            head += f", the newest {len(result.matches)}:"
        lines = [head]
        for m in result.matches:
            lines.append(f"- **{render.plain(m.chat, 80)}**, {when_text(m.when)}, {m.who}: {m.snippet}")
        text = "\n".join(lines)
    if result.unfinished:
        text += (f"\n\nI stopped after {TIME_LIMIT:.0f} seconds, so {result.unfinished} "
                 f"chat{'s were' if result.unfinished != 1 else ' was'} not searched to the end.")
    return text


async def find(bridge: "Bridge", text: str) -> str:
    """The lobby's `find TEXT`: the reply to post."""
    needle = text.strip()
    if len(needle) > 1 and needle[0] == needle[-1] and needle[0] in "\"'":
        needle = needle[1:-1].strip()
    if len(needle) < MIN_LENGTH:
        return f"Give me at least {MIN_LENGTH} characters to look for, like `find contact form`."
    mirrors = getattr(bridge, "mirrors", None)
    projects = getattr(mirrors, "projects", None) or Path.home() / ".claude" / "projects"
    found = await asyncio.to_thread(sources, bridge, projects)
    if not found:
        return "None of your chats has a conversation on this computer yet."
    result = await asyncio.to_thread(search, found, needle)
    return reply(result, needle)
