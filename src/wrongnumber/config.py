"""Settings and saved state.

Settings live in ``config.toml`` in the user's config folder. State that the
bridge keeps for itself (chats, sync position, local control port) lives in
``state.json`` next to it. Unknown keys in either file are kept as they are.
"""

from __future__ import annotations

import json
import os
import sys
import time
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

APP = "wrongnumber"


def config_dir() -> Path:
    override = os.environ.get("WRONGNUMBER_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP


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
    voice_replies: bool = True
    tts_voice: str = "en_GB-jenny_dioco-medium"
    announce_online: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def cwd(self) -> str:
        return self.default_cwd or str(Path.home())

    @property
    def files(self) -> Path:
        return Path(self.files_dir).expanduser() if self.files_dir else config_dir() / "files"


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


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
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# wrongnumber settings. See docs/CONFIGURATION.md.", ""]
    for f in fields(Config):
        if f.name == "extra":
            continue
        lines.append(f"{f.name} = {_toml_value(getattr(cfg, f.name))}")
    for k, v in cfg.extra.items():
        if isinstance(v, (str, int, bool, list)):
            lines.append(f"{k} = {_toml_value(v)}")
    _write_private(path, "\n".join(lines) + "\n")
    return path


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    # Created owner-only from the start, so the tokens are never readable by others.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: another program has the file open
            if attempt == 4:
                raise
            time.sleep(0.2)


@dataclass
class Chat:
    room_id: str
    name: str
    cwd: str
    session_id: str = ""
    closed: bool = False
    model: str = ""  # empty: the configured default
    mode: str = ""


class State:
    """Chats, the Matrix sync position and the local control port."""

    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "state.json"
        self.lobby: str = ""
        self.since: str = ""
        self.control_port: int = 0
        self.control_token: str = ""
        self.chats: dict[str, Chat] = {}
        self._extra: dict[str, Any] = {}
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.lobby = data.pop("lobby", "")
        self.since = data.pop("since", "")
        self.control_port = data.pop("control_port", 0)
        self.control_token = data.pop("control_token", "")
        for raw in data.pop("chats", []):
            known = {f.name for f in fields(Chat)}
            chat = Chat(**{k: v for k, v in raw.items() if k in known})
            self.chats[chat.room_id] = chat
        self._extra = data

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(self._extra)
        data.update(
            lobby=self.lobby,
            since=self.since,
            control_port=self.control_port,
            control_token=self.control_token,
            chats=[vars(c) for c in self.chats.values()],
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
