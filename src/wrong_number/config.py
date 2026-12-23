"""Settings and saved state.

Settings live in ``config.toml`` in the user's config folder. State that the
bridge keeps for itself (chats, sync position, local control port) lives in
``state.json`` next to it. Unknown keys in either file are kept as they are.
"""

from __future__ import annotations

import json
import math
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


def full_path(path: str) -> str:
    """A folder with its ~ written out, and on Windows with backslashes throughout: ~/a would become C:\\Users\\you/a."""
    return str(Path(os.path.expanduser(path))) if path else path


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
    # what load_config found wrong, in words: `mistakes` have a safe way to go on, `stops` don't (see _checked)
    mistakes: list[str] = field(default_factory=list)
    stops: list[str] = field(default_factory=list)
    wrong: dict[str, tuple[Any, Any]] = field(default_factory=dict)  # setting -> (as in the file, as used)

    @property
    def cwd(self) -> str:
        return full_path(self.default_cwd) or str(Path.home())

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


class ConfigError(Exception):
    """config.toml can't be read. The message names the file, the line where it is known, and what to do."""


NOT_SETTINGS = {"extra", "mistakes", "stops", "wrong"}  # fields of Config that aren't in config.toml
# Without these nothing works, or Claude would run without what you asked for: a wrong one stops the start
MUST_BE_RIGHT = {"homeserver", "user_id", "access_token", "device_id", "owner", "default_cwd", "claude_command",
                 "extra_args"}
# Used for a wrong value that can't be guessed, where the default would delete, close or allow something
SAFE = {"files_keep_days": 0, "close_idle_days": 0, "terminal_answers": False, "screenshots": False}
SWITCHED_OFF = {"auto_title": "off", "model": "", "voice_language": ""}  # what `false` means for a setting with text
WORDS = {"true": True, "yes": True, "on": True, "false": False, "no": False, "off": False}
SHAPES = {
    "extra_args": 'a list with each word in its own quotes, like ["--add-dir", "/data"]',
    "folder_roots": 'a list of folders in quotes, like ["~/Apps", "~/Projects"]',
    "folders": 'names and folders between braces, like { site = "~/Apps/site" }',
    "resident": "tables that each start with [[resident]], with two brackets on both sides",
}


def _shape(name: str, default: Any) -> str:
    """What a setting must look like, in words."""
    if name in SHAPES:
        return SHAPES[name]
    if isinstance(default, bool):
        return "true or false, without quotes"
    if isinstance(default, (int, float)):
        return f"a number without quotes, like {default or 60}"
    return "text in quotes" + (f', like "{default}"' if default else "")


def _is_right(name: str, default: Any, value: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isnan(value)
    if name == "show_cost" and isinstance(value, bool):
        return True  # context.cost_shown takes these too
    if name in ("extra_args", "folder_roots"):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if name == "folders":
        return isinstance(value, dict) and all(isinstance(v, str) for v in value.values())
    return isinstance(value, type(default))  # a [[resident]] table's own keys are checked where they are used


def _meant(name: str, default: Any, value: Any) -> Any:
    """What a value of the wrong type can only mean, like the number in "30". None when that isn't plain."""
    if isinstance(default, bool):
        if isinstance(value, str):
            return WORDS.get(value.strip().casefold())
        return bool(value) if value in (0, 1) else None
    if isinstance(default, (int, float)):
        if value is False:
            return 0  # switched off
        if isinstance(value, str) and re.fullmatch(r"\s*[+-]?[0-9]{1,9}(\.[0-9]{1,9})?\s*", value):
            return float(value) if "." in value else int(value)
        return None
    if value is False:
        return SWITCHED_OFF.get(name)
    if name == "folder_roots":
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else (
            [value] if isinstance(value, str) else None)
    if name == "folders" and isinstance(value, dict):
        return {k: v for k, v in value.items() if isinstance(v, str)}
    if name == "resident" and isinstance(value, dict):
        return [value]  # [resident], with one bracket
    return None


def _checked(cfg: Config, data: dict[str, Any], text: str) -> None:
    """Put the settings in cfg. One of the wrong type is named in cfg.stops, or in cfg.mistakes with what is used
    instead: what it can only mean, else a safe value, else the default. Values are never quoted: they can be secret."""
    defaults = Config()
    for f in fields(Config):
        if f.name in NOT_SETTINGS or f.name not in data:
            continue
        name, value, default = f.name, data[f.name], getattr(defaults, f.name)
        at = next((f" (line {n})" for n, line in enumerate(text.splitlines(), 1)
                   if re.match(rf"\s*\[*\s*[\"']?{name}[\"']?\s*[\]=]", line)), "")
        if _is_right(name, default, value):
            setattr(cfg, name, value)
            if name in ("default_cwd", "files_dir", "claude_command") and re.search(r"[\x00-\x1f]", value):
                cfg.mistakes.append(f"`{name}`{at} isn't a usable path: in double quotes a backslash has a special "
                                    "meaning. Put a Windows path in single quotes, like 'C:\\Users\\you\\Files'.")
            continue
        must = f"`{name}`{at} must be {_shape(name, default)}."
        if name in MUST_BE_RIGHT:
            cfg.stops.append(must)
            used = default
        else:
            used = _meant(name, default, value)
            if used is None:
                used = SAFE.get(name, default)
            shown = "what is usable in it" if isinstance(used, (list, dict)) and used else _toml_value(used)
            cfg.mistakes.append(f"{must} Until you correct it, {shown} is used.")
        setattr(cfg, name, used)
        cfg.wrong[name] = (value, used)


def _parse(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        data = _with_added_tables(text)
        if data is None:
            raise
        return data


def _with_added_tables(text: str) -> dict[str, Any] | None:
    """Setup used to write `resident = []` (or every [[resident]] table on that one line) and `folders = {}`. TOML
    allows no table of that name after it, though the docs say to add one. Such a line is read by itself here, and
    the tables come on top. None when something else is wrong with the file."""
    lines = text.split("\n")
    first: dict[str, Any] = {}
    for n, line in enumerate(lines):
        if line.lstrip().startswith("["):
            break  # the tables: setup's lines are above them
        if re.match(r"\s*(resident|folders)\s*=", line):
            try:
                first.update(tomllib.loads(line))
            except tomllib.TOMLDecodeError:
                return None
            lines[n] = ""
    try:
        data = tomllib.loads("\n".join(lines)) if first else {}
    except tomllib.TOMLDecodeError:
        return None
    for name, value in first.items():
        added = data.get(name, type(value)())
        if isinstance(value, list) and isinstance(added, list):
            data[name] = value + added
        elif isinstance(value, dict) and isinstance(added, dict):
            data[name] = {**value, **added}
        else:
            return None
    return data or None


def _what_is_wrong(text: str, error: str) -> str:
    """A TOML error in words, with its line."""
    found = re.search(r"\s*\(at (?:line (\d+), column \d+|end of document)\)$", error)
    what = error[: found.start()] if found else error
    number = int(found[1]) if found and found[1] else 0
    lines = text.split("\n")
    if "overwrite" in what:  # the parser is past the line by then: look for the setting itself
        seen: dict[str, int] = {}
        for n, line in enumerate(lines, 1):
            if line.lstrip().startswith("["):
                seen = {}
            key = re.match(r"\s*([A-Za-z0-9_-]+)\s*=", line)
            if key and key[1] in seen:
                return f"`{key[1]}` is in it twice, on lines {seen[key[1]]} and {n}. Delete one of them."
            if key:
                seen[key[1]] = n
    line = lines[number - 1] if 0 < number <= len(lines) else ""
    hint = ""
    if "\\" in line and '"' in line:
        hint = " A Windows path needs single quotes, like 'C:\\Users\\you\\Files'."
    elif what == "Invalid value":
        hint = " Text needs quotes around it, true, false and numbers don't."
    where = f"on line {number}" if number else "near its end"
    return f"there is a mistake {where}: {what[:1].lower() + what[1:]}.{hint}"


def load_config(path: Path | None = None) -> Config:
    """The settings. A setting of the wrong type is named in cfg.mistakes or cfg.stops; a file that can't be read
    at all raises ConfigError."""
    path = path or config_dir() / "config.toml"
    if not path.exists():
        return Config()
    try:
        text = path.read_text(encoding="utf-8-sig")  # Notepad can put a byte order mark in front
        data = _parse(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"The settings in {path} can't be read: {_what_is_wrong(text, str(exc))}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"The settings in {path} can't be read: the file isn't saved as UTF-8. Open it in your "
                          "editor and save it again with the encoding UTF-8.") from None
    except OSError as exc:
        raise ConfigError(f"The settings in {path} can't be read: {exc.strerror or exc}.") from None
    cfg = Config()
    _checked(cfg, data, text)
    known = {f.name for f in fields(Config)} - NOT_SETTINGS
    cfg.extra = {k: v for k, v in data.items() if k not in known}
    return cfg


def _is_tables(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def save_config(cfg: Config, path: Path | None = None) -> Path:
    path = path or config_dir() / "config.toml"
    private_dir(path.parent)
    lines = ["# wrong-number settings. See docs/CONFIGURATION.md.", ""]
    tables: list[tuple[str, Any]] = []  # these go last, as TOML requires
    for f in fields(Config):
        if f.name in NOT_SETTINGS:
            continue
        value = getattr(cfg, f.name)
        if f.name in cfg.wrong and value == cfg.wrong[f.name][1]:
            value = cfg.wrong[f.name][0]  # a mistake stays as you wrote it, for you to correct
        if f.name in ("resident", "folders") and not value:
            continue  # with an empty one in the file, TOML doesn't let you add the table
        if f.name == "resident" and (_is_tables(value) or isinstance(value, dict)):
            tables.append((f.name, value))
        else:
            lines.append(f"{f.name} = {_toml_value(value)}")
    for k, v in cfg.extra.items():
        if isinstance(v, dict) or _is_tables(v):
            tables.append((k, v))
        else:
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    for k, v in tables:
        key = _toml_key(k)
        if isinstance(v, dict):
            lines += ["", f"[{key}]"] + [f"{_toml_key(kk)} = {_toml_value(vv)}" for kk, vv in v.items()]
            continue
        for entry in v:  # with its own tables ([resident.commands]) after its other keys
            lines += ["", f"[[{key}]]"]
            lines += [f"{_toml_key(kk)} = {_toml_value(vv)}" for kk, vv in entry.items() if not isinstance(vv, dict)]
            for kk, vv in entry.items():
                if isinstance(vv, dict):
                    lines += [f"[{key}.{_toml_key(kk)}]"]
                    lines += [f"{_toml_key(kkk)} = {_toml_value(vvv)}" for kkk, vvv in vv.items()]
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


def sendable_name(path: str | Path) -> str:
    """The file's name as text that can be sent and shown. On Linux a name can hold bytes that aren't valid UTF-8 (from
    an old archive or disk): each becomes "\ufffd"."""
    return os.fsencode(os.path.basename(path)).decode("utf-8", "replace")


def safe_name(name: str, max_bytes: int = 120, leading_dot: bool = False) -> str:
    """A file or folder name that is safe on every OS, cut to fit in max_bytes of UTF-8. leading_dot: a dot in front
    stays (`.gitignore`), for a name that something else is put before."""
    name = name.encode("utf-8", "replace").decode()  # half a character (a lone surrogate) can't be in a name
    # Brackets too: the saved path is quoted to Claude inside [ ... ]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\[\]]', "_", name).rstrip(" .").lstrip(" " if leading_dot else " .")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", name):
        name = "_" + name  # names Windows reserves for devices
    if len(name.encode()) > max_bytes:
        suffix = Path(name).suffix if len(Path(name).suffix) <= 10 else ""
        stem = name[: len(name) - len(suffix)]
        while stem and len((stem + suffix).encode()) > max_bytes:
            stem = stem[:-1]
        name = stem.rstrip(" .") + suffix
    return name or "file"


def folder_code(room_id: str) -> str:
    """What the name of a chat's own files folder ends in."""
    import hashlib

    return hashlib.sha256(room_id.encode()).hexdigest()[:8]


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
        chat.files_folder = f"{safe_name(chat.name, 80)} {folder_code(chat.room_id)}"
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
    # its conversations before a fresh start, oldest first: {"session": ID, "folders": the files folders it could read}
    past: list[dict[str, Any]] = field(default_factory=list)
    voice: bool = False  # !voice on: every reply in this chat is also spoken (not only answers to voice messages)
    name_auto: bool = False  # still called by the automatic "Chat N": takes Claude's session title once it has one
    context_warned: bool = False  # the "context nearly full" note was posted; cleared when it drops below again
    resident: bool = False  # kept open by a [[resident]] entry in config.toml: never closed for being idle
    fresh_at: float = 0.0  # when a resident chat last started a fresh session (fresh_daily)
    # What waits for the chat to be idle, kept so that a restart doesn't drop it (core.Bridge.apply_fresh)
    fresh_pending: bool = False  # !fresh or `wrong-number fresh` while Claude worked: start fresh once idle
    # own commands sent while Claude worked: {"word", "args", "sent" (time.time()), "after_fresh": sent while a fresh
    # start waited, "started": it is running, so it isn't run again after a restart}
    own_pending: list[dict[str, Any]] = field(default_factory=list)
    working: bool = False  # Claude is at work here; still set at the start, a stop of wrong-number cut it off
    on_way: int = 0  # messages that haven't reached Claude yet; the same goes for them
    cut_off: str = ""  # what the chat is still to be told about a restart (core.Bridge.after_restart)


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
        # files programs sent while nothing might buzz, posted later (posts.py): room, post (the event ID of the message
        # that says so), path (a copy), name, caption, tap (the event ID of the reaction under it), tries
        self.files_waiting: list[dict[str, Any]] = []
        self.leave_due: dict[str, float] = {}  # closed rooms the bot leaves later -> when (time.time())
        # closed rooms in leave_due -> the room their m.room.tombstone points at ("": marked, target unknown).
        # A room in leave_due but not here isn't marked yet: it waits for you to join the lobby (lobby_joined).
        self.replaced_by: dict[str, str] = {}
        self.lobby_joined: bool = True  # False from `clear` until you have joined the new lobby
        # room -> how many messages to it haven't gone out (matrix.py). Their text is kept in memory only, so what is
        # here after a restart is lost, and the chat is told how many
        self.undelivered: dict[str, int] = {}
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
        held = data.pop("files_waiting", [])
        self.files_waiting = [
            {**f, "tries": _int(f.get("tries"))} for f in held
            if isinstance(f, dict) and all(isinstance(f.get(k), str) for k in ("room", "post", "path", "name", "caption", "tap"))
        ] if isinstance(held, list) else []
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
        unsent = data.pop("undelivered", {})
        self.undelivered = {str(k): n for k, v in unsent.items()
                            if (n := _int(v)) > 0} if isinstance(unsent, dict) else {}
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
            if isinstance(chat.cwd, str) and chat.cwd.startswith("~"):
                # default_cwd used to be taken over with its ~, where Claude can't start
                chat.cwd = full_path(chat.cwd)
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
            files_waiting=self.files_waiting,
            leave_due=self.leave_due,
            replaced_by=self.replaced_by,
            lobby_joined=self.lobby_joined,
            undelivered=self.undelivered,
        )
        _write_private(self.path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def leave_rooms(self, keep: set[str]) -> int:
        """The bot is another account now, or yours is: only the rooms in `keep` still work. Chats in other rooms are
        closed (their session IDs stay, for `resume`), and what else was tied to those rooms or to the old server is
        dropped. Returns how many chats that closed."""
        gone = [c for c in self.open_chats() if c.room_id not in keep]
        for chat in gone:
            chat.closed = True
        if self.lobby not in keep:
            self.lobby, self.lobby_look, self.lobby_joined = "", 0, True
        self.since = ""  # a place in the old account's sync means nothing to another
        self.picture_urls = {}  # uploaded to the old server
        self.away = {}
        self.mirrors = {k: m for k, m in self.mirrors.items() if m.room_id in keep}
        self.subrooms = {k: r for k, r in self.subrooms.items() if k in keep}
        self.posts = {k: p for k, p in self.posts.items() if p.get("room") in keep}
        self.taps_waiting = [t for t in self.taps_waiting if t.get("room") in keep]
        self.leave_due = {k: w for k, w in self.leave_due.items() if k in keep}
        self.replaced_by = {k: r for k, r in self.replaced_by.items() if k in keep}
        return len(gone)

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
