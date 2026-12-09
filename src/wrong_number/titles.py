"""A short title for a chat opened without a name (`Chat 3`), made from its first message.

`claude -p` sessions never get a title of their own in the transcript, so the bridge makes one. With
`auto_title = "model"` that is one small request to Claude's fastest model with no tools, no saved session and
one fixed empty folder, and a fallback to the first words of the message when it fails or times out. With
`"first-words"` it is only the fallback and nothing is sent anywhere."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import sys
import weakref
from pathlib import Path
from typing import Any

from .config import config_dir, private_dir
from .session import resolve_command

log = logging.getLogger("wrong_number")

TIMEOUT = 30  # seconds the title request may take
MESSAGE_CHARS = 500  # how much of the first message the request sees
PROMPT = ("Give a 2-5 word title for a chat that starts with this request. Reply with the title only.\n\n"
          "Request:\n")


def clean_title(text: str, limit: int = 60) -> str:
    """One line, no quotes, markdown or end punctuation, cut at a word."""
    line = next((ln for ln in re.sub(r"[\x00-\x1f\x7f]", "\n", text or "").split("\n") if ln.strip()), "")
    line = re.sub(r"[`*_#>]+", "", line).strip().strip("\"'“”‘’").strip().rstrip(".:;,!?").strip()
    line = re.sub(r"\s+", " ", line)
    if len(line) > limit:
        line = line[:limit].rsplit(" ", 1)[0] or line[:limit]
    return line


def first_words(message: str, limit: int = 40) -> str:
    """The start of the first message as a title: no code fences, links or paths cut in half."""
    text = re.sub(r"```.*?(```|$)", " ", message or "", flags=re.S)
    text = re.sub(r"https?://\S+", " ", text)
    title = clean_title(" ".join(text.split()), limit)
    return title[:1].upper() + title[1:] if title else ""


def workdir_path() -> Path:
    return config_dir() / "title-workdir"


def workdir() -> Path:
    """The one private, empty folder every title request runs in, so Claude Code makes at most one project
    folder under ~/.claude/projects for all of them."""
    return private_dir(workdir_path())


def is_workdir(cwd: str) -> bool:
    """Whether a session ran in the title folder (the mirror watcher skips those)."""
    if not cwd:
        return False
    try:
        return os.path.realpath(cwd) == os.path.realpath(workdir_path())
    except OSError:
        return False


_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    """One title request at a time, so several new chats never start several Claude processes at once."""
    loop = asyncio.get_running_loop()
    if loop not in _locks:
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


def _kill(proc: Any) -> None:
    """Stop the request and anything it started."""
    try:
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (OSError, ProcessLookupError):
        pass


def title_argv(command: str) -> list[str]:
    """The title request: print mode, the small model, no tools (so nothing can ask for permission), no session
    saved or resumed, no MCP servers, no skills or commands. The message goes in on standard input."""
    return resolve_command(command) + ["-p", "--model", "haiku", "--no-session-persistence", "--tools", "",
                                        "--strict-mcp-config", "--disable-slash-commands"]


async def model_title(cfg: Any, message: str) -> str:
    """Claude's title for the message, or "" when it can't be had in time."""
    argv = title_argv(cfg.claude_command)
    prompt = PROMPT + (message or "").strip()[:MESSAGE_CHARS]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("WRONG_NUMBER", "WRONGNUMBER"))}
    proc = None
    try:
        async with _lock():
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=workdir(), env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=sys.platform != "win32")  # its own process group, killed as one
            out, _ = await asyncio.wait_for(proc.communicate(prompt.encode()), TIMEOUT)
            if proc.returncode != 0:
                return ""
            return clean_title(out.decode("utf-8", "replace"))
    except (OSError, asyncio.TimeoutError):
        log.debug("the title request failed", exc_info=True)
        return ""
    finally:
        if proc is not None and proc.returncode is None:
            _kill(proc)
            try:
                await proc.wait()
            except (OSError, ProcessLookupError):
                pass


async def make_title(cfg: Any, message: str) -> str:
    """The chat's title per `auto_title`, or "" for none."""
    mode = getattr(cfg, "auto_title", "model")
    if mode == "off" or not (message or "").strip():
        return ""
    if mode == "model":
        title = await model_title(cfg, message)
        if title:
            return title
    return first_words(message)
