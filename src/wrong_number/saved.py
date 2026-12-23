"""The files wrong-number saves and makes in the files folder, and deleting them after files_keep_days.

`files_dir` can be a folder with files of your own in it, so a name that looks right proves nothing. What wrong-number
makes is therefore written down in a list (LIST) in the folder it is made in, and only what is in such a list is ever
deleted.

Files from before there were lists are added to them once, where they can only be wrong-number's: in the folders of its
chats and `outgoing` when the files folder is inside the config folder. In a `files_dir` of your choice, a chat's folder
counts only when its name ends in the chat's own code (older ones are just called what the chat is called, as a folder of
yours may be), and the names must have a random part that doesn't look like a word or a number. What stays in doubt is
left alone.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .config import _write_private, config_dir, folder_code, private_dir, safe_name

log = logging.getLogger(__name__)

LIST = ".wrong-number-files"
LOOKED = "# files from before this list have been added"
_WHEN = r"\d{4}-\d{2}-\d{2} \d{6} "
_OURS = re.compile(_WHEN + r"\S{1,6} .+")  # what every name wrong-number gives looks like
_RECEIVED = re.compile(_WHEN + r"(?![A-Za-z][a-z]{5} |[A-Z]{6} |\d{6} )[A-Za-z0-9_-]{6} .+")
_MADE = re.compile(_WHEN + r"(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{6} .+")
_LOCK = threading.Lock()  # the clean-up runs in a thread of its own


def make_dir(path: Path) -> Path:
    """The files folder, or a folder in it. Made so that only you can open it; one that was there already keeps its
    mode, as others may have a use for it, unless it is in wrong-number's own config folder."""
    if Path(os.path.normpath(path)).is_relative_to(config_dir()):
        return private_dir(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _listable(name: str) -> bool:
    """Whether a name looks like one of ours and fits on a line of the list. Nothing else is deleted, whoever wrote it
    there."""
    return (_OURS.fullmatch(name) is not None and Path(name).name == name and "\r" not in name
            and name == name.encode("utf-8", "replace").decode())


def record(path: Path) -> None:
    """Writes down that wrong-number makes this file, so that it is deleted one day."""
    if not _listable(path.name):
        return
    try:
        with _LOCK:
            fd = os.open(path.parent / LIST, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(f"{path.name}\n".encode())
    except OSError:
        log.warning("couldn't write %s: this file won't be deleted by itself", path.parent / LIST, exc_info=True)


def prune(root: Path, chats: Iterable[Any], days: int) -> int:
    """Deletes what wrong-number made in the folders in root and is older than so many days (0: nothing). Returns how
    many files."""
    whole = root.is_relative_to(config_dir().resolve())
    known = set()
    for chat in chats:
        name = safe_name(chat.files_folder) if isinstance(chat.files_folder, str) and chat.files_folder else ""
        if name and (whole or name.endswith(" " + folder_code(chat.room_id))):
            known.add(name)
    removed = 0
    for folder in root.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        before = None
        if folder.name == "outgoing":
            before = _OURS if whole else _MADE
        elif folder.name in known:
            before = _OURS if whole else _RECEIVED
        try:
            removed += _prune_folder(folder, before, days)
        except OSError:
            log.warning("cleaning up %s failed", folder, exc_info=True)
    return removed


def _prune_folder(folder: Path, before: re.Pattern[str] | None, days: int) -> int:
    """before: which names were wrong-number's in this folder before it had a list (None: can't be told)."""
    now, removed = time.time(), 0
    with _LOCK:
        try:
            old = (folder / LIST).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            old = ""
        lines = old.split("\n")
        names = {n for n in lines if _listable(n)}
        looked = LOOKED in lines
        if before is not None and not looked:
            names |= {p.name for p in folder.iterdir() if before.fullmatch(p.name) and _listable(p.name)}
            looked = True
        kept = [LOOKED] if looked else []
        for name in sorted(names):
            path = folder / name
            try:
                st = path.lstat()
            except FileNotFoundError:
                # Written down just before it is made, so a name from today may still come
                if name[:10] >= f"{datetime.fromtimestamp(now - 86400):%Y-%m-%d}":
                    kept.append(name)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if days > 0 and st.st_mtime < now - days * 86400:
                try:
                    path.unlink()
                    removed += 1
                    continue
                except OSError:
                    pass  # in use on Windows: next time
            kept.append(name)
        text = "".join(k + "\n" for k in kept)
        if text != old:
            _write_private(folder / LIST, text)
    return removed
