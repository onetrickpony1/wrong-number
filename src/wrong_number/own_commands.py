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
import tempfile
from typing import IO, Any, Callable

from . import render
from .session import _system32

log = logging.getLogger(__name__)

TIMEOUT = 15 * 60  # seconds
OUTPUT_MAX = 6000  # characters posted
# Exit codes of a program told to stop (SIGHUP, SIGINT, SIGTERM; as a shell passes them on; Ctrl+C on Windows)
TOLD_TO_STOP = {-1, -2, -15, 129, 130, 143, 0xC000013A}
STOP_WAIT = 3  # seconds to find out that wrong-number was told to stop as well
WORD = re.compile(r"[a-z][a-z0-9_-]{0,30}")


class CutOff(Exception):
    """The program ended without doing all it had to, because wrong-number is being stopped. str() says so, for the
    chat."""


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
              silent: bool = False, stopping: Callable[[], bool] = lambda: False) -> str:
    """Runs the program and returns what to post: what it printed, and why it failed if it did. silent: "" when it went
    well and printed nothing, not "Done.". stopping: whether wrong-number is being stopped; a program that fails then
    raises CutOff, as whatever stops a service stops its programs too, often before wrong-number hears of it.

    It is over when the program itself ends. What it prints goes to files, not pipes: a pipe stays open for as long as
    something it left running in the background holds it, and that may go on, printing too, after this has returned."""
    name = os.path.basename(argv[0])
    files: list[IO[bytes]] = []
    try:
        try:
            for _ in range(2):
                files += _output_file()
            out_to, out, err_to, err = files
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env={**os.environ, **env}, stdin=subprocess.DEVNULL, stdout=out_to, stderr=err_to,
                start_new_session=sys.platform != "win32")
        except (OSError, ValueError) as exc:  # ValueError: an argument no program can be given, such as one with a NUL
            why = getattr(exc, "strerror", None) or type(exc).__name__
            return f"⚠️ `{name}` couldn't be started: {why}. Nothing was done."
        out_to.close()  # the program has its own
        err_to.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError:
            _kill(proc)
            await proc.wait()
            return _joined(_printed(out), f"⚠️ `{name}` took longer than {round(timeout / 60)} minutes, so I stopped it. "
                                          "It may be half done.")
        except BaseException:  # wrong-number is closing
            _kill(proc)
            raise
        text = _printed(out)
        if proc.returncode:
            if await _stopped_too(proc.returncode, stopping):
                raise CutOff(_joined(text, cut_off(name)))
            why = _last_line(err)
            return _joined(text, f"⚠️ `{name}` failed (exit code {proc.returncode})" + (f": {why}" if why else "."))
        return text or ("" if silent else "Done.")
    finally:
        for file in files:
            file.close()


def cut_off(name: str) -> str:
    return (f"⚠️ `{name}` was cut off, as wrong-number was stopped. It may be half done. Send the command again if it "
            "still has to run.")


async def _stopped_too(code: int, stopping: Callable[[], bool]) -> bool:
    """Whether a program that failed did so because wrong-number is being stopped."""
    end = asyncio.get_running_loop().time() + (STOP_WAIT if code in TOLD_TO_STOP else 0)
    while not stopping() and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.05)
    return stopping()


def _output_file() -> tuple[IO[bytes], IO[bytes]]:
    """A file for a program to print to, open for writing and, apart from that, for reading: with one position for both,
    reading would move where the program writes. It is gone from the disk once everybody has closed it."""
    to = tempfile.NamedTemporaryFile(prefix="wrong-number-")
    try:
        # O_TEMPORARY: Windows opens a file that deletes itself a second time only like this
        fd = os.open(to.name, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_TEMPORARY", 0))
    except OSError:
        to.close()
        raise
    return to, os.fdopen(fd, "rb")


def _printed(out: IO[bytes]) -> str:
    text = out.read(16 * OUTPUT_MAX).decode("utf-8", "replace").strip()
    return text if len(text) <= OUTPUT_MAX else render.close_fence(text[:OUTPUT_MAX].rstrip()) + "\n… (cut here)"


def _last_line(err: IO[bytes]) -> str:
    err.seek(max(0, err.seek(0, os.SEEK_END) - 4096))
    return "".join(err.read().decode("utf-8", "replace").strip().splitlines()[-1:])[:500]


def _joined(text: str, warning: str) -> str:
    return f"{render.close_fence(text)}\n\n{warning}" if text else warning


def _kill(proc: asyncio.subprocess.Process) -> None:
    """Stops the program and what it started."""
    try:
        if sys.platform == "win32":
            subprocess.run([_system32("taskkill.exe"), "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            proc.kill()  # if that didn't work
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:  # it has ended
        pass
