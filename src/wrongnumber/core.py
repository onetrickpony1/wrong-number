"""The bridge itself: chats, commands, permission questions and notifications.

This module knows nothing about Matrix. It talks to a ``Transport``, so the
same logic is tested with a fake one and run with the Matrix one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from . import render
from .activity import Activity
from .config import Chat, Config, State
from .session import ClaudeSession, Decision, Handlers

log = logging.getLogger(__name__)

LOBBY_HELP = """**wrongnumber lobby.** Each chat with me is its own Claude session on this computer.

- `new NAME` opens a new chat. Add `in FOLDER` to start in that folder, like `new site fixes in ~/Apps/site`.
- `resume SESSION-ID [NAME]` opens a chat on a session you started in a terminal.
- `list` shows your chats and what each is doing.
- `usage` shows how much of your Claude limits is used.
- `close NAME` ends a chat. Its session stays on disk, so `claude --resume` still finds it.
- `help` shows this.

You can also invite me to a new unencrypted room from your app: it becomes a new session."""

CHAT_HELP = """**Chat commands.**
- `!stop` interrupts what Claude is doing, and answers no to a waiting question.
- `!agents` lists the subagents Claude started. `!agent N` shows what one reported.
- `!model NAME` switches model for this chat (`opus`, `sonnet`, `haiku` or a full name). `!model` shows it.
- `!mode NAME` switches permission mode: `default`, `acceptEdits`, `plan`, `auto`. `!mode` shows it.
- `!usage` shows how much of your Claude limits is used.
- `!restart` restarts Claude in this chat. The conversation carries on.
- `!status` shows the folder, session ID and state.
- `!close` ends this chat.
Anything else goes to Claude."""

CHAT_COMMANDS = {"stop", "restart", "status", "close", "help", "agents", "agent", "model", "mode", "usage"}
MODES = ("default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions")


class Stopped(Exception):
    """The owner or the bridge stopped a waiting question. It is answered no."""


def _stop_reply(live: "Live") -> None:
    if live.waiting:
        live.reply.set_exception(Stopped())


MAX_INLINE_IMAGE = 3_500_000  # bytes; bigger images are passed as a path for Claude to open


class Transport(Protocol):
    # send and send_file return the new event's ID, or "" when it failed
    async def send(self, room_id: str, text: str, *, notice: bool = False) -> str: ...
    async def send_file(self, room_id: str, path: str, caption: str = "", voice_seconds: float | None = None) -> str: ...
    async def edit(self, room_id: str, event_id: str, text: str, *, notice: bool = True) -> bool: ...
    async def react(self, room_id: str, event_id: str, key: str) -> None: ...
    async def typing(self, room_id: str, on: bool) -> None: ...
    async def create_room(self, name: str, topic: str = "") -> str: ...
    async def leave(self, room_id: str) -> None: ...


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
    prompt_event: str = ""  # the question waiting for an answer
    prompt_keys: tuple[str, ...] = ()  # the reactions that answer it
    turn_text: list[str] = field(default_factory=list)
    voice_turn: bool = False  # the turn was started by a voice message

    @property
    def waiting(self) -> bool:
        return self.reply is not None and not self.reply.done()


SessionFactory = Callable[..., ClaudeSession]


class Bridge:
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
        self.t = transport
        self.session_factory = session_factory
        self.live: dict[str, Live] = {}
        self._tasks: set[asyncio.Task] = set()
        self._inbox: dict[str, asyncio.Lock] = {}
        self.transcriber = transcriber
        self.speaker = speaker
        self.usage: dict[str, Any] = {}

    # entry points called by the transport

    async def on_message(self, room_id: str, sender: str, text: str) -> None:
        if sender != self.cfg.owner:
            return
        text = text.strip()
        if not text:
            return
        # These skip the room's queue, so they work while a file is still downloading
        # or a voice message is being transcribed: !stop, and answers to a waiting question.
        live = self.live.get(room_id)
        chat = self.state.chats.get(room_id)
        if live and chat and not chat.closed:
            parts = text[1:].split() if text.startswith("!") and len(text) > 1 else []
            word = parts[0].casefold() if parts else ""
            if word == "stop":
                await self._chat_command(live, "stop")
                return
            if live.waiting and word not in CHAT_COMMANDS:
                live.reply.set_result(text)
                return
        # One message at a time per room, in order, without holding up other rooms.
        async with self._inbox.setdefault(room_id, asyncio.Lock()):
            if room_id == self.state.lobby:
                await self._lobby(text)
                return
            chat = self.state.chats.get(room_id)
            if chat is None or chat.closed:
                return
            live = self._live(chat)
            parts = text[1:].split() if text.startswith("!") and len(text) > 1 else []
            word = parts[0].casefold() if parts else ""
            if word in CHAT_COMMANDS:
                await self._chat_command(live, word, parts[1:])
                return
            if live.waiting:
                live.reply.set_result(text)
                return
            await self._to_claude(live, text)

    async def on_media(self, room_id: str, sender: str, kind: str, path: str | Callable[[str], Any],
                       name: str, mimetype: str, caption: str = "") -> None:
        """The owner sent a photo, file, video or voice message.

        ``kind`` is image, voice, audio, video or file. ``path`` is the saved file,
        or a coroutine function the transport gives to download it: it is called
        with the chat's name only once this message's turn in the room has come,
        so a photo and the text sent after it reach Claude in that order, and
        nothing is downloaded for the lobby or a closed chat. Voice messages are
        transcribed, and a transcript can answer a waiting question.
        """
        if sender != self.cfg.owner:
            return
        async with self._inbox.setdefault(room_id, asyncio.Lock()):
            chat = self.state.chats.get(room_id)
            if chat is None or chat.closed:
                if room_id == self.state.lobby:
                    await self.t.send(room_id, "Send files in a chat, not the lobby.", notice=True)
                return
            if callable(path):
                try:
                    path = await path(chat.name)
                except Exception as exc:
                    log.warning("download failed: %s", exc)
                    await self.t.send(room_id, f"I couldn't save that file: {exc}", notice=True)
                    return
            live = self._live(chat)
            if kind == "voice":
                text = await self._transcribe(room_id, path)
                if text is None:
                    return
                if live.waiting:
                    live.reply.set_result(text)
                    return
                await self._to_claude(live, f"[Voice message, transcribed on this computer]\n{text}\n\n(The recording is saved at {path})", voice=True)
                return
            size = os.path.getsize(path)
            sniffed = _sniff_image(path) if kind == "image" else None
            note = f"[The user sent a {kind}: {name}, {_size(size)}, {sniffed or mimetype or 'unknown type'}. Saved at {path}]"
            if caption and caption != name:
                note += f"\n{caption}"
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
                await self._to_claude(live, content)
            else:
                await self._to_claude(live, note)

    async def _transcribe(self, room_id: str, path: str) -> str | None:
        if self.transcriber is None:
            await self.t.send(room_id, "Voice messages aren't set up on this computer. Reinstall with the voice extra: `uv tool install --force 'wrongnumber[voice]'`", notice=True)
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
        await self.t.send(room_id, f"🎤 {text}", notice=True)
        return text

    async def on_reaction(self, room_id: str, sender: str, event_id: str, key: str) -> None:
        """A reaction: answers a waiting question when it is on that question."""
        if sender != self.cfg.owner:
            return
        live = self.live.get(room_id)
        if live is None or not live.waiting or event_id != live.prompt_event:
            return
        if not any(render.same_emoji(key, k) for k in live.prompt_keys):
            return  # only the reactions offered on that question count
        answer = render.reaction_answer(key)
        if answer:
            live.reply.set_result(answer)

    async def announce(self, text: str) -> None:
        if self.cfg.announce_online and self.state.lobby:
            await self.t.send(self.state.lobby, text, notice=True)

    def usage_text(self) -> str:
        return render.usage_text(self.usage)

    async def send_file(self, target: str, path: str, caption: str = "") -> str:
        """Post a file from this computer into a chat (the send command)."""
        chat = self.state.find(target) if target else None
        if target and chat is None:
            raise LookupError(f"no open chat called {target!r}")
        real = Path(path).resolve()
        if not real.is_file():
            raise FileNotFoundError(f"no file at {path}")
        from .config import config_dir

        home = config_dir().resolve()
        secrets = [home / "config.toml", home / "state.json", self.state.path]
        if any(p.exists() and os.path.samefile(real, p) for p in secrets) or (
            real.is_relative_to(home) and not real.is_relative_to(self.cfg.files.resolve())
        ):
            # config.toml and state.json hold the bot's tokens
            raise PermissionError("wrongnumber's own settings files can't be sent")
        if real.stat().st_size > self.cfg.max_file_mb * 1024 * 1024:
            raise PermissionError(f"the file is over the {self.cfg.max_file_mb} MB limit (max_file_mb)")
        path = str(real)
        room = chat.room_id if chat else self.state.lobby
        if not await self.t.send_file(room, path, caption):
            raise RuntimeError("the chat server didn't take the file")
        return room

    async def on_invite(self, room_id: str, sender: str, room_name: str) -> bool:
        """The owner invited the bot to a new room. Returns True to join it."""
        if sender != self.cfg.owner:
            return False
        if room_id == self.state.lobby or room_id in self.state.chats:
            chat = self.state.chats.get(room_id)
            if chat and chat.closed:
                chat.closed = False
                self.state.save()
            return True
        name = room_name or self._next_name()
        self.state.chats[room_id] = Chat(room_id=room_id, name=name, cwd=self.cfg.cwd)
        self.state.save()
        return True

    async def on_joined(self, room_id: str) -> None:
        """The bot finished joining a room the owner invited it to."""
        chat = self.state.chats.get(room_id)
        if chat and not chat.closed and chat.room_id not in self.live:
            await self._greet(room_id)

    async def on_encrypted(self, room_id: str, sender: str = "") -> None:
        """The room is end-to-end encrypted, which this bridge can't read."""
        if sender and sender not in (self.cfg.owner, self.cfg.user_id):
            return
        if room_id == self.state.lobby:
            await self.t.send(room_id, "This lobby is now end-to-end encrypted, and wrongnumber can't read encrypted messages. Run `wrongnumber setup` again after removing `lobby` from state.json to get a new lobby.", notice=True)
            return
        chat = self.state.chats.get(room_id)
        if chat is None or chat.closed:
            return
        await self.t.send(
            room_id,
            "This chat is end-to-end encrypted, and wrongnumber can't read encrypted messages, so I'm leaving it. "
            "Open new chats from the lobby with `new NAME` instead.",
            notice=True,
        )
        await self._close(chat, leave=True, tell_lobby=True)

    async def on_owner_left(self, room_id: str) -> None:
        chat = self.state.chats.get(room_id)
        if chat and not chat.closed:
            await self._close(chat, leave=True, tell_lobby=True)

    async def on_room_renamed(self, room_id: str, name: str, sender: str = "") -> None:
        if sender and sender not in (self.cfg.owner, self.cfg.user_id):
            return
        chat = self.state.chats.get(room_id)
        if chat and name:
            chat.name = name
            self.state.save()

    async def notify(self, target: str, text: str, wake: bool = False) -> str:
        """Post a message from outside (the notify command). Returns the room used."""
        chat = self.state.find(target) if target else None
        if target and chat is None:
            raise LookupError(f"no open chat called {target!r}")
        room = chat.room_id if chat else self.state.lobby
        if not await self.t.send(room, text):
            raise RuntimeError("the chat server didn't take the message")
        if wake and chat and not chat.closed:
            await self._to_claude(self._live(chat), f"[notification] {text}")
        return room

    async def reap_idle(self) -> None:
        """Stop sessions that have been quiet for longer than idle_minutes."""
        limit = self.cfg.idle_minutes * 60
        if limit <= 0:
            return
        now = time.monotonic()
        for live in list(self.live.values()):
            s = live.session
            if s and s.running and not s.busy and not live.waiting and now - s.last_active > limit:
                log.info("stopping idle chat %s", live.chat.name)
                await self._stop_session(live)

    async def shutdown(self) -> None:
        for live in list(self.live.values()):
            await self._stop_session(live, everything=True)

    # lobby

    async def _lobby(self, text: str) -> None:
        try:
            # Windows paths use backslashes, which POSIX splitting would read as escapes.
            words = shlex.split(text, posix=os.name != "nt")
        except ValueError:
            words = text.split()
        words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w for w in words]
        if not words:
            return
        cmd, args = words[0].casefold().lstrip("/!"), words[1:]
        if cmd == "new":
            name, cwd = _split_in(args)
            await self._new_chat(name or self._next_name(), cwd)
        elif cmd == "resume" and args:
            sid = args[0]
            try:
                sid = str(uuid.UUID(sid))
            except ValueError:
                await self.t.send(self.state.lobby, f"`{sid}` isn't a session ID. They look like `123e4567-e89b-12d3-a456-426614174000`.", notice=True)
                return
            name, cwd = _split_in(args[1:])
            cwd = cwd or find_session_cwd(sid)
            if not cwd:
                await self.t.send(self.state.lobby, f"I can't find session `{sid}` on this computer. Add `in FOLDER` if it ran somewhere I don't know.", notice=True)
                return
            await self._new_chat(name or f"Resumed {sid[:8]}", cwd, session_id=sid)
        elif cmd == "usage":
            await self.t.send(self.state.lobby, self.usage_text(), notice=True)
        elif cmd in ("list", "ls", "chats"):
            await self.t.send(self.state.lobby, self._list_text(), notice=True)
        elif cmd == "close" and args:
            chat = self.state.find(" ".join(args))
            if not chat:
                await self.t.send(self.state.lobby, f"No open chat called {' '.join(args)!r}.", notice=True)
                return
            await self._close(chat, leave=True, tell_lobby=False)
            await self.t.send(self.state.lobby, f"Closed **{chat.name}**.", notice=True)
        else:
            await self.t.send(self.state.lobby, LOBBY_HELP, notice=True)

    async def _new_chat(self, name: str, cwd: str | None, session_id: str = "") -> None:
        folder = os.path.expanduser(cwd) if cwd else self.cfg.cwd
        if not os.path.isdir(folder):
            await self.t.send(self.state.lobby, f"The folder `{folder}` doesn't exist.", notice=True)
            return
        if self.state.find(name):
            await self.t.send(self.state.lobby, f"There is already a chat called **{name}**.", notice=True)
            return
        try:
            room = await self.t.create_room(name, topic=f"Claude in {folder}")
        except Exception as exc:
            log.exception("creating a room failed")
            await self.t.send(self.state.lobby, f"I couldn't open the chat: {exc}", notice=True)
            return
        self.state.chats[room] = Chat(room_id=room, name=name, cwd=folder, session_id=session_id)
        self.state.save()
        await self._greet(room)
        await self.t.send(self.state.lobby, f"Opened **{name}**. Look for it in your chat list.", notice=True)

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
            lines.append(f"- **{chat.name}**: {self._status(self.live.get(chat.room_id))}, `{chat.cwd}`")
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
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("could not create %s", folder)
        return folder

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
        return live

    async def _chat_command(self, live: Live, cmd: str, args: list[str] | None = None) -> None:
        args = args or []
        room = live.chat.room_id
        if cmd == "stop":
            answered = live.waiting
            live.stopped_at = time.monotonic()
            _stop_reply(live)
            if live.session and live.session.running and live.session.busy:
                await live.session.interrupt()
                await self.t.send(room, "Stopping.", notice=True)
            elif not answered:
                await self.t.send(room, "Nothing is running.", notice=True)
        elif cmd == "restart":
            await self._stop_session(live)
            await self.t.send(room, "Restarted. Your next message carries on the conversation.", notice=True)
        elif cmd == "status":
            s = live.session
            sid = (s.session_id if s else live.chat.session_id) or "not started yet"
            await self.t.send(room, f"`{live.chat.cwd}`, session `{sid}`, {self._status(live)}.", notice=True)
        elif cmd == "close":
            await self._close(live.chat, leave=True, tell_lobby=True)
        elif cmd == "agents":
            await self.t.send(room, live.activity.agent_list(), notice=True)
        elif cmd == "agent":
            detail = live.activity.agent_detail(int(args[0])) if args and args[0].isdigit() else None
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
            self.state.save()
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
            self.state.save()
            await self.t.send(room, f"Permission mode is now `{mode}` for this chat.", notice=True)
        elif cmd == "usage":
            await self.t.send(room, self.usage_text(), notice=True)
        else:
            await self.t.send(room, CHAT_HELP, notice=True)

    async def _send_long(self, live: Live, head: str, body: str, filename: str) -> None:
        """Send a heading and text. Long text goes as a file, with the start shown."""
        room = live.chat.room_id
        if len(body) <= 6000:
            await self.t.send(room, f"{head}\n\n{body}")
            return
        path = self._outgoing(live, filename)
        path.write_text(body, encoding="utf-8")
        await self.t.send(room, f"{head}\n\n{body[:1500]}\n\n[The full text is in the attached file]")
        await self.t.send_file(room, str(path))

    def _outgoing(self, live: Live, name: str) -> Path:
        from datetime import datetime

        folder = self._files_folder() / "outgoing"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{datetime.now():%Y-%m-%d %H%M%S} {uuid.uuid4().hex[:6]} {name}"

    def prune_files(self) -> int:
        """Delete saved and generated files older than files_keep_days. Returns how many."""
        days = self.cfg.files_keep_days
        if days <= 0:
            return 0
        import re

        from .config import config_dir

        root = self.cfg.files.resolve()
        if not root.is_dir() or config_dir().resolve().is_relative_to(root):
            return 0  # never prune a folder that holds the settings
        cutoff = time.time() - days * 86400
        ours = re.compile(r"^\d{4}-\d{2}-\d{2} \d{6} ")  # only names wrongnumber gave
        removed = 0
        for folder in [root, *[p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]]:
            for sub in [folder, folder / "outgoing"]:
                if not sub.is_dir() or sub.is_symlink():
                    continue
                for path in sub.iterdir():
                    try:
                        if (ours.match(path.name) and path.is_file() and not path.is_symlink()
                                and path.stat().st_mtime < cutoff):
                            path.unlink()
                            removed += 1
                    except OSError:
                        continue
        return removed

    async def _to_claude(self, live: Live, text: str | list[dict[str, Any]], voice: bool = False) -> None:
        if live.chat.closed:
            return
        # A spoken reply only when the latest message was a voice message.
        live.voice_turn = voice
        async with live.life_lock:
            if live.chat.closed or self.live.get(live.chat.room_id) is not live:
                return
            try:
                if live.session is None or not live.session.running:
                    await self._make_room_for_one(live)
                    live.session = self._new_session(live)
                await live.session.send(text)
            except OSError as exc:  # includes BrokenPipeError and a missing command
                log.exception("sending to claude failed")
                live.session = None
                live.voice_turn = False
                await self.t.send(live.chat.room_id, f"Couldn't reach Claude: {exc}. Send your message again to retry.", notice=True)

    async def _make_room_for_one(self, starting: Live) -> None:
        running = [l for l in self.live.values() if l is not starting and l.session and l.session.running]
        if len(running) < max(1, self.cfg.max_running):
            return
        idle = [l for l in running if not l.session.busy and not l.waiting]
        if idle:
            oldest = min(idle, key=lambda l: l.session.last_active)
            log.info("max_running reached, putting %s to sleep", oldest.chat.name)
            await self._stop_session(oldest)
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
            live.turn_text.append(t)
            for part in render.split_message(t):
                await self.t.send(room, part)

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
                    self.state.save()
            if not current():
                return
            changed = live.activity.feed(event)
            while live.activity.finished_in_background:
                agent = live.activity.finished_in_background.pop(0)
                if agent.announced:
                    continue
                agent.announced = True
                n = live.activity.number_of(agent)
                await self.t.send(room, f"{agent.line()}\nFinished in the background. `!agent {n}` shows its report.", notice=True)
            # Between turns (a background subagent finishing) there is no message to update.
            if changed and self.cfg.show_tools and current() and live.session and live.session.busy:
                self._schedule_progress(live)

        async def permission(name: str, tool_input: dict[str, Any], _req: dict[str, Any]) -> Decision:
            asked_at = time.monotonic()
            if not current():
                return Decision(False, "The chat was stopped.")
            return await self._ask_permission(live, name, tool_input, asked_at, current)

        async def busy(on: bool) -> None:
            if on:
                # Synchronous, before any await, so a turn ending at the same moment
                # has already taken its snapshot.
                live.turn_gen += 1
                live.activity.reset_turn()
                live.progress_event = ""
                live.turn_text = []
            ending = not on and current()  # decided now: a stop during the await below doesn't cancel it
            if ending:
                end = self._turn_snapshot(live)
            if current() or not on:
                await self._set_typing(live, on)
            if ending:
                await self._end_turn(live, end)

        async def session_id(sid: str) -> None:
            if live.chat.session_id != sid:
                live.chat.session_id = sid
                self.state.save()

        async def ended(code: int | None, stderr: str) -> None:
            if not current():
                return  # stopped on purpose
            # Cleared before any await: a message arriving meanwhile must start a fresh
            # session that stays tracked, not one this handler then overwrites.
            live.session = None
            live.always = False
            _stop_reply(live)
            await self._abandon_progress(live, "■ Claude stopped")
            await self._set_typing(live, False)
            if not live.chat.closed:
                msg = f"Claude stopped (exit code {code}). Your next message starts it again."
                if stderr:
                    msg += "\n\n" + render.code_block(stderr[-1500:])
                await self.t.send(room, msg)

        async def error(detail: str) -> None:
            await self.t.send(room, f"Claude reported an error: {detail[:2000]}", notice=True)

        handlers = Handlers(text=text, tool=tool, permission=permission, busy=busy,
                            session_id=session_id, ended=ended, error=error, raw=raw)
        session = self.session_factory(
            handlers,
            cwd=live.chat.cwd,
            command=self.cfg.claude_command,
            session_id=live.chat.session_id,
            name=live.chat.name,
            permission_mode=live.chat.mode or self.cfg.permission_mode,
            model=live.chat.model or self.cfg.model,
            # Files the owner sends are saved here, so Claude may read them without asking.
            extra_args=["--add-dir", str(self._files_folder())] + list(self.cfg.extra_args),
            env={"WRONGNUMBER_CHAT": room},
        )
        me.append(session)
        return session

    async def _ask(self, live: Live, prompt: str, reactions: tuple[str, ...] = ("👍", "👎")) -> str:
        fut: asyncio.Future | None = None
        try:
            await self._set_typing(live, False)
            event_id = await self.t.send(live.chat.room_id, prompt)
            if not event_id:
                raise RuntimeError("the question couldn't be sent to the chat")
            # Only now, so a message sent before the question appeared isn't taken as
            # the answer, but before adding reactions, so an early tap counts.
            fut = asyncio.get_running_loop().create_future()
            live.reply = fut
            live.prompt_event = event_id if isinstance(event_id, str) else ""
            live.prompt_keys = reactions
            if live.prompt_event:
                for key in reactions:  # ready-made reactions to tap
                    if fut.done():
                        break
                    try:
                        await self.t.react(live.chat.room_id, live.prompt_event, key)
                    except Exception:
                        log.debug("adding a reaction failed", exc_info=True)
            return await fut
        finally:
            if fut is not None and live.reply is fut:
                live.reply = None
            if live.session and live.session.running and live.session.busy:
                await self._set_typing(live, True)

    async def _ask_permission(self, live: Live, name: str, tool_input: dict[str, Any],
                              asked_at: float = 0.0, current: Callable[[], bool] = lambda: True) -> Decision:
        async with live.ask_lock:
            if not current():
                return Decision(False, "The chat was stopped.")
            if asked_at and asked_at <= live.stopped_at:
                return Decision(False, "The user stopped this.")
            try:
                return await self._ask_permission_locked(live, name, tool_input)
            except Stopped:
                return Decision(False, "The user stopped this.")

    async def _ask_permission_locked(self, live: Live, name: str, tool_input: dict[str, Any]) -> Decision:
        if name == "AskUserQuestion":
            questions = tool_input.get("questions") or []
            answers: dict[str, str] = {}
            for i, q in enumerate(questions):
                options = len(q.get("options") or [])
                keys = tuple(render.NUMBER_EMOJI[:options]) if 0 < options <= 9 and not q.get("multiSelect") else ()
                reply = await self._ask(live, render.question_prompt(q, i, len(questions)), keys)
                answers[q.get("question", str(i))] = render.parse_question_reply(q, reply)
            return Decision(True, updated_input={**tool_input, "answers": answers})
        if live.always and name != "ExitPlanMode":
            return Decision(True)
        diff = None
        if name in ("Edit", "Write", "MultiEdit"):
            diff = await asyncio.to_thread(render.edit_diff, name, tool_input)  # big edits are slow to diff
            if len(diff) > 1500:
                # Too long to read in the prompt: attach the whole change as a file first.
                stem = Path(tool_input.get("file_path") or "change").name
                path = self._outgoing(live, f"{stem}.diff" if name != "Write" else f"new {stem}")
                path.write_text(diff, encoding="utf-8")
                await self.t.send_file(live.chat.room_id, str(path), f"Full {'change to' if name != 'Write' else 'new content of'} {stem}")
        verdict, reason = render.parse_permission_reply(
            await self._ask(live, render.permission_prompt(name, tool_input, diff))
        )
        if verdict == "always":
            live.always = True
        if verdict in ("yes", "always"):
            if name == "ExitPlanMode" and (live.chat.mode or self.cfg.permission_mode) == "plan":
                live.chat.mode = "default"  # the plan is approved: don't come back in plan mode
                self.state.save()
            return Decision(True)
        return Decision(False, f"The user said no: {reason}" if reason else "The user said no.")

    def _schedule_progress(self, live: Live) -> None:
        """Update the progress message now, or within 2 seconds if it changed just now."""
        if live.progress_task and not live.progress_task.done():
            return
        wait = max(0.0, 2.0 - (time.monotonic() - live.progress_at)) if live.progress_event else 0.0
        gen = live.turn_gen

        async def later() -> str:
            await asyncio.sleep(wait)
            async with live.progress_lock:
                if gen != live.turn_gen or not live.activity.has_progress():
                    return ""  # the turn this was for is over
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

        live.progress_task = asyncio.create_task(later())

    async def _write_progress(self, live: Live, event_id: str, text: str) -> str:
        """Edit the progress message, or send it when there is none. Returns its event ID."""
        live.progress_at = time.monotonic()
        try:
            if event_id:
                await self.t.edit(live.chat.room_id, event_id, text)
                return event_id
            return await self.t.send(live.chat.room_id, text, notice=True) or ""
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
        return {
            "gen": live.turn_gen,
            "segment": live.segment,
            "event": live.progress_event,
            # No new message just to repeat agent lines already shown above Claude's text
            "text": live.activity.render(done=True) if has else "",
            "tools": live.activity.turn_tools,
            "turn_text": list(live.turn_text),
            "voice": live.voice_turn,
            "task": live.progress_task,
        }

    async def _end_turn(self, live: Live, end: dict[str, Any]) -> None:
        """Claude finished: close the progress message, tell the phone, answer a voice message by voice."""
        if self.cfg.show_tools and end["text"]:
            created = await self._settle_progress(live, end["task"])
            async with live.progress_lock:
                event_id = end["event"]
                if not event_id and live.segment == end["segment"]:
                    event_id = created  # the first send of this segment landed after the snapshot
                await self._write_progress(live, event_id, end["text"])
                if live.progress_event == event_id:
                    live.progress_event = ""
        if not end["turn_text"] and end["tools"]:
            await self.t.send(live.chat.room_id, "✓ Done.")  # a normal message, so the phone buzzes
        if end["voice"] and end["turn_text"] and self.speaker and self.cfg.voice_replies:
            self._spawn(self._speak(live, "\n\n".join(end["turn_text"])))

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

        spoken = speakable(text)
        if not spoken:
            return
        path = self._outgoing(live, "reply.ogg")
        try:
            seconds = await self.speaker.speak(spoken, path)
            await self.t.send_file(live.chat.room_id, str(path), "", voice_seconds=seconds)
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

    async def _stop_session(self, live: Live, everything: bool = False) -> None:
        # Detach first, so a message that arrives meanwhile starts a fresh process
        # (with --resume) instead of writing into the one that is closing.
        # With everything=True (closing, shutting down) that fresh one is stopped too.
        was_busy = bool(live.session and live.session.busy)
        session, live.session = live.session, None
        live.always = False
        live.stopped_at = time.monotonic()
        _stop_reply(live)
        if was_busy:
            await self._abandon_progress(live, "■ Stopped")
        await self._set_typing(live, False)
        async with live.life_lock:
            # A start that was in progress has finished by now; stop that one too.
            for s in (session, live.session if everything else None):
                if s is None:
                    continue
                if s is live.session:
                    live.session = None
                try:
                    await s.stop()
                except Exception:
                    log.exception("stopping %s failed", live.chat.name)

    async def _close(self, chat: Chat, *, leave: bool, tell_lobby: bool) -> None:
        chat.closed = True
        self.state.save()
        live = self.live.pop(chat.room_id, None)
        if live:
            await self._stop_session(live, everything=True)
        if leave:
            try:
                await self.t.send(chat.room_id, "Chat closed. The session is saved, so `claude --resume` can open it in a terminal.", notice=True)
                await self.t.leave(chat.room_id)
            except Exception:
                log.exception("leaving %s failed", chat.room_id)
        if tell_lobby and self.state.lobby:
            await self.t.send(self.state.lobby, f"Closed **{chat.name}**.", notice=True)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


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


def _looks_like_path(text: str) -> bool:
    return (
        text.startswith(("~", "/", ".", "\\"))
        or "/" in text
        or "\\" in text
        or (len(text) > 1 and text[1] == ":")
    )
