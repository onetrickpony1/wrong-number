"""`!trust`: permission prompts in one chat are allowed by themselves for a while.

Trust is kept in memory only, so a restart of wrong-number ends it. It ends by
itself when its time runs out, with `!trust off`, or when the chat is closed.
A chat going to sleep keeps it: the time limit is what you agreed to.

Some requests are always asked, even while a chat is trusted: plan approval
(ExitPlanMode), Claude's questions (AskUserQuestion), anything the prompt
would show with a ⚠ warning (running outside the sandbox, replacing every
occurrence, an odd path) or with hidden characters in it, and changes that
could outlive the trust: a file edit outside the chat's folder or in a place
that holds settings or start-up code (``~/.claude``, ``~/.config``, shell
start-up files, ``~/.ssh``, ``~/.local/bin``, ``AppData\\Roaming`` and the
PowerShell profiles on Windows, a ``.claude`` or ``.git`` folder), and a Bash
or PowerShell command that mentions wrong-number, Claude's settings,
sudo or those places. The Bash check is a list of words, not a reading of
what the command does, so it is a safety net, not a wall: any other command
is let through and can change anything you can.

When the chat's folder is your home folder (the default), `/`, or any folder
holding your home folder, "inside the chat's folder" would cover nearly
everything, so there every file change is asked.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import render
from .session import Decision

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge, Live

log = logging.getLogger(__name__)

DEFAULT_MINUTES = 10
MAX_MINUTES = 120
OFF_WORDS = {"off", "stop", "end", "no", "0"}
NEVER_TRUSTED = {"ExitPlanMode", "AskUserQuestion"}

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)?$")


def parse_minutes(args: list[str]) -> float | None:
    """Minutes from `!trust` arguments: 10 with none, 0 for off, None when unreadable."""
    text = " ".join(args).strip().casefold()
    if not text:
        return DEFAULT_MINUTES
    if text in OFF_WORDS:
        return 0
    m = _DURATION.match(text)
    if not m:
        return None
    number = float(m.group(1))
    if number <= 0:
        return 0
    return number * 60 if (m.group(2) or "m").startswith("h") else number


def _hidden(value: Any) -> bool:
    if isinstance(value, str):
        return bool(render._HIDDEN.search(value))
    if isinstance(value, dict):
        return any(_hidden(k) or _hidden(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_hidden(v) for v in value)
    return False


FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
# Files and folders under your home that hold settings or code that runs later (or other sessions' rules)
HOME_PLACES = (".claude", ".claude.json", ".config", ".ssh", ".local/bin", ".local/share/systemd", ".bashrc",
               ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zprofile", ".zshenv",
               ".zlogin", ".zlogout", ".cshrc", ".tcshrc", ".kshrc", ".inputrc", ".xprofile", ".xinitrc",
               ".xsessionrc", ".pam_environment", ".gitconfig", ".npmrc", ".pypirc", ".gnupg", ".netrc")
# More places under your home that hold code that runs later: installed tools and libraries, your own
# commands, menu entries. Anything hidden directly in your home folder (~/.*) is asked too.
HOME_CODE = (".local/share/uv", ".local/lib", ".local/share/applications", "bin", ".cargo/bin")
# The same on Windows: AppData\Roaming holds settings, the Start-up folder and uv's tools, AppData\Local\Programs
# installed programs (Python among them), and Documents holds the PowerShell profiles
WINDOWS_PLACES = ("AppData/Roaming", "AppData/Local/Programs", "AppData/Local/Microsoft/WindowsApps",
                  "Documents/PowerShell", "Documents/WindowsPowerShell", "OneDrive/Documents/PowerShell",
                  "OneDrive/Documents/WindowsPowerShell")
# Folders and files that hold settings, hooks or tasks wherever they are, also inside the chat's own folder
NEVER_FOLDERS = {".claude", ".git", ".vscode", ".idea", ".envrc"}
# Paths are compared without regard to case where the file system usually ignores it, so .GIT counts
FOLD_CASE = sys.platform in ("darwin", "win32")
# Words that make a Bash command always asked. Quotes and backslashes are taken out first, so `s\udo` counts
# (and a Windows path like .local\bin reads .localbin).
BASH_WORDS = ("wrong-number", "wrongnumber", "wrong_number", ".claude", "sudo", "doas", "pkexec", "su -",
              "crontab", "systemctl", "systemd", ".ssh", "authorized_keys", ".bashrc", ".bash_profile",
              ".profile", ".zshrc", ".zprofile", ".zshenv", "config.fish", ".config/fish", ".local/bin",
              ".config/autostart", ".localbin", "schtasks", "scheduledtask", "$profile", "start menu",
              "currentversionrun", "new-service", "sc create", "sc.exe")


def _real(path: str, cwd: str) -> str:
    """A path as it really is: ~ expanded, relative to the chat's folder, .. and links resolved where they exist."""
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    return os.path.realpath(path)


def _fold(path: str) -> str:
    return os.path.normcase(path).casefold() if FOLD_CASE else path


def _inside(path: str, folder: str) -> bool:
    path, folder = _fold(path), _fold(folder)
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # different drives on Windows
        return False


def _home() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def holds_home(cwd: str) -> bool:
    """True when the chat's folder is your home folder, `/` (or a drive's root), or another folder that holds
    your home folder: there "inside the chat's folder" covers nearly everything, so every file change is asked."""
    if not cwd:
        return True
    folder = os.path.realpath(os.path.expanduser(cwd))
    if os.path.dirname(folder) == folder:
        return True  # `/`, or the root of any drive on Windows (which need not be the drive your home is on)
    return _inside(_home(), folder)


def _own_places() -> list[str]:
    """wrong-number's own code and the Python it runs in: a change there runs at the next start."""
    import wrong_number

    places = [os.path.dirname(os.path.realpath(wrong_number.__file__)), os.path.realpath(sys.prefix)]
    return [p for p in places if p and _fold(p) != _fold(os.path.realpath(os.sep))]


def risky_path(path: str, cwd: str) -> bool:
    """True for a file edit that could outlive trust: outside the chat's folder, or somewhere that holds
    settings or start-up code (wrong-number's and Claude's own settings, shell start-up files and so on)."""
    if holds_home(cwd):
        return True
    real = _real(path, cwd)
    folder = os.path.realpath(os.path.expanduser(cwd))
    if not _inside(real, folder):
        return True
    from .config import config_dir

    home = _home()
    places = ([os.path.join(home, p) for p in HOME_PLACES + HOME_CODE + WINDOWS_PLACES]
              + [os.path.realpath(config_dir())]
              + _own_places())
    if any(_inside(real, p) for p in places):
        return True
    if _inside(real, home):
        first = os.path.relpath(real, home).split(os.sep)[0]
        if first.startswith("."):
            return True  # a hidden file or folder directly in your home folder
    parts = {_fold(p) for p in os.path.relpath(real, folder).split(os.sep)}
    return bool(parts & {_fold(p) for p in NEVER_FOLDERS})


def risky_command(command: str) -> bool:
    """True for a Bash command that mentions wrong-number, Claude's settings, sudo or start-up places."""
    flat = re.sub(r"[\\'\"]", "", command).casefold()
    return any(word in flat for word in BASH_WORDS)


def needs_asking(name: str, tool_input: dict[str, Any], cwd: str = "") -> bool:
    """True for a request that trust never allows by itself. cwd: the chat's folder; file edits
    outside it are always asked (with no folder, every file edit is)."""
    if name in NEVER_TRUSTED:
        return True
    if name in FILE_TOOLS:
        path = tool_input.get(FILE_TOOLS[name]) or tool_input.get("file_path") or tool_input.get("notebook_path")
        if not isinstance(path, str) or not path.strip() or risky_path(path, cwd):
            return True
    if name in ("Bash", "PowerShell") and risky_command(str(tool_input.get("command", ""))):
        return True
    warned = [key for key, text in render.WARNINGS.items() if "⚠" in text]
    if any(tool_input.get(key) for key in warned):
        return True
    edits = tool_input.get("edits")
    if isinstance(edits, list) and any(isinstance(e, dict) and e.get("replace_all") for e in edits):
        return True
    for key in ("file_path", "notebook_path", "path"):
        path = tool_input.get(key)
        if isinstance(path, str) and "⚠" in render._path_line(path):
            return True
    if _hidden(tool_input):
        return True
    if name == "Bash" and render.command_view(str(tool_input.get("command", "")))[1]:
        return True  # padded with blank lines or spaces, or too long for the phone: worth a look
    return False


def clock(when: float) -> str:
    return datetime.fromtimestamp(when).strftime("%H:%M")


def left(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours, rest = divmod(minutes, 60)
    text = f"{hours} hour{'s' if hours != 1 else ''}"
    return text + (f" {rest} minute{'s' if rest != 1 else ''}" if rest else "")


class Trust:
    """Which chats are trusted, and until when (wall-clock time, so a sleeping computer counts)."""

    tick = 30.0  # seconds between checks of the clock while trust runs

    def __init__(self, bridge: "Bridge"):
        self.bridge = bridge
        self.until: dict[str, float] = {}  # room -> time.time() when trust ends
        self._timers: dict[str, asyncio.Task] = {}

    def active(self, room: str) -> float:
        """When trust in this chat ends, or 0 when it isn't trusted."""
        end = self.until.get(room, 0.0)
        return end if end > time.time() else 0.0

    def status(self, room: str) -> str:
        """A line for !status and !help, or "" when the chat isn't trusted."""
        end = self.active(room)
        if not end:
            return ""
        return (f"Trusted: permission prompts are allowed by themselves for {left(end - time.time())} more "
                f"(until {clock(end)}). `!trust off` ends it.")

    def allows(self, room: str, name: str, tool_input: dict[str, Any]) -> bool:
        if not self.active(room):
            return False
        chat = self.bridge.state.chats.get(room)
        return not needs_asking(name, tool_input, chat.cwd if chat else "")

    async def record(self, live: "Live", name: str, tool_input: dict[str, Any]) -> Decision:
        """Allow a request by trust, posting it quietly with a mark, so there is a record."""
        room = live.chat.room_id
        diff = None
        if name in ("Edit", "Write", "MultiEdit"):
            diff = await asyncio.to_thread(render.edit_diff, name, tool_input)
        prompt = render.permission_prompt(name, tool_input, diff)
        body = prompt.split("\n\nTap 👍", 1)[0]  # the how-to-answer line doesn't apply
        mark = f"→ Allowed (trusted until {clock(self.active(room) or time.time())})"
        try:
            await self.bridge.t.send(room, f"{body}\n\n**{mark}**", notice=True, quiet=True)
        except Exception:
            log.debug("posting a trusted request failed", exc_info=True)
        return Decision(True)

    async def command(self, live: "Live", args: list[str]) -> None:
        room = live.chat.room_id
        minutes = parse_minutes(args)
        if minutes is None:
            await self.bridge.t.send(room, "Use `!trust 10m`, `!trust 1h` or `!trust 30` (minutes), up to 2 hours. "
                                     "`!trust off` ends it.", notice=True)
            return
        if minutes == 0:
            was = bool(self.active(room))
            self.end(room)
            await self.bridge.t.send(room, "Trust is off. Permission prompts are asked again." if was
                                     else "This chat isn't trusted, so prompts are asked as usual.", notice=True)
            return
        capped = minutes > MAX_MINUTES
        minutes = min(minutes, MAX_MINUTES)
        end = time.time() + minutes * 60
        self.until[room] = end
        self._start_timer(room)
        text = (f"Trusted for {left(minutes * 60)}, until {clock(end)}: permission prompts in this chat are allowed "
                "by themselves and posted quietly as a record. Still asked: plans, Claude's questions, prompts "
                "with a ⚠ warning, file changes outside this chat's folder or to settings and start-up files, and "
                "commands that mention wrong-number, Claude's settings or sudo. Other commands are let through, "
                "and a command can change anything on this computer that you can. `!trust off` ends it.")
        if holds_home(live.chat.cwd):
            folder = os.path.realpath(os.path.expanduser(live.chat.cwd or "~"))
            if _fold(folder) == _fold(_home()):
                text += "\n\nThis chat works in your home folder, so file changes are still asked."
            elif not _inside(_home(), folder):
                text += "\n\nThis chat works in the top folder of a drive, so file changes are still asked."
            else:
                text += "\n\nThis chat works in a folder that holds your home folder, so file changes are still asked."
        if capped:
            text = "That's longer than 2 hours, so it's 2 hours. " + text
        if live.waiting:
            text += "\n\nThe question already waiting above still needs your answer."
        await self.bridge.t.send(room, text, notice=True)

    def end(self, room: str) -> None:
        """End trust in a chat without a message (off, closed, shut down)."""
        self.until.pop(room, None)
        timer = self._timers.pop(room, None)
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()

    def end_all(self) -> None:
        for room in list(self.until):
            self.end(room)

    def _start_timer(self, room: str) -> None:
        old = self._timers.pop(room, None)
        if old is not None:
            old.cancel()
        self._timers[room] = asyncio.create_task(self._run_out(room))

    async def _run_out(self, room: str) -> None:
        # Short sleeps against the wall clock: a computer that was asleep wakes with trust already over
        while True:
            end = self.until.get(room)
            if end is None:
                return
            rest = end - time.time()
            if rest <= 0:
                break
            await asyncio.sleep(min(rest, self.tick))
        self.until.pop(room, None)
        self._timers.pop(room, None)
        chat = self.bridge.state.chats.get(room)
        if chat is None or chat.closed:
            return
        try:
            await self.bridge.t.send(room, "Trust ran out. Permission prompts are asked again.", notice=True)
        except Exception:
            log.debug("posting the end of trust failed", exc_info=True)
