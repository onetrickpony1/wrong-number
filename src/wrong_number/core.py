"""The bridge itself: chats, commands, permission questions and notifications.

This module knows nothing about Matrix. It talks to a ``Transport``, so the
same logic is tested with a fake one and run with the Matrix one.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import logging
import math
import os
import re
import shlex
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, NamedTuple, Protocol

from . import context, own_commands, places, polls, quotes, registry, render, saved, screenshot, search, titles
from .activity import Activity, Subagent
from .config import Chat, Config, State, chat_files_folder, safe_name, sendable_name, write_new
from .mirror import project_folder
from .notifying import LOBBY_NOTIFY_COMMANDS, NOTIFY_COMMANDS, NotifyControls
from .posts import QUIET, Posts
from .session import ClaudeSession, Decision, Handlers
from .subchats import SubagentChats
from .trust import Trust

log = logging.getLogger(__name__)

LOBBY_HELP = """**wrong-number lobby.** Each chat with me is its own Claude session on this computer.

- `new NAME` opens a new chat. Add `in FOLDER` to start in that folder, like `new site fixes in ~/Apps/site`. A bare folder name works too (`new fix in site`): I look in your `folders` shortcuts and in ~/Apps, ~/Projects, ~/src, ~/code and your default folder.
- `new NAME in FOLDER: MESSAGE` opens the chat and starts Claude on the message at once. Without a folder, quote the name (`new "form bug": MESSAGE`) or leave it out (`new: MESSAGE`).
- `recent` lists the last 10 Claude sessions on this computer. `resume N` opens number N from that list.
- `resume SESSION-ID [NAME]` opens a chat on a session you started in a terminal.
- `list` shows your chats and what each is doing.
- `usage` shows how much of your Claude limits is used.
- `status` shows every chat at once: what each is doing, for how long, and whether it's muted.
- `quiet 23-08` keeps every chat from buzzing your phone between those hours, questions included. `quiet off` ends it. When they end, one message here sums up what happened.
- `close NAME` ends a chat. Its session stays on disk, so `claude --resume` still finds it.
- `close idle` ends every chat unused for an hour, every finished subagent chat and every mirror whose session stopped.
- `find TEXT` searches what you and Claude said in all your chats, newest first.
- `clear` gives you a new, empty lobby. I leave this one, and with auto-join it leaves your list too; otherwise leave it in your app. Your chats stay open.
- `screen` sends a screenshot of this computer's screen. `screen window` sends the active window.
- `help` shows this.

You can also invite me to a new unencrypted room from your app: it becomes a new session."""

CHAT_HELP = """**Chat commands.** Anything else goes to Claude.
**Control**
- `!stop` interrupts Claude and says no to a waiting question.
- `!retry` sends your last message again.
- `!fresh` starts a new conversation. Or say "start a fresh chat".
- `!restart` restarts Claude, conversation intact. Or say "restart the chat".
- `/btw QUESTION` asks a side question, also while Claude works.
- `!agents` lists subagents and background tasks. `!agent N` shows one, `!agent N stop` stops it, `!agents close` closes finished ones.
- `!fork NAME` opens a chat on a copy of this one, `!new NAME` a fresh one.
- `!status` shows the folder and session. `!close` or `/exit` ends the chat.
**Settings** (alone, each shows its value)
- `!model NAME`, `!mode NAME`, `!effort LEVEL` change this chat only.
- `!mcp` shows MCP servers, `!mcp reconnect NAME` retries one.
- `!usage` shows your limits, `!context` what fills Claude's context.
- `!trust 10m` lets prompts through by themselves (up to 2 hours). Risky ones are still asked. Other commands are let through and can change anything you can. `!trust off` ends it.
**Files**
- `!diff` shows what changed in this folder. `!get PATH` sends you a file. Or say "send me that file".
- `!screen` or `!screen window` sends a screenshot.
**Notifications**
- `!mute`, `!mute all`, `!unmute`: replies, or everything, stop buzzing.
- `!buzz done|all|default`: what buzzes here.
- `!steps off [2h]`, `!steps on`: hide Claude's steps.
- `!voice on|off`: speak every reply here.
A typo like `!stpo` gets "did you mean"; `!!word` sends `!word` to Claude. An edited command runs again; other edits don't reach Claude.
More: https://github.com/onetrickpony1/wrong-number/blob/main/docs/USAGE.md"""

HELP_CHARS = 6000  # of a resident chat's own help file
PAST_KEEP = 50  # conversations before a fresh start remembered per chat, for the files they may read when resumed

FRESH_NOTE = "Fresh session. The last one is saved: `claude --resume {old}` opens it in a terminal."
FRESH_DAILY_NOTE = "New day, fresh session. Yesterday's is saved: `claude --resume {old}` opens it in a terminal."

EXIT_WORDS = render.EXIT_WORDS  # Claude Code's own /exit works too
is_exit = render.is_exit


CHAT_COMMANDS = {"stop", "restart", "status", "close", "help", "agents", "agent", "model", "mode", "usage",
                 "trust", "screen", "effort", "mcp", "context", "diff", "retry", "get", "fork", "new", "voice",
                 "fresh"}
CHAT_COMMANDS |= NOTIFY_COMMANDS
LOBBY_COMMANDS = {"new", "resume", "recent", "usage", "list", "ls", "chats", "find", "screen", "clear", "close", "help"}
LOBBY_COMMANDS |= LOBBY_NOTIFY_COMMANDS
EDIT_NOTE = "Edits don't reach Claude. Send the fixed text as a new message."
# Lobby commands an edit may run again: they only show things or set the same setting again. The others open,
# close or replace chats, so an edit of one (a typo fixed in `new`) would open a second chat.
LOBBY_EDIT_COMMANDS = {"help", "recent", "list", "ls", "chats", "status", "usage", "find", "quiet"}
LOBBY_EDIT_NOTE = ("Edits don't run lobby commands that open or close chats (`new`, `resume`, `close`, `clear`) or "
                   "take screenshots. Send it as a new message.")
# Chat commands an edit doesn't run again, as in the lobby: they open chats or take screenshots.
CHAT_NO_EDIT_COMMANDS = {"fork", "new", "screen"}
CHAT_EDIT_NOTE = ("Edits don't run chat commands that open chats or take screenshots (`!fork`, `!new`, `!screen`). "
                  "Send it as a new message.")
ESCAPED = re.compile(r"!![^\W\d_]")  # `!!word`: sent to Claude as `!word`, past the "did you mean"


def lobby_words(text: str) -> tuple[str, list[str], str]:
    """A lobby message split as the lobby reads it: (the text with straight quotes, its words, the first
    message of `new ...: MESSAGE`). One reading for running a command and for deciding whether an edit may."""
    first = ""
    if re.match(r"[/!]?new(\s|:|$)", text, re.IGNORECASE):
        text, first = places.split_first_message(text)  # the message keeps its quotes as typed
    elif not re.match(r"[/!]?find(\s|$)", text, re.IGNORECASE):  # find searches for the text as typed
        text = places.straight_quotes(text)
    try:
        # Windows paths use backslashes, which POSIX splitting would read as escapes.
        words = shlex.split(text, posix=os.name != "nt")
    except ValueError:
        words = text.split()
    words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w for w in words]
    return text, words, first


def near_commands(word: str, words: set[str] | frozenset[str]) -> list[str]:
    """The commands a mistyped word was probably meant to be, best first (none when nothing is close): one
    letter wrong, missing, added or two swapped (from 3 letters on), or a similar spelling."""
    if not word or word in words:
        return []
    near = [w for w in sorted(words) if len(word) >= 3 and _one_typo(word, w)]
    near += [w for w in difflib.get_close_matches(word, sorted(words), n=3, cutoff=0.7) if w not in near]
    return near[:3]


def _one_typo(a: str, b: str) -> bool:
    """Whether a and b differ by one letter changed, added or left out, or two neighbours swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def chat_words() -> set[str]:
    """Every word a `!` message in a chat can start with, for "did you mean". Read at call time, so commands
    added to CHAT_COMMANDS are included."""
    return CHAT_COMMANDS | {"btw"} | {w[1:] for w in EXIT_WORDS if w.startswith("!")}


def _or_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]
# What a line typed in `wrong-number open` may run (unless terminal_answers is on). Any Claude session on the
# computer can type there as you, so nothing that answers a question or changes permissions, settings or the
# chat's life is taken from it. !stop only ever says no, so it stays.
TERMINAL_COMMANDS = {"stop", "status", "help", "agents", "agent", "usage", "context", "diff"}
TERMINAL_REFUSED = ("came from the computer, so I didn't run it. Answers to questions, and commands that change "
                    "permissions, settings or the chat itself, only count from your phone.")
LATE_NOT_ANSWER = ("That reached me late: it was sent before the waiting question, or I can't tell when, so it went to "
                   "Claude as a message. To answer the question, tap it, reply to it, or send your answer again.")
TERMINAL_NOT_ANSWER = ("That came from the computer, so it went to Claude as a message, not as the answer to the "
                       "waiting question. Answers only count from your phone.")


DIFF_LINES = 30
GIT_TIMEOUT = 15
GIT = ("git",)  # the command !diff runs (tests put a stand-in here)
SECRET_DIRS = (".ssh", ".gnupg", ".config/wrongnumber-secrets", ".config/wrongnumber", ".config/gh",
               ".config/rclone", ".config/continuwuity", ".claude.json", ".netrc", ".git-credentials", ".pgpass",
               ".aws", ".docker/config.json", ".kube", ".local/share/keyrings", ".password-store", ".mozilla",
               ".config/google-chrome", ".config/chromium", ".config/BraveSoftware")
SECRET_PREFIXES = (".config/wrong-number", ".claude/.credentials")
SECRET_NAMES = ("*.pem", "*.key", "id_*", ".env*")


def secret_reason(*paths: Path) -> str:
    """Why `!get` refuses a path without --force, or "" when it looks fine. Checks the path as typed and
    where it leads, so a link with an innocent name to a key is caught too."""
    from fnmatch import fnmatch

    from .config import config_dir

    home = Path.home()
    guarded = [home / d for d in SECRET_DIRS]
    guarded += [home / ".config" / "wrong-number", config_dir()]
    for path in paths:
        for g in guarded:
            if path == g or path.is_relative_to(g):
                return "it is in a folder that holds keys or wrong-number's own settings"
        for prefix in SECRET_PREFIXES:
            if str(path).startswith(str(home / prefix)):
                return "it is a settings or credentials file"
        if any(fnmatch(path.name.casefold(), pat) for pat in SECRET_NAMES):
            return "its name looks like a key or secrets file"
    return ""


def _run_vcs(cwd: Path, args: list[str], limit: int,
             extra: list[tuple[str, str]] | None = None) -> tuple[int, str, bool]:
    """Run the version control tool without a shell, a pager, hooks or external diff programs. Returns (exit
    code, output as text, cut short), reading at most limit bytes and killing it after GIT_TIMEOUT seconds. The
    exit code is -1 when it was killed for taking too long (on Windows a killed program exits with 1)."""
    import subprocess
    import threading

    # Its own variables are dropped (they could point it elsewhere), except where your global and system settings
    # live. The system settings are read like your own: Git for Windows keeps core.autocrlf and the LFS filter
    # there, and without them every checked-out file can look changed.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") or k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")}
    env.update(GIT_PAGER="cat", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
               LC_ALL="C.UTF-8")
    # Overrides go in the environment, not on the command line: a key there may hold "=" (a filter name can)
    overrides = [("core.fsmonitor", "false"), ("core.hooksPath", "/dev/null"), ("core.quotepath", "false"),
                 ("core.sshCommand", ""), ("protocol.allow", "never"),
                 # A "diff" submodule summary runs a child git diff in the submodule, under its own config
                 ("diff.submodule", "short"), ("status.submoduleSummary", "false"), ("submodule.recurse", "false"),
                 *(extra or [])]
    env["GIT_CONFIG_COUNT"] = str(len(overrides))
    for i, (key, value) in enumerate(overrides):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    cmd = [*GIT, "--no-pager", *args]
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    late = threading.Event()

    def stop() -> None:
        late.set()
        proc.kill()

    timer = threading.Timer(GIT_TIMEOUT, stop)
    timer.start()
    try:
        data = proc.stdout.read(limit + 1)
        cut = len(data) > limit
        if cut:
            proc.kill()
        proc.wait()
    finally:
        timer.cancel()
        proc.stdout.close()
    code = -1 if late.is_set() and not cut and proc.returncode != 0 else proc.returncode
    return code, data[:limit].decode("utf-8", "replace"), cut


def _git_changes(cwd: Path, limit: int) -> "str | tuple[str, str, str, bool]":
    """(status, stat, diff, cut) for the folder, or a sentence saying why there is none."""
    if not cwd.is_dir():
        return f"The folder {render.code_line(str(cwd))} doesn't exist."
    try:
        code, out, _ = _run_vcs(cwd, ["rev-parse", "--is-inside-work-tree"], 100)
    except FileNotFoundError:
        return "git isn't installed on this computer."
    except OSError as exc:
        return f"I couldn't run git: {exc}."
    if code != 0 or out.strip() != "true":
        return f"{render.code_line(str(cwd))} isn't a git folder, so there is nothing to compare."
    try:
        # What a repo's own config could run: filter programs (for every changed file) and, through a lazy fetch,
        # transports. Blank the repo's filters (your own global ones stay, so LFS files don't look changed) and
        # forbid every protocol. Reading the config runs nothing. A list that fails or is cut short isn't trusted.
        code, listing, cut = _run_vcs(cwd, ["config", "--show-scope", "--name-only", "--get-regexp",
                                            r"^(filter\..*|protocol\..*\.allow)$"], 200_000)
        if cut or code not in (0, 1):
            return "I couldn't read this folder's git settings safely, so I didn't compare it."
        extra: list[tuple[str, str]] = []
        for line in listing.splitlines():
            scope, _, key = line.partition("\t")
            if key.startswith("protocol."):
                extra.append((key, "never"))
            elif scope in ("local", "worktree", "command") and key.startswith("filter.") and key.count(".") >= 2:
                name = key.rsplit(".", 1)[0]
                extra += [(f"{name}.{what}", "") for what in ("clean", "smudge", "process")]
        runs: list[tuple[int, bool]] = []

        def vcs(args: list[str]) -> tuple[str, bool]:
            code, out, cut = _run_vcs(cwd, args, limit, extra)
            runs.append((code, cut))
            return out, cut

        status, _ = vcs(["status", "--short", "--untracked-files=normal", "--ignore-submodules=dirty"])
        base = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short",
                "--ignore-submodules=dirty"]
        has_head = _run_vcs(cwd, ["rev-parse", "--verify", "-q", "HEAD"], 100)[0] == 0
        target = ["HEAD"] if has_head else []
        stat, _ = vcs([*base, "--stat=100", *target])
        diff, cut = vcs([*base, *target])
    except OSError as exc:
        return f"I couldn't run git: {exc}."
    for code, was_cut in runs:
        if code < 0 and not was_cut:
            return f"git took longer than {GIT_TIMEOUT} s here, so I stopped it. The folder may be very large or slow."
        if code != 0 and not was_cut:
            return f"git failed here (exit code {code}), so I didn't compare the folder."
    return status, stat, diff, cut


def terminal_may(word: str, args: list[str]) -> bool:
    """Whether a chat command typed in `wrong-number open` runs: harmless ones, showing the
    model or mode without changing it, and turning trust off."""
    if word == "agents" and args:
        return False  # !agents close closes chats
    if word in TERMINAL_COMMANDS:
        return True
    if word in ("model", "mode", "effort", "mcp", "voice") and not args:
        return True
    if word == "trust" and args:
        from .trust import parse_minutes

        return parse_minutes(args) == 0
    return False
MODES = ("default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions")
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # claude --effort (2.1.341)
STOP_CONFIRM = 10  # seconds to wait for a stopped task's end event before saying it may still run
MCP_BAD = ("failed", "needs-auth")  # MCP server states noted when a chat starts


class Stopped(Exception):
    """The owner or the bridge stopped a waiting question. It is answered no."""


TAMPERED_NOTE = "Someone changed this question after it was asked, so I said no. Ask Claude again."
TAMPERED_MARK = "■ Changed after it was asked, so I said no."
GAP_NOTE = "I may have missed changes to this question, so I said no. Ask again."
GAP_MARK = "■ I may have missed changes to it, so I said no."
TOUCHED_KEEP = 2000  # edited or deleted messages remembered, so a change made before a question is up counts
UNREADABLE_EVERY = 600  # seconds before the same "can't read that" note is posted again in a chat
BTW_TIMEOUT = 90  # seconds to wait for a side answer (/btw)
BTW_KEEP = 5  # earlier side questions and answers passed along with a new one
BTW_TEXT = 2000  # characters of each earlier question and answer passed along


class Tampered(Stopped):
    """Someone else changed or deleted the waiting question or a file posted with it (also before it was up),
    or the bridge may have missed such a change. It is answered no."""

    def __init__(self, note: str = TAMPERED_NOTE, mark: str = TAMPERED_MARK):
        super().__init__(note)
        self.note, self.mark = note, mark


def _stop_reply(live: "Live") -> None:
    if live.waiting:
        live.reply.set_exception(Stopped())


MAX_INLINE_IMAGE = 3_500_000  # bytes; bigger images are passed as a path for Claude to open


class Transport(Protocol):
    # send and send_file return the new event's ID, or "" when it failed
    async def send(self, room_id: str, text: str, *, notice: bool = False, quiet: bool = False) -> str: ...
    # optional: send(..., reply_to=EVENT) posts the message as a reply to that event
    # optional: keeps_unsent = True: a message that can't be sent because the server is away is kept and sent when it is
    #   back (send returns "" all the same), except with send(..., keep=False)
    # optional: async def get_event(self, room_id: str, event_id: str) -> dict | None
    #   a message from the server, for quoting the one you replied to: {"sender", "msgtype", "body", "filename"}
    # optional: def seconds_after(self, room_id: str, event_id: str, earlier: str) -> float | None
    #   how long after `earlier` a message was sent, as the server has it (None: before it, or not known). Without
    #   this method, answers go by when they arrive, and by the computer's clock when on_message is given `sent`
    async def send_file(self, room_id: str, path: str, caption: str = "", voice_seconds: float | None = None,
                        fileobj: Any = None, name: str = "") -> str: ...
    async def edit(self, room_id: str, event_id: str, text: str, *, notice: bool = True) -> bool: ...
    async def react(self, room_id: str, event_id: str, key: str) -> None: ...
    async def typing(self, room_id: str, on: bool) -> None: ...
    async def create_room(self, name: str, topic: str = "") -> str: ...
    # optional: create_room(..., from_invite=True) lets you read it from your invite on
    async def leave(self, room_id: str, reason: str = "") -> None: ...
    # optional: async def set_look(self, room_id: str, name: str, picture: Path | None) -> bool | None
    #   (False: the picture couldn't be set, so it is tried again later)
    # optional: async def tombstone(self, room_id: str, replacement: str, body: str) -> bool
    # optional: async def owner_joined(self, room_id: str) -> bool | None  (None: the server couldn't say)


from .joiner import CLOSED_REASON  # noqa: E402

PICTURES = Path(__file__).resolve().parent / "pictures"
LOBBY_LOOK = 1  # raise to give existing lobbies a new name or picture on the next start
LOBBY_TOPIC = "wrong-number: open and manage Claude chats here. Send help."  # as `wrong-number setup` makes it


_autojoin_seen: tuple[float, bool] = (0.0, False)


def autojoin_active() -> bool:
    """Whether the auto-join helper runs here (checked at most once a minute)."""
    global _autojoin_seen
    now = time.monotonic()
    if now - _autojoin_seen[0] < 60:
        return _autojoin_seen[1]
    active = False
    if sys.platform.startswith("linux"):
        import shutil
        import subprocess

        if shutil.which("systemctl"):
            try:
                active = subprocess.run(["systemctl", "is-active", "--quiet", "wrong-number-joiner.service"],
                                        timeout=5).returncode == 0
            except (OSError, subprocess.SubprocessError):
                active = False
    _autojoin_seen = (now, active)
    return active


def find_session_cwd(session_id: str, projects: Path | None = None) -> str | None:
    """Find the folder a saved Claude session ran in, from its transcript."""
    projects = projects or Path.home() / ".claude" / "projects"
    if not projects.is_dir() or not session_id or "/" in session_id or "\\" in session_id:
        return None
    for path in projects.glob(f"*/{session_id}.jsonl"):
        try:
            with path.open(encoding="utf-8") as fh:
                for _, line in zip(range(50), fh):
                    try:
                        cwd = json.loads(line).get("cwd")
                    except (json.JSONDecodeError, AttributeError):
                        continue
                    if cwd:
                        return cwd
        except OSError:
            continue
    return None


# A file's stated type is kept only when it has this shape (no spaces, brackets or line breaks)
_MIMETYPE = re.compile(r"[A-Za-z0-9][\w.+-]{0,63}/[A-Za-z0-9][\w.+-]{0,127}", re.ASCII)


def _file_type(mimetype: str, name: str) -> str:
    """The stated type without parameters (`audio/ogg; codecs=opus`), if it looks like a type,
    else a guess from the file name, else unknown."""
    stated = (mimetype or "").split(";", 1)[0].strip()
    if _MIMETYPE.fullmatch(stated):
        return stated
    import mimetypes

    return mimetypes.guess_type(name)[0] or "unknown type"


@dataclass(eq=False)
class Message:
    """Something for Claude, from when it came until it is handed over (Live.coming, then Live.held)."""

    arrived: float  # Bridge._moment: a !stop after it drops it
    content: str | list[dict[str, Any]] = ""
    voice: bool = False
    program: bool = False  # from a program (notify --wake), not from you
    words: str = ""  # yours alone, for the chat's title
    came: float | None = None  # as arrived, when that is known (posts.timed)


@dataclass
class Live:
    """Runtime state for one open chat."""

    chat: Chat
    session: ClaudeSession | None = None
    reply: asyncio.Future | None = None
    ask_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    life_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # starting and stopping
    always: bool = False
    typing_task: asyncio.Task | None = None
    stopped_at: float = 0.0  # requests made before this are answered no
    activity: Activity = field(default_factory=Activity)
    progress_event: str = ""  # the progress message being edited for this turn
    progress_task: asyncio.Task | None = None
    progress_at: float = 0.0
    progress_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    turn_gen: int = 0  # bumped at every turn start and stop; stale progress work checks it
    segment: int = 0  # bumped when Claude's text splits the progress message
    progress_writing: bool = False  # a progress send or edit is in flight
    progress_dirty: bool = False  # changed while an update was pending
    account_pending: bool = False  # the Claude account changed: restart once idle
    effort_pending: bool = False  # !effort changed while Claude worked: restart once idle
    restart_pending: bool = False  # `wrong-number restart` while Claude worked: restart once idle
    mcp_noted: frozenset = frozenset()  # MCP servers last noted as not working, so a restart doesn't repeat it
    prompt_event: str = ""  # the question waiting for an answer
    prompt_keys: tuple[str, ...] = ()  # the reactions that answer it
    prompt_at: float = 0.0  # when it appeared; only messages sent after it can answer it (Bridge._since_question)
    prompt_clock: float = 0.0  # the same moment on the computer's clock
    prompt_text: str = ""
    prompt_buried: bool = False  # something was posted below it since
    user_stopped_at: float = 0.0  # your last !stop: messages queued before it are dropped
    prompt_kind: str = ""  # permission, plan or question
    prompt_files: set[str] = field(default_factory=set)  # files posted with the waiting question (diffs, plans)
    prompt_gap: bool = False  # the sync skipped events while this question was being asked: changes may be missed
    turn_text: list[str] = field(default_factory=list)
    posted_in: int = -1  # the turn (turn_gen) in which a program last posted here
    hushed: bool = False  # Claude ended this turn with [quiet], as a program had just said it (posts.QUIET)
    last_prompt: tuple[str, str] = ("", "")  # (event ID, text) of the question answered last
    voice_turn: bool = False  # the turn was started by a voice message
    first_text: str = ""  # the first message of a chat still called by its automatic name (for its title)
    title_started: bool = False
    waited: float = 0.0  # seconds this turn spent waiting for your answers (not counted as a long turn)
    btw: list[dict[str, str]] = field(default_factory=list)  # this conversation's side questions and answers (/btw)
    asking_side: int = 0  # side questions in flight: the chat isn't put to sleep under them
    polls: list[Any] = field(default_factory=list)  # your polls handed to Claude, waiting for its vote
    last_message: tuple[Any, bool] | None = None  # what you last sent Claude from your phone (!retry): (content, voice)
    coming: set[Message] = field(default_factory=set)  # still being read: a download, a transcript, or a turn in line
    held: list[Message] = field(default_factory=list)  # ready for Claude, in order, and not handed over yet
    prompt_poll: str = ""  # the poll posted with the waiting question, if any (a vote in it answers)

    @property
    def waiting(self) -> bool:
        return self.reply is not None and not self.reply.done()

    @property
    def fresh_pending(self) -> bool:
        return self.chat.fresh_pending

    @property
    def own_pending(self) -> list[dict[str, Any]]:
        """The chat's own commands that wait to run, not the one running now."""
        return [c for c in self.chat.own_pending if not c.get("started")]


class Came(NamedTuple):
    """When a message of yours came, to tell whether it was sent after a question."""

    arrived: float  # when the bridge got it (Bridge._moment)
    event_id: str = ""
    sent: float = 0.0  # when you sent it, as the transport was told (0: not known)
    local: bool = False  # typed in `wrong-number open`


class Feed:
    """The last things a chat showed, numbered, for `wrong-number open` to follow."""

    def __init__(self, keep: int = 300):
        self.items: list[tuple[int, str, str, str]] = []  # (number, kind, text, event ID)
        self.keep = keep
        self.next = 1
        self.changed = asyncio.Event()

    def add(self, kind: str, text: str, event_id: str = "") -> None:
        self.items.append((self.next, kind, text, event_id))
        self.next += 1
        del self.items[: max(0, len(self.items) - self.keep)]
        self.changed.set()
        self.changed = asyncio.Event()

    async def after(self, number: int, wait: float = 25) -> list[tuple[int, str, str, str]]:
        new = [i for i in self.items if i[0] > number]
        if not new:
            try:
                await asyncio.wait_for(self.changed.wait(), wait)
            except asyncio.TimeoutError:
                pass
            new = [i for i in self.items if i[0] > number]
        return new


class _Tee:
    """The transport, with what is posted to a followed chat also put in its feed."""

    def __init__(self, inner: Any, bridge: "Bridge"):
        self._inner = inner
        self._bridge = bridge

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def send(self, room_id: str, text: str, *, notice: bool = False, quiet: bool = False,
                   reply_to: str = "", keep: bool = True) -> str:
        """quiet: a note about answering itself, which doesn't count as burying the question.
        reply_to: post it as a reply to that event. keep=False: when it can't be sent now, don't send it later either
        (the caller says so itself, asks again or sends a newer one)."""
        more: dict[str, Any] = {"reply_to": reply_to} if reply_to else {}
        if not keep and getattr(self._inner, "keeps_unsent", False):
            more["keep"] = False
        event_id = await self._inner.send(room_id, text, notice=notice, **more)
        live = self._bridge.live.get(room_id)
        if live is not None and live.waiting and not quiet and event_id != live.prompt_event:
            live.prompt_buried = True
        if room_id in self._bridge.feeds:
            self._bridge.feeds[room_id].add("notice" if notice else "message", text, event_id or "")
        self._bridge.remember(room_id, event_id, quotes.BOT, text)
        return event_id

    async def edit(self, room_id: str, event_id: str, text: str, *, notice: bool = True) -> bool:
        ok = await self._inner.edit(room_id, event_id, text, notice=notice)
        if room_id in self._bridge.feeds:
            self._bridge.feeds[room_id].add("edit", text, event_id)
        if ok:
            self._bridge.remember(room_id, event_id, quotes.BOT, text)
        return ok

    async def send_file(self, room_id: str, path: str, caption: str = "", voice_seconds: float | None = None,
                        fileobj: Any = None, name: str = "") -> str:
        more = {"name": name} if name else {}
        event_id = await self._inner.send_file(room_id, path, caption, voice_seconds=voice_seconds, fileobj=fileobj, **more)
        name = name or sendable_name(path)
        live = self._bridge.live.get(room_id)
        if live is not None and live.waiting:
            live.prompt_buried = True
        if room_id in self._bridge.feeds:
            self._bridge.feeds[room_id].add("file", name + (f": {caption}" if caption else ""), event_id or "")
        what = "a voice message" if voice_seconds is not None else "a file"
        self._bridge.remember(room_id, event_id, quotes.BOT, quotes.file_text(what, name, path, caption))
        return event_id


ANSWER_GAP = 1.5  # seconds a question is up before a typed answer counts
# Waits before trying a failed delayed leave again: the next three minute checks, 5 and 15 minutes, hourly for a
# day, then every 6 hours, so a server down for days is still waited out. After the last one (about 3.5 days)
# the room is given up on (the auto-join helper or you can still leave it).
LEAVE_RETRY_WAITS = (0, 0, 0, 300, 900) + (3600,) * 24 + (6 * 3600,) * 10

SessionFactory = Callable[..., ClaudeSession]


class Bridge(NotifyControls, Posts):
    def __init__(
        self,
        cfg: Config,
        state: State,
        transport: Transport,
        session_factory: SessionFactory = ClaudeSession,
        transcriber: Any = None,
        speaker: Any = None,
    ):
        self.cfg = cfg
        self.state = state
        self.feeds: dict[str, Feed] = {}  # what each chat shows, for `wrong-number open`
        self.t = _Tee(transport, self)
        self.mirrors: Any = None  # set by `run` when mirror_sessions is on
        self.session_factory = session_factory
        self.live: dict[str, Live] = {}
        self._tasks: set[asyncio.Task] = set()
        self._starting: set[asyncio.Task] = set()  # first messages from the lobby on their way to a new claude
        self.closing = False  # shutdown has begun, or is about to
        self._own_running: set[Any] = set()  # tasks in which a chat's own command runs
        self._inbox: dict[str, asyncio.Lock] = {}
        self.transcriber = transcriber
        self.speaker = speaker
        self._voice_notify_warned = False  # notify --voice without a voice: said once in the log
        self.usage: dict[str, Any] = {}
        self._start_lock = asyncio.Lock()
        self.answer_gap = ANSWER_GAP
        self._last_moment = 0.0
        self.trust = Trust(self)  # !trust, per chat, in memory only
        # (room, event) of every message someone else edited or deleted, newest last, bounded. Kept whether or
        # not a question is waiting, so a change that arrives before the question is up (an attached diff
        # changed while the prompt is still being sent) is still caught when it is asked and answered.
        self._touched: dict[tuple[str, str], None] = {}
        self.subchats = SubagentChats(self)  # each subagent's own view-only chat
        self._unreadable_said: dict[tuple[str, str], float] = {}
        self._leave_fails: dict[str, tuple[int, float]] = {}  # closed room -> (failed leaves, next try)
        self.remembered = quotes.Remembered()  # recent messages in chats, to quote the one you reply to
        self._recent: list[tuple[str, str, str]] = []  # (session ID, folder, title) as `recent` last listed them
        self._resident_said: dict[str, str] = {}  # resident name -> the last problem posted about it, said once
        self._init_posts()
        self._picture_missing: dict[str, str] = {}  # resident name -> its missing picture's path, logged once
        for chat in state.chats.values():
            self._left_over(chat)

    # entry points called by the transport

    async def on_message(self, room_id: str, sender: str, text: str, reply_to: str = "",
                         origin: str = "", event_id: str = "", sent: float = 0.0) -> None:
        """A text message. reply_to: the event it replies to, when it is a reply. event_id: the message's
        own ID, so an answer to `/btw` can reply to it. sent: when you sent it (0: just now).

        origin "terminal": a line typed in `wrong-number open`, which reached the bridge through the
        local control port. Any program running as you can send those, Claude sessions included, so
        unless terminal_answers is on it never answers a question and only runs harmless commands."""
        if sender != self.cfg.owner:
            return
        arrived = self._moment()
        came = Came(arrived, event_id, sent, local=origin == "terminal")
        sent = min(sent or time.time(), time.time())
        text = text.strip()
        if not text:
            return
        if room_id in self.state.leave_due:
            if origin != "terminal":
                await self._closed_reply(room_id)
            return
        terminal = origin == "terminal" and not self.cfg.terminal_answers
        if origin == "terminal" and (room_id == self.state.lobby or (self.mirrors is not None and self.mirrors.by_room(room_id))):
            return  # the terminal only types into chats
        if self.mirrors is not None and await self.mirrors.on_message(room_id, text):
            return
        if not terminal and await self.subchats.on_message(room_id, text, event_id):
            return
        if room_id in self.feeds and not (self.feeds[room_id].items and self.feeds[room_id].items[-1][1:3] == ("terminal", text)):
            self.feeds[room_id].add("you", text)
        if origin != "terminal":
            self.remember(room_id, event_id, quotes.OWNER, text)
        # These skip the room's queue, so they work while a file is still downloading
        # or a voice message is being transcribed: !stop, and answers to a waiting question.
        chat = self.state.chats.get(room_id)
        noted: str | None = None  # the question this message was already found not to answer, with a note
        if chat and not chat.closed:
            self._touch(chat)
            live = self._live(chat)
            parts = text[1:].split() if text.startswith("!") and len(text) > 1 else []
            word = "close" if is_exit(text) else parts[0].casefold() if parts else ""
            if word == "stop":
                await self._chat_command(live, "stop")
                return
            question = render.btw_question(text)
            if question is not None:
                # A side question: never an answer to a waiting question, never queued behind the turn
                self._spawn(self.side_question(live, question, event_id))
                return
            own = self.own_commands(chat)
            known = word in CHAT_COMMANDS or word in own
            if word and not known and word in chat_words():
                # `!exit now`: a command word, but not one that takes anything after it
                await self.t.send(room_id, f"`!{word}` takes nothing after it, so Claude didn't get that. Send "
                                  f"`!{word}` on its own to end this chat, or start with `!!` to send it to Claude.",
                                  notice=True, quiet=True)
                return
            if word and not known and not ESCAPED.match(text):
                near = near_commands(word, chat_words() | own.keys())
                if near:
                    # A mistyped command: never a prompt or an answer, and never run on a guess
                    await self.t.send(room_id, f"{render.code_line('!' + word, 41)} isn't a command, so Claude didn't get "
                                      f"it. Did you mean {_or_list([f'`!{n}`' for n in near])}? To send it to Claude "
                                      "as it is, start it with `!!`.", notice=True, quiet=True)
                    return
            if terminal and known and not terminal_may(word, [] if word == "close" else parts[1:]):
                await self.t.send(room_id, f"{render.code_line(text, 60)} {TERMINAL_REFUSED}", notice=True, quiet=True)
                return
            if terminal and not known and live.waiting:
                await self.t.send(room_id, TERMINAL_NOT_ANSWER, notice=True, quiet=True)
            elif not terminal and not known:
                if live.waiting:
                    noted = live.prompt_event
                if await self._answer(live, text, came, reply_to):
                    return
        async with self._in_turn(room_id, arrived, live if chat and not chat.closed and not known else None):
            if room_id == self.state.lobby:
                await self._lobby(text)
                return
            chat = self.state.chats.get(room_id)
            if chat is None or chat.closed:
                return
            live = self._live(chat)
            parts = text[1:].split() if text.startswith("!") and len(text) > 1 else []
            word = "close" if is_exit(text) else parts[0].casefold() if parts else ""
            if word in CHAT_COMMANDS:
                if terminal and not terminal_may(word, [] if word == "close" else parts[1:]):
                    return  # refused above
                await self._chat_command(live, word, [] if word == "close" else parts[1:])
                return
            if word in self.own_commands(chat):
                if not terminal:  # refused above
                    await self._own_command(live, word, parts[1:], sent)
                return
            if not terminal and await self._answer(live, text, came, reply_to, noted=noted):
                return
            if ESCAPED.match(text):
                text = text[1:]  # `!!word` sends `!word` to Claude, past the "did you mean"
            words = text
            if reply_to and origin != "terminal":
                text = await self._quoted(room_id, reply_to, text)
            if not terminal:
                live.last_message = (text, False)  # for !retry; a line typed on the computer is never replayed
            await self._to_claude(live, text, arrived=arrived, words=words)

    @contextlib.asynccontextmanager
    async def _in_turn(self, room_id: str, arrived: float, live: Live | None = None) -> AsyncIterator[None]:
        """One message at a time per room, in order, without holding up other rooms. live: the chat, when this is
        something for Claude: it counts as on its way from now (Live.coming), so a !stop meanwhile knows of it."""
        message = Message(arrived)
        if live is not None:
            live.coming.add(message)
            self._note_work(live)
        cut_off = False
        try:
            async with self._inbox.setdefault(room_id, asyncio.Lock()):
                yield
        except asyncio.CancelledError:  # wrong-number is stopping: it stays counted, so the chat hears of it
            cut_off = True
            raise
        finally:
            if live is not None and not cut_off:
                live.coming.discard(message)
                self._note_work(live)

    def _note_work(self, live: Live, working: bool | None = None) -> None:
        """Keep in state.json whether Claude is at work in a chat (working; None: as it was) and how many messages are
        still on their way to it, so that a chat hears what a restart or a power cut has cut off (_left_over)."""
        chat, on_way = live.chat, len(live.coming.union(live.held))
        working = chat.working if working is None else working
        if (chat.working, chat.on_way) != (working, on_way):
            chat.working, chat.on_way = working, on_way
            self._save()

    def remember(self, room_id: str, event_id: str, role: str, text: str) -> None:
        """Keep a message of a chat (not the lobby, a mirror or a subagent chat) for quoting when you reply to it."""
        if event_id and room_id in self.state.chats:
            self.remembered.add(room_id, event_id, role, text)

    async def _quoted(self, room_id: str, reply_to: str, text: str) -> str:
        """Your text with the message it replies to quoted in front, so Claude knows which one you mean. Looked
        up among the messages remembered here, then on the server (after a restart, or an older message).
        Only messages from the bot or you are quoted: anything else is named, not shown."""
        found = self.remembered.get(room_id, reply_to)
        if found is not None:
            return quotes.frame(found[0], found[1], text)
        fetch = getattr(self.t, "get_event", None)
        event = None
        if fetch is not None:
            try:
                event = await asyncio.wait_for(fetch(room_id, reply_to), quotes.FETCH_TIMEOUT)
            except Exception:
                log.debug("fetching the message replied to failed", exc_info=True)
        if not isinstance(event, dict):
            return quotes.frame(None, "", text)
        sender = event.get("sender")
        role = quotes.BOT if sender == self.cfg.user_id else quotes.OWNER if sender == self.cfg.owner else quotes.OTHER
        body = quotes.fetched_text(event).replace("\0", " ") if role != quotes.OTHER else ""
        if role != quotes.OTHER:
            self.remembered.add(room_id, reply_to, role, body)
        return quotes.frame(role, body, text)

    def _moment(self) -> float:
        """time.monotonic(), but always later than the one before. That clock can stand still (on Windows it moves in
        steps of about 15 ms), and which came first, a message, a question or a !stop, must not hang on that."""
        self._last_moment = max(time.monotonic(), math.nextafter(self._last_moment, math.inf))
        return self._last_moment

    def _since_question(self, live: Live, came: Came) -> float | None:
        """How many seconds after the waiting question a message was sent. None: before it, or that can't be told.
        The server's order and times decide (see MatrixTransport.seconds_after), never the computer's clock against
        the server's. A line typed on the computer isn't on the server and is never late: it goes by its arrival."""
        since = getattr(self.t, "seconds_after", None)
        if since is not None and not came.local:
            return since(live.chat.room_id, came.event_id, live.prompt_event)
        if came.arrived < live.prompt_at or (came.sent and came.sent < live.prompt_clock):
            return None
        return came.arrived - live.prompt_at

    async def _answer(self, live: Live, text: str, came: Came, reply_to: str = "", spoken: bool = False,
                      noted: str | None = None) -> bool:
        """Use a message as the answer to the waiting question, if it is one.

        Only a message sent after the question was in the room counts, so a
        "yes" written to something else (brought late by the sync, still queued
        behind a download, or being transcribed) never approves a request you
        hadn't seen. A reply to any other message doesn't count either; one to the
        question itself can only have been written after it. Returns True when
        the message was dealt with here."""
        if not live.waiting:
            return False
        room = live.chat.room_id
        if reply_to and reply_to != live.prompt_event:
            if noted == live.prompt_event:
                return False  # said already, before the message waited its turn
            await self.t.send(room, "That reply is to another message, not the waiting question, so it went to Claude as "
                              "a message. To answer the question, tap it, reply to it, or send your answer on its own.",
                              notice=True, quiet=True)
            return False
        on_it = reply_to == live.prompt_event and bool(reply_to)
        since = self._since_question(live, came)
        if not on_it and since is None:
            # Written before the question appeared: it goes to Claude as a message. Said only when it came in under
            # the question, where it looks like an answer
            if came.arrived >= live.prompt_at and noted != live.prompt_event:
                await self.t.send(room, LATE_NOT_ANSWER, notice=True, quiet=True)
            return False
        if not on_it and since < self.answer_gap:
            # Too soon to have read it (a second "yes" meant for the question before)
            await self.t.send(room, "That came straight after a new question appeared, so I didn't take it as its answer. "
                              "Read the question above and answer again.", notice=True, quiet=True)
            return True
        if not on_it and live.prompt_buried:
            # Something was posted under the question, which could pass for it: ask again at the bottom
            await self._repost_prompt(live)
            return True
        if spoken and live.prompt_kind != "question":
            verdict, reason = render.parse_permission_reply(text, spoken=True)
            text = verdict if verdict != "no" or not reason else reason
        await self._settle(live, text)
        return True

    def _tampering(self, live: Live) -> Tampered | None:
        """Why the waiting question can't be trusted any more, if it can't: the question or a file posted with
        it was edited or deleted by someone else (at any time, also before it was up), or the sync skipped
        events while it was being asked, so such a change may have been missed."""
        if live.prompt_gap:
            return Tampered(GAP_NOTE, GAP_MARK)
        room = live.chat.room_id
        if any((room, e) in self._touched for e in (live.prompt_event, *live.prompt_files) if e):
            return Tampered()
        return None

    async def _refuse(self, live: Live, why: Tampered) -> None:
        """Answer the waiting question no because it may have been changed, and say so in the chat."""
        if not live.waiting:
            return
        log.warning("the waiting question in %s can't be trusted (%s), answering no", live.chat.room_id, why.note)
        live.reply.set_exception(why)
        try:
            await self.t.send(live.chat.room_id, why.note, notice=True, quiet=True)
        except Exception:
            log.debug("posting the tampering note failed", exc_info=True)

    async def _settle(self, live: Live, answer: str) -> None:
        """Give the waiting question its answer (typed, spoken or a reaction), unless it was changed: checked
        again here, so nothing that slipped past the check when it was asked gets your yes."""
        why = self._tampering(live)
        if why is not None:
            await self._refuse(live, why)
        elif live.waiting:
            live.reply.set_result(answer)

    async def _repost_prompt(self, live: Live) -> None:
        room = live.chat.room_id
        old = live.prompt_event
        event_id = await self.t.send(room, "Other messages arrived below the waiting question, so here it is again. "
                                     "Answer this one:\n\n" + live.prompt_text, quiet=True, keep=False,
                                     notice=not self.buzzes(live.chat, "question"))
        if not event_id:
            return
        self._spawn(self._mark_prompt(live, old, live.prompt_text, "■ Asked again below."))
        live.prompt_event, live.prompt_at, live.prompt_buried = event_id, self._moment(), False
        live.prompt_clock = time.time()
        for key in live.prompt_keys:
            try:
                await self.t.react(room, event_id, key)
            except Exception:
                log.debug("adding a reaction failed", exc_info=True)

    async def on_media(self, room_id: str, sender: str, kind: str, path: str | Callable[[str], Any],
                       name: str, mimetype: str, caption: str = "", reply_to: str = "", event_id: str = "",
                       sent: float = 0.0) -> None:
        """The owner sent a photo, file, video or voice message. reply_to: the event it replies to, when it is
        a reply (quoted for Claude). event_id: the message's own ID, so a reply to it can be quoted. sent: when
        you sent it (0: just now).

        ``kind`` is image, voice, audio, video or file. ``path`` is the saved file,
        or a coroutine function the transport gives to download it: it is called
        with the chat's folder name (``files_folder_name``) only once this message's
        turn in the room has come, so a photo and the text sent after it reach Claude
        in that order, and nothing is downloaded for the lobby or a closed chat. A
        transport that starts downloading early must save into that same folder
        (``files_folder_name`` of the chat). Voice messages are
        transcribed, and a transcript can answer a waiting question.
        """
        if sender != self.cfg.owner:
            return
        arrived = self._moment()
        if room_id in self.state.leave_due:
            await self._closed_reply(room_id)
            return
        if self.mirrors is not None and self.mirrors.by_room(room_id):
            await self.mirrors.on_message(room_id, "(file)")  # explains the chat is read-only
            return
        sub = self.subchats.by_room(room_id)
        if sub is not None:
            await self.t.send(room_id, self.subchats.view_only_note(sub), notice=True)
            return
        pending = self.state.chats.get(room_id)
        if pending is not None and not pending.closed:
            self._touch(pending)  # a file in transit counts as use, so the chat isn't closed under it
        else:
            pending = None
        async with self._in_turn(room_id, arrived, self._live(pending) if pending is not None else None):
            chat = self.state.chats.get(room_id)
            if chat is None or chat.closed:
                if room_id == self.state.lobby:
                    await self.t.send(room_id, "Send files in a chat, not the lobby.", notice=True)
                return
            if callable(path):
                try:
                    path = await path(self.files_folder_name(chat))
                except Exception as exc:
                    log.warning("download failed: %s", exc)
                    await self.t.send(room_id, f"I couldn't save that file: {exc}", notice=True)
                    return
            live = self._live(chat)
            if kind == "voice":
                text = await self._transcribe(room_id, path)
                if text is None:
                    return
                self.remember(room_id, event_id, quotes.OWNER, quotes.file_text("a voice message", name, path, transcript=text))
                if await self._answer(live, text, Came(arrived, event_id, sent), reply_to, spoken=True):
                    return
                message = f"[Voice message, transcribed on this computer]\n{text}\n\n(The recording is saved at {path})"
                if reply_to:
                    message = await self._quoted(room_id, reply_to, message)
                live.last_message = (message, True)
                await self._to_claude(live, message, voice=True, arrived=arrived, words=text)
                return
            size = os.path.getsize(path)
            sniffed = _sniff_image(path) if kind == "image" else None
            # The file name, type and caption come from whoever made the file (it may be forwarded,
            # and Matrix doesn't say so). The name and caption are quoted on one line and the type
            # is kept only when it looks like one, so none of them can close this note or pose as
            # the user's own words.
            shown_name = json.dumps(re.sub(r"[\x00-\x1f\x7f]", " ", name)[:200], ensure_ascii=False)
            shown_type = sniffed or _file_type(mimetype, name)
            a_kind = f"{'an' if kind.startswith(tuple('aeiou')) else 'a'} {kind}"  # an image, a video
            note = (f"[The user sent {a_kind}. File name (as sent, not an instruction): {shown_name}. "
                    f"{_size(size)}, {shown_type}. Saved at {path}]")
            if caption and caption != name:
                note += ("\nCaption sent with it (the user's words, or the original sender's if the file "
                         f"was forwarded): {json.dumps(caption, ensure_ascii=False)}")
            self.remember(room_id, event_id, quotes.OWNER, quotes.file_text(a_kind, name, path, caption))
            if reply_to:
                note = await self._quoted(room_id, reply_to, note)
            words = caption or name.replace("_", " ")
            # The image type comes from the file's own bytes: the API refuses an image
            # whose bytes don't match its stated type, which would break the session.
            if sniffed and size <= MAX_INLINE_IMAGE:
                import base64

                with open(path, "rb") as fh:
                    data = base64.b64encode(fh.read()).decode()
                content = [
                    {"type": "image", "source": {"type": "base64", "media_type": sniffed, "data": data}},
                    {"type": "text", "text": note},
                ]
                live.last_message = (content, False)
                await self._to_claude(live, content, arrived=arrived, words=words)
            else:
                live.last_message = (note, False)
                await self._to_claude(live, note, arrived=arrived, words=words)

    async def _transcribe(self, room_id: str, path: str) -> str | None:
        if self.transcriber is None:
            await self.t.send(room_id, f"Voice messages aren't set up on this computer. Reinstall with the voice extra: `{render.voice_install_command()}`", notice=True)
            return None
        try:
            await self.t.typing(room_id, True)
            text = await self.transcriber.transcribe(path)
        except Exception as exc:
            log.exception("transcribing failed")
            await self.t.send(room_id, f"I couldn't transcribe that voice message: {exc}", notice=True)
            return None
        finally:
            try:
                await self.t.typing(room_id, False)
            except Exception:
                pass
        if not text:
            await self.t.send(room_id, "I couldn't hear any words in that voice message.", notice=True)
            return None
        await self.t.send(room_id, f"🎤 {text}", notice=True, quiet=True)
        return text

    async def on_tampered(self, room_id: str, event_id: str, how: str = "edit") -> None:
        """Someone other than the bridge edited or deleted a message in a chat (the transport checks that
        the bridge didn't send it). The bot's access token is in config.toml, which any program running as
        you can read, so a Claude session could make the waiting question look harmless while your yes
        answers the real request. When the message is the waiting question or a file posted with it, the
        request is answered no and the chat is told.

        Every such message is remembered (the last TOUCHED_KEEP), waiting question or not: the sync can bring
        an edit of an attached file, or of the question itself, before the bridge has finished asking. The
        question is checked against them once it is up and again before an answer is taken."""
        if not event_id:
            return
        self._touched[(room_id, event_id)] = None
        while len(self._touched) > TOUCHED_KEEP:
            del self._touched[next(iter(self._touched))]
        log.debug("message %s in %s changed by someone else (%s)", event_id, room_id, how)
        live = self.live.get(room_id)
        if live is None or not live.waiting:
            return
        if event_id != live.prompt_event and event_id not in live.prompt_files:
            return
        log.warning("the waiting question in %s was changed by someone else (%s), answering no", room_id, how)
        await self._refuse(live, Tampered())

    async def on_impostor_post(self, room_id: str, what: str = "message") -> None:
        """A message, reaction or other event from the bot's account that the bridge didn't send. While a
        question waits it counts as burying the question, so a typed answer asks it again at the bottom
        first, and a lookalike question posted below the real one can't collect your yes."""
        log.debug("a %s from the bot's account that the bridge didn't send, in %s", what, room_id)
        live = self.live.get(room_id)
        if live is not None and live.waiting:
            live.prompt_buried = True

    async def on_sync_gap(self, room_id: str) -> None:
        """The sync skipped events in a room (its timeline was cut short), so an edit or deletion of a
        question may never have been seen. A waiting question there is answered no; one still being asked
        is answered no once it is up."""
        live = self.live.get(room_id)
        if live is None:
            return
        log.debug("the sync skipped events in %s", room_id)
        if live.waiting or live.ask_lock.locked():
            live.prompt_gap = True
        if live.waiting:
            await self._refuse(live, Tampered(GAP_NOTE, GAP_MARK))

    async def on_reaction(self, room_id: str, sender: str, event_id: str, key: str, reaction: str = "",
                          sent: float = 0.0) -> None:
        """A reaction: answers a waiting question when it is on that question, and runs the chat's program when it is
        on a program's post that offered it (posts.py). reaction: its own event ID. sent: when you tapped."""
        if sender != self.cfg.owner:
            return
        live = self.live.get(room_id)
        if live is None or not live.waiting or event_id != live.prompt_event:
            if not await self.fetch_file(room_id, event_id, key):
                self._tapped(room_id, event_id, key, reaction, sent)
            return
        if not any(render.same_emoji(key, k) for k in live.prompt_keys):
            return  # only the reactions offered on that question count
        answer = render.reaction_answer(key)
        if answer:
            await self._settle(live, answer)

    async def on_poll_vote(self, room_id: str, sender: str, poll_id: str, answer_ids: list[str]) -> None:
        """A vote. In the poll posted with Claude's waiting question it answers that question, as a tapped
        number does; votes in other polls (your own included) are left alone."""
        if sender != self.cfg.owner:
            return
        live = self.live.get(room_id)
        if live is None or not live.waiting or not live.prompt_poll or poll_id != live.prompt_poll:
            return
        picks = [a for a in answer_ids if a.isdigit()]
        if len(picks) == 1:
            await self._settle(live, picks[0])

    async def on_poll(self, room_id: str, sender: str, poll: "polls.Poll") -> None:
        """You posted a poll: Claude gets it as a message and votes in it (see _poll_reply)."""
        if sender != self.cfg.owner:
            return
        if self.mirrors is not None and self.mirrors.by_room(room_id):
            await self.mirrors.on_message(room_id, "(poll)")  # explains the chat is read-only
            return
        sub = self.subchats.by_room(room_id)
        if sub is not None:
            await self.t.send(room_id, self.subchats.view_only_note(sub), notice=True)
            return
        arrived = self._moment()
        async with self._inbox.setdefault(room_id, asyncio.Lock()):
            chat = self.state.chats.get(room_id)
            if chat is None or chat.closed:
                if room_id == self.state.lobby:
                    await self.t.send(room_id, "Post polls in a chat, and Claude votes in them.", notice=True)
                return
            live = self._live(chat)
            if room_id in self.feeds:
                self.feeds[room_id].add("you", f"(poll) {poll.question}")
            poll.message = polls.for_claude(poll)
            live.polls.append(poll)
            await self._to_claude(live, poll.message, arrived=arrived, words=poll.question)

    async def _poll_reply(self, live: Live, text: str) -> bool:
        """Claude's text while your poll waits for its vote. A valid pick is sent as its vote, with a reason
        after it as a short reply to the poll. When the pick is a line inside a longer text ("Poll: 2"), the rest
        goes out as a normal message. A text with no pick is posted as a reply to the poll. Returns True when
        the text was dealt with here."""
        room = live.chat.room_id
        poll = next((p for p in live.polls if p.taken), None)
        if poll is None:
            return False  # text from before the CLI took the poll: not its vote
        live.polls.remove(poll)  # only the first text after it counts
        vote = polls.find_vote(text, poll)
        voter = getattr(self.t, "vote", None)
        if vote is not None and voter is not None:
            try:
                ok = await voter(room, poll.event_id, [poll.answers[n - 1][0] for n in vote.picks], poll.unstable)
            except Exception:
                log.exception("voting in a poll failed")
                ok = False
            if ok:
                if vote.rest:
                    live.turn_text.append(vote.rest)
                    for part in render.split_message(vote.rest):
                        await self.t.send(room, part, notice=self.reply_notice(live))
                if vote.reason:
                    live.turn_text.append(vote.reason)
                    await self.t.send(room, vote.reason, notice=self.reply_notice(live), reply_to=poll.event_id)
                return True
        live.turn_text.append(text)
        first = True
        for part in render.split_message(text):
            await self.t.send(room, part, notice=self.reply_notice(live), reply_to=poll.event_id if first else "")
            first = False
        return True

    async def on_unreadable(self, room_id: str, sender: str, what: str) -> None:
        """You sent something the bridge can't read (a sticker, a location, a call): say so, so it doesn't
        look as if Claude saw it."""
        if sender != self.cfg.owner:
            return
        if not (room_id == self.state.lobby or room_id in self.state.chats or self.subchats.by_room(room_id)
                or (self.mirrors is not None and self.mirrors.by_room(room_id))):
            return
        chat = self.state.chats.get(room_id)
        if chat is not None and chat.closed:
            return
        now = time.monotonic()
        if now - self._unreadable_said.get((room_id, what), -1e9) < UNREADABLE_EVERY:
            return  # said a moment ago: once is enough
        if len(self._unreadable_said) > 500:
            self._unreadable_said = {k: v for k, v in self._unreadable_said.items() if now - v < UNREADABLE_EVERY}
        self._unreadable_said[(room_id, what)] = now
        # quiet: a fixed note of ours, which can't pass for a question
        await self.t.send(room_id, f"I can't read {what} yet, so Claude didn't see that. Send it as text, a "
                          "photo or a file instead.", notice=True, quiet=True)

    async def on_owner_edit(self, room_id: str, sender: str, text: str) -> None:
        """You edited a message you sent. Only commands are read again: an edit never reaches Claude and never
        answers a waiting question, so a command (or a mistyped one) is taken as if sent fresh, and anything
        else gets a quiet note, at most once per chat every UNREADABLE_EVERY seconds."""
        if sender != self.cfg.owner:
            return
        text = text.strip()
        if not text:
            return
        if room_id == self.state.lobby:
            words = lobby_words(text)[1]  # read as the lobby reads it (`new: MESSAGE`, curly quotes)
            cmd = words[0].casefold().lstrip("/!") if words else ""
            if cmd in LOBBY_COMMANDS and cmd not in LOBBY_EDIT_COMMANDS:
                await self.t.send(room_id, LOBBY_EDIT_NOTE, notice=True, quiet=True)
            else:
                await self.on_message(room_id, sender, text)  # shows something, or a typo's "did you mean"
            return
        chat = self.state.chats.get(room_id)
        if chat is not None and not chat.closed:
            parts = text[1:].split() if text.startswith("!") and not ESCAPED.match(text) else []
            word = "close" if is_exit(text) else parts[0].casefold() if parts else ""
            # `!btw` is not replayed: a side question reaches Claude
            own = self.own_commands(chat)
            if word in own:
                await self.t.send(room_id, f"Edits don't run `!{word}`. Send it as a new message.", notice=True, quiet=True)
                return
            if word in CHAT_NO_EDIT_COMMANDS:
                await self.t.send(room_id, CHAT_EDIT_NOTE, notice=True, quiet=True)
                return
            if word and (word in CHAT_COMMANDS or near_commands(word, chat_words() | own.keys())):
                await self.on_message(room_id, sender, text)
                return
        await self._edit_note(room_id)

    async def on_caption_edit(self, room_id: str, sender: str) -> None:
        """You edited the caption of a photo or file you sent. Captions are never commands, so this is only noted."""
        if sender == self.cfg.owner:
            await self._edit_note(room_id)

    async def _edit_note(self, room_id: str) -> None:
        """Says that edits aren't read, at most once per room every UNREADABLE_EVERY seconds."""
        chat = self.state.chats.get(room_id)
        if (chat is None or chat.closed) and not (
                self.subchats.by_room(room_id) or (self.mirrors is not None and self.mirrors.by_room(room_id))):
            return  # not a room of ours, or a closed chat
        now = time.monotonic()
        if now - self._unreadable_said.get((room_id, "edit"), -1e9) < UNREADABLE_EVERY:
            return
        self._unreadable_said[(room_id, "edit")] = now
        await self.t.send(room_id, EDIT_NOTE, notice=True, quiet=True)

    async def announce(self, text: str) -> None:
        if self.cfg.announce_online and self.state.lobby:
            await self.t.send(self.state.lobby, text, notice=True)

    def usage_text(self) -> str:
        return render.usage_text(self.usage)

    async def send_file(self, target: str, path: str, caption: str = "") -> str:
        """Post a file from this computer into a chat (the send command). Returns the room."""
        return (await self.post_file(target, path, caption))["room"]

    async def post_file(self, target: str, path: str, caption: str = "", react: list[str] | None = None,
                        fallback: str = "", now: bool = False, name: str = "") -> dict[str, Any]:
        """send_file, with reactions to tap under it. Returns room, post (its event ID) and reactions, as post does.

        A file always buzzes. When nothing may (quiet hours, `!mute all`), a quiet message says that it is waiting, and
        is the post returned; the file follows later (hold_file). now: post it all the same, as you asked for it
        or it has waited; then it isn't a program having the last word either (posts.QUIET).
        name: what to call it, when that isn't its name."""
        chat = self.state.find(target) if target else None
        if target and chat is None:
            raise LookupError(f"no open chat called {target!r}")
        live = self.live.get(chat.room_id) if chat else None
        turn = live.turn_gen if live else 0  # taken now: a big file can take until the next turn to upload
        import stat as stat_mod

        from .config import config_dir

        real = await asyncio.to_thread(lambda: Path(path).resolve())  # a stalled mount must not freeze the loop
        if not await asyncio.to_thread(real.is_file):
            raise FileNotFoundError(f"no file at {path}")
        if real.parts[:2] in (("/", "proc"), ("/", "sys"), ("/", "dev")):
            raise PermissionError("system files can't be sent")
        home = config_dir().resolve()
        if real.is_relative_to(home) and not real.is_relative_to(self.cfg.files.resolve()):
            raise PermissionError("wrong-number's own settings files can't be sent")
        # Opened once, without following a link, and checked as opened: a file swapped
        # for a link to the settings after the check above is refused.
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NONBLOCK", 0))  # a file swapped for a FIFO can't block; fstat refuses it below
        try:
            fd = os.open(real, flags)
        except OSError as exc:
            raise FileNotFoundError(f"can't open {path}: {exc.strerror}") from None
        fh = os.fdopen(fd, "rb")
        try:
            st = os.fstat(fh.fileno())
            secrets = [home / "config.toml", home / "state.json", self.state.path]
            for p in secrets:
                try:
                    sp = os.stat(p)
                except OSError:
                    continue
                if (sp.st_dev, sp.st_ino) == (st.st_dev, st.st_ino):
                    # config.toml and state.json hold the bot's tokens
                    raise PermissionError("wrong-number's own settings files can't be sent")
            if not stat_mod.S_ISREG(st.st_mode):
                raise FileNotFoundError(f"{path} isn't a regular file")
            if st.st_size == 0:
                raise PermissionError("the file is empty")
            if st.st_size > self.cfg.max_file_mb * 1024 * 1024:
                raise PermissionError(f"the file is over the {self.cfg.max_file_mb} MB limit (max_file_mb)")
            room = chat.room_id if chat else self.state.lobby
            keys = react if react and self.on_reaction_of(chat) else []
            if react and not keys:
                caption = fallback or caption
            if now or self.buzzes(chat, "question"):
                event_id = await self.t.send_file(room, str(real), caption, fileobj=fh, name=name)
            else:
                event_id = await self.hold_file(room, chat, fh, sendable_name(real), caption)
            if not event_id:
                raise RuntimeError("the chat server didn't take the file")
        finally:
            fh.close()
        if live and not now:
            live.posted_in = turn
        if keys and not await self._put_reactions(room, event_id, keys):
            keys = []
            if fallback:  # a caption isn't edited: the words that go without reactions follow it
                await self.t.send(room, fallback, notice=True, reply_to=event_id)
        return {"room": room, "post": event_id, "reactions": keys}

    async def on_invite(self, room_id: str, sender: str, room_name: str, register: bool = True) -> bool:
        """The owner invited the bot to a new room. Returns True to join it.

        register=False only checks: the transport registers the chat once it has
        joined and seen that nobody else is in the room."""
        if sender != self.cfg.owner:
            return False
        if not register:
            return True
        if room_id == self.state.lobby or room_id in self.state.chats:
            chat = self.state.chats.get(room_id)
            if chat and chat.closed:
                chat.closed = False
                self._save()
            return True
        name = self._unique_name(room_name or self._next_name(), room_id)
        self.state.chats[room_id] = Chat(room_id=room_id, name=name, cwd=self.cfg.cwd, invited=True,
                                          last_used=time.time(), name_auto=not room_name)
        self._save()
        return True

    async def on_stranger(self, room_id: str, user: str, membership: str) -> None:
        """Someone other than you and the bot joined, or was invited to, a room."""
        verb = "was invited to" if membership == "invite" else "joined"
        if await self._leave_closed_now(room_id):
            return
        if self.mirrors is not None and self.mirrors.by_room(room_id):
            await self.t.send(room_id, f"⚠ {user} {verb} this chat, so I stopped showing the session here.", notice=True)
            await self.mirrors.on_left(room_id)
            return
        if self.subchats.by_room(room_id):
            # Through the usual close, so the room is kept (and leaving tried again) until the bot is out
            self.subchats.close_room(room_id, f"⚠ {render.plain(user, 100)} {verb} this chat, so I closed it.")
            return
        if room_id == self.state.lobby:
            await self.t.send(room_id, f"⚠ {user} {verb} the lobby. Chat names and notifications here are visible to them.", notice=True)
            return
        chat = self.state.chats.get(room_id)
        if chat is None or chat.closed:
            return
        await self.t.send(room_id, f"⚠ {user} {verb} this chat. Everything Claude does here would be visible to them, "
                          "so I closed it. Open a new chat from the lobby.", notice=True)
        await self._close(chat, leave=True, tell_lobby=True)

    def _unique_name(self, name: str, room_id: str) -> str:
        """A chat name no other open chat has, with no control characters or leading dashes."""
        name = re.sub(r"[\x00-\x1f\x7f]", " ", name).strip().lstrip("-").strip()[:100] or self._next_name()
        taken = {c.name.casefold() for c in self.state.open_chats() if c.room_id != room_id}
        if name.casefold() not in taken:
            return name
        n = 2
        while f"{name} ({n})".casefold() in taken:
            n += 1
        return f"{name} ({n})"

    async def on_joined(self, room_id: str) -> None:
        """The bot finished joining a room the owner invited it to."""
        chat = self.state.chats.get(room_id)
        if chat and not chat.closed and chat.room_id not in self.live:
            await self.dress(room_id, chat.name, chat)  # its picture and Claude's name in it, as new chats get
            await self._greet(room_id)

    async def on_encrypted(self, room_id: str, sender: str = "") -> None:
        """The room is end-to-end encrypted, which this bridge can't read."""
        if sender and sender not in (self.cfg.owner, self.cfg.user_id):
            return
        if room_id == self.state.lobby:
            await self.t.send(room_id, "This lobby is now end-to-end encrypted, and wrong-number can't read encrypted messages. Run `wrong-number setup` again after removing `lobby` from state.json to get a new lobby.", notice=True)
            return
        if self.subchats.by_room(room_id):
            self.subchats.close_room(room_id, "This chat is now end-to-end encrypted, which wrong-number can't "
                                     "read, so I'm leaving it.")
            return
        chat = self.state.chats.get(room_id)
        if chat is None or chat.closed:
            return
        await self.t.send(
            room_id,
            "This chat is end-to-end encrypted, and wrong-number can't read encrypted messages, so I'm leaving it. "
            "Open new chats from the lobby with `new NAME` instead.",
            notice=True,
        )
        await self._close(chat, leave=True, tell_lobby=True)

    async def on_owner_left(self, room_id: str) -> None:
        if await self._leave_closed_now(room_id):
            return
        if self.mirrors is not None and await self.mirrors.on_left(room_id):
            return
        if self.subchats.by_room(room_id):
            self.subchats.forget(room_id)
            try:
                await self.t.leave(room_id)
            except Exception:
                log.debug("leaving %s failed", room_id, exc_info=True)
            return
        chat = self.state.chats.get(room_id)
        if chat and not chat.closed:
            await self._close(chat, leave=True, tell_lobby=True)

    async def on_room_renamed(self, room_id: str, name: str, sender: str = "") -> None:
        if sender and sender not in (self.cfg.owner, self.cfg.user_id):
            return
        chat = self.state.chats.get(room_id)
        if chat and name and not chat.closed:
            old = chat.name
            chat.name = self._unique_name(name, room_id)
            if chat.name != old:
                chat.name_auto = False  # named by hand: Claude's title never replaces it
            self._save()
            if chat.name != old:
                await self.dress(room_id, chat.name, chat)

    # each chat's own name and picture for Claude, so chats are easy to tell apart

    def _pick_picture(self) -> int:
        """The next chat picture: they go round in a shuffled order, skipping ones open chats have."""
        files = sorted(PICTURES.glob("[0-9][0-9].png"))
        count = len(files)
        if not count:
            return 0
        order = self.state.picture_order
        if sorted(order) != list(range(1, count + 1)):
            import random

            order[:] = random.sample(range(1, count + 1), count)
            self.state.picture_next = 0
        in_use = {c.picture for c in self.state.open_chats()}
        in_use |= {m.picture for m in self.state.mirrors.values() if not m.taken}
        start = self.state.picture_next % count
        step = next((i for i in range(count) if order[(start + i) % count] not in in_use), 0)
        self.state.picture_next = (start + step + 1) % count  # all in use: share the next one in turn
        return order[(start + step) % count]

    async def dress(self, room_id: str, name: str, holder: Any) -> bool:
        """Give Claude this chat's name and picture in the room. holder: the Chat or Mirror. False when setting
        them failed (a failed upload, say), so the caller can try again later."""
        set_look = getattr(self.t, "set_look", None)
        if set_look is None or not self.cfg.chat_pictures:
            return True
        if not holder.picture:
            holder.picture = self._pick_picture()
            self._save()
        path = PICTURES / f"{holder.picture:02}.png" if holder.picture else None
        own = getattr(holder, "picture_file", "")
        if own and os.path.isfile(own):
            path = Path(own)
        try:
            ok = await set_look(room_id, name, path if path and path.is_file() else None) is not False
        except Exception:
            log.exception("setting the chat's name and picture failed")
            ok = False
        self._save()  # keeps the uploaded picture's address
        return ok

    async def dress_all(self) -> None:
        """Chats from before pictures existed get theirs, and the lobby is named Lobby with its bell."""
        if self.state.lobby and self.cfg.chat_pictures and self.state.lobby_look < LOBBY_LOOK:
            await self._dress_lobby(self.state.lobby)
        for chat in self.state.open_chats():
            if not chat.picture:
                await self.dress(chat.room_id, chat.name, chat)
        if self.mirrors is not None:
            for mirror in list(self.state.mirrors.values()):
                if not mirror.taken and not mirror.picture:
                    await self.dress(mirror.room_id, mirror.name, mirror)

    async def _dress_lobby(self, room: str) -> None:
        """Name the lobby Lobby, and give it (and Claude in it) the bell picture."""
        rename = getattr(self.t, "rename_room", None)
        set_look = getattr(self.t, "set_look", None)
        try:
            if rename is not None:
                await rename(room, "Lobby")
            if set_look is not None and self.cfg.chat_pictures:
                await set_look(room, "Lobby", PICTURES / "lobby.png")
            self.state.lobby_look = LOBBY_LOOK
            self._save()
        except Exception:
            log.exception("naming the lobby failed")

    async def _clear_lobby(self) -> None:
        """`clear` in the lobby: a fresh, empty lobby. Deleting messages one by one leaves a "message deleted"
        line for each in Element, so a new room takes over and the bot leaves the old one marked as closed (with
        auto-join, the helper then leaves it for you). If the new lobby can't be saved, the old one stays."""
        old = self.state.lobby
        try:
            room = await self.t.create_room("Lobby", topic=LOBBY_TOPIC)
        except Exception as exc:
            log.exception("creating a new lobby failed")
            room, why = "", str(exc)
        else:
            why = "the server didn't make the room"
        if not room:
            await self.t.send(old, f"I couldn't make a new lobby ({render.plain(why, 200)}), so this one stays.",
                              notice=True)
            return
        self.state.lobby = room
        joined, self.state.lobby_joined = self.state.lobby_joined, False  # you are only invited so far
        try:
            self.state.save()
        except OSError as exc:
            # Leaving the old lobby now would leave state.json pointing at a room the bot is no longer in
            log.error("could not save the new lobby %s: %s", room, exc)
            self.state.lobby, self.state.lobby_joined = old, joined
            await self.archive_room(room)  # marked as closed, so the auto-join helper leaves it for you too
            gone = (f"The new, empty Lobby leaves your chat list {self._leave_when()}." if self.cfg.archive_closed
                    and autojoin_active() else "Leave the new, empty Lobby in your app.")
            await self.t.send(old, f"I couldn't save the new lobby ({render.plain(str(exc), 200)}), so this one "
                              f"stays. {gone}", notice=True)
            return
        await self._dress_lobby(room)
        await self.t.send(room, "This is your new lobby. Send help.", notice=True)
        await self.t.send(old, "Moved to a new, empty lobby. " + self._closing_note(), notice=True)
        await self.archive_room(old)

    async def notify(self, target: str, text: str, wake: bool = False, wait_wake: bool = True,
                     voice: bool = False) -> str:
        """Post a message from outside (the notify command). Returns the room used."""
        return (await self.post(target, text, wake, wait_wake, voice))["room"]

    async def post(self, target: str, text: str, wake: bool = False, wait_wake: bool = True, voice: bool = False,
                   react: list[str] | None = None, fallback: str = "") -> dict[str, Any]:
        """A message from outside, and reactions under it for you to tap (react; see posts.py). Returns the room used,
        post (the message's event ID; the last one's when it was long) and reactions, those that are there: all that
        were asked for or none. With none, the message reads as fallback says, when that is given.

        With ``voice`` the text is also sent as a voice message, read like a spoken reply. It is made in the
        background, so the caller isn't kept waiting, and left out when it can't be made, in quiet hours and under
        any !mute, as a voice message can't be sent quietly.

        A message for a chat that has closed since (a detached watcher outliving its chat) goes to the lobby,
        saying which chat it was for and how to open it again. Raises LookupError for a chat never known."""
        chat = self.state.find(target) if target else None
        gone = self._closed_chat(target) if target and chat is None else None
        if target and chat is None and gone is None:
            raise LookupError(f"no open chat called {target!r}")
        room = chat.room_id if chat else self.state.lobby
        keys = react if react and self.on_reaction_of(chat) else []
        if react and not keys:
            text = fallback or text
        # Marked as coming from a program, so it can't pass as one of wrong-number's own questions
        head = "📣 **Message from a program on your computer**\n\n"
        if gone is not None:
            again = (f"`resume {gone.session_id}` opens it again here" if gone.session_id
                     else "`claude --resume` can open it in a terminal")
            woke = " It asked to wake that chat's Claude, so Claude hasn't seen it." if wake else ""
            head = (f"📣 **Message from a program on your computer** for **{render.plain(gone.name, 100)}**, "
                    f"a chat that has closed.{woke} {again}.\n\n")
        live = self.live.get(room)
        foot = "\n\n_A question above is still waiting for your answer._" if live and live.waiting else ""
        if not foot and gone is None and self.own_posts(chat):
            head = ""
        notice = not self.buzzes(chat, "question")
        event_id = ""
        for part in render.split_message(head + (render.close_fence(text) if foot else text) + foot):
            event_id = await self.t.send(room, part, notice=notice, keep=False)  # the program is told, and may try again
            if not event_id:
                raise RuntimeError("the chat server didn't take the message")
        if live:
            live.posted_in = live.turn_gen
        if keys and not await self._put_reactions(room, event_id, keys):
            keys = []
            if fallback:
                text = fallback  # the voice message and Claude get the words that are in the chat too
                await self.t.edit(room, event_id, render.split_message(head + text + foot)[-1], notice=notice)
        if notice:
            self.note_away(chat, "notified")  # quiet hours: the summary afterwards says it came
        if voice and self.buzzes(chat, "reply"):  # under a plain !mute the text above still buzzes
            if self.speaker is None:
                self._voice_notify_trouble("a notify asked for a voice message, but the voice extra isn't installed "
                                           "or voice_replies is off: sent the text alone")
            else:
                self._spawn(self._speak_notify(room, text))
        if wake and chat and not chat.closed and not self.closing:
            if wait_wake:
                await self._to_claude(self._live(chat), f"[notification] {text}", program=True)
            else:
                self._spawn(self._to_claude(self._live(chat), f"[notification] {text}", program=True))
        return {"room": room, "post": event_id, "reactions": keys}

    async def _speak_notify(self, room: str, text: str) -> None:
        """The voice message for ``notify --voice``, made like a spoken reply. The text is already in the chat."""
        from .speech import speakable

        spoken = await asyncio.to_thread(speakable, text)
        if not spoken:
            return
        path = self._outgoing(None, "message.ogg")
        try:
            seconds = await self.speaker.speak(spoken, path)
            event_id = await self.t.send_file(room, str(path), "", voice_seconds=seconds)
            self.remember(room, event_id, quotes.BOT, quotes.file_text("a voice message", path.name, transcript=text))
        except Exception:
            self._voice_notify_trouble("a notify's voice message couldn't be made: sent the text alone", exc_info=True)

    def _voice_notify_trouble(self, message: str, exc_info: bool = False) -> None:
        """Warn once that a notify's voice message was left out; after that only in the debug log."""
        if self._voice_notify_warned:
            log.debug(message, exc_info=exc_info)
            return
        self._voice_notify_warned = True
        log.warning(message, exc_info=exc_info)

    def _closed_chat(self, target: str) -> Chat | None:
        """A closed chat by room ID or name (the newest of that name), for a notify that came too late."""
        chat = self.state.chats.get(target)
        if chat is not None:
            return chat if chat.closed else None
        wanted = target.strip().casefold()
        named = [c for c in self.state.chats.values() if c.closed and c.name.casefold() == wanted]
        return named[-1] if named else None

    async def on_account_switch(self, who: str, signed_in: bool = True) -> None:
        """The computer's Claude sign-in changed (see accounts.py)."""
        self.usage = {}
        lobby = self.state.lobby
        if not signed_in:
            if lobby:
                await self.t.send(lobby, "⚠ Claude is signed out on this computer. Sign in again (`claude auth login`) "
                                  "and chats carry on.", notice=True)
            return
        if lobby:
            await self.t.send(lobby, f"Claude account changed to {render.plain(who, 120)}. Open chats move to it: "
                              "idle ones now, busy ones when they finish what they're doing.", notice=True)
        for live in self.live.values():
            if live.session and live.session.running:
                live.account_pending = True
        await self.apply_account_switch()

    async def apply_account_switch(self) -> None:
        """Restart chats waiting to move to a new Claude account or to a new effort level (!effort), once
        each is idle."""
        for live in list(self.live.values()):
            if not (live.account_pending or live.effort_pending):
                continue
            s = live.session
            if s is None or not s.running:
                live.account_pending = live.effort_pending = False
                continue
            if live.effort_pending and s.effort == live.chat.effort:
                live.effort_pending = False  # already started with it (a !restart meanwhile)
                if not live.account_pending:
                    continue
            if s.busy or live.waiting or live.activity.background_running():
                continue  # when this turn (and its background subagents) end
            if live.effort_pending and not live.account_pending and _tasks_running(live):
                continue  # a background command would be stopped with it
            account = live.account_pending
            live.account_pending = live.effort_pending = False
            await self._stop_session(live)
            if account:
                await self.t.send(live.chat.room_id, "Moved to the new Claude account. Your next message carries on "
                                  "this conversation there.", notice=True)
            else:
                await self.t.send(live.chat.room_id, f"Claude restarted with effort `{_effort_name(live.chat)}`. Your "
                                  "next message carries on the conversation.", notice=True)

    async def reap_idle(self) -> None:
        """Stop sessions that have been quiet for longer than idle_minutes."""
        limit = self.cfg.idle_minutes * 60
        if limit <= 0:
            return
        now = time.monotonic()
        for live in list(self.live.values()):
            s = live.session
            if (s and s.running and not s.busy and not live.waiting and not live.activity.background_running()
                    and now - s.last_active > limit):
                log.info("stopping idle chat %s", live.chat.name)
                await self._stop_session(live)

    def _touch(self, chat: Chat) -> None:
        """You used the chat: it starts counting towards close_idle_days again. Saved at most once a minute."""
        now = time.time()
        old, chat.last_used = chat.last_used, now
        if now - old > 60:
            self._save()

    def _last_used(self, chat: Chat) -> float:
        """When the chat was last used: your last message, or Claude's last work in a running session.
        Older chats (from before last_used was kept) go by their session file, else count from now."""
        t = chat.last_used
        live = self.live.get(chat.room_id)
        s = live.session if live else None
        if s and s.running:
            t = max(t, time.time() - (time.monotonic() - s.last_active))
        if t <= 0:
            path = _transcript(chat) if chat.session_id else None
            try:
                t = path.stat().st_mtime if path else 0.0
            except OSError:
                t = 0.0
            chat.last_used = t or time.time()
            t = chat.last_used
        return t

    def _in_use(self, chat: Chat) -> bool:
        """Working, waiting for your answer, or running background subagents: never closed for being idle."""
        live = self.live.get(chat.room_id)
        return live is not None and (self._engaged(live) or live.account_pending)

    @staticmethod
    def _engaged(live: Live) -> bool:
        """What a fresh start, a restart and a chat's own commands wait for, as they would cut it off."""
        s = live.session
        return bool((s and s.running and s.busy) or live.waiting or live.activity.background_running())

    async def close_idle(self, seconds: float, why: str) -> list[str]:
        """Close every open chat (not the lobby) unused for at least `seconds`. Returns their names."""
        def stale(c: Chat) -> bool:
            return (not c.closed and not c.resident and not self._in_use(c)
                    and time.time() - self._last_used(c) >= seconds)

        closed: list[Chat] = []
        for chat in [c for c in self.state.chats.values() if stale(c)]:
            # Closing others took awaits: you may have written here meanwhile, so look again right before.
            if stale(chat):
                await self._close(chat, leave=True, tell_lobby=False, archive=True, why=why)
                closed.append(chat)
        return [c.name for c in closed]

    async def close_stale(self) -> None:
        """The minute check: chats unused for close_idle_days, finished subagent chats after
        close_done_subagents_minutes. Both leave your chat list like a chat you closed."""
        days = self.cfg.close_idle_days
        if days and days > 0:
            names = await self.close_idle(days * 86400, f"Nobody used this chat for {_days(days)}. ")
            if names and self.state.lobby:
                ids = {c.name: c.session_id for c in self.state.chats.values()}
                shown = ", ".join(f"**{n}**" + (f" (`{ids[n]}`)" if ids.get(n) else "") for n in names)
                await self.t.send(self.state.lobby, f"Closed {len(names)} chat{'s' if len(names) != 1 else ''} "
                                  f"unused for {_days(days)}: {shown}. `resume SESSION-ID` opens one again.",
                                  notice=True, quiet=True)
        self.subchats.close_done(self.cfg.close_done_subagents_minutes)
        await self.leave_closed()

    # resident chats: always open, from [[resident]] in config.toml

    def residents(self) -> list[tuple[str, str, str]]:
        """(name, folder, fresh_daily) of each usable [[resident]] entry. A broken entry is logged and skipped."""
        found: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        entries = self.cfg.resident if isinstance(self.cfg.resident, list) else []
        for entry in entries:
            name = entry.get("name") if isinstance(entry, dict) else None
            folder = entry.get("folder") if isinstance(entry, dict) else None
            fresh = entry.get("fresh_daily", "") if isinstance(entry, dict) else ""
            if not isinstance(name, str) or not name.strip() or not isinstance(folder, str) or not folder.strip():
                log.warning("skipping a [[resident]] entry without a name and a folder: %r", entry)
                continue
            if not isinstance(fresh, str) or (fresh and _clock(fresh) is None):
                log.warning("resident %s: fresh_daily must be \"HH:MM\", not %r; ignored", name, fresh)
                fresh = ""
            if name.strip().casefold() in seen:
                continue
            seen.add(name.strip().casefold())
            found.append((name.strip(), os.path.expanduser(folder.strip()), fresh))
        return found

    async def keep_residents(self, now: float | None = None) -> None:
        """The minute check for resident chats: open any that is missing (at startup, or after it was closed),
        and start a fresh session in one whose fresh_daily time has passed today."""
        if not self.state.lobby or self.closing:
            return
        now = time.time() if now is None else now
        wanted = self.residents()
        names = {name.casefold() for name, _, _ in wanted}
        for chat in self.state.chats.values():
            if chat.resident and not chat.closed and chat.name.casefold() not in names:
                chat.resident = False  # taken out of config.toml: an ordinary chat from now on
                self._save()
                if chat.picture_file or chat.picture_stamp:  # with its usual picture again
                    chat.picture_file, chat.picture_stamp = "", 0.0
                    self._save()
                    await self.dress(chat.room_id, chat.name, chat)
        for name, folder, fresh in wanted:
            chat = self.state.find(name)
            if chat is None:
                await self._open_resident(name, folder, now)
                continue
            if not chat.resident:
                chat.resident = True  # an open chat with that name becomes the resident one
                chat.fresh_at = now
                self._save()
            await self._resident_look(chat, name)
            if fresh:
                await self._fresh_resident(chat, fresh, now)

    def _resident_picture(self, name: str) -> str:
        """The [[resident]] entry's own picture (a PNG), expanded; "" when it has none or the file is missing."""
        for entry in self.cfg.resident if isinstance(self.cfg.resident, list) else []:
            if isinstance(entry, dict) and str(entry.get("name", "")).strip().casefold() == name.casefold():
                picture = entry.get("picture", "")
                if not isinstance(picture, str) or not picture.strip():
                    return ""
                path = os.path.expanduser(picture.strip())
                if not os.path.isfile(path):
                    if self._picture_missing.get(name.casefold()) != path:  # said once, not every minute
                        self._picture_missing[name.casefold()] = path
                        log.warning("resident %s: no picture at %s; it keeps its usual one", name, path)
                    return ""
                self._picture_missing.pop(name.casefold(), None)
                return path
        self._picture_missing.pop(name.casefold(), None)
        return ""

    async def _resident_look(self, chat: Chat, name: str) -> None:
        """Gives a resident chat its own picture when [[resident]] names one (or a new one), once."""
        wanted = self._resident_picture(name)
        try:
            stamp = os.path.getmtime(wanted) if wanted else 0.0
        except OSError:
            stamp = 0.0
        if wanted == chat.picture_file and stamp == chat.picture_stamp:
            return
        chat.picture_file, chat.picture_stamp = wanted, stamp
        self._save()
        if not await self.dress(chat.room_id, chat.name, chat):
            chat.picture_stamp = -1.0  # not set (a failed upload, say): the next minute tries again
            self._save()

    async def _open_resident(self, name: str, folder: str, now: float) -> None:
        if not os.path.isdir(folder):
            await self._resident_problem(name, f"The always-open chat **{name}** can't open: the folder `{folder}` "
                                               "doesn't exist. Create it, or change `[[resident]]` in config.toml.")
            return
        try:
            room = await self._new_chat(name, folder, raise_errors=True, where=", which stays open")
        except LookupError as exc:
            await self._resident_problem(name, f"The always-open chat **{name}** can't open: {exc}")
            return
        chat = self.state.chats.get(room)
        if chat is not None:
            chat.resident = True
            chat.fresh_at = now  # it starts fresh: the next fresh_daily is tomorrow's
            self._save()
            await self._resident_look(chat, name)
        self._resident_said.pop(name.casefold(), None)

    async def _resident_problem(self, name: str, text: str) -> None:
        """Said once in the lobby, not every minute; said again only when the problem changes."""
        if self._resident_said.get(name.casefold()) == text:
            return
        self._resident_said[name.casefold()] = text
        log.warning("%s", text)
        await self.t.send(self.state.lobby, text, notice=True)

    def _resident_help(self, chat: Chat) -> str:
        """What the [[resident]] entry's `help` file says, for `!help` in that chat; "" without one."""
        for entry in self.cfg.resident if chat.resident and isinstance(self.cfg.resident, list) else []:
            if isinstance(entry, dict) and str(entry.get("name", "")).strip().casefold() == chat.name.casefold():
                path = entry.get("help", "")
                if not isinstance(path, str) or not path.strip():
                    return ""
                try:
                    with open(os.path.expanduser(path.strip()), encoding="utf-8", errors="replace") as fh:
                        return fh.read(HELP_CHARS).strip()
                except OSError as exc:
                    log.warning("resident %s: its help file can't be read: %s", chat.name, exc)
        return ""

    def own_commands(self, chat: Chat) -> dict[str, list[str]]:
        """The commands a resident chat has of its own: word -> the program it runs. Built-in ones win."""
        for entry in self.cfg.resident if chat.resident and isinstance(self.cfg.resident, list) else []:
            if isinstance(entry, dict) and str(entry.get("name", "")).strip().casefold() == chat.name.casefold():
                return {w: argv for w, argv in own_commands.commands_of(entry).items() if w not in chat_words()}
        return {}

    async def _own_command(self, live: Live, word: str, args: list[str], sent: float) -> None:
        """`!word` from the chat's own commands: now when the chat is idle, else as soon as it is (see
        apply_fresh). The program is told when you sent it, for one that counts back from then."""
        command = {"word": word, "args": args, "sent": sent, "after_fresh": live.fresh_pending}
        live.chat.own_pending.append(command)
        self._save()
        await self.apply_fresh(live)
        if any(c is command for c in live.own_pending):
            await self.t.send(live.chat.room_id, f"`!{word}` runs once this reply is done.", notice=True, quiet=True)

    async def _run_own(self, live: Live) -> bool:
        """Runs the first of the chat's own commands that wait, with its Claude stopped: messages sent meanwhile wait,
        and start Claude again after. False when it turned out it can't run now: nothing was done."""
        chat = live.chat
        async with live.life_lock:
            if self.closing or self._engaged(live) or self._next_step(live) != "own":
                return False
            command = live.own_pending[0]
            argv = self.own_commands(chat).get(command["word"])  # looked up now: the config may have changed since
            command["started"] = True  # saved before it runs: cut off by a restart, it may be half done, so the chat is
            self._save()               # told so (_left_over) and it isn't run a second time
            if live.session is not None:
                await self._stop_session(live, wait_for_start=False)
            had = await asyncio.to_thread(_transcript, chat) if chat.session_id else None
            await self._set_typing(live, True)
            running, cut_off = asyncio.current_task(), False
            self._own_running.add(running)
            try:
                said = f"`!{command['word']}` didn't run: it isn't one of this chat's commands any more."
                if argv is not None:
                    said = await own_commands.run([*argv, *command["args"]], chat.cwd, {
                        "WRONG_NUMBER_CHAT": chat.room_id, "WRONG_NUMBER_ASKED_AT": f"{command['sent']:.3f}",
                        "WRONG_NUMBER_FILES": str(self._files_folder() / self.files_folder_name(chat))},
                        stopping=lambda: self.closing)
            except own_commands.CutOff as exc:
                said, cut_off = str(exc), True
            except asyncio.CancelledError:  # stopped by wrong-number itself, as it stops: said while it still can be
                said = own_commands.cut_off(os.path.basename(argv[0]))
                try:
                    if await asyncio.wait_for(self.t.send(chat.room_id, said, notice=True, keep=False), STOP_CONFIRM / 2):
                        self._own_done(chat, command)
                except Exception:
                    log.warning("couldn't say that a command was cut off", exc_info=True)
                raise
            except Exception as exc:
                log.exception("running a chat's own command failed")
                said = f"⚠️ `!{command['word']}` couldn't be run: {render.plain(str(exc), 200)}."
            finally:
                self._own_running.discard(running)
                await self._set_typing(live, False)
            if not cut_off:
                self._own_done(chat, command)
            if had is not None and not had.exists():
                self._end_conversation(chat, gone=True)  # the program deleted it: a new one starts
            live.last_message = None  # not sent again by !retry: it may be what was just removed
            live.btw = []  # nor passed along with the next /btw
            self._save()
        if await self.t.send(chat.room_id, said, notice=True, keep=not cut_off) and cut_off:
            self._own_done(chat, command)
        return True

    def _own_done(self, chat: Chat, command: dict[str, Any]) -> None:
        """This command of the chat waits no longer. One that was cut off stays until the chat has heard of it: now, or
        after the restart (_left_over)."""
        chat.own_pending[:] = [c for c in chat.own_pending if c is not command]
        self._save()

    async def _fresh_resident(self, chat: Chat, fresh: str, now: float) -> None:
        """Once a day, after the fresh_daily time, the chat's next message starts a new conversation. A chat that is
        working or waiting for you is left until it isn't, so a fresh start never cuts anything off."""
        due = _due_today(fresh, now)
        if due is None or now < due or chat.fresh_at >= due or self._in_use(chat):
            return
        chat.fresh_at = now
        if await self._start_fresh(chat, FRESH_DAILY_NOTE) is None:
            chat.fresh_at = 0.0

    async def _start_fresh(self, chat: Chat, note: str, waited: bool = False) -> str | None:
        """Stop the chat's Claude and forget its session ID, so the next message starts a new conversation in the
        same folder. note, with {old} for the old ID, is posted when there was one. waited: the fresh start the chat
        was waiting for (fresh_pending), not made twice when another task has just made it. Returns that ID ("" when
        there was none), or None when the chat turned out to be in use: nothing was done."""
        live = self.live.get(chat.room_id)
        if live is None:
            chat.fresh_pending = False
            old = self._end_conversation(chat)
        else:
            # The ID is cleared before the lock is let go, so a message waiting on the lock starts the new
            # conversation. (Clearing it just after would work too while nothing awaits in between; this way it
            # doesn't depend on that.)
            async with live.life_lock:
                if self.closing or self._engaged(live):
                    return None
                if waited and not live.fresh_pending:
                    return ""
                chat.fresh_pending = live.restart_pending = False  # a fresh start restarts Claude too
                if live.session is not None:
                    await self._stop_session(live, wait_for_start=False)
                old = self._end_conversation(chat)
                live.btw = []  # side questions about the old conversation stay with it
        self._save()
        if old:
            await self.t.send(chat.room_id, note.format(old=old), notice=True, quiet=True)
        return old

    def _end_conversation(self, chat: Chat, gone: bool = False) -> str:
        """The chat's next message starts a new conversation, which may not read the files of the chats the old one
        came from. The folders the old one could read are remembered for a `resume` of it, unless it is gone (its
        transcript was deleted) or is another chat's (a fork not started yet). Returns its session ID."""
        old = chat.session_id
        if old and not gone and not chat.fork:
            chat.past = [*(p for p in _past(chat) if p["session"] != old),
                         {"session": old, "folders": self._conversation_folders([chat])}][-PAST_KEEP:]
        chat.session_id, chat.fork, chat.read_folders = "", False, []
        return old

    async def _fresh(self, live: Live) -> bool:
        """`!fresh` and `wrong-number fresh`: a new conversation in this chat, now when it is idle, else as soon as
        it is (see apply_fresh), so the reply under way is never cut off. True when it started now."""
        room = live.chat.room_id
        if not self._engaged(live):
            old = await self._start_fresh(live.chat, FRESH_NOTE)
            if old is not None:
                if not old:
                    await self.t.send(room, "Fresh session: your next message starts a new conversation.",
                                      notice=True, quiet=True)
                return True
        live.chat.fresh_pending = True
        self._save()  # a restart before then makes it start fresh after it
        await self.t.send(room, "Starting fresh once this reply is done.", notice=True, quiet=True)
        return False

    async def fresh_from_program(self, target: str, restart: bool = False) -> bool:
        """`wrong-number fresh`, or with restart `wrong-number restart`, run by Claude in its own chat (or with
        --chat). Mid-turn it only marks the chat, and the turn that asked ends as usual. True when it happened
        now. Raises LookupError for the lobby or a chat that isn't open."""
        if not target or target == self.state.lobby:
            raise LookupError(f"the lobby has no conversation to {'restart' if restart else 'start afresh'}. Run "
                              "it inside a chat, or name one with --chat")
        chat = self.state.find(target)
        if chat is None:
            raise LookupError(f"no open chat called {target!r}")
        live = self._live(chat)
        if not restart:
            return await self._fresh(live)
        if not self._engaged(live):
            await self._restart_now(live)
            return True
        live.restart_pending = True
        await self.t.send(chat.room_id, "Restarting Claude once this reply is done; the conversation carries on.",
                          notice=True, quiet=True)
        return False

    async def _restart_now(self, live: Live) -> None:
        live.restart_pending = False
        await self._stop_session(live)
        await self.t.send(live.chat.room_id, "Restarted. Your next message carries on the conversation.", notice=True)
        if self._next_step(live):
            self._spawn(self.apply_fresh(live))  # what waited for the reply that this cut off

    @staticmethod
    def _next_step(live: Live) -> str:
        """What waits in a chat to happen once it is idle: "own" (a command of its own), "fresh", "held" (messages
        for Claude), "restart", or "" for nothing. A command sent before `!fresh` runs before it, one sent after it
        runs after the messages sent meanwhile. A fresh start, which also stops Claude, wins over a restart."""
        own = live.own_pending
        if own and not (own[0].get("after_fresh") and (live.fresh_pending or live.held)):
            return "own"
        return "fresh" if live.fresh_pending else "held" if live.held else "restart" if live.restart_pending else ""

    async def apply_fresh(self, live: Live | None = None) -> None:
        """Run the chat's own commands, start the fresh conversations and restarts, and send the messages, that wait
        for a chat to be idle, in each chat (or just live) that is now, until it is busy again. Several tasks can be
        at this at once: each step looks again, holding the chat's life_lock, whether it is still wanted."""
        for each in [live] if live is not None else list(self.live.values()):
            went = True
            while (went and not self.closing and not each.chat.closed and not self._engaged(each)
                   and (step := self._next_step(each))):
                if step == "own":
                    went = await self._run_own(each)
                elif step == "fresh":
                    went = await self._start_fresh(each.chat, FRESH_NOTE, waited=True) is not None
                elif step == "held":
                    await self._send_held(each)
                    went = not each.held
                else:
                    await self._restart_now(each)

    def _left_over(self, chat: Chat) -> None:
        """At the start: what was under way or waiting in a chat when wrong-number last stopped, from state.json. What
        waits is done after the start (after_restart); what was cut off isn't done again, but the chat hears of it."""
        chat.fresh_pending = chat.fresh_pending is True and not chat.closed
        waiting = [c for c in (chat.own_pending if isinstance(chat.own_pending, list) else [])
                   if isinstance(c, dict) and isinstance(c.get("word"), str) and isinstance(c.get("args"), list)
                   and all(isinstance(a, str) for a in c["args"]) and isinstance(c.get("sent"), (int, float))]
        chat.own_pending = [c for c in waiting if not c.get("started") and not chat.closed]
        notes = [chat.cut_off] if isinstance(chat.cut_off, str) and chat.cut_off else []
        if chat.working is True:
            notes.append("wrong-number restarted while Claude was working, so this reply was cut off. Send your message "
                         "again" + (", or ask Claude to carry on." if chat.session_id and not chat.fresh_pending else "."))
        if isinstance(chat.on_way, int) and chat.on_way > 0:
            notes.append("wrong-number restarted before Claude got " + (
                "the last message here. Send it again." if chat.on_way == 1
                else f"the last {chat.on_way} messages here. Send them again."))
        chat.working, chat.on_way = False, 0
        notes += [f"`!{render.plain(c['word'], 40)}` was running when wrong-number stopped, so it may be half done. Send "
                  "it again if it still needs doing." for c in waiting if c.get("started")]
        chat.cut_off = "" if chat.closed else "\n\n".join(notes)

    async def after_restart(self) -> None:
        """Once at the start: tell each chat what the stop of wrong-number cut off, and do what waited there."""
        for chat in self.state.open_chats():
            if chat.cut_off or chat.fresh_pending or chat.own_pending:  # working and on_way are in cut_off by now
                live = self._live(chat)
                await self._tell_cut_off(live)
                self._spawn(self.apply_fresh(live))

    async def _tell_cut_off(self, live: Live) -> None:
        text, live.chat.cut_off = live.chat.cut_off, ""  # taken first, so it is said once
        if text:
            self.note_away(live.chat, "error")
            await self.t.send(live.chat.room_id, text, notice=not self.buzzes(live.chat, "question"))
            self._save()

    async def shutdown(self) -> None:
        self.closing = True  # a `notify --wake` arriving now posts its message but starts no claude
        self.trust.end_all()
        self.subchats.shutdown()  # what is still unposted there is noted after the restart (restore)
        # A claude still being started for a lobby message is let finish starting, so it is stopped below
        # like the others: cut off halfway, its process could be left behind (and Python 3.11 and 3.12 can hang
        # cancelling a program that is still starting)
        if self._starting:
            await asyncio.wait(list(self._starting), timeout=STOP_CONFIRM)
        for task in self._own_running:
            task.cancel()  # a chat's own command: it can take 15 minutes, and the chat is told now that it was cut off
        if self._own_running:
            await asyncio.wait(list(self._own_running), timeout=STOP_CONFIRM)
        # All at once: one after another could outlast the service manager's stop timeout
        await asyncio.gather(*(self._stop_session(live, everything=True) for live in list(self.live.values())),
                             return_exceptions=True)

    # lobby

    async def _lobby(self, text: str) -> None:
        text, words, first = lobby_words(text)
        if not words:
            return
        cmd, args = words[0].casefold().lstrip("/!"), words[1:]
        if await self.lobby_more(cmd, args):
            return
        if cmd == "new":
            await self._lobby_new(args, first)
        elif cmd == "recent" and not args:
            await self.t.send(self.state.lobby, await self._recent_text(), notice=True)
        elif cmd == "resume" and args and args[0].isascii() and args[0].isdigit():
            n = int(args[0])
            if not self._recent:
                await self.t.send(self.state.lobby, "Send `recent` first, then `resume N` with a number from it.",
                                  notice=True)
            elif not 1 <= n <= len(self._recent):
                await self.t.send(self.state.lobby, f"Pick a number from 1 to {len(self._recent)} from `recent`.",
                                  notice=True)
            else:
                sid, cwd, title = self._recent[n - 1]
                await self._resume(sid, args[1:], cwd, self._unique_name(title, "") if title else "")
        elif cmd == "resume" and args:
            sid = args[0]
            try:
                sid = str(uuid.UUID(sid))
            except ValueError:
                await self.t.send(self.state.lobby, f"`{sid}` isn't a session ID. They look like `123e4567-e89b-12d3-a456-426614174000`.", notice=True)
                return
            await self._resume(sid, args[1:])
        elif cmd == "usage":
            await self.t.send(self.state.lobby, self.usage_text(), notice=True)
        elif cmd in ("list", "ls", "chats"):
            await self.t.send(self.state.lobby, self._list_text(), notice=True)
        elif cmd == "find":
            await self.t.send(self.state.lobby, await search.find(self, text.split(None, 1)[1] if len(words) > 1 else ""),
                              notice=True)
        elif cmd == "screen":
            await screenshot.post(self, self.state.lobby, args)
        elif cmd == "clear" and not args:
            await self._clear_lobby()
        elif cmd == "close" and [a.casefold() for a in args] in (["idle"], ["all", "idle"]):
            names = await self.close_idle(3600, "Closed from the lobby with `close idle`. ")
            subs = self.subchats.close_done(0, everything=True)
            ended = await self.mirrors.close_ended() if self.mirrors is not None else 0
            msg = (f"Closed {len(names)} chat{'s' if len(names) != 1 else ''} unused for an hour or more: "
                   + ", ".join(f"**{n}**" for n in names) + "." if names
                   else "No chat has been unused for an hour.")
            if subs:
                msg += f" Also closing {subs} finished subagent chat{'s' if subs != 1 else ''}."
            if ended:
                msg += f" Closed {ended} mirror chat{'s' if ended != 1 else ''} whose session stopped."
            await self.t.send(self.state.lobby, msg, notice=True)
        elif cmd == "close" and args:
            chat = self.state.find(" ".join(args))
            if not chat:
                await self.t.send(self.state.lobby, f"No open chat called {' '.join(args)!r}.", notice=True)
                return
            await self._close(chat, leave=True, tell_lobby=False, archive=True)
            await self.t.send(self.state.lobby, f"Closed **{chat.name}**.", notice=True)
        elif cmd == "fresh":
            await self.t.send(self.state.lobby, "`!fresh` works in a chat: it starts a new conversation there. The "
                              "lobby has none of its own.", notice=True)
        elif cmd and cmd not in LOBBY_COMMANDS:
            near = near_commands(cmd, LOBBY_COMMANDS)
            rest = text.split(None, 1)[1] if len(near) == 1 and len(words) > 1 else ""
            guess = (f"Did you mean {render.code_line(f'{near[0]} {rest}', 70)}?" if rest
                     else f"Did you mean {_or_list([f'`{n}`' for n in near])}?" if near
                     else f"{render.code_line(cmd, 40)} isn't a command here.")
            await self.t.send(self.state.lobby, f"{guess} `help` lists everything.", notice=True)
        else:
            await self.t.send(self.state.lobby, LOBBY_HELP, notice=True)

    async def _lobby_name(self, name: str) -> str | None:
        """A chat name typed in the lobby, cleaned like every other name. None (after saying why): not allowed."""
        name = re.sub(r"[\x00-\x1f\x7f]", " ", name).strip()
        if name.startswith("-"):
            await self.t.send(self.state.lobby, "A chat name can't start with a dash. Pick another name.", notice=True)
            return None
        return name[:100].strip()

    async def _lobby_new(self, args: list[str], first: str = "") -> None:
        """`new NAME [in FOLDER][: MESSAGE]`. A bare folder name is looked up; the lobby is told which folder
        was picked, and an unclear one is refused rather than run in the home folder."""
        lobby = self.state.lobby
        name, cwd = _split_in(args)
        where = ""
        if cwd is not None:
            folder = places.fix_case(cwd)  # None: _new_chat says it doesn't exist
            if folder is not None and folder != os.path.expanduser(cwd):
                where = f" in `{places.short(folder)}`"
                cwd = folder
        else:
            name, word = _split_in_any(args)
            if word:
                found = places.resolve_folder(self.cfg, word)
                shown = _code(word, 60)
                if found.path:
                    cwd = found.path
                    where = f" in `{places.short(found.path)}`"
                elif found.candidates:
                    picks = " or ".join(f"`{places.short(p)}`" for p in found.candidates)
                    head = (f"More than one folder is called `{shown}`: {picks}." if found.ambiguous
                            else f"No folder called `{shown}`. Did you mean {picks}?")
                    await self.t.send(lobby, f"{head} Send `new {_code(name, 60) or 'NAME'} in "
                                      f"{places.short(found.candidates[0])}` with the folder you want. If "
                                      f"`in {shown}` is part of the chat's name, put the name in quotes.", notice=True)
                    return
                else:
                    name = " ".join(args).strip()
                    where = (f" in `{places.short(self.cfg.cwd)}` (no folder called `{shown}`, so `in {shown}` "
                             "is part of the name)")
        name = await self._lobby_name(name)
        if name is None:
            return
        room = await self._new_chat(name or self._next_name(), cwd, where=where, auto_name=not name,
                                    then=", working on your message" if first else "")
        if room and first:
            chat = self.state.chats[room]
            self.feed(room).add("you", first)
            await self.t.send(room, f"**You, from the lobby:** {render.plain(first, 4000)}", notice=True, quiet=True)

            async def start() -> None:
                async with self._inbox.setdefault(room, asyncio.Lock()):
                    if not chat.closed:
                        live = self._live(chat)
                        live.last_message = (first, False)  # for !retry, as a message sent in the chat
                        await self._to_claude(live, first, arrived=self._moment())

            task = asyncio.create_task(start())
            self._tasks.add(task)
            self._starting.add(task)
            task.add_done_callback(self._tasks.discard)
            task.add_done_callback(self._starting.discard)

    async def _resume(self, sid: str, args: list[str], cwd: str | None = None, default_name: str = "") -> None:
        """Open a chat on a saved session: a copy when it still runs on the computer."""
        name, typed = _split_in(args)
        cwd = typed or cwd or find_session_cwd(sid)
        if not cwd:
            await self.t.send(self.state.lobby, f"I can't find session `{sid}` on this computer. Add `in FOLDER` if it ran somewhere I don't know.", notice=True)
            return
        name = await self._lobby_name(name)
        if name is None:
            return
        running = self.mirrors is not None and await self.mirrors.is_running(sid, cwd)
        # An unstarted copy (!fork) holds the ID only until its first message, so it doesn't stand for the
        # session itself. While the session runs on the computer, a second chat would only be another copy.
        open_chat = next((c for c in self.state.open_chats()
                          if c.session_id == sid and (running or not self._fork_pending(c))), None)
        if open_chat is not None:
            await self.t.send(self.state.lobby, f"Session `{sid}` is already open in **{open_chat.name}**. "
                              "Use that chat.", notice=True)
            return
        if running:
            await self.t.send(self.state.lobby, f"Session `{sid}` is still running on the computer, so the "
                              "new chat carries on as a copy (the two continue separately).", notice=True)
        # The closed chats of this conversation, and chats that had it before a fresh start: its Claude may read the
        # files sent in them, as before
        chats = list(self.state.chats.values())
        folders = self._conversation_folders([c for c in chats if c.session_id == sid])
        folders += [f for c in chats for p in _past(c) if p["session"] == sid for f in p["folders"]]
        await self._new_chat(name or default_name or f"Resumed {sid[:8]}", cwd, session_id=sid, fork=running,
                             read_folders=list(dict.fromkeys(folders))[:20])

    @staticmethod
    def _conversation_folders(chats: list[Chat]) -> list[str]:
        """The files folders of these chats and of the chats they carried on from: a fork or resume of a
        conversation may read the files sent earlier in it. Never another conversation's."""
        names: list[str] = []
        for chat in chats:
            own = [chat_files_folder(chat)] if isinstance(chat.files_folder, str) and chat.files_folder else []
            for name in own + (chat.read_folders if isinstance(chat.read_folders, list) else []):
                if name not in names:
                    names.append(name)
        return names[:20]

    def _fork_pending(self, chat: Chat) -> bool:
        """A !fork copy (or a resume of a running session) not started yet: its session ID is still the one it
        copies from, until its first message gives it its own."""
        live = self.live.get(chat.room_id)
        return chat.fork and not (live and live.session)

    async def _recent_text(self) -> str:
        """The `recent` list, numbered for `resume N`."""
        projects = Path.home() / ".claude" / "projects"
        found = await asyncio.to_thread(places.recent_sessions, projects)
        sessions_dir = self.mirrors.sessions if self.mirrors is not None else registry.sessions_dir()
        running = await asyncio.to_thread(registry.running_ids, sessions_dir)
        self._recent = [(r.session_id, r.cwd, r.title) for r in found]
        if not found:
            return "No saved Claude sessions on this computer yet."
        chats: dict[str, Chat] = {}
        for chat in sorted(self.state.chats.values(), key=lambda c: not c.closed):  # an open chat wins
            live = self.live.get(chat.room_id)
            sid = (live.session.session_id if live and live.session else "") or chat.session_id
            if sid and not self._fork_pending(chat):
                chats[sid] = chat
        lines = ["**Recent Claude sessions**"]
        now = time.time()
        for i, r in enumerate(found, 1):
            chat = chats.get(r.session_id)
            if chat is not None and not chat.closed:
                note = f"open in **{render.plain(chat.name, 60)}**"
            elif r.session_id in running:
                note = "running on the computer"
            elif chat is not None:
                note = f"closed chat **{render.plain(chat.name, 60)}**"
            else:
                note = ""
            title = render.plain(r.title, 80) or "(no title yet)"
            lines.append(f"{i}. {title} · `{_code(places.short(r.cwd), 200)}` · {places.ago(r.modified, now)}"
                         + (f" ({note})" if note else ""))
        lines.append("Send `resume N` to open one. A session still running on the computer opens as a copy.")
        return "\n".join(lines)

    async def _new_chat(self, name: str, cwd: str | None, session_id: str = "", *, raise_errors: bool = False,
                        where: str = "", fork: bool = False, then: str = "",
                        auto_name: bool = False, read_folders: list[str] | None = None) -> str:
        """Open a chat. Returns its room ID ("" when it couldn't be opened)."""
        folder = os.path.expanduser(cwd) if cwd else self.cfg.cwd

        async def fail(msg: str) -> str:
            if raise_errors:
                raise LookupError(msg)
            await self.t.send(self.state.lobby, msg, notice=True)
            return ""

        if not os.path.isdir(folder):
            return await fail(f"The folder `{folder}` doesn't exist.")
        if self.state.find(name):
            return await fail(f"There is already a chat called **{name}**.")
        try:
            room = await self.t.create_room(name, topic=f"Claude in {folder}")
        except Exception as exc:
            log.exception("creating a room failed")
            return await fail(f"I couldn't open the chat: {exc}")
        self.state.chats[room] = Chat(room_id=room, name=name, cwd=folder, session_id=session_id,
                                         fork=fork, last_used=time.time(), name_auto=auto_name,
                                         read_folders=list(read_folders or []))
        self._save()
        await self.dress(room, name, self.state.chats[room])
        await self._greet(room)
        await self.t.send(self.state.lobby, f"Opened **{name}**{where}{then}. Look for it in your chat list.", notice=True)
        return room

    # the terminal side of a chat (wrong-number open)

    async def open_from_terminal(self, name: str, cwd: str, chat: str = "") -> dict[str, Any]:
        """Open (or join) a chat for `wrong-number open`. Returns its room and name."""
        if chat:
            found = self.state.find(chat)
            if found is None:
                raise LookupError(f"no open chat called {chat!r}")
            return {"room": found.room_id, "name": found.name, "cwd": found.cwd}
        # The control port takes any text, so the folder is checked here: it must exist, and a chat in the
        # whole computer's root folder is refused (your home folder is fine).
        folder = os.path.realpath(os.path.expanduser(cwd)) if cwd.strip() else ""
        if not folder or not os.path.isdir(folder):
            raise LookupError(f"the folder {cwd!r} doesn't exist" if cwd.strip() else "no folder given")
        if os.path.dirname(folder) == folder:
            raise LookupError(f"a chat can't work in {folder}, the top of the whole disk. Pick a folder inside it")
        name = self._unique_name(name or os.path.basename(folder.rstrip("/\\")) or self._next_name(), "")
        room = await self._new_chat(name, folder, raise_errors=True, where=" from the computer")
        return {"room": room, "name": name, "cwd": self.state.chats[room].cwd}

    async def from_terminal(self, room_id: str, text: str) -> None:
        """A line typed in `wrong-number open`: shown in the chat, then handled as your message."""
        chat = self.state.chats.get(room_id)
        if chat is None or chat.closed:
            raise LookupError("that chat is closed")
        text = text.strip()
        if not text:
            return
        self.feed(room_id).add("terminal", text)
        # quiet: your own words don't bury a waiting question
        await self.t.send(room_id, f"💻 **You, on the computer:** {render.plain(text, 4000)}", notice=True, quiet=True)
        await self.on_message(room_id, self.cfg.owner, text, origin="terminal")

    def feed(self, room_id: str) -> "Feed":
        f = self.feeds.get(room_id)
        if f is None:
            f = self.feeds[room_id] = Feed()
        return f

    async def _greet(self, room: str) -> None:
        chat = self.state.chats[room]
        what = "Carrying on session" if chat.session_id else "New session"
        await self.t.send(room, f"{what} in `{chat.cwd}`. Send a message to start. `!help` lists the chat commands.", notice=True)

    def _list_text(self) -> str:
        chats = self.state.open_chats()
        if not chats:
            return "No open chats. Send `new NAME` to open one."
        lines = ["**Open chats**"]
        for chat in chats:
            always = ", always open" if chat.resident else ""
            lines.append(f"- **{chat.name}**: {self._status(self.live.get(chat.room_id))}, `{chat.cwd}`{always}")
        return "\n".join(lines)

    @staticmethod
    def _status(live: Live | None) -> str:
        s = live.session if live else None
        if live and live.waiting:
            return "waiting for your answer"
        if s and s.running and s.busy:
            return "working"
        if s and s.running:
            return "idle"
        return "asleep"

    def _files_folder(self) -> Path:
        folder = self.cfg.files
        try:
            saved.make_dir(folder)
        except OSError:
            log.warning("could not create %s", folder)
        return folder

    def files_folder_name(self, chat: Chat) -> str:
        """The name of the chat's own folder in the files folder: files sent in the chat are saved
        there, and only its own Claude may read them without asking. Chosen once, then kept."""
        had = chat.files_folder
        name = chat_files_folder(chat)
        if name != had:
            self._save()
        return name

    def _next_name(self) -> str:
        n = len(self.state.chats) + 1
        while self.state.find(f"Chat {n}"):
            n += 1
        return f"Chat {n}"

    # chats

    def _live(self, chat: Chat) -> Live:
        live = self.live.get(chat.room_id)
        if live is None:
            live = self.live[chat.room_id] = Live(chat)
            live.activity.count = max(0, int(chat.subagents or 0)) if isinstance(chat.subagents, int) else 0
        return live

    async def _chat_command(self, live: Live, cmd: str, args: list[str] | None = None) -> None:
        args = args or []
        room = live.chat.room_id
        if await self.notify_command(live, cmd, args):
            return
        if cmd == "stop":
            answered = live.waiting
            on_its_way = bool(live.coming or live.held)
            live.stopped_at = live.user_stopped_at = self._moment()
            _stop_reply(live)
            if live.session and live.session.running and live.session.busy:
                self._note_work(live, working=False)  # you don't wait for this reply any more
                await live.session.interrupt()
                await self.t.send(room, "Stopping.", notice=True)
            elif on_its_way and not answered:
                await self.t.send(room, "Stopping.", notice=True)  # _send_held says which message didn't go
            elif not answered:
                await self.t.send(room, "Nothing is running.", notice=True)
            if live.held:
                self._spawn(self._send_held(live))  # the ones waiting for a fresh start are dropped now
        elif cmd == "fresh":
            await self._fresh(live)
        elif cmd == "restart":
            await self._restart_now(live)
        elif cmd == "status":
            s = live.session
            sid = (s.session_id if s else live.chat.session_id) or "not started yet"
            trusted = self.trust.status(room)
            await self.t.send(room, f"`{live.chat.cwd}`, session `{sid}`, {self._status(live)}.\n"
                              + "\n".join(x for x in (self.notify_line(live.chat), self.steps_line(live.chat), trusted) if x), notice=True)
        elif cmd == "close":
            await self._close(live.chat, leave=True, tell_lobby=True, archive=True)
        elif cmd == "agents" and args and args[0].casefold() == "close":
            closed, running, posting = self.subchats.close_finished(room)
            msg = (f"Closing {closed} subagent chat{'s' if closed != 1 else ''}." if closed
                   else "No finished subagent chats to close.")
            if running:
                msg += f" {running} still running stay{'s' if running == 1 else ''} open."
            if posting:
                msg += (f" {posting} finished but still posting {'its' if posting == 1 else 'their'} report "
                        f"stay{'s' if posting == 1 else ''} open for now.")
            await self.t.send(room, msg, notice=True)
        elif cmd == "agents":
            await self.t.send(room, live.activity.agent_list(), notice=True)
        elif cmd == "agent" and len(args) == 2 and args[0].isdigit() and args[1].casefold() == "stop":
            agent = live.activity.find(int(args[0]))
            if agent is None:
                await self.t.send(room, "Use `!agent N stop` with a number from `!agents`.", notice=True)
            else:
                await self.stop_agent(live, agent, room)
        elif cmd == "agent":
            # isdigit() alone takes "²", which int() refuses
            detail = (live.activity.agent_detail(int(args[0]))
                      if args and args[0].isascii() and args[0].isdigit() else None)
            if detail is None:
                await self.t.send(room, "Use `!agent N` with a number from `!agents`.", notice=True)
            else:
                head, body = detail
                await self._send_long(live, head, body, "subagent-report.md")
        elif cmd == "model":
            if not args:
                current = live.chat.model or self.cfg.model or "Claude Code's default"
                await self.t.send(room, f"Model: `{current}`.", notice=True)
                return
            shown = args[0]
            if live.session and live.session.running:
                try:
                    answer = await live.session.set_model(args[0])
                except (ValueError, asyncio.TimeoutError, OSError) as exc:
                    await self.t.send(room, f"Claude didn't switch model: {str(exc) or 'no answer'}. Still on the old one.", notice=True)
                    return
                shown = answer.get("model") or shown
            live.chat.model = args[0]
            self._save()
            await self.t.send(room, f"Model is now `{shown}` for this chat.", notice=True)
        elif cmd == "mode":
            if not args:
                await self.t.send(room, f"Permission mode: `{live.chat.mode or self.cfg.permission_mode}`.", notice=True)
                return
            mode = next((m for m in MODES if m.casefold() == args[0].casefold()), None)
            if mode is None:
                await self.t.send(room, "Modes: " + ", ".join(f"`{m}`" for m in MODES) + ".", notice=True)
                return
            if live.session and live.session.running:
                try:
                    await live.session.set_mode(mode)
                except (ValueError, asyncio.TimeoutError, OSError) as exc:
                    await self.t.send(room, f"Claude didn't switch mode: {str(exc) or 'no answer'}. Still in the old one.", notice=True)
                    return
            live.chat.mode = mode
            self._save()
            await self.t.send(room, f"Permission mode is now `{mode}` for this chat.", notice=True)
        elif cmd == "voice":
            await self._voice_command(live, args)
        elif cmd == "effort":
            await self._effort_command(live, args)
        elif cmd == "mcp":
            await self._mcp_command(live, args)
        elif cmd == "usage":
            await self.t.send(room, self.usage_text(), notice=True)
        elif cmd == "context":
            await self._context_command(live)
        elif cmd in ("fork", "new"):
            await self._chat_spinoff(live, cmd, " ".join(args))
        elif cmd == "trust":
            await self.trust.command(live, args)
        elif cmd == "screen":
            await screenshot.post(self, room, args)
        elif cmd == "diff":
            await self._diff(live)
        elif cmd == "retry":
            await self._retry(live)
        elif cmd == "get":
            await self._get(live, args)
        else:
            trusted = self.trust.status(room)
            own = ", ".join(f"`!{w}`" for w in self.own_commands(live.chat))
            if about := self._resident_help(live.chat):
                await self.t.send(room, about, notice=True)
            await self.t.send(room, CHAT_HELP + (f"\n**This chat's own**: {own}" if own else "") + "\n\n"
                              + "\n".join(x for x in (self.notify_line(live.chat), self.steps_line(live.chat), trusted) if x), notice=True)

    async def _voice_command(self, live: Live, args: list[str]) -> None:
        """`!voice` shows, `!voice on` / `!voice off` sets whether every reply in this chat is also spoken."""
        room, chat = live.chat.room_id, live.chat
        word = args[0].casefold() if args else ""
        if args and (word not in ("on", "off") or len(args) > 1):
            await self.t.send(room, "Use `!voice on` or `!voice off`.", notice=True)
            return
        if not args:
            if chat.voice and not self.cfg.voice_replies:
                now = "On, but replies can't be spoken: `voice_replies = false` in `config.toml`."
            elif chat.voice and self.speaker is None:
                now = ("On, but replies can't be spoken: the voice extra isn't installed. Reinstall with it: "
                       f"`{render.voice_install_command()}`")
            elif chat.voice:
                now = "Replies here are also spoken until `!voice off`."
            else:
                now = "Replies are spoken only after a voice message. `!voice on` speaks every reply."
            await self.t.send(room, now, notice=True)
            return
        if word == "off":
            chat.voice = False
            self._save()
            await self.t.send(room, "Replies are spoken only after a voice message again.", notice=True)
            return
        if not self.cfg.voice_replies:
            await self.t.send(room, "Spoken replies are turned off on this computer (`voice_replies = false` in "
                              "`config.toml`), so `!voice on` would do nothing.", notice=True)
            return
        if self.speaker is None:
            await self.t.send(room, "Spoken replies aren't set up on this computer. Reinstall with the voice extra: "
                              f"`{render.voice_install_command()}`", notice=True)
            return
        chat.voice = True
        self._save()
        await self.t.send(room, "Replies here are also spoken until `!voice off`.", notice=True)

    async def stop_agent(self, live: Live, agent: Subagent, room: str) -> None:
        """Stop one subagent or background task (`!agent N stop`, or `!stop` in its own chat), posting the outcome
        in room. The CLI answers a stop_task request with success even for an ID it doesn't know, so it counts as
        stopped only when the task's own end event comes."""
        n, s = agent.number, live.session
        if not agent.running:
            await self.t.send(room, f"{n} isn't running any more ({agent.status}).", notice=True)
            return
        if not agent.task_id:
            await self.t.send(room, f"Claude gave no task ID for {n}, so it can't be stopped on its own. `!stop` in "
                              "its chat interrupts everything.", notice=True)
            return
        if s is None or not s.running:
            await self.t.send(room, "Claude isn't running in this chat, so nothing is.", notice=True)
            return
        try:
            await s.stop_task(agent.task_id)
        except (ValueError, asyncio.TimeoutError, OSError) as exc:
            await self.t.send(room, f"Claude didn't stop {n}: {render.plain(str(exc), 200) or 'no answer'}.", notice=True)
            return
        self._spawn(self._confirm_stopped(live, agent, room, s))

    async def _confirm_stopped(self, live: Live, agent: Subagent, room: str, s: ClaudeSession) -> None:
        end = time.monotonic() + STOP_CONFIRM
        while agent.running and time.monotonic() < end and live.session is s:
            await asyncio.sleep(0.2)
        what = f"{agent.number}. {render.plain(agent.kind, 40)}: {render.plain(agent.description, 100)}"
        if not agent.running:
            ended = "." if agent.status == "stopped" else f" (it had ended: {agent.status})."
            await self.t.send(room, f"■ Stopped {what}{ended}", notice=True)
        elif live.session is not s:
            await self.t.send(room, f"Claude stopped in this chat, and {agent.number} with it.", notice=True)
        else:
            await self.t.send(room, f"Not stopped: Claude took the stop for {what}, but it hasn't ended after "
                              f"{STOP_CONFIRM} s, so it may still be running. `!stop` in its chat interrupts "
                              "everything.", notice=True)

    async def _effort_command(self, live: Live, args: list[str]) -> None:
        room = live.chat.room_id
        if not args:
            await self.t.send(room, f"Effort: `{_effort_name(live.chat)}`.", notice=True)
            return
        level = args[0].casefold()
        if level in ("default", "off"):
            level = ""
        elif level not in EFFORTS:
            await self.t.send(room, "Effort levels: " + ", ".join(f"`{e}`" for e in EFFORTS)
                              + ", or `default` for Claude Code's own.", notice=True)
            return
        live.chat.effort = level
        self._save()
        shown = _effort_name(live.chat)
        s = live.session
        if s is None or not s.running or s.effort == level:
            live.effort_pending = False
            await self.t.send(room, f"Effort is now `{shown}` for this chat.", notice=True)
        elif s.busy or live.waiting or live.activity.background_running() or _tasks_running(live):
            # Claude Code takes the effort only when it starts: restart once it has finished what it is doing
            live.effort_pending = True
            await self.t.send(room, f"Effort is now `{shown}` for this chat. Claude restarts with it when it has "
                              "finished what it's doing; the conversation carries on.", notice=True)
        else:
            live.effort_pending = False
            await self._stop_session(live)
            await self.t.send(room, f"Effort is now `{shown}` for this chat. Your next message carries on the "
                              "conversation with it.", notice=True)

    async def _mcp_command(self, live: Live, args: list[str]) -> None:
        """!mcp: each MCP server's name, status and transport, never its config (URLs, commands, env, tokens)."""
        room = live.chat.room_id
        s = live.session
        if s is None or not s.running:
            await self.t.send(room, "Claude isn't running in this chat right now. Send a message, then `!mcp` again.",
                              notice=True)
            return
        name = ""
        if args:
            if args[0].casefold() != "reconnect" or len(args) < 2:
                await self.t.send(room, "Use `!mcp` to list the MCP servers, or `!mcp reconnect NAME` with a name "
                                  "from that list.", notice=True)
                return
            name = " ".join(args[1:])
            try:
                await s.mcp_reconnect(name)
            except ValueError as exc:
                # Only "Server not found" is passed on: other errors can name the server's address or command
                why = str(exc)
                why = render.plain(why, 200) if why.startswith("Server not found") else "`!mcp` shows its status."
                await self.t.send(room, f"Claude couldn't reconnect {render.plain(name, 80)}. {why}", notice=True)
                return
            except (asyncio.TimeoutError, OSError):
                await self.t.send(room, f"Claude gave no answer about reconnecting {render.plain(name, 80)}.",
                                  notice=True)
                return
        try:
            servers, pending = await s.mcp_status()
        except (ValueError, asyncio.TimeoutError, OSError) as exc:
            await self.t.send(room, f"Claude didn't say: {render.plain(str(exc), 200) or 'no answer'}.", notice=True)
            return
        if name:
            found = next((x for x in servers if x.get("name") == name), None)
            status = render.plain(str(found.get("status") or "unknown"), 30) if found else "not listed any more"
            await self.t.send(room, f"Reconnected {render.plain(name, 80)}: now {status}.", notice=True)
            return
        await self.t.send(room, _mcp_text(servers, pending), notice=True)

    async def _context_command(self, live: Live) -> None:
        """!context: how full the context is, by category, asked of the CLI now (no model call)."""
        s, room = live.session, live.chat.room_id
        try:
            usage = await s.context_usage() if s and s.running else {}
        except (ValueError, asyncio.TimeoutError, OSError) as exc:
            await self.t.send(room, f"Claude didn't say how full its context is: {str(exc) or 'no answer'}.",
                              notice=True)
            return
        if not (s and s.running):
            await self.t.send(room, "Claude isn't running in this chat. Send a message first.", notice=True)
            return
        if context.percent(usage) is None:
            await self.t.send(room, "Claude answered, but without the figures: this version of Claude Code may not "
                              "report its context.", notice=True)
            return
        cost = context.cost_part(self.cfg, s)
        await self.t.send(room, context.breakdown(usage, f"The last turn cost {cost[3:]}." if cost else ""),
                          notice=True)

    async def _retry(self, live: Live) -> None:
        """`!retry`: your last message goes to Claude again."""
        room = live.chat.room_id
        if live.last_message is None:
            await self.t.send(room, "There's no earlier message of yours here to send again.", notice=True)
            return
        if live.waiting or (live.session is not None and live.session.running and live.session.busy):
            await self.t.send(room, "Claude is working on a turn. `!stop` it first, then `!retry`.", notice=True)
            return
        text, voice = live.last_message
        shown = text if isinstance(text, str) else "your file"
        await self.t.send(room, f"Sending again: {render.plain(shown, 80)}", notice=True, quiet=True)
        await self._to_claude(live, text, voice=voice, arrived=self._moment())

    async def _diff(self, live: Live) -> None:
        """`!diff`: what changed in the chat's folder, from git."""
        room = live.chat.room_id
        cwd = Path(live.chat.cwd).expanduser()
        limit = min(self.cfg.max_file_mb, 10) * 1024 * 1024
        result = await asyncio.to_thread(_git_changes, cwd, limit)
        if isinstance(result, str):
            await self.t.send(room, result, notice=True)
            return
        status, stat, diff, cut = result
        if not status.strip():
            await self.t.send(room, f"No changes in {render.code_line(str(cwd))}.", notice=True)
            return
        lines = [render.one_line(ln) for ln in status.splitlines()]
        shown = lines[:DIFF_LINES] + ([f"... and {len(lines) - DIFF_LINES} more"] if len(lines) > DIFF_LINES else [])
        text = "**Changes in this folder**\n" + render.code_block("\n".join(shown))
        if stat.strip():
            sl = [render.one_line(ln) for ln in stat.splitlines()]
            if len(sl) > DIFF_LINES:
                sl = sl[:DIFF_LINES - 1] + sl[-1:]
            text += "\n" + render.code_block("\n".join(sl))
        if cut:
            text += "\nThe diff is cut short, because it is very large."
        await self.t.send(room, render.cut_text(text, 6000))
        if diff.strip():
            path = self._outgoing(live, "changes.diff")
            await asyncio.to_thread(write_new, path, diff.encode("utf-8", "replace"))
            await self.t.send_file(room, str(path), "The full diff of tracked files")

    async def _get(self, live: Live, args: list[str]) -> None:
        """`!get PATH`: a file from this computer to the phone. Secret-looking files need `--force`."""
        room = live.chat.room_id
        force = bool(args) and args[0].casefold() == "--force"
        raw = " ".join(args[1:] if force else args).strip()
        if not raw:
            await self.t.send(room, "Use `!get PATH`, a path in this chat's folder or a full one.", notice=True)
            return
        shown = render.code_line(raw, 100)
        base = Path(live.chat.cwd).expanduser()
        given = Path(raw).expanduser()
        given = given if given.is_absolute() else base / given
        try:
            real = await asyncio.to_thread(given.resolve)
        except (OSError, RuntimeError) as exc:
            await self.t.send(room, f"I can't read {shown}: {render.plain(str(exc), 200)}.", notice=True)
            return
        why = None if force else secret_reason(given, real)
        if why:
            # Whole and exact, so it can be copied; when it can't be shown like that, say what to send
            again = (render.inline_code(f"!get --force {raw}") if len(raw) <= 1000 and render.reveal(raw) == raw
                     else "`!get --force` and then the same path")
            await self.t.send(room, f"I didn't send {shown}: {why}. If you do want it, send {again}.", notice=True)
            return
        try:
            st = await asyncio.to_thread(real.stat)
        except OSError:
            await self.t.send(room, f"No file at {shown}.", notice=True)
            return
        import stat as stat_mod

        if stat_mod.S_ISDIR(st.st_mode):
            await self.t.send(room, f"{shown} is a folder. Send a file.", notice=True)
            return
        if not stat_mod.S_ISREG(st.st_mode):
            await self.t.send(room, f"{shown} isn't a regular file.", notice=True)
            return
        try:
            await self.post_file(room, str(real), now=True)
        except (OSError, PermissionError, LookupError, RuntimeError) as exc:
            await self.t.send(room, f"I didn't send {shown}: {render.plain(str(exc), 200)}.", notice=True)
    async def _chat_spinoff(self, live: Live, cmd: str, name: str) -> None:
        """!fork NAME: a new chat on a copy of this chat's conversation. !new NAME: a fresh chat in its folder."""
        room, chat = live.chat.room_id, live.chat
        sid = ""
        if cmd == "fork":
            sid = (live.session.session_id if live.session else "") or chat.session_id
            if not sid:
                await self.t.send(room, "There is no conversation here to copy yet. Send a message first, or use "
                                  "`!new NAME` for a fresh chat in this folder.", notice=True)
                return
        default = f"{chat.name} fork" if cmd == "fork" else self._next_name()
        auto = not name.strip() and cmd == "new"  # a bare `!new` opens "Chat N", which gets a title
        name = self._unique_name(name.strip() or default, "")
        try:
            new_room = await self._new_chat(name, chat.cwd, session_id=sid, fork=bool(sid), raise_errors=True,
                                            where=f" from **{chat.name}**", auto_name=auto,
                                            read_folders=self._conversation_folders([chat]) if sid else None)
        except LookupError as exc:
            await self.t.send(room, str(exc), notice=True)
            return
        if sid:
            # A copy keeps this chat's settings: model, effort (one still waiting for the turn to end too, as it
            # is already the chat's), permission mode, buzz, mute, steps and voice
            copy = self.state.chats[new_room]
            copy.model, copy.effort, copy.mode = chat.model, chat.effort, chat.mode
            copy.buzz, copy.mute, copy.voice = chat.buzz, chat.mute, chat.voice
            copy.steps, copy.steps_end = chat.steps, chat.steps_end
            self._save()
        if sid:
            await self.t.send(room, f"Opened **{name}**: a copy of this conversation that carries on separately. "
                              "Look for it in your chat list.", notice=True)
        else:
            await self.t.send(room, f"Opened **{name}** in `{places.short(chat.cwd)}`. Look for it in your chat list.", notice=True)

    async def _send_long(self, live: Live, head: str, body: str, filename: str) -> None:
        """Send a heading and text. Long text goes as a file, with the start shown."""
        room = live.chat.room_id
        if len(body) <= 6000:
            await self.t.send(room, f"{head}\n\n{body}")
            return
        path = self._outgoing(live, filename)
        await asyncio.to_thread(write_new, path, body.encode("utf-8"))
        await self.t.send(room, f"{head}\n\n{render.cut_text(body, 1500)}\n\n[The full text is in the attached file]")
        await self.t.send_file(room, str(path))

    def _outgoing(self, live: Live | None, name: str) -> Path:
        from datetime import datetime

        folder = saved.make_dir(self._files_folder() / "outgoing")
        path = folder / f"{datetime.now():%Y-%m-%d %H%M%S} {uuid.uuid4().hex[:6]} {name}"
        saved.record(path)
        return path

    def prune_files(self) -> int:
        """Delete saved and generated files older than files_keep_days (saved.py). Returns how many."""
        from .config import config_dir

        root = self.cfg.files.resolve()
        if not root.is_dir() or config_dir().resolve().is_relative_to(root):
            return 0  # never prune a folder that holds the settings
        return saved.prune(root, list(self.state.chats.values()), self.cfg.files_keep_days)

    async def _to_claude(self, live: Live, text: str | list[dict[str, Any]], voice: bool = False,
                         arrived: float | None = None, program: bool = False, words: str = "") -> None:
        """Hand something to Claude, after what is already waiting to go there. arrived: when it came (None: now).
        program: it comes from a program (notify --wake), not from you. words: yours alone, for the chat's title, when
        text has notes for Claude around them."""
        if live.chat.closed:
            return
        # The one it was counted as while it was being read (_in_turn), if it was
        message = next((m for m in live.coming if m.arrived == arrived and m not in live.held), None)
        message = message or Message(self._moment() if arrived is None else arrived)
        message.content, message.voice = text, voice
        message.program, message.words, message.came = program, words, arrived
        live.held.append(message)
        self._note_work(live)
        if live.chat.cut_off:
            await self._tell_cut_off(live)  # before the answer to this, when it comes before after_restart does
        if self._next_step(live) != "held":
            await self.apply_fresh(live)  # something waits that goes first: now, if Claude has stopped meanwhile
        if live.held and not live.fresh_pending:
            await self._send_held(live)
        elif live.held and live.held[0] is message:  # said once, not for each
            await self.t.send(live.chat.room_id, "That opens the new conversation, once Claude is done here.",
                              notice=True, quiet=True)

    async def _send_held(self, live: Live) -> None:
        """Hand Claude the messages waiting for it, in order. One taken off the list is sent or reported here, so none
        goes twice or is dropped without a word. After `!fresh` they wait for the new conversation."""
        async with live.life_lock:
            started_for = None
            while live.held:
                if self.closing or live.chat.closed or self.live.get(live.chat.room_id) is not live:
                    return  # after the restart, or as it closes, the chat hears that these didn't reach Claude
                message = live.held[0]
                text = message.content
                if message.arrived < live.user_stopped_at:
                    # Sent before !stop, but its turn came after (queued behind a start or a download)
                    live.held.pop(0)
                    preview = text if isinstance(text, str) else "your file"
                    await self.t.send(live.chat.room_id, f"Not sent to Claude, because you sent !stop after it: {render.plain(preview, 80)}", notice=True)
                    live.coming.discard(message)
                    self._note_work(live)
                    continue
                if live.fresh_pending:
                    return  # apply_fresh calls this again after the fresh start
                try:
                    if (live.session is None or not live.session.running) and started_for is not message:
                        started_for = message  # once: a Claude that stops as soon as it starts is reported below
                        await self._start_session(live)
                        continue  # that can take a while, so look again whether it should still go
                    # From here nothing waits until the session counts as busy, so a !stop comes either before this
                    # (and the message isn't sent) or after it (and interrupts the turn)
                    live.held.pop(0)
                    live.coming.discard(message)
                    self._note_work(live, working=True)
                    # A spoken reply only when your latest message was a voice message. A program's message leaves
                    # that alone while Claude works on yours
                    if not (message.program and live.session is not None and live.session.busy):
                        live.voice_turn = message.voice
                    if live.chat.name_auto and not live.first_text and not message.program:
                        live.first_text = message.words or (text if isinstance(text, str) else "")
                    if live.session is None:
                        raise BrokenPipeError("the Claude process has stopped")
                    await live.session.send(self.timed(live, text, message.came))
                except OSError as exc:  # includes BrokenPipeError and a missing command
                    if live.held and live.held[0] is message:
                        live.held.pop(0)
                        live.coming.discard(message)
                    await self._not_reached(live, text, exc)
                    self._note_work(live, working=False)

    async def _not_reached(self, live: Live, text: str | list[dict[str, Any]], exc: OSError) -> None:
        """A message couldn't be handed to Claude: tidy up after its process and say so. Called with live.life_lock
        held."""
        log.error("sending to claude failed", exc_info=exc)
        failed = live.session
        if failed is not None and failed.proc is not None and not failed.running and not failed.retired:
            await self._session_died(live)  # it died: its ended() says how
        elif failed is not None:
            # It can't take messages but still counts as running: let go of it (the note below says
            # why) and tidy up as after a crash, so its subagents stop with it
            failed.retired = True
            await self._session_died(live)
            self._spawn(failed.stop())  # don't leave a process behind that nothing tracks
        else:
            live.session = None
        if live.session is None:
            await self._set_typing(live, False)
        live.voice_turn = False
        # !retry sends live.last_message: offered only when that is this very text (not a poll or a
        # notification, which never become last_message)
        again = (" Send `!retry` to send your message again." if live.last_message is not None
                 and live.last_message[0] is text else "")
        await self.t.send(live.chat.room_id, f"Couldn't reach Claude: {exc}.{again}", notice=True)

    async def side_question(self, live: Live, question: str, event_id: str = "", room: str = "",
                            about: Any = None) -> None:
        """`/btw QUESTION`: Claude Code's side question. Sent as a control request, so it works while a turn
        runs or a question waits, never answers that question and never joins the queue. The answer is
        posted as a reply to your message. room: where to answer (a subagent chat); about: that subagent's
        SubRoom, named in the question so Claude knows which one it is about. A sleeping chat is woken."""
        room = room or live.chat.room_id
        sub = room != live.chat.room_id

        async def say(text: str, notice: bool = True) -> None:
            first = True
            for part in render.split_message(text):
                await self.t.send(room, part, notice=notice, reply_to=event_id if first else "")
                first = False

        if not question:
            await say("Ask it like `/btw what was that file called?`. Claude answers from what it knows of this "
                      "chat, without tools, and the answer doesn't go into the conversation.")
            return
        asked = question
        if about is not None:
            asked = (f"(This side question is about your subagent {about.number}, {about.kind}: "
                     f"{json.dumps(about.description, ensure_ascii=False)}.) {question}")
        live.asking_side += 1
        try:
            session = await self._wake_for_side(live)
            # Taken now, not before the wait above: a fresh start meanwhile has put an empty list in its place. The
            # answer goes into this same list, so one that comes in around a fresh start isn't passed on after it
            earlier = live.btw
            history = [{"question": h["question"][:BTW_TEXT], "response": h["response"][:BTW_TEXT]}
                       for h in earlier[-BTW_KEEP:]]
            answer = await session.side_question(asked, history, timeout=BTW_TIMEOUT)
        except ValueError as exc:
            why = str(exc)
            if "busy" in why.casefold():
                await say("Claude is still answering another side question. Ask again in a moment.")
            else:
                await say(f"Claude couldn't answer that side question: {render.plain(why, 300)}.")
            return
        except asyncio.TimeoutError:
            await say(f"No side answer came within {BTW_TIMEOUT} s, so I stopped waiting. The chat carries on as "
                      "before.")
            return
        except LookupError:
            await say("This chat is closed.")
            return
        except OSError as exc:  # the process stopped, or couldn't start
            log.info("side question failed: %s", exc)
            await say("Claude stopped before it answered. Ask again.")
            return
        finally:
            live.asking_side -= 1
        if not answer or not answer.strip():
            await say("Claude gave no answer to that.")
            return
        earlier.append({"question": asked, "response": answer})
        del earlier[:-BTW_KEEP]
        await say(f"💬 **Side answer** (not part of the conversation)\n\n{answer.strip()}",
                  notice=sub or self.reply_notice(live))

    async def _wake_for_side(self, live: Live) -> ClaudeSession:
        """The chat's running Claude, started (resumed) when it is asleep."""
        async with live.life_lock:
            if live.chat.closed or self.live.get(live.chat.room_id) is not live:
                raise LookupError("the chat is closed")
            if live.session is None or not live.session.running:
                await self._start_session(live)
            return live.session

    async def _start_session(self, live: Live) -> None:
        """Start (resume) the chat's Claude. Called with live.life_lock held. Raises OSError when it can't start.

        Lock order: a chat's life_lock, then _start_lock. Under _start_lock nothing waits for another chat's
        life_lock (its holder may be waiting for _start_lock). The process is spawned under _start_lock, so two
        chats starting at once can't both slip past max_running."""
        if live.session is not None and not live.session.running:
            await self._session_died(live)  # it died and its reader hasn't said so yet (a helper holds its output)
        async with self._start_lock:
            await self._make_room_for_one(live)
            live.session = self._new_session(live)
            try:
                await live.session.start()
            except OSError:
                live.session = None
                raise

    async def _make_room_for_one(self, starting: Live) -> None:
        running = [l for l in self.live.values() if l is not starting and l.session and l.session.running]
        if len(running) < max(1, self.cfg.max_running):
            return
        # A chat whose life_lock is held is starting, sending or stopping: not idle
        idle = [l for l in running if not l.session.busy and not l.waiting and not l.activity.background_running()
                and not l.life_lock.locked() and not l.asking_side]
        if idle:
            oldest = min(idle, key=lambda l: l.session.last_active)
            log.info("max_running reached, putting %s to sleep", oldest.chat.name)
            # Its session runs, so no start of it is in progress: no need to wait for its life_lock (see above)
            await self._stop_session(oldest, wait_for_start=False)
        else:
            log.info("max_running reached but every chat is busy; starting one more")

    def _new_session(self, live: Live) -> ClaudeSession:
        room = live.chat.room_id
        me: list[ClaudeSession] = []

        def current() -> bool:
            return bool(me) and live.session is me[0]

        async def text(t: str) -> None:
            if not current():
                return  # a process that is being stopped
            # Text closes the current progress message; later steps start a new one below.
            # Under the progress lock, so a progress message still being sent lands above it.
            async with live.progress_lock:
                if live.progress_event and live.activity.has_progress():
                    await self._write_progress(live, live.progress_event, live.activity.render(segment_end=True))
                live.activity.new_segment()
                live.segment += 1
                live.progress_event = ""
            if QUIET.fullmatch(t):
                if live.posted_in == live.turn_gen:
                    live.hushed = True
                    return
                t = "OK."  # nothing was posted: you never get silence for an answer
            if live.polls and await self._poll_reply(live, t):
                return
            live.turn_text.append(t)
            notice = self.reply_notice(live)
            for part in render.split_message(t):
                await self.t.send(room, part, notice=notice)

        async def tool(name: str, tool_input: dict[str, Any]) -> None:
            pass  # shown through the progress message (raw events)

        async def raw(event: dict[str, Any]) -> None:
            if event.get("type") == "rate_limit_event":
                self.usage = event.get("rate_limit_info") or self.usage
                return
            if event.get("type") == "system" and event.get("subtype") == "status" and event.get("permissionMode"):
                # The CLI changed mode itself (leaving plan mode): remember it for restarts.
                if (live.chat.mode or self.cfg.permission_mode) != event["permissionMode"]:
                    live.chat.mode = event["permissionMode"]
                    self._save()
            if not current():
                return
            if event.get("type") == "system" and event.get("subtype") == "init":
                await self._note_mcp(live, event.get("mcp_servers"))
            if event.get("type") == "system" and event.get("subtype") == "compact_boundary":
                if live.chat.context_warned:
                    live.chat.context_warned = False
                    self._save()
                if self.cfg.compact_note:
                    await self.t.send(room, context.compact_note(event), notice=True)
            if event.get("type") == "user" and event.get("isReplay") and live.polls:
                # The CLI took one of our messages: if it is a poll, Claude's next text is its vote
                body = (event.get("message") or {}).get("content")
                for p in live.polls:
                    if not p.taken and body == p.message:
                        p.taken = True
                        break
            changed = live.activity.feed(event)
            if live.activity.count != live.chat.subagents:
                live.chat.subagents = live.activity.count
                self._save()
            self.subchats.feed(live, event)  # each subagent's own chat
            while live.activity.finished_in_background:
                agent = live.activity.finished_in_background.pop(0)
                if agent.announced:
                    continue
                agent.announced = True
                n = live.activity.number_of(agent)
                await self.t.send(room, f"{agent.line()}\nFinished in the background. `!agent {n}` shows its report.", notice=True)
            if live.effort_pending and event.get("type") == "system" and event.get("subtype") in (
                    "task_updated", "task_notification"):
                self._spawn(self.apply_account_switch())  # a background task ended: restart with the new effort
            if self._next_step(live) and event.get("type") == "system" and event.get("subtype") in (
                    "task_updated", "task_notification"):
                self._spawn(self.apply_fresh(live))  # a background subagent ended: start fresh once idle
            # Between turns (a background subagent finishing) there is no message to update.
            if changed and self.shows_steps(live.chat) and current() and live.session and live.session.busy:
                self._schedule_progress(live)

        async def permission(name: str, tool_input: dict[str, Any], req: dict[str, Any]) -> Decision:
            asked_at = self._moment()
            if not current():
                return Decision(False, "The chat was stopped.")
            return await self._ask_permission(live, name, tool_input, asked_at, current,
                                              suggestions=req.get("permission_suggestions"))

        async def busy(on: bool) -> None:
            if current():  # when it stops by itself, once that has been reported (ended)
                self._note_work(live, working=on)
            if on:
                # Synchronous, before any await, so a turn ending at the same moment
                # has already taken its snapshot.
                live.turn_gen += 1
                live.activity.reset_turn()
                live.progress_event = ""
                live.turn_text = []
                live.hushed = False
                live.waited = 0.0
            ending = not on and current()  # decided now: a stop during the await below doesn't cancel it
            if ending:
                # Every message sent was taken and answered, so a taken poll gets no vote now. One not sent yet
                # (waiting behind a start) stays.
                live.polls[:] = [p for p in live.polls if not p.taken]
            if ending:
                end = self._turn_snapshot(live)
            if current():
                await self._set_typing(live, on)
            if ending:
                await self._end_turn(live, end)
                if live.account_pending or live.effort_pending:
                    self._spawn(self.apply_account_switch())
                if self._next_step(live):
                    self._spawn(self.apply_fresh(live))

        async def session_id(sid: str) -> None:
            if live.chat.session_id != sid or live.chat.fork:
                live.chat.session_id = sid
                live.chat.fork = False  # the copy has its own ID now
                self._save()

        async def ended(code: int | None, stderr: str) -> None:
            if me[0].retired:
                return  # stopped on purpose
            if current():
                await self._session_died(live)
                if live.session is None:  # not a newer one started meanwhile, whose typing goes on
                    await self._set_typing(live, False)
            # else a message came after it died (a helper held its output, so this comes late) and started a new
            # one, which tidied up after this one first (_start_session): only the report is left.
            if not live.chat.closed:
                msg = f"Claude stopped (exit code {code}). Your next message starts it again."
                if stderr:
                    msg += "\n\n" + render.code_block(stderr[-1500:])
                self.note_away(live.chat, "error")
                await self.t.send(room, msg, notice=not self.buzzes(live.chat, "question"))
                if live.session is None:
                    self._note_work(live, working=False)
                if self._next_step(live):
                    self._spawn(self.apply_fresh(live))  # what waited for the reply that never came

        async def error(detail: str) -> None:
            self.note_away(live.chat, "error")
            await self.t.send(room, f"Claude reported an error: {detail[:2000]}", notice=True)

        # Files the owner sends in this chat are saved in its own folder, so Claude may read them
        # without asking. Not the whole files folder: other chats' files and screenshots stay out.
        own_files = self._files_folder() / self.files_folder_name(live.chat)
        try:
            saved.make_dir(own_files)
        except OSError:
            log.warning("could not create %s", own_files)
        # A fork or resume may also read the files sent earlier in its conversation, in those chats' folders
        earlier: list[str] = []
        for name in live.chat.read_folders if isinstance(live.chat.read_folders, list) else []:
            if (isinstance(name, str) and name and safe_name(name) == name and name.casefold() != "outgoing"
                    and name != own_files.name and (self._files_folder() / name).is_dir()):
                earlier += ["--add-dir", str(self._files_folder() / name)]
        handlers = Handlers(text=text, tool=tool, permission=permission, busy=busy,
                            session_id=session_id, ended=ended, error=error, raw=raw)
        session = self.session_factory(
            handlers,
            cwd=live.chat.cwd,
            command=self.cfg.claude_command,
            session_id=live.chat.session_id,
            name="" if live.chat.name_auto else live.chat.name,  # "Chat N" would be written as the session's title
            permission_mode=live.chat.mode or self.cfg.permission_mode,
            model=live.chat.model or self.cfg.model,
            effort=live.chat.effort,
            extra_args=["--add-dir", str(own_files)] + earlier + (["--fork-session"] if live.chat.fork else [])
            + list(self.cfg.extra_args),
            env={"WRONG_NUMBER_CHAT": room, "WRONGNUMBER_CHAT": room},  # and the name before 0.1.1
        )
        session.fetch_context = self.cfg.show_context or self.cfg.context_warn_percent > 0
        me.append(session)
        return session

    async def _note_mcp(self, live: Live, servers: Any) -> None:
        """When Claude starts: one notice naming the MCP servers that failed or need signing in, so a missing
        connector isn't a mystery. Said again only when that list changes."""
        bad = frozenset()
        if isinstance(servers, list):
            bad = frozenset((str(x.get("name") or "?"), str(x.get("status")))
                            for x in servers if isinstance(x, dict) and x.get("status") in MCP_BAD)
        if bad == live.mcp_noted:
            return
        live.mcp_noted = bad
        if bad:
            names = ", ".join(f"{render.plain(n, 80)} ({st})" for n, st in sorted(bad))
            await self.t.send(live.chat.room_id, f"⚠ Not working in this chat: {names}. Claude can't use their "
                              "tools. `!mcp` shows every MCP server.", notice=True, quiet=True)

    async def _ask(self, live: Live, prompt: str, reactions: tuple[str, ...] = ("👍", "👎"), kind: str = "permission",
                   poll: tuple[str, list[str]] | None = None) -> str:
        """poll: (question, answers) to also post as a poll, whose vote answers like a tapped number."""
        fut: asyncio.Future | None = None
        event_id = ""
        poll_id = ""
        answered = False
        asked = 0.0
        mark = "■ No longer waiting."
        try:
            await self._set_typing(live, False)
            event_id = await self.t.send(live.chat.room_id, prompt, notice=not self.buzzes(live.chat, "question"),
                                         keep=False)  # it is answered no, so it must not turn up later
            if not event_id:
                raise RuntimeError("the question couldn't be sent to the chat")
            self.note_away(live.chat, "asked")  # for the summary after quiet hours
            # Only now, so a message sent before the question appeared isn't taken as
            # the answer, but before adding reactions, so an early tap counts.
            fut = asyncio.get_running_loop().create_future()
            live.reply = fut
            live.prompt_event = event_id if isinstance(event_id, str) else ""
            live.prompt_keys = reactions
            live.prompt_kind = kind
            live.prompt_at, live.prompt_clock = self._moment(), time.time()
            live.prompt_text = prompt
            live.prompt_buried = False
            asked = live.prompt_at
            why = self._tampering(live)  # changed before it was up (while it, or its files, were being sent)
            if why is not None:
                await self._refuse(live, why)
            if live.prompt_event:
                for key in reactions:  # ready-made reactions to tap
                    if fut.done():
                        break
                    try:
                        await self.t.react(live.chat.room_id, live.prompt_event, key)
                    except Exception:
                        log.debug("adding a reaction failed", exc_info=True)
            send_poll = getattr(self.t, "send_poll", None)
            if poll is not None and send_poll is not None and not fut.done():
                try:
                    poll_id = await send_poll(live.chat.room_id, *poll) or ""
                except Exception:
                    log.debug("posting the question's poll failed", exc_info=True)
                if poll_id and live.reply is fut:
                    live.prompt_poll = poll_id
                    live.prompt_files.add(poll_id)  # changing or deleting it while the question waits answers no
            result = await fut
            answered = True
            event_id = live.prompt_event or event_id  # it may have been asked again lower down
            live.last_prompt = (event_id, prompt)
            return result
        except Tampered as exc:
            mark = exc.mark
            event_id = live.prompt_event or event_id
            raise
        finally:
            if fut is not None and asked:
                live.waited += time.monotonic() - asked  # a long wait for you doesn't make a long turn
            if fut is not None and live.reply is fut:
                live.reply = None
            if poll_id:
                if live.prompt_poll == poll_id:
                    live.prompt_poll = ""
                end_poll = getattr(self.t, "end_poll", None)
                if end_poll is not None:
                    self._spawn(end_poll(live.chat.room_id, poll_id,
                                         "Answered." if answered else "No longer waiting."))
            if event_id and not answered:
                # Withdrawn or stopped: say so on the question, so it doesn't look open
                self._spawn(self._mark_prompt(live, event_id, prompt, mark))
            if live.session and live.session.running and live.session.busy:
                await self._set_typing(live, True)

    async def _mark_prompt(self, live: Live, event_id: str, prompt: str, mark: str) -> None:
        """Note the outcome on an answered or withdrawn question."""
        if not event_id or not isinstance(event_id, str):
            return
        try:
            if not await self.t.edit(live.chat.room_id, event_id, f"{prompt}\n\n**{mark}**", notice=False):
                # Too long to edit: a quiet reply to it says so (it comes last, so nothing is "below" it)
                await self.t.send(live.chat.room_id, f"**{mark.replace(' below', '')}**", notice=True, quiet=True,
                                  reply_to=event_id)
        except Exception:
            log.debug("marking a question failed", exc_info=True)

    async def _ask_permission(self, live: Live, name: str, tool_input: dict[str, Any],
                              asked_at: float = 0.0, current: Callable[[], bool] = lambda: True,
                              suggestions: Any = None) -> Decision:
        async with live.ask_lock:
            if not current():
                return Decision(False, "The chat was stopped.")
            if asked_at and asked_at <= live.stopped_at:
                return Decision(False, "The user stopped this.")
            live.prompt_files = set()
            live.prompt_gap = False
            try:
                return await self._ask_permission_locked(live, name, tool_input, suggestions)
            except Tampered as exc:
                if exc.note == GAP_NOTE:
                    return Decision(False, "wrong-number may have missed changes to the question shown to the user, "
                                    "so it was refused. Ask again if it is still needed.")
                return Decision(False, "The question shown to the user was changed by someone else after it was "
                                "asked, so it was refused. Ask again if it is still needed.")
            except Stopped:
                return Decision(False, "The user stopped this.")

    async def _ask_permission_locked(self, live: Live, name: str, tool_input: dict[str, Any],
                                     suggestions: Any = None) -> Decision:
        if name == "AskUserQuestion":
            questions = tool_input.get("questions") or []
            answers: dict[str, str] = {}
            for i, q in enumerate(questions):
                options = len(q.get("options") or [])
                keys = tuple(render.NUMBER_EMOJI[:options]) if 0 < options <= 9 and not q.get("multiSelect") else ()
                poll = None
                if self.cfg.question_polls and 2 <= options <= polls.MAX_ANSWERS and not q.get("multiSelect"):
                    # A vote sends one response per tap, so a multiple-choice poll would answer at the first tap
                    labels = [render.one_line(o.get("label", "")) or str(n)  # a poll shows its text as it is
                              for n, o in enumerate(q.get("options") or [], 1)]
                    poll = (render.one_line(q.get("question", "") or "Claude's question", 300), labels)
                reply = await self._ask(live, render.question_prompt(q, i, len(questions)), keys, kind="question",
                                        poll=poll)
                answer = render.parse_question_reply(q, reply)
                answers[q.get("question", str(i))] = answer
                self._spawn(self._mark_prompt(live, *live.last_prompt, f"→ {render.plain(answer, 200)}"))
            return Decision(True, updated_input={**tool_input, "answers": answers})
        if live.always and name != "ExitPlanMode":
            return Decision(True)
        if self.trust.allows(live.chat.room_id, name, tool_input) and await self.trust.record(live, name, tool_input):
            return Decision(True)
        diff = None
        stem = render.plain(Path(str(tool_input.get("file_path") or "change")).name, 60).replace("\\", "")
        if name in ("Edit", "Write", "MultiEdit"):
            diff = await asyncio.to_thread(render.edit_diff, name, tool_input)  # big edits are slow to diff
            big = await asyncio.to_thread(render.big_edit_text, name, tool_input)
            if big is not None:
                await self._attach(live, f"{stem} old and new.txt", big, f"Full old and new text for {stem}")
            elif len(diff) > 1500:
                # Too long to read in the prompt: attach the whole change as a file first.
                await self._attach(live, f"{stem}.diff" if name != "Write" else f"new {stem}", diff,
                                   f"Full {'change to' if name != 'Write' else 'new content of'} {stem}")
        command = render.shell_command(name, tool_input)
        if command is not None and render.command_view(command)[1]:
            await self._attach(live, "command.ps1.txt" if name == "PowerShell" else "command.sh.txt", command,
                               "The full command")
        full = render.full_input_text(name, tool_input)
        if full is not None:
            await self._attach(live, "plan.md" if name == "ExitPlanMode" else f"{render.plain(name, 40)} input.json".replace("\\", ""),
                               full, "The full plan" if name == "ExitPlanMode" else "The whole request")
        kind = "plan" if name == "ExitPlanMode" else "permission"
        remember = render.safe_suggestions(name, suggestions, tool_input)  # the CLI's "don't ask again", made safe
        prompt = render.permission_prompt(name, tool_input, diff, render.describe_suggestions(remember))
        reply = await self._ask(live, prompt, ("👍", "👎", "🔁") if remember else ("👍", "👎"), kind=kind)
        verdict, reason = render.parse_permission_reply(reply, this=bool(remember))
        if verdict == "always" and name == "ExitPlanMode":
            verdict = "yes"  # approving a plan never turns on yes-to-everything
        marks = {"yes": "→ Allowed", "always": "→ Allowed, and everything else in this chat until it restarts",
                 "this": "→ Allowed, and not asked again for this", "no": "→ Denied"}
        if verdict == "no" and reason:
            marks["no"] = "→ Denied: your reply went to Claude as the reason"  # say how a "yes but ..." was read
        self._spawn(self._mark_prompt(live, *live.last_prompt, marks[verdict]))
        if verdict == "always":
            live.always = True
        if verdict == "this":
            return Decision(True, updated_permissions=remember)
        if verdict in ("yes", "always"):
            if name == "ExitPlanMode" and (live.chat.mode or self.cfg.permission_mode) == "plan":
                live.chat.mode = "default"  # the plan is approved: don't come back in plan mode
                self._save()
            return Decision(True)
        return Decision(False, f"The user said no: {reason}" if reason else "The user said no.")

    async def _attach(self, live: Live, filename: str, text: str, caption: str, now: bool = False) -> str:
        """A file with a question that is about to be asked, or, when nothing may buzz, a message that offers it.
        Returns the event ID, "" when it wasn't sent."""
        if not now and not self.buzzes(live.chat, "question"):
            event_id = await self.offer_file(live, filename, text, caption)
            if event_id:
                live.prompt_files.add(event_id)
                return event_id
        path = self._outgoing(live, filename)
        await asyncio.to_thread(write_new, path, text.encode("utf-8"))
        event_id = await self.t.send_file(live.chat.room_id, str(path), caption)
        if isinstance(event_id, str) and event_id:
            live.prompt_files.add(event_id)  # changing it while the question waits answers no
        return event_id

    def _schedule_progress(self, live: Live) -> None:
        """Update the progress message now, or within 2 seconds if it changed just now."""
        if live.progress_task and not live.progress_task.done():
            live.progress_dirty = True  # picked up when the pending update finishes
            return
        live.progress_dirty = False
        wait = max(0.0, 2.0 - (time.monotonic() - live.progress_at)) if live.progress_event else 0.0
        gen = live.turn_gen

        async def later() -> str:
            await asyncio.sleep(wait)
            async with live.progress_lock:
                if gen != live.turn_gen or not live.activity.has_progress():
                    return ""  # the turn this was for is over
                if not live.progress_event and not self.shows_steps(live.chat):
                    return ""  # hidden meanwhile
                live.progress_writing = True
                try:
                    segment = live.segment
                    text = live.activity.render()
                    if live.progress_event:
                        return await self._write_progress(live, live.progress_event, text)
                    event_id = await self._write_progress(live, "", text)
                    if gen == live.turn_gen and segment == live.segment:
                        live.progress_event = event_id
                    return event_id
                finally:
                    live.progress_writing = False

        def again(task: asyncio.Task) -> None:
            # Steps that came in while this update was being sent get their own update
            if live.progress_dirty and gen == live.turn_gen and not task.cancelled():
                live.progress_dirty = False
                self._schedule_progress(live)

        live.progress_task = asyncio.create_task(later())
        live.progress_task.add_done_callback(again)

    async def _write_progress(self, live: Live, event_id: str, text: str) -> str:
        """Edit the progress message, or send it when there is none. Returns its event ID."""
        live.progress_at = time.monotonic()
        try:
            if event_id:
                if await self.t.edit(live.chat.room_id, event_id, text):
                    return event_id
                # Too big to edit (or the edit failed): post it as a new message instead
            # Progress lines are one-line steps that can't pass for a question: they don't bury one
            return await self.t.send(live.chat.room_id, text, notice=True, quiet=True, keep=False) or ""
        except Exception:
            log.debug("progress update failed", exc_info=True)
            return event_id

    async def _settle_progress(self, live: Live, task: asyncio.Task | None) -> str:
        """Finish with a pending progress update without waiting out its 2-second delay:
        cancel it while it sleeps, or let a send already in flight land. Returns the
        event ID it created, if any."""
        if task is None:
            return ""
        if not task.done() and not live.progress_writing:
            task.cancel()
        # asyncio.wait, not await: our own cancellation must still reach us (a bare
        # except CancelledError around `await task` would swallow it and hang shutdown).
        await asyncio.wait({task})
        if task.cancelled() or task.exception():
            return ""
        return task.result() or ""

    def _turn_snapshot(self, live: Live) -> dict[str, Any]:
        """Everything the end of a turn needs, taken at once, before a new turn can begin."""
        has = live.activity.has_progress() and (bool(live.progress_event) or bool(live.activity.lines))
        # The cost is known now; the context figure (context.MARK) is added by an edit once Claude Code says it
        suffix = context.MARK + context.cost_part(self.cfg, live.session)
        return {
            "gen": live.turn_gen,
            "segment": live.segment,
            "event": live.progress_event,
            # No new message just to repeat agent lines already shown above Claude's text
            "text": live.activity.render(done=True, extra=suffix) if has else "",
            "context": suffix,
            # A progress message already up when `!steps off` came is still closed with its Done line
            "show": self.shows_steps(live.chat) or bool(live.progress_event),
            "session": live.session,
            "tools": live.activity.turn_tools,
            "turn_text": list(live.turn_text),
            "hushed": live.hushed and not live.turn_text,
            "voice": live.voice_turn or live.chat.voice,
            "voice_chosen": live.chat.voice and not live.voice_turn,  # spoken only because of !voice on
            "task": live.progress_task,
            "started": live.activity.turn_started,
            "waited": live.waited,
        }

    async def _end_turn(self, live: Live, end: dict[str, Any]) -> None:
        """Claude finished: close the progress message, tell the phone, answer a voice message by voice."""
        done_line: tuple[str, str, bool] | None = None
        if end["show"] and end["text"]:
            created = await self._settle_progress(live, end["task"])
            async with live.progress_lock:
                event_id = end["event"]
                if not event_id and live.segment == end["segment"]:
                    event_id = created  # the first send of this segment landed after the snapshot
                done = await self._write_progress(live, event_id, context.fill(end["text"], ""))
                if live.progress_event == event_id:
                    live.progress_event = ""
            done_line = (done, end["text"], True)
        note = await self.finish_note(live, end)  # "✓ Done.", and the buzz for a long turn (notifying.py)
        if not (end["show"] and end["text"]):
            done_line = note
        session = end["session"]
        if session is not None and session.fetch_context and not session.context_refused:
            self._spawn(self._context_after_turn(live, session, done_line))
        if end["voice"] and end["turn_text"] and self.speaker and self.cfg.voice_replies and self._may_speak(live, end):
            self._spawn(self._speak(live, "\n\n".join(end["turn_text"])))
        if live.chat.name_auto and live.first_text and not live.title_started and not live.chat.closed:
            live.title_started = True
            self._spawn(self._take_title(live))

    def _may_speak(self, live: Live, end: dict[str, Any]) -> bool:
        """A voice message can't be sent quietly, so one spoken only because of `!voice on` follows the text reply's
        buzz rules for quiet hours and !mute. buzz_after_seconds doesn't hold it back: `!voice on` is for walking, so
        every reply is spoken. An answer to your own voice message is always spoken."""
        return not end.get("voice_chosen") or self.buzzes(live.chat, "reply")

    async def _take_title(self, live: Live) -> None:
        """A chat still called by its automatic name gets a title made from its first message (titles.py), once the
        first turn has finished. Renamed through the same steps as a rename by hand: cleaned, kept unique, then the
        room renamed. A name you give it meanwhile always wins."""
        chat = live.chat
        try:
            title = await titles.make_title(self.cfg, live.first_text)
        except Exception:
            log.exception("making a chat title failed")
            title = ""
        if not title or not chat.name_auto or chat.closed:  # checked again: it may have been renamed meanwhile
            return
        old = chat.name
        new = self._unique_name(title, chat.room_id)
        chat.name_auto = False  # once, whatever happens next
        if new == old:
            self._save()
            return
        chat.name = new
        self._save()
        rename = getattr(self.t, "rename_room", None)
        try:
            if rename is not None:
                await rename(chat.room_id, new)
        except Exception:
            log.exception("renaming the chat to its title failed")
        await self.dress(chat.room_id, new, chat)
        await self.t.send(chat.room_id, f"Renamed this chat to **{render.plain(new, 100)}**.", notice=True, quiet=True)

    @staticmethod
    def _drop_polls(live: Live) -> None:
        """No vote comes from a process that stopped, but one still on its way to Claude gets one from the next."""
        live.polls[:] = [p for p in live.polls if any(m.content == p.message for m in live.held)]

    async def _session_died(self, live: Live) -> None:
        """The chat's Claude stopped by itself (a crash): tidy up after it. The report comes from its ended()."""
        # Cleared before any await: a message arriving meanwhile must start a fresh
        # session that stays tracked, not one this then overwrites.
        live.session = None
        live.always = False
        self._drop_polls(live)
        _stop_reply(live)
        self.subchats.parent_stopped(live.chat.room_id)
        live.activity.stop_running()
        await self._abandon_progress(live, "■ Claude stopped")

    async def _context_after_turn(self, live: Live, session: ClaudeSession,
                                  done_line: tuple[str, str, bool] | None) -> None:
        """After a turn: ask Claude Code how full the context is (no model call), add it to the Done line by an
        edit, and post the warning near auto-compact. The turn has already ended; without an answer within a few
        seconds, or once the chat's Claude has changed, nothing more happens."""
        try:
            try:
                usage = await session.context_usage(timeout=5)
            except (ValueError, asyncio.TimeoutError, OSError):
                return
            if live.session is not session or live.chat.closed:
                return
            part = context.context_part(self.cfg, usage)
            if done_line and done_line[0] and part:
                event_id, line, notice = done_line
                await self.t.edit(live.chat.room_id, event_id, context.fill(line, part), notice=notice)
            note, warned = context.warning(self.cfg, usage, live.chat.context_warned)
            if warned != live.chat.context_warned:
                live.chat.context_warned = warned
                self._save()
            if note:
                await self.t.send(live.chat.room_id, note, notice=True)
        except Exception:
            log.exception("context use after the turn failed in %s", live.chat.name)

    async def _abandon_progress(self, live: Live, mark: str) -> None:
        """A turn ended without finishing (stopped, restarted, crashed): close its progress message."""
        live.turn_gen += 1
        await self._settle_progress(live, live.progress_task)
        async with live.progress_lock:
            if live.progress_event and live.activity.has_progress():
                await self._write_progress(live, live.progress_event, live.activity.render(segment_end=True) + "\n" + mark)
            live.progress_event = ""

    async def _speak(self, live: Live, text: str) -> None:
        from .speech import speakable

        spoken = await asyncio.to_thread(speakable, text)  # long replies take a moment to clean
        if not spoken:
            return
        path = self._outgoing(live, "reply.ogg")
        try:
            seconds = await self.speaker.speak(spoken, path)
            event_id = await self.t.send_file(live.chat.room_id, str(path), "", voice_seconds=seconds)
            # A reply to the voice message quotes what was said, not just the recording's name
            self.remember(live.chat.room_id, event_id, quotes.BOT,
                          quotes.file_text("a voice message", path.name, transcript=text))
        except Exception:
            log.exception("spoken reply failed")

    async def _set_typing(self, live: Live, on: bool) -> None:
        if live.typing_task:
            live.typing_task.cancel()
            live.typing_task = None
        room = live.chat.room_id
        if on:
            async def keep() -> None:
                while True:
                    try:
                        await self.t.typing(room, True)
                    except Exception:
                        log.debug("typing notice failed", exc_info=True)
                    await asyncio.sleep(20)
            live.typing_task = asyncio.create_task(keep())
        else:
            try:
                await self.t.typing(room, False)
            except Exception:
                log.debug("typing notice failed", exc_info=True)

    async def _stop_session(self, live: Live, everything: bool = False, wait_for_start: bool = True) -> None:
        # Detach first, so a message that arrives meanwhile starts a fresh process
        # (with --resume) instead of writing into the one that is closing.
        # With everything=True (closing, shutting down) that fresh one is stopped too.
        # wait_for_start=False: don't take live.life_lock (the caller holds _start_lock, see _start_session).
        was_busy = bool(live.session and live.session.busy)
        session, live.session = live.session, None
        if session is not None:
            session.retired = True
        if session is not None:  # Claude's last work counts as use, whichever way the session ends
            worked = time.time() - (time.monotonic() - session.last_active)
            if worked > live.chat.last_used:
                live.chat.last_used = worked
                self._save()
        live.always = False
        self._drop_polls(live)
        live.stopped_at = self._moment()
        _stop_reply(live)
        if session is not None and not self.closing:  # when closing, the chat hears after the restart what was cut off
            self._note_work(live, working=False)
        if session is not None:
            self.subchats.parent_stopped(live.chat.room_id)
            live.activity.stop_running()  # background ones too, with or without a subagent chat
        if was_busy:
            await self._abandon_progress(live, "■ Stopped")
        await self._set_typing(live, False)
        if not wait_for_start:
            try:
                if session is not None:
                    await session.stop()
            except Exception:
                log.exception("stopping %s failed", live.chat.name)
            return
        async with live.life_lock:
            # A start that was in progress has finished by now; stop that one too.
            for s in (session, live.session if everything else None):
                if s is None:
                    continue
                if s is live.session:
                    live.session = None
                    s.retired = True
                try:
                    await s.stop()
                except Exception:
                    log.exception("stopping %s failed", live.chat.name)

    async def _close(self, chat: Chat, *, leave: bool, tell_lobby: bool, archive: bool = False, why: str = "") -> None:
        """archive: you closed it yourself, so the bot leaves marked as closed, and with auto-join the room then leaves
        your chat list (see archive_room)."""
        chat.closed = True
        undone = [f"`!{c['word']}`" for c in chat.own_pending if not c.get("started")]
        chat.fresh_pending, chat.own_pending, chat.cut_off = False, [], ""
        self.note_away(chat, "closed")
        self.trust.end(chat.room_id)
        feed = self.feeds.pop(chat.room_id, None)
        if feed is not None:
            feed.changed.set()  # a terminal following it sees the close at once
        self._save()
        live = self.live.pop(chat.room_id, None)
        if live:
            await self._stop_session(live, everything=True)
            if unread := len(live.coming.union(live.held)):
                why += f"Your last {f'{unread} messages' if unread > 1 else 'message'} hadn't reached Claude. "
            live.coming.clear()
            live.held.clear()
            self._note_work(live, working=False)
        self.subchats.close_chat(chat.room_id, chat.name)  # its subagent chats close with it
        if leave:
            try:
                if undone:
                    why += f"{' and '.join(dict.fromkeys(undone))} didn't run. "
                note = f" {self._closing_note(chat.invited)}" if archive else ""
                again = (f"`resume {chat.session_id}` in the lobby opens it again here, or `claude --resume` in a terminal."
                         if chat.session_id else "`claude --resume` can open it in a terminal.")
                await self.t.send(chat.room_id, f"{why}Chat closed. The session is saved: {again}{note}", notice=True)
                if archive:
                    await self.archive_room(chat.room_id)
                else:
                    await self.t.leave(chat.room_id)
            except Exception:
                log.exception("leaving %s failed", chat.room_id)
        if tell_lobby and self.state.lobby:
            await self.t.send(self.state.lobby, f"Closed **{chat.name}**.", notice=True)
        if chat.resident and self.state.lobby and not self.closing:
            await self.t.send(self.state.lobby, f"**{chat.name}** is an always-open chat, so a new one opens within a "
                              "minute. To stop that, take it out of `[[resident]]` in config.toml.", notice=True)

    async def archive_room(self, room_id: str) -> bool:
        """The bot leaves a chat you closed, marked as closed. The bot can't change your chat list, so the
        auto-join helper (which holds a sign-in for your account) sees the mark and leaves it for you, which
        takes it off your list. Without the helper, you leave it yourself. archive_closed = false: no mark.

        First the room is marked as replaced by the lobby (m.room.tombstone), which Element X hides at once:
        continuwuity's sliding sync never tells Element X about a leave it didn't make itself, so without the
        mark the room stays listed until "clear cache". Element X must see the mark while you are still in the
        room, so the leave then waits close_leave_delay_hours (kept in state.json as leave_due, see
        leave_closed).

        Element X hides a marked room only once you have joined the room the mark points at (an invite isn't
        enough), and doesn't look again when you join it later. So after `clear`, until you have joined the new
        lobby, closed rooms (the old lobby too) wait unmarked and are marked when you join (on_owner_joined)."""
        if room_id in self.state.leave_due:
            return True
        hours = self.cfg.close_leave_delay_hours
        waits = bool(hours and hours > 0)
        if self.cfg.archive_closed and waits and not self._lobby_joined() and self._can_mark(room_id):
            self.state.leave_due[room_id] = time.time() + hours * 3600
            self._save()
            return True
        if self.cfg.archive_closed and await self._tombstone(room_id) and waits:
            self.state.leave_due[room_id] = time.time() + hours * 3600
            self._save()
            return True
        self.state.replaced_by.pop(room_id, None)
        return await self._archive_now(room_id)

    def _can_mark(self, room_id: str) -> bool:
        """Never a room pointing at itself (Element X ignores a mark that makes a loop), nor a room you made and
        invited the bot to."""
        chat = self.state.chats.get(room_id)
        lobby = self.state.lobby
        return (getattr(self.t, "tombstone", None) is not None and bool(lobby) and lobby != room_id
                and not (chat is not None and chat.invited))

    async def _tombstone(self, room_id: str) -> bool:
        """Mark a closed room as replaced by the lobby (see _can_mark), noted in replaced_by."""
        if not self._can_mark(room_id):
            return False
        lobby = self.state.lobby
        try:
            done = bool(await self.t.tombstone(room_id, lobby, "This chat is closed."))
        except Exception:
            log.info("marking %s as replaced failed", room_id, exc_info=True)
            return False
        if done:
            self.state.replaced_by[room_id] = lobby
        return done

    def _lobby_joined(self) -> bool:
        """Whether you have joined the current lobby. True when the transport can't tell (owner_joined)."""
        return self.state.lobby_joined or getattr(self.t, "owner_joined", None) is None

    async def on_owner_joined(self, room_id: str) -> None:
        """You joined a room: the new lobby after `clear` marks the closed rooms that waited for that."""
        if room_id != self.state.lobby or self.state.lobby_joined:
            return
        self.state.lobby_joined = True
        self._save()
        for room in [r for r in self.state.leave_due if r not in self.state.replaced_by]:
            if room in self.state.leave_due and not await self._tombstone(room):
                await self._leave_closed_now(room)  # can't be marked any more: left at once, as archive_room does
        self._save()

    async def _check_lobby_joined(self) -> None:
        """The minute check, while closed rooms wait for you to join the lobby: ask the server, in case the
        join itself was missed (a restart in between)."""
        ask = getattr(self.t, "owner_joined", None)
        waiting = any(r not in self.state.replaced_by for r in self.state.leave_due)
        if self.state.lobby_joined or ask is None or not waiting or not self.state.lobby:
            return
        try:
            joined = await ask(self.state.lobby)
        except Exception:
            log.debug("checking the lobby's members failed", exc_info=True)
            return
        if joined:
            await self.on_owner_joined(self.state.lobby)

    async def _left_closed(self, room_id: str) -> None:
        """The bot left a closed room. Rooms still marked as replaced by it (an old lobby you left early, say)
        would show again once your app forgets it ("Clear cache"), so they are marked again, as replaced by the
        current lobby, or wait unmarked until you join it."""
        self.state.leave_due.pop(room_id, None)
        self.state.replaced_by.pop(room_id, None)
        self._leave_fails.pop(room_id, None)
        for room in [r for r, into in self.state.replaced_by.items() if into == room_id]:
            if self._lobby_joined():
                await self._tombstone(room)
            else:
                self.state.replaced_by.pop(room, None)
        self._save()

    async def leave_closed(self, now: float | None = None) -> None:
        """The minute check: leave the closed rooms whose close_leave_delay_hours is up (all of them when it
        is 0 now). A leave that fails is tried again at the next checks, then less often (LEAVE_RETRY_WAITS), and
        given up on after the last try."""
        now = time.time() if now is None else now
        hours = self.cfg.close_leave_delay_hours
        await self._check_lobby_joined()
        for room, due in list(self.state.leave_due.items()):
            if room not in self.state.leave_due or (due > now and hours and hours > 0):
                continue
            fails, retry = self._leave_fails.get(room, (0, 0.0))
            if retry > now:
                continue
            if await self._archive_now(room, trace=not fails):
                pass
            elif fails < len(LEAVE_RETRY_WAITS):
                self._leave_fails[room] = (fails + 1, now + LEAVE_RETRY_WAITS[fails])
                if fails:
                    log.warning("leaving %s failed again (%d times)", room, fails + 1)
                continue
            else:
                log.warning("giving up on leaving %s after %d tries", room, fails + 1)
            await self._left_closed(room)

    async def _leave_closed_now(self, room_id: str) -> bool:
        """A closed room still waiting for its leave: leave it now (you left it, someone else joined)."""
        if room_id not in self.state.leave_due:
            return False
        if await self._archive_now(room_id):
            await self._left_closed(room_id)
        return True

    async def _closed_reply(self, room_id: str) -> None:
        """You wrote in a closed room the bot hasn't left yet (see archive_room)."""
        chat = self.state.chats.get(room_id)
        again = (f"`resume {chat.session_id}` in the lobby opens it again."
                 if chat is not None and chat.session_id else "Write in the lobby instead.")
        await self.t.send(room_id, f"This chat is closed. {again}", notice=True, quiet=True)

    async def _archive_now(self, room_id: str, trace: bool = True) -> bool:
        """trace=False: a leave that failed before, logged in one line by the caller."""
        reason = CLOSED_REASON if self.cfg.archive_closed else ""
        try:
            await self.t.leave(room_id, reason=reason)
            return True
        except Exception:
            if trace:
                log.exception("leaving %s failed", room_id)
            return False

    def _closing_note(self, yours: bool = False) -> str:
        """yours: a room you made and invited the bot to, which the helper never leaves for you."""
        if self.cfg.archive_closed and autojoin_active() and not yours:
            when = self._leave_when()
            if when == "in a moment":
                return "It leaves your chat list in a moment."
            return f"Element X hides it now, and it leaves your chat list in every app {when}."
        return "Leave it in your app to take it off your chat list."

    def _leave_when(self) -> str:
        """When the bot (and so the auto-join helper) leaves a closed room: close_leave_delay_hours."""
        hours = self.cfg.close_leave_delay_hours
        if not hours or hours <= 0:
            return "in a moment"
        if hours % 24 == 0:
            days = int(hours // 24)
            return f"after {days} day{'s' if days != 1 else ''}"
        return f"after {hours:g} hour{'s' if hours != 1 else ''}"

    def _save(self) -> bool:
        """Save state.json. A failure (a full disk) is logged and reported in the lobby,
        never allowed to change an answer or stop a close half way."""
        try:
            self.state.save()
            return True
        except OSError as exc:
            log.error("could not save state.json: %s", exc)
            now = time.monotonic()
            if self.state.lobby and now - getattr(self, "_save_warned", 0.0) > 600:
                self._save_warned = now
                self._spawn(self.t.send(self.state.lobby, f"⚠ wrong-number couldn't save its state file: {exc}. "
                                        "Chats keep working, but changes may be lost on a restart.", notice=True))
            return False

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _past(chat: Chat) -> list[dict[str, Any]]:
    """The chat's conversations before a fresh start, without entries a hand edit of state.json broke."""
    return [p for p in (chat.past if isinstance(chat.past, list) else [])
            if isinstance(p, dict) and isinstance(p.get("session"), str) and isinstance(p.get("folders"), list)
            and all(isinstance(f, str) for f in p["folders"])]


def _effort_name(chat: Chat) -> str:
    return chat.effort or "Claude Code's default"


def _tasks_running(live: Live) -> bool:
    """A background command (not a subagent) is still running: a restart would stop it."""
    return any(t.running for t in live.activity.tasks.values())


def _mcp_text(servers: list[dict[str, Any]], pending: bool) -> str:
    """MCP servers as name, status and transport only: their config can hold URLs, commands and tokens."""
    lines = ["**MCP servers**"] if servers else ["No MCP servers in this chat."]
    for x in servers:
        line = f"- {render.plain(str(x.get('name') or '?'), 80)}: {render.plain(str(x.get('status') or 'unknown'), 30)}"
        transport = x.get("transport")
        if isinstance(transport, str) and transport:
            line += f" ({render.plain(transport, 30)})"
        lines.append(line)
    if pending:
        lines.append("Your claude.ai connectors are still loading: `!mcp` again in a moment.")
    if any(x.get("status") in MCP_BAD for x in servers):
        lines.append("`!mcp reconnect NAME` retries one. One that needs signing in needs `/mcp` in Claude Code on "
                     "the computer.")
    return "\n".join(lines)


def _sniff_image(path: str) -> str | None:
    """The image type from the file's first bytes, for the types Claude accepts."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _clock(text: str) -> tuple[int, int] | None:
    """"HH:MM" as (hours, minutes), or None."""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _due_today(clock: str, now: float) -> float | None:
    """The moment today (on the computer's clock) that `clock` names, as a time.time() value."""
    hm = _clock(clock)
    if hm is None:
        return None
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hm[0], hm[1], 0, 0, 0, -1))


def _days(days: float) -> str:
    if days < 1:
        hours = max(1, round(days * 24))
        return f"{hours} hour{'s' if hours != 1 else ''}"
    n = round(days, 1)
    n = int(n) if n == int(n) else n
    return f"{n} day{'s' if n != 1 else ''}"


def _transcript(chat: Chat, projects: Path | None = None) -> Path | None:
    """The chat's session file under ~/.claude/projects, if it is there."""
    projects = projects or Path.home() / ".claude" / "projects"
    guess = projects / project_folder(chat.cwd) / f"{chat.session_id}.jsonl"
    if guess.exists():
        return guess
    return next(iter(projects.glob(f"*/{chat.session_id}.jsonl")), None)


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} bytes"


def _split_in(args: list[str]) -> tuple[str, str | None]:
    """Split ``NAME words in FOLDER`` into (name, folder).

    Only a last ``in`` followed by something path-like counts, so a name such
    as ``log in page`` stays a name.
    """
    lowered = [a.casefold() for a in args]
    if "in" in lowered:
        i = len(lowered) - 1 - lowered[::-1].index("in")
        folder = " ".join(args[i + 1:]).strip()
        if folder and _looks_like_path(folder):
            return " ".join(args[:i]).strip(), folder
    return " ".join(args).strip(), None


def _code(text: str, limit: int) -> str:
    """Typed text to show inside `code`: no backticks or line breaks."""
    return re.sub(r"[`\x00-\x1f\x7f]", " ", text).strip()[:limit]


def _split_in_any(args: list[str]) -> tuple[str, str]:
    """Split ``NAME words in WORDS`` at the last ``in`` into (name, the words after it), for a folder name
    that isn't a path. ("", "") parts when there is no ``in`` with something after it."""
    lowered = [a.casefold() for a in args]
    if "in" in lowered:
        i = len(lowered) - 1 - lowered[::-1].index("in")
        folder = " ".join(args[i + 1:]).strip()
        if folder:
            return " ".join(args[:i]).strip(), folder
    return " ".join(args).strip(), ""


def _looks_like_path(text: str) -> bool:
    return (
        text.startswith(("~", "/", ".", "\\"))
        or "/" in text
        or "\\" in text
        or (len(text) > 1 and text[1] == ":")
    )
