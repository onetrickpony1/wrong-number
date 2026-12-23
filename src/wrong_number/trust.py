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
PowerShell profiles on Windows, a ``.claude`` or ``.git`` folder), and a shell
command (Bash, PowerShell, Monitor) that mentions wrong-number, Claude's settings,
sudo or those places. The command check is a list of words, not a reading of
what the command does, so it is a safety net, not a wall: any other command
is let through and can change anything you can.

When the chat's folder is your home folder (the default), `/`, or any folder
holding your home folder, "inside the chat's folder" would cover nearly
everything, so there every file change is asked.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, Iterator

from . import render
from .config import write_new

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge, Live

log = logging.getLogger(__name__)

DEFAULT_MINUTES = 10
MAX_MINUTES = 120
OFF_WORDS = {"off", "stop", "end", "no", "0"}
NEVER_TRUSTED = {"ExitPlanMode", "AskUserQuestion"}
RECORD_PART = 6000  # characters per notice for the record of a long change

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
# The places above that dotfile managers fill with links to files elsewhere. A link in them makes its target count
# too. Not the folders with commands: a project's own program is often linked there, and it is the chat's work.
LINKED_PLACES = (".claude", ".config", ".ssh", ".gnupg", ".local/share/systemd", ".local/share/applications")
# Folders and files that hold settings, hooks or tasks wherever they are, also inside the chat's own folder
NEVER_FOLDERS = {".claude", ".git", ".vscode", ".idea", ".envrc"}
# Paths are compared without regard to case where the file system usually ignores it, so .GIT counts
FOLD_CASE = sys.platform in ("darwin", "win32")
# Words that make a shell command always asked. Quotes and backslashes are taken out first, so `s\udo` counts
# (and a Windows path like .local\bin reads .localbin).
BASH_WORDS = ("wrong-number", "wrongnumber", "wrong_number", ".claude", "sudo", "doas", "pkexec", "su -",
              "crontab", "systemctl", "systemd", ".ssh", "authorized_keys", ".bashrc", ".bash_profile",
              ".profile", ".zshrc", ".zprofile", ".zshenv", "config.fish", ".config/fish", ".local/bin",
              ".config/autostart", ".localbin", "schtasks", "scheduledtask", "$profile", "start menu",
              "currentversionrun", "new-service", "sc create", "sc.exe")
# Encoded text that is run: PowerShell's -EncodedCommand (any short form), or decoded text given to a shell
_ENCODED = re.compile(r"\b(?:powershell|pwsh)(?:\.exe)?\s(?:[^|;&\n]*\s)?[-/\u2013]e(?:c|n\w*)?\s+\S")
_DECODES = re.compile(r"base64\s(?:[^|;&\n]*\s)?--?\w*d|\bxxd\s(?:[^|;&\n]*\s)?-\w*r|frombase64string")
_RUNS_TEXT = re.compile(r"(?:^|[\s;|&(])(?:[^\s;|&(]*/)?(?:sh|bash|zsh|dash|ksh|fish|eval|source|iex|invoke-expression)"
                        r"(?=[\s;|&()]|$)")
_ANSI_C = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S)
_ANSI_C_CODE = re.compile(r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3}))")


def _odd_windows_name(path: str) -> bool:
    """A Windows path with a name that stands for another one: dots or spaces at its end are dropped, and
    NAME:STREAM is the file NAME."""
    path = path.replace("\\", "/")
    parts = [p for p in path.split("/") if p not in (".", "..")]
    return ":" in path[2:] or any(p != p.rstrip(". ") for p in parts)


def _link_targets(folder: str, depth: int) -> Iterator[str]:
    """Where the links in a folder lead, up to depth folders deep. Links to folders aren't followed further."""
    try:
        with os.scandir(folder) as found:
            entries = list(found)
    except OSError:
        return  # not there, a file, or not ours to read
    for entry in entries:
        try:
            if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                yield os.path.realpath(entry.path)
            elif depth > 1 and entry.is_dir(follow_symlinks=False):
                yield from _link_targets(entry.path, depth - 1)
        except OSError:
            continue


def _fold(path: str) -> str:
    return os.path.normcase(path).casefold() if FOLD_CASE else path


def _inside(path: str, folder: str) -> bool:
    path, folder = _fold(path), _fold(folder)
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # different drives on Windows
        return False


def _names(path: str, base: str) -> list[str]:
    """The folder and file names of an absolute path: those below base, or all of them when it isn't in base."""
    rest = os.path.relpath(path, base) if _inside(path, base) else os.path.splitdrive(path)[1]
    return [name for name in rest.split(os.sep) if name]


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
    settings or start-up code (wrong-number's and Claude's own settings, shell start-up files and so on).

    Both the path as given and the file it leads to are checked, against each place as named and where it
    leads: ~/.bashrc may be a link into the chat's folder."""
    if holds_home(cwd):
        return True
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        return True  # relative to wherever Claude's shell is now, which isn't known here
    if sys.platform == "win32" and (not os.path.splitdrive(path)[0] or _odd_windows_name(path)):
        return True  # \x is on the drive Claude's shell is on (Python calls it absolute up to 3.12)
    given, real = os.path.abspath(path), os.path.realpath(path)
    cwd = os.path.abspath(os.path.expanduser(cwd))
    folder = os.path.realpath(cwd)
    if not _inside(real, folder):
        return True
    from .config import config_dir

    homes = {os.path.abspath(os.path.expanduser("~")), _home()}
    settings = os.path.abspath(config_dir())
    places = [os.path.join(h, p) for h in homes for p in HOME_PLACES + HOME_CODE + WINDOWS_PLACES]
    places += [settings] + _own_places()
    places += [os.path.realpath(p) for p in places]
    if any(_inside(p, place) for p in (given, real) for place in places):
        return True
    for p in (given, real):
        # a hidden file or folder directly in your home folder
        if any(_inside(p, h) and _names(p, h)[0].startswith(".") for h in homes):
            return True
    never = {_fold(p) for p in NEVER_FOLDERS}
    names = _names(real, folder) + _names(given, folder if _inside(given, folder) else cwd)
    if never & {_fold(name) for name in names}:
        return True
    return _linked_from_settings(real, folder, settings)


def _linked_from_settings(real: str, folder: str, settings: str) -> bool:
    """True when a link in one of the places that hold settings leads to this file or a folder it is in: a link
    hidden directly in your home folder, one inside ~/.config, ~/.claude and the like (up to three folders
    deep), or one in or for a .claude, .git, .vscode or .idea folder beside the file or above it."""
    home = _home()
    targets = [os.path.realpath(os.path.join(home, name)) for name in _hidden_links(home)]
    for place in [os.path.join(home, p) for p in LINKED_PLACES] + [settings]:
        targets += _link_targets(place, 3)
    # A link to your home folder or above holds everything, so it says nothing about this file
    if any(_inside(real, t) and not _inside(home, t) for t in targets):
        return True
    at = os.path.dirname(real)
    while _inside(at, folder):
        for name in NEVER_FOLDERS:
            place = os.path.join(at, name)
            if _inside(real, os.path.realpath(place)):
                return True
            if any(_inside(real, t) and not _inside(folder, t) for t in _link_targets(place, 2)):
                return True
        if os.path.dirname(at) == at:
            break
        at = os.path.dirname(at)
    return False


def _hidden_links(home: str) -> list[str]:
    """The names of the links hidden directly in your home folder."""
    try:
        return [n for n in os.listdir(home) if n.startswith(".") and os.path.islink(os.path.join(home, n))]
    except OSError:
        return []


def _decoded(command: str) -> str:
    """The command with Bash's $'...' codes read, so $'\\x73udo' is sudo."""
    def char(m: re.Match) -> str:
        code = int(m.group(4), 8) if m.group(4) else int(m.group(1) or m.group(2) or m.group(3), 16)
        return chr(code) if code <= 0x10FFFF else ""

    return _ANSI_C.sub(lambda m: _ANSI_C_CODE.sub(char, m.group(1)), command)


def risky_command(command: str) -> bool:
    """True for a shell command that mentions wrong-number, Claude's settings, sudo or start-up places, or
    that runs encoded text, which can't be read here."""
    for text in (command, _decoded(command)):
        text = re.sub(r"[\\`]\r?\n", "", text)  # a line break after \ (or ` in PowerShell) carries on the same word
        flat = re.sub(r"[\\'\"`]", "", text).casefold()
        if any(word in flat for word in BASH_WORDS) or _ENCODED.search(flat):
            return True
        if _DECODES.search(flat) and _RUNS_TEXT.search(flat):
            return True
    return False


def needs_asking(name: str, tool_input: dict[str, Any], cwd: str = "") -> bool:
    """True for a request that trust never allows by itself. cwd: the chat's folder; file edits
    outside it are always asked (with no folder, every file edit is). One that can't be checked is asked too."""
    try:
        return _needs_asking(name, tool_input, cwd)
    except Exception:
        log.warning("checking a request in a trusted chat failed, asking instead", exc_info=True)
        return True


def _needs_asking(name: str, tool_input: dict[str, Any], cwd: str) -> bool:
    if name in NEVER_TRUSTED:
        return True
    if name in FILE_TOOLS:
        path = tool_input.get(FILE_TOOLS[name]) or tool_input.get("file_path") or tool_input.get("notebook_path")
        if not isinstance(path, str) or not path.strip() or risky_path(path, cwd):
            return True
    command = render.shell_command(name, tool_input)
    if command is not None and risky_command(command):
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
    if command is not None and render.command_view(command)[1]:
        return True  # padded with blank lines or spaces, or too long for the phone: worth a look
    if render.big_edit_text(name, tool_input) is not None:
        return True  # too big to show what changes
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

    async def record(self, live: "Live", name: str, tool_input: dict[str, Any]) -> bool:
        """Post a request that trust allows, quietly and with a mark, so there is a record. False when that
        failed or trust ended meanwhile: then the request is asked as usual.

        A long change comes in several notices, since a file would buzz. Past MAX_RECORD the whole of it is
        saved on the computer and its path given."""
        room = live.chat.room_id
        try:
            diff = None
            if name in ("Edit", "Write", "MultiEdit"):
                diff = await asyncio.to_thread(render.edit_diff, name, tool_input)
            body = render.permission_prompt(name, tool_input, diff, record=True)
            if len(json.dumps(tool_input, ensure_ascii=False) if diff is None else diff) > render.MAX_RECORD:
                whole = json.dumps(tool_input, ensure_ascii=False, indent=2) if diff is None else diff
                path = self.bridge._outgoing(live, "request.txt")
                await asyncio.to_thread(write_new, path, whole.encode("utf-8"))
                body += f"\n\nCut short here. The whole of it is saved on the computer: {render.inline_code(f'!get {path}')}"
            end = self.active(room)
            if not end:
                return False
            for part in render.split_message(f"{body}\n\n**→ Allowed (trusted until {clock(end)})**", RECORD_PART):
                if not await self.bridge.t.send(room, part, notice=True, quiet=True, keep=False):
                    raise RuntimeError("the record couldn't be sent to the chat")  # nor later: it is asked now
        except Exception:
            log.warning("posting the record of a trusted request failed, asking instead", exc_info=True)
            return False
        return True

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
