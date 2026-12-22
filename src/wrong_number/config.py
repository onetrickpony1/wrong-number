"""Settings and saved state.

Settings live in ``config.toml`` in the user's config folder. State that the
bridge keeps for itself (chats, sync position, local control port) lives in
``state.json`` next to it. Unknown keys in either file are kept as they are.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

APP = "wrong-number"


OLD_APP = "wrongnumber"  # the name before 0.1.1


def env(name: str, default: str = "") -> str:
    """A WRONG_NUMBER_ variable, or its name from before 0.1.1 (WRONGNUMBER_)."""
    return os.environ.get(f"WRONG_NUMBER_{name}") or os.environ.get(f"WRONGNUMBER_{name}") or default


def config_dir() -> Path:
    override = env("HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))
    new, old = base / APP, base / OLD_APP
    if not new.exists() and old.is_dir():
        # Settings from before the rename move over once; if that fails they are used where they are
        try:
            old.rename(new)
        except OSError:
            # Another command may have just moved it: then the new folder is the one to use
            return new if new.is_dir() else old
    return new


@dataclass
class Config:
    homeserver: str = ""
    user_id: str = ""
    access_token: str = ""
    device_id: str = ""
    owner: str = ""
    default_cwd: str = ""
    permission_mode: str = "default"
    model: str = ""
    claude_command: str = "claude"
    extra_args: list[str] = field(default_factory=list)
    idle_minutes: int = 30
    max_running: int = 4
    show_tools: bool = True
    voice_model: str = "small.en"
    voice_language: str = "en"
    files_dir: str = ""
    max_file_mb: int = 100
    files_keep_days: int = 30
    follow_account_switch: bool = True
    mirror_sessions: bool = True
    chat_pictures: bool = True
    archive_closed: bool = True
    voice_replies: bool = True
    tts_voice: str = "bf_alice"
    announce_online: bool = True
    screenshots: bool = True
    buzz_after_seconds: int = 0  # 0: every reply buzzes; more: only turns that took this long
    terminal_answers: bool = False  # lines typed in `wrong-number open` may answer questions and change settings
    subagent_chats: bool = True  # each subagent gets its own view-only chat, named after its parent
    question_polls: bool = True  # Claude's single-choice questions also come as a poll to vote in
    close_idle_days: float = 3  # a chat nobody used for this long is closed (0: never)
    close_done_subagents_minutes: int = 60  # a finished subagent's chat is closed this long after (0: never)
    show_context: bool = True  # the Done line ends with how full the context is
    show_cost: str = "auto"  # the Done line shows the turn's cost: auto (only on API billing), always or never
    context_warn_percent: int = 80  # one quiet note when the context gets this full (0: never)
    compact_note: bool = True  # a note when the conversation is compacted
    auto_title: str = "model"  # a chat called "Chat N" gets a title from its first message: model, first-words or off
    close_leave_delay_hours: float = 72  # a closed chat is marked replaced at once; the bot leaves it this long after
    # `new NAME in FOLDER` looks a bare folder name up here: shortcuts first, then the folders inside these
    folders: dict[str, str] = field(default_factory=dict)
    folder_roots: list[str] = field(default_factory=lambda: ["~/Apps", "~/Projects", "~/src", "~/code"])
    # chats that are always open: [[resident]] tables with name, folder and optionally fresh_daily = "HH:MM"
    resident: list[dict[str, Any]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def cwd(self) -> str:
        return self.default_cwd or str(Path.home())

    @property
    def files(self) -> Path:
        return Path(self.files_dir).expanduser() if self.files_dir else config_dir() / "files"


def _toml_key(k: str) -> str:
    import re

    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else _toml_string(k)


def _toml_string(text: str) -> str:
    """A TOML basic string. json.dumps escapes the control characters except DEL, which TOML forbids raw."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(v: Any) -> str:
    import datetime as dt

    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + "}"
    return _toml_string(str(v))


def load_config(path: Path | None = None) -> Config:
    path = path or config_dir() / "config.toml"
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    known = {f.name for f in fields(Config)} - {"extra"}
    cfg = Config(**{k: v for k, v in data.items() if k in known})
    cfg.extra = {k: v for k, v in data.items() if k not in known}
    return cfg


def save_config(cfg: Config, path: Path | None = None) -> Path:
    path = path or config_dir() / "config.toml"
    private_dir(path.parent)
    lines = ["# wrong-number settings. See docs/CONFIGURATION.md.", ""]
    for f in fields(Config):
        if f.name == "extra":
            continue
        lines.append(f"{f.name} = {_toml_value(getattr(cfg, f.name))}")
    tables = []
    for k, v in cfg.extra.items():
        if isinstance(v, dict):
            tables.append((k, v))  # tables go last, as TOML requires
        else:
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    for k, v in tables:
        lines += ["", f"[{_toml_key(k)}]"] + [f"{_toml_key(kk)} = {_toml_value(vv)}" for kk, vv in v.items()]
    _write_private(path, "\n".join(lines) + "\n")
    return path


def private_dir(path: Path) -> Path:
    """Create a folder only you can open (0700 where the OS has such modes)."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32":
        try:
            if path.stat().st_mode & 0o077:
                path.chmod(0o700)
        except OSError:
            pass
    return path


def safe_name(name: str, max_bytes: int = 120) -> str:
    """A file or folder name that is safe on every OS, cut to fit in max_bytes of UTF-8."""
    # Brackets too: the saved path is quoted to Claude inside [ ... ]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\[\]]', "_", name).strip(" .")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", name):
        name = "_" + name  # names Windows reserves for devices
    if len(name.encode()) > max_bytes:
        suffix = Path(name).suffix if len(Path(name).suffix) <= 10 else ""
        stem = name[: len(name) - len(suffix)]
        while stem and len((stem + suffix).encode()) > max_bytes:
            stem = stem[:-1]
        name = stem.rstrip(" .") + suffix
    return name or "file"


def chat_files_folder(chat: Chat) -> str:
    """The chat's own folder in the files folder, chosen once and kept, so a rename doesn't move it.

    Its name plus a short hash of the room ID: two chats never share a folder, even when their
    names map to the same safe name, and a new chat named like a closed one doesn't get its files. A stored
    name is cleaned like any other (a hand-edited state.json), and never the screenshots' "outgoing"."""
    if not isinstance(chat.files_folder, str):
        chat.files_folder = ""
    if chat.files_folder:
        clean = safe_name(chat.files_folder)
        chat.files_folder = "" if clean.casefold() == "outgoing" else clean
    if not chat.files_folder:
        import hashlib

        tag = hashlib.sha256(chat.room_id.encode()).hexdigest()[:8]
        chat.files_folder = f"{safe_name(chat.name, 80)} {tag}"
    return chat.files_folder


def write_new(path: Path, data: bytes) -> None:
    """Write a new file, never overwriting one (O_EXCL), readable only by you."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


_WRITE_LOCK = threading.Lock()  # one swap at a time in this process: on Windows a second os.replace onto the same file fails


def _write_private(path: Path, text: str) -> None:
    with _WRITE_LOCK:
        _swap_in(path, text)


def _swap_in(path: Path, text: str) -> None:
    import tempfile

    # A temp file with its own unique name, owner-only from the start (mkstemp uses 0600),
    # flushed to disk, then swapped in: two writers can't collide and a reader never sees half a file.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: another program has the file open
                if attempt == 4:
                    raise
                time.sleep(0.2)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@dataclass
class Chat:
    room_id: str
    name: str
    cwd: str
    session_id: str = ""
    closed: bool = False
    model: str = ""  # empty: the configured default
    mode: str = ""
    effort: str = ""  # thinking effort (--effort); empty: Claude Code's default
    fork: bool = False  # the next start copies session_id into a new conversation (--fork-session)
    picture: int = 0  # which of the chat pictures this chat has (0: none yet)
    picture_file: str = ""  # a resident chat's own picture ([[resident]] picture), used instead of `picture`
    picture_stamp: float = 0.0  # that file's modified time when it was set, so an edited picture is set again
    mute: str = ""  # "": replies and questions buzz, "replies": only questions do, "all": nothing does
    steps: str = ""  # !steps: "off" hides Claude's steps in this chat, "on" shows them, "": as show_tools says
    steps_end: float = 0.0  # when that ends (wall clock; 0: not until you change it)
    buzz: str = ""  # "": as buzz_after_seconds says, "done": only turn ends and questions, "all": every reply
    invited: bool = False  # you made the room and invited the bot: closing it never takes it off your list
    subagents: int = 0  # subagents numbered so far, so numbers (and subagent chat names) go on after a restart
    last_used: float = 0.0  # when you last wrote in it or Claude last worked in it (wall clock; 0: not known yet)
    files_folder: str = ""  # its own folder in the files folder, named once and kept (see chat_files_folder)
    read_folders: list[str] = field(default_factory=list)  # files folders of earlier chats of its conversation
    voice: bool = False  # !voice on: every reply in this chat is also spoken (not only answers to voice messages)
    name_auto: bool = False  # still called by the automatic "Chat N": takes Claude's session title once it has one
    context_warned: bool = False  # the "context nearly full" note was posted; cleared when it drops below again
    resident: bool = False  # kept open by a [[resident]] entry in config.toml: never closed for being idle
    fresh_at: float = 0.0  # when a resident chat last started a fresh session (fresh_daily)


@dataclass
class Mirror:
    """A read-only view of a Claude session started outside wrong-number."""

    session_id: str
    room_id: str
    name: str
    cwd: str
    transcript: str = ""
    offset: int = 0  # how far the transcript has been read
    ended_at: float = 0.0  # when the session stopped running (0: still running)
    taken: bool = False  # carried on in a wrong-number chat (!take): not followed any more
    picture: int = 0
    title_kind: str = ""  # where the name came from: "custom" (/rename), "ai" (Claude's own) or "" (the session list)
    mute: str = ""  # as Chat.mute
    steps: str = ""  # as Chat.steps
    steps_end: float = 0.0
    remote_id: str = ""  # the Remote Control session (bridgeSessionId), when it is on
    waiting_event: str = ""  # the "waiting for you" message still up, if any
    waiting_key: str = ""  # which wait it was posted for, so one wait is posted once


@dataclass
class SubRoom:
    """A view-only chat that shows one subagent of a chat (see subchats.py)."""

    room_id: str
    chat_room: str  # the chat whose Claude started it (for a nested subagent too)
    name: str
    tool_use_id: str = ""
    number: int = 0  # as in the chat's !agents
    kind: str = ""
    description: str = ""
    done_at: float = 0.0  # when the bridge first saw it finished (wall clock), for close_done_subagents_minutes
    done: bool = False  # its subagent ended (saved when it ends, before everything is posted)
    closing: bool = False  # being closed: the bot is leaving it (tried again after a restart)


def _int(value: Any, default: int = 0) -> int:
    """A number from state.json, or the default when a hand edit left something else there."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


DISMISSED_KEEP = 24 * 3600  # a closed mirror's session is remembered this long after it was last seen running
DISMISSED_MAX = 500


class State:
    """Chats, the Matrix sync position and the local control port."""

    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "state.json"
        self.lobby: str = ""
        self.since: str = ""
        self.control_port: int = 0
        self.control_token: str = ""
        self.chats: dict[str, Chat] = {}
        self.mirrors: dict[str, Mirror] = {}  # by session ID
        self.picture_order: list[int] = []  # the chat pictures in a shuffled order, handed out in turn
        self.picture_next: int = 0
        self.lobby_look: int = 0  # which version of the lobby's name and picture it has
        self.picture_urls: dict[str, str] = {}  # picture file name -> its mxc:// address once uploaded
        self.quiet: str = ""  # quiet hours, "HH:MM-HH:MM" on the computer's clock ("": none)
        # what happened in each chat during the current quiet hours, for the summary when they end (notifying.py)
        self.away: dict[str, Any] = {}
        # sessions whose mirror chat you closed while they ran -> when last seen running (time.time())
        self.dismissed: dict[str, float] = {}
        self.subrooms: dict[str, SubRoom] = {}  # subagent chats, by room ID
        # posts of programs with reactions to tap, oldest first (posts.py): event ID -> room, at (time.time()), keys
        # (those offered), ours (reaction -> its event) and taps (your reactions' events -> which)
        self.posts: dict[str, dict[str, Any]] = {}
        self.taps_waiting: list[dict[str, Any]] = []  # your taps not handed to the chat's program yet
        self.leave_due: dict[str, float] = {}  # closed rooms the bot leaves later -> when (time.time())
        # closed rooms in leave_due -> the room their m.room.tombstone points at ("": marked, target unknown).
        # A room in leave_due but not here isn't marked yet: it waits for you to join the lobby (lobby_joined).
        self.replaced_by: dict[str, str] = {}
        self.lobby_joined: bool = True  # False from `clear` until you have joined the new lobby
        self._extra: dict[str, Any] = {}
        # keys in a chat, mirror or subagent entry that this version doesn't know, kept for the next save
        self._entry_extra: dict[str, dict[str, dict[str, Any]]] = {"chats": {}, "mirrors": {}, "subagent_rooms": {}}
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        text = lambda v: v if isinstance(v, str) else ""  # noqa: E731
        self.lobby = text(data.pop("lobby", ""))
        self.since = text(data.pop("since", ""))
        self.control_port = _int(data.pop("control_port", 0))
        self.control_token = text(data.pop("control_token", ""))
        order = data.pop("picture_order", [])
        self.picture_order = [n for n in order if isinstance(n, int)] if isinstance(order, list) else []
        self.picture_next = _int(data.pop("picture_next", 0))
        self.lobby_look = _int(data.pop("lobby_look", 0))
        self.quiet = text(data.pop("quiet", ""))
        away = data.pop("quiet_away", {})
        self.away = away if isinstance(away, dict) else {}
        urls = data.pop("picture_urls", {})
        self.picture_urls = {str(k): str(v) for k, v in urls.items()} if isinstance(urls, dict) else {}
        dismissed = data.pop("dismissed_mirrors", {})
        if isinstance(dismissed, dict):
            for sid, seen in dismissed.items():
                try:
                    self.dismissed[str(sid)] = float(seen)
                except (TypeError, ValueError):
                    continue
        posts = data.pop("posts", {})
        for post, entry in posts.items() if isinstance(posts, dict) else []:
            if (isinstance(entry, dict) and isinstance(entry.get("room"), str) and isinstance(entry.get("keys"), list)
                    and isinstance(entry.get("at"), (int, float)) and isinstance(entry.get("ours"), dict)
                    and isinstance(entry.get("taps"), dict)):
                self.posts[post] = entry
        waiting = data.pop("taps_waiting", [])
        self.taps_waiting = [t for t in waiting if isinstance(t, dict) and isinstance(t.get("sent"), (int, float))
                             and all(isinstance(t.get(k), str) for k in ("room", "post", "key", "change"))
                             ] if isinstance(waiting, list) else []
        due = data.pop("leave_due", {})
        if isinstance(due, dict):
            for room, when in due.items():
                try:
                    self.leave_due[str(room)] = float(when)
                except (TypeError, ValueError):
                    continue
        marks = data.pop("replaced_by", None)
        if isinstance(marks, dict):
            self.replaced_by = {str(k): v for k, v in marks.items()
                                if isinstance(v, str) and str(k) in self.leave_due}
        else:  # from before this: every waiting room was marked when it closed
            self.replaced_by = dict.fromkeys(self.leave_due, "")
        self.lobby_joined = data.pop("lobby_joined", True) is not False
        mirrors = data.pop("mirrors", [])
        for raw in mirrors if isinstance(mirrors, list) else []:
            known = {f.name for f in fields(Mirror)}
            try:
                mirror = Mirror(**{k: v for k, v in raw.items() if k in known})
            except (AttributeError, TypeError):
                continue  # a hand-edited entry missing its IDs
            self.mirrors[mirror.session_id] = mirror
            self._keep_unknown("mirrors", mirror.session_id, raw, known)
        subrooms = data.pop("subagent_rooms", [])
        for raw in subrooms if isinstance(subrooms, list) else []:
            known = {f.name for f in fields(SubRoom)}
            try:
                sub = SubRoom(**{k: v for k, v in raw.items() if k in known})
            except (AttributeError, TypeError):
                continue
            if isinstance(sub.room_id, str) and isinstance(sub.chat_room, str):
                self.subrooms[sub.room_id] = sub
                self._keep_unknown("subagent_rooms", sub.room_id, raw, known)
        chats = data.pop("chats", [])
        for raw in chats if isinstance(chats, list) else []:
            known = {f.name for f in fields(Chat)}
            try:
                chat = Chat(**{k: v for k, v in raw.items() if k in known})
            except (AttributeError, TypeError):
                continue
            if "files_folder" not in raw and isinstance(chat.name, str):
                # From before chats had their own folder: keep the one named after the chat, where its files are
                legacy = safe_name(chat.name)
                chat.files_folder = "" if legacy.casefold() == "outgoing" else legacy
            self.chats[chat.room_id] = chat
            self._keep_unknown("chats", chat.room_id, raw, known)
        self._unshare_folders()
        self._extra = data

    def _unshare_folders(self) -> None:
        """Open chats from before each chat had its own folder can share one (an "a/b" and an "a_b" chat): the
        first keeps it, the others get their own (see chat_files_folder), so none reads another's files."""
        used: set[str] = set()
        for chat in self.open_chats():
            if not isinstance(chat.files_folder, str) or not isinstance(chat.room_id, str):
                continue
            key = safe_name(chat.files_folder).casefold() if chat.files_folder else ""
            if key and key in used:
                chat.files_folder = ""
            elif key:
                used.add(key)

    def _keep_unknown(self, kind: str, key: Any, raw: dict, known: set[str]) -> None:
        extra = {k: v for k, v in raw.items() if k not in known}
        if extra and isinstance(key, str):
            self._entry_extra[kind][key] = extra

    def _entries(self, kind: str, items: dict[str, Any]) -> list[dict[str, Any]]:
        """Saved form of chats, mirrors or subagent chats: unknown keys first, so the known fields win."""
        kept = self._entry_extra[kind]
        for gone in [key for key in kept if key not in items]:
            del kept[gone]  # a removed entry's unknown keys don't move to a new entry with the same ID
        return [{**kept.get(key, {}), **vars(item)} for key, item in items.items()]

    def dismiss(self, session_id: str, now: float | None = None) -> None:
        """Remember that you closed this session's mirror chat, so it doesn't get a new one."""
        self.dismissed[session_id] = time.time() if now is None else now
        self.prune_dismissed(now)

    def prune_dismissed(self, now: float | None = None) -> bool:
        """Forget sessions not seen running for a day, and keep the list bounded. True when it changed."""
        now = time.time() if now is None else now
        before = len(self.dismissed)
        self.dismissed = {sid: seen for sid, seen in self.dismissed.items() if now - seen <= DISMISSED_KEEP}
        if len(self.dismissed) > DISMISSED_MAX:
            newest = sorted(self.dismissed.items(), key=lambda item: item[1])[-DISMISSED_MAX:]
            self.dismissed = dict(newest)
        return len(self.dismissed) != before

    def save(self) -> None:
        private_dir(self.path.parent)
        data = dict(self._extra)
        data.update(
            lobby=self.lobby,
            since=self.since,
            control_port=self.control_port,
            control_token=self.control_token,
            picture_order=self.picture_order,
            picture_next=self.picture_next,
            lobby_look=self.lobby_look,
            picture_urls=self.picture_urls,
            quiet=self.quiet,
            quiet_away=self.away,
            dismissed_mirrors=self.dismissed,
            chats=self._entries("chats", self.chats),
            mirrors=self._entries("mirrors", self.mirrors),
            subagent_rooms=self._entries("subagent_rooms", self.subrooms),
            posts=self.posts,
            taps_waiting=self.taps_waiting,
            leave_due=self.leave_due,
            replaced_by=self.replaced_by,
            lobby_joined=self.lobby_joined,
        )
        _write_private(self.path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def open_chats(self) -> list[Chat]:
        return [c for c in self.chats.values() if not c.closed]

    def find(self, name_or_id: str) -> Chat | None:
        chat = self.chats.get(name_or_id)
        if chat is not None:
            return None if chat.closed else chat
        wanted = name_or_id.strip().casefold()
        for chat in self.open_chats():
            if chat.name.casefold() == wanted:
                return chat
        return None
