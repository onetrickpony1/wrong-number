"""A resident chat's own commands: `commands` in its [[resident]] table maps a word to a program on this computer.

    [resident.commands]
    forget = "~/.local/bin/black-box forget"

Then `!forget 10 minutes` in that chat runs `black-box forget 10 minutes` and posts what it prints. Claude is
stopped first and carries on with your next message, so the program may change what Claude keeps between messages:
its transcript, or files it has open. No shell is involved: what you type can only be arguments.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import signal
import subprocess
import sys
from typing import Any

from . import render

log = logging.getLogger(__name__)

TIMEOUT = 15 * 60  # seconds
OUTPUT_MAX = 6000  # characters posted
WORD = re.compile(r"[a-z][a-z0-9_-]{0,30}")


def program_of(line: Any, what: str = "") -> list[str]:
    """A program and its first arguments, from a line in config.toml. [] when there is none or it isn't usable."""
    try:
        # Windows paths use backslashes, which POSIX splitting would read as escapes (and which it leaves the quotes on)
        argv = shlex.split(line, posix=os.name != "nt") if isinstance(line, str) else []
    except ValueError:
        argv = []
    if os.name == "nt":
        argv = [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w for w in argv]
    if not argv:
        if line and what:
            log.warning("skipping %s: it must be the program it runs", what)
        return []
    return [os.path.expanduser(argv[0]), *argv[1:]]


def commands_of(entry: Any) -> dict[str, list[str]]:
    """word -> program and first arguments, from one [[resident]] table. What isn't usable is logged and left out."""
    table = entry.get("commands") if isinstance(entry, dict) else None
    if not isinstance(table, dict):
        return {}
    found: dict[str, list[str]] = {}
    for word, line in table.items():
        argv = program_of(line)
        if not argv or not WORD.fullmatch(word.casefold()):
            log.warning("skipping the chat command %r: it must be a word and the program it runs", word)
            continue
        found[word.casefold()] = argv
    return found


async def run(argv: list[str], cwd: str, env: dict[str, str], timeout: float = TIMEOUT,
              silent: bool = False) -> str:
    """Runs the program and returns what to post: what it printed, or why it failed. silent: "" when it went well and
    printed nothing, not "Done."."""
    name = os.path.basename(argv[0])
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env={**os.environ, **env}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=sys.platform != "win32")
    except OSError as exc:
        return f"⚠️ `{name}` couldn't be started: {exc.strerror or type(exc).__name__}. Nothing was done."
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        _kill(proc)
        await proc.wait()
        return f"⚠️ `{name}` took longer than {round(timeout / 60)} minutes, so I stopped it. It may be half done."
    except BaseException:  # wrong-number is closing
        _kill(proc)
        raise
    text = out.decode("utf-8", "replace").strip()
    if not text and proc.returncode:
        why = err.decode("utf-8", "replace").strip().splitlines()[-1:]
        text = f"⚠️ `{name}` failed (exit code {proc.returncode})" + (f": {why[0]}" if why else ".")
    if len(text) > OUTPUT_MAX:
        text = render.close_fence(text[:OUTPUT_MAX].rstrip()) + "\n… (cut here)"
    return text or ("" if silent else "Done.")


def _kill(proc: asyncio.subprocess.Process) -> None:
    try:
        if sys.platform == "win32":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
