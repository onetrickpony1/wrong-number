"""Claude Code's own list of running sessions: ``~/.claude/sessions/<pid>.json``.

Each running Claude Code session keeps a small file there with its state. The
fields used here, as seen with Claude Code 2.1.332:

- ``status``: ``"busy"``, ``"idle"`` or ``"waiting"`` (``"blocked"`` also exists in the CLI)
- ``waitingFor``: why it is waiting, such as ``"permission prompt"`` or ``"input needed"``
  (a question from Claude), only while ``status`` is ``"waiting"``
- ``statusUpdatedAt``: when the status last changed, in milliseconds
- ``bridgeSessionId``: the Remote Control session (``session_01...``), only while Remote Control is on

The files belong to Claude Code and change under us: a file may be missing,
half written, or left behind by a process that has gone, so every read here
is careful and anything odd counts as "nothing known". Nothing read here is
sent anywhere except into the owner's own chat.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

MAX_BYTES = 256 * 1024
REMOTE_ID = re.compile(r"session_[A-Za-z0-9]{8,80}")
REMOTE_URL = "https://claude.ai/code/"


def sessions_dir() -> Path:
    return Path.home() / ".claude" / "sessions"


def read(folder: Path, pid: Any, session_id: str) -> dict[str, Any]:
    """The registry entry of one running session, or {} when there is none that fits.

    The file must be named after the pid and name the same session, so a file
    a dead process left behind (whose pid was reused) is never taken."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or not session_id:
        return {}
    path = folder / f"{pid}.json"
    try:
        with path.open("rb") as fh:
            data = fh.read(MAX_BYTES + 1)
    except OSError:
        return {}
    if len(data) > MAX_BYTES:
        return {}
    try:
        entry = json.loads(data)
    except ValueError:
        return {}  # caught half written: the next look reads it whole
    if not isinstance(entry, dict) or entry.get("sessionId") != session_id or entry.get("pid") not in (None, pid):
        return {}
    return entry


def remote_id(entry: dict[str, Any]) -> str:
    """The Remote Control session ID, when it has the expected shape."""
    value = entry.get("bridgeSessionId")
    return value if isinstance(value, str) and REMOTE_ID.fullmatch(value) else ""


def remote_link(rid: str) -> str:
    return REMOTE_URL + rid if rid and REMOTE_ID.fullmatch(rid) else ""


def waiting_for(info: dict[str, Any]) -> str | None:
    """What a session waits for you about, "" when that isn't said, or None when it isn't waiting."""
    if info.get("status") != "waiting":
        return None
    why = info.get("waitingFor")
    return re.sub(r"[\x00-\x1f\x7f]", " ", why).strip()[:120] if isinstance(why, str) else ""


def describe_wait(why: str) -> str:
    """The waitingFor value in plain words."""
    return {"permission prompt": "a permission question", "input needed": "your answer to a question"}.get(why, why)


def running_ids(folder: Path, limit: int = 500) -> set[str]:
    """The session IDs Claude Code lists as running on this computer. A file whose process has gone is
    skipped where that can be told (not on Windows, where a file counts as long as it is there)."""
    import os

    found: set[str] = set()
    try:
        paths = sorted(folder.glob("*.json"))[:limit]
    except OSError:
        return found
    for path in paths:
        try:
            pid = int(path.stem)
        except ValueError:
            continue
        if pid <= 0:
            continue
        if os.name != "nt":  # os.kill on Windows ends the process
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except OSError:
                pass  # someone else's process: it runs
        sid = None
        try:
            with path.open("rb") as fh:
                data = fh.read(MAX_BYTES + 1)
            entry = json.loads(data) if len(data) <= MAX_BYTES else None
            sid = entry.get("sessionId") if isinstance(entry, dict) and entry.get("pid") in (None, pid) else None
        except (OSError, ValueError):
            continue
        if isinstance(sid, str) and sid:
            found.add(sid)
    return found
