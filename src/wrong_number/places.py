"""Finding folders and past sessions from a few typed words: `new NAME in FOLDER` and `recent`.

Typing a full path on a phone is slow and autocorrect breaks it, so `in wrongnumber` is looked up as a folder
name: first in the `folders` shortcuts of config.toml, then among the folders directly inside the
`folder_roots` (and the default folder). Every look is bounded: a few folders, the first entries of each.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .mirror import last_title

ROOT_ENTRIES = 2000  # entries read from each root folder
HEAD_LINES = 60  # lines read from the start of a session file for its folder and first message
HEAD_BYTES = 256 * 1024
SESSION_FILES = 20000  # session files looked at (by date only) for `recent`
SESSION_READS = 60  # newest session files opened for `recent`

# iPhone "smart punctuation" turns typed quotes into curly ones
CURLY_DOUBLE = str.maketrans({"“": '"', "”": '"', "„": '"'})
CURLY_SINGLE_PAIR = re.compile(r"(?<!\S)‘([^‘’\"]*)’(?!\S)")


def straight_quotes(text: str) -> str:
    """Curly double quotes become straight ones, and a word group in curly single quotes is put in straight
    double quotes. A lone curly apostrophe (don’t) stays, so it doesn't open a quote."""
    return CURLY_SINGLE_PAIR.sub(lambda m: '"' + m.group(1) + '"', text.translate(CURLY_DOUBLE))


def _may_split(head: str, quoted_end: int) -> bool:
    """Whether a colon after this command part starts the first message: right after `new`, after a quoted
    name, or after an `in FOLDER` part. Not after a lone drive letter (`in C:`)."""
    if re.search(r"(^|\s)[A-Za-z]$", head):
        return False
    words = head.split()
    if len(words) <= 1:
        return True  # new: MESSAGE
    if quoted_end >= 0 and not head[quoted_end + 1:].strip():
        return True  # new "NAME": MESSAGE
    lowered = [w.casefold() for w in words]
    return "in" in lowered[1:-1]  # new NAME in FOLDER: MESSAGE


def split_first_message(text: str) -> tuple[str, str]:
    """Split `new NAME in FOLDER: first message`, `new "NAME": first message` or `new: first message` at the
    colon (followed by a space) that ends that part, outside quotes. A colon in a plain name (`new Bug: login
    page`) stays part of the name. Returns (the command part with straight quotes, the message as typed), the
    message "" when there is none."""
    straight = straight_quotes(text)  # same length: each curly quote becomes one straight one
    quote, quoted_end = "", -1
    for i, ch in enumerate(straight):
        if quote:
            if ch == quote:
                quote, quoted_end = "", i
        elif ch in "\"'" and (i == 0 or straight[i - 1].isspace()):
            quote = ch
        elif ch == ":" and (i + 1 == len(straight) or straight[i + 1].isspace()):
            head, message = straight[:i], text[i + 1:].strip()
            if message and _may_split(head, quoted_end):
                return head, message
    return straight, ""


def short(path: str, home: str | None = None, pathmod: Any = os.path) -> str:
    """A path with the home folder shown as ~, in the same `~/a/b` form on every system: Windows takes it
    back as typed in `new NAME in ~/a/b`. Other paths are shown as they are."""
    home = (str(Path.home()) if home is None else home).rstrip("/\\")
    norm = pathmod.normcase  # on Windows letter case and / or \ don't matter
    if not home or norm(path.rstrip("/\\")) == norm(home):
        return "~" if home else path
    cut = len(home) + 1
    if len(path) > cut and norm(path[:cut]) == norm(home + pathmod.sep):
        rest = path[cut:]
        return "~/" + (rest.replace("\\", "/") if pathmod.sep == "\\" else rest)
    return path


def fix_case(path: str) -> str | None:
    """The folder a typed path means, each step spelled as the folder list on disk spells it (`~/apps/site`
    gives `~/Apps/site`). On a disk that ignores letter case (macOS, Windows) the typed path opens too, but the
    chat would keep a spelling that differs from the real folder's. A step in the wrong case must fit exactly
    one folder. None when there is no such folder."""
    full = os.path.expanduser(path)
    if not os.path.isabs(full):
        return full if os.path.isdir(full) else None
    parts = Path(full).parts
    current = parts[0]
    for part in parts[1:]:
        nxt = os.path.join(current, part)
        if part in (".", ".."):
            current = nxt
            continue
        try:
            with os.scandir(current) as it:
                names = [e.name for _, e in zip(range(ROOT_ENTRIES), it)]
        except OSError:
            names = []
        if part in names or (len(names) >= ROOT_ENTRIES and os.path.isdir(nxt)):
            current = nxt  # spelled as on disk, or in a folder too big to read in full: kept as typed
            continue
        fits = [n for n in names if n.casefold() == part.casefold() and os.path.isdir(os.path.join(current, n))]
        if len(fits) == 1:
            current = os.path.join(current, fits[0])
        elif os.path.isdir(nxt):
            current = nxt  # opens as typed: past the first entries read, or several names differ only in case
        else:
            return None
    return current if os.path.isdir(current) else None


@dataclass
class Found:
    path: str = ""  # the folder, when exactly one fits
    how: str = ""  # "shortcut" or "folder"
    candidates: tuple[str, ...] = ()  # several fit (path is ""), or close names when none does
    ambiguous: bool = False  # the candidates all have exactly that name


def _shortcuts(cfg: Any) -> dict[str, str]:
    raw = getattr(cfg, "folders", None)
    if not isinstance(raw, dict):
        return {}
    return {str(k).casefold(): os.path.expanduser(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}


def roots(cfg: Any) -> list[str]:
    """The folders whose subfolders a bare name is looked up in: folder_roots, then the default folder."""
    listed = getattr(cfg, "folder_roots", None)
    out: list[str] = []
    seen: set[str] = set()
    for r in (listed if isinstance(listed, list) else []) + [cfg.cwd]:
        if not isinstance(r, str) or not r.strip():
            continue
        full = os.path.abspath(os.path.expanduser(r))  # not resolved, so ~/Apps stays ~/Apps when it is a link
        if os.path.realpath(full) not in seen and os.path.isdir(full):
            seen.add(os.path.realpath(full))
            out.append(full)
    return out


def resolve_folder(cfg: Any, name: str) -> Found:
    """The folder a bare name like `wrongnumber` means."""
    key = name.strip().casefold()
    if not key:
        return Found()
    shortcuts = _shortcuts(cfg)
    if key in shortcuts and os.path.isdir(shortcuts[key]):
        return Found(path=shortcuts[key], how="shortcut")
    children: dict[str, list[str]] = {}  # casefolded name -> folders
    for root in roots(cfg):
        try:
            with os.scandir(root) as it:
                for _, e in zip(range(ROOT_ENTRIES), it):
                    try:
                        if e.is_dir() and not e.name.startswith("."):
                            path = os.path.join(root, e.name)
                            folders = children.setdefault(e.name.casefold(), [])
                            if path not in folders:
                                folders.append(path)
                    except OSError:
                        continue
        except OSError:
            continue
    exact = children.get(key, [])
    if len(exact) == 1:
        return Found(path=exact[0], how="folder")
    if exact:
        return Found(candidates=tuple(exact), ambiguous=True)
    names = list(children) + [k for k in shortcuts if os.path.isdir(shortcuts[k])]
    close = [n for n in names if n.startswith(key) and len(key) >= 3]
    close += [n for n in difflib.get_close_matches(key, names, n=3, cutoff=0.7) if n not in close]
    paths: list[str] = []
    for n in close[:4]:
        for p in ([shortcuts[n]] if n in shortcuts else children.get(n, [])):
            if p not in paths:
                paths.append(p)
    return Found(candidates=tuple(paths[:4]))


# `recent`: the newest Claude sessions on this computer


@dataclass
class Recent:
    session_id: str
    cwd: str
    title: str
    modified: float


def _head(path: Path) -> tuple[str, bool, str]:
    """(folder, is a side chain, first thing you typed) from the start of a session file."""
    cwd, side, first = "", False, ""
    try:
        with path.open("rb") as fh:
            data = fh.read(HEAD_BYTES)
    except OSError:
        return "", False, ""
    for line in data.splitlines()[:HEAD_LINES]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("isSidechain") is True:
            side = True
        if not cwd and isinstance(event.get("cwd"), str):
            cwd = event["cwd"]
        if not first and event.get("type") == "user" and not event.get("isMeta"):
            content = (event.get("message") or {}).get("content") if isinstance(event.get("message"), dict) else None
            if isinstance(content, list):
                content = next((b.get("text") for b in content
                                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)), None)
            if isinstance(content, str) and content.strip() and not content.lstrip().startswith("<"):
                first = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", content)).strip()[:60]
    return cwd, side, first


def recent_sessions(projects: Path, limit: int = 10) -> list[Recent]:
    """The newest saved Claude sessions, newest first. Subagent transcripts (in each session's own folder)
    and side chains are left out."""
    if not projects.is_dir():
        return []
    files: list[tuple[float, Path]] = []
    try:
        for folder in projects.iterdir():
            if len(files) >= SESSION_FILES:
                break
            if not folder.is_dir():
                continue
            for path in folder.glob("*.jsonl"):
                try:
                    uuid.UUID(path.stem)
                    files.append((path.stat().st_mtime, path))
                except (ValueError, OSError):
                    continue
                if len(files) >= SESSION_FILES:
                    break
    except OSError:
        return []
    files.sort(key=lambda x: x[0], reverse=True)
    out: list[Recent] = []
    for mtime, path in files[:SESSION_READS]:
        cwd, side, first = _head(path)
        if side or not cwd:
            continue
        title = last_title(path)
        out.append(Recent(str(uuid.UUID(path.stem)), cwd, title[1] if title else first, mtime))
        if len(out) >= limit:
            break
    return out


def ago(stamp: float, now: float | None = None) -> str:
    seconds = max(0.0, (now if now is not None else time.time()) - stamp)
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{round(seconds / 60)} min ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} h ago"
    days = round(seconds / 86400)
    return "yesterday" if days <= 1 else f"{days} days ago"
