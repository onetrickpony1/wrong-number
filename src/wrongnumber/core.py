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


IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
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
    prompt_event: str = ""  # the question waiting for an answer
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

    async def on_media(self, room_id: str, sender: str, kind: str, path: str,
                       name: str, mimetype: str, caption: str = "") -> None:
        """The owner sent a photo, file, video or voice message, already saved at ``path``.

        ``kind`` is image, audio, video or file. Voice messages are transcribed,
        and a transcript can answer a waiting question like a typed reply.
        """
        if sender != self.cfg.owner:
            return
        async with self._inbox.setdefault(room_id, asyncio.Lock()):
            chat = self.state.chats.get(room_id)
            if chat is None or chat.closed:
                if room_id == self.state.lobby:
                    await self.t.send(room_id, "Send files in a chat, not the lobby.", notice=True)
                return
            live = self._live(chat)
            if kind == "audio":
                text = await self._transcribe(room_id, path)
                if text is None:
                    return
                if live.waiting:
                    live.reply.set_result(text)
                    return
                live.voice_turn = True
                await self._to_claude(live, f"[Voice message, transcribed on this computer]\n{text}\n\n(The recording is saved at {path})")
                return
            size = os.path.getsize(path)
            note = f"[The user sent a {kind}: {name}, {_size(size)}, {mimetype or 'unknown type'}. Saved at {path}]"
            if caption and caption != name:
                note += f"\n{caption}"
            if kind == "image" and mimetype in IMAGE_TYPES and size <= MAX_INLINE_IMAGE:
                import base64

                with open(path, "rb") as fh:
                    data = base64.b64encode(fh.read()).decode()
                content = [
                    {"type": "image", "source": {"type": "base64", "media_type": mimetype, "data": data}},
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
        if not os.path.isfile(path):
            raise FileNotFoundError(f"no file at {path}")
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

    async def on_room_renamed(self, room_id: str, name: str) -> None:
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
            words = shlex.split(text)
        except ValueError:
            words = text.split()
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
            live.chat.model = args[0]
            self.state.save()
            if live.session and live.session.running:
                await live.session.set_model(args[0])
            await self.t.send(room, f"Model is now `{args[0]}` for this chat.", notice=True)
        elif cmd == "mode":
            if not args:
                await self.t.send(room, f"Permission mode: `{live.chat.mode or self.cfg.permission_mode}`.", notice=True)
                return
            mode = next((m for m in MODES if m.casefold() == args[0].casefold()), None)
            if mode is None:
                await self.t.send(room, "Modes: " + ", ".join(f"`{m}`" for m in MODES) + ".", notice=True)
                return
            live.chat.mode = mode
            self.state.save()
            if live.session and live.session.running:
                await live.session.set_mode(mode)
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
        return folder / f"{datetime.now():%Y-%m-%d %H%M%S} {name}"

    async def _to_claude(self, live: Live, text: str | list[dict[str, Any]]) -> None:
        if live.chat.closed:
            return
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
            # Text closes the current progress message; later steps start a new one below.
            if live.progress_event:
                await self._progress(live, final=True, segment_only=True)
            live.activity.new_segment()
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
            if live.activity.feed(event) and self.cfg.show_tools and current():
                self._schedule_progress(live)

        async def permission(name: str, tool_input: dict[str, Any], _req: dict[str, Any]) -> Decision:
            asked_at = time.monotonic()
            if not current():
                return Decision(False, "The chat was stopped.")
            return await self._ask_permission(live, name, tool_input, asked_at, current)

        async def busy(on: bool) -> None:
            if current() or not on:
                await self._set_typing(live, on)
            if on:
                live.activity.reset_turn()
                live.progress_event = ""
                live.turn_text = []
            elif current():
                await self._end_turn(live)

        async def session_id(sid: str) -> None:
            if live.chat.session_id != sid:
                live.chat.session_id = sid
                self.state.save()

        async def ended(code: int | None, stderr: str) -> None:
            if not current():
                return  # stopped on purpose
            live.session = None
            live.always = False
            _stop_reply(live)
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
            live.prompt_event = event_id if isinstance(event_id, str) else ""
            if live.prompt_event:
                for key in reactions:  # ready-made reactions to tap
                    try:
                        await self.t.react(live.chat.room_id, live.prompt_event, key)
                    except Exception:
                        log.debug("adding a reaction failed", exc_info=True)
            # Only now, so a message sent before the question appeared isn't taken as the answer.
            fut = asyncio.get_running_loop().create_future()
            live.reply = fut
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
        if name in ("Edit", "Write", "MultiEdit") and len(render.edit_diff(name, tool_input)) > 1500:
            # Too long to read in the prompt: attach the whole change as a file first.
            diff = render.edit_diff(name, tool_input)
            stem = Path(tool_input.get("file_path") or "change").name
            path = self._outgoing(live, f"{stem}.diff" if name != "Write" or diff.startswith("---") else stem)
            path.write_text(diff, encoding="utf-8")
            await self.t.send_file(live.chat.room_id, str(path), f"Full change to {stem}")
        verdict, reason = render.parse_permission_reply(
            await self._ask(live, render.permission_prompt(name, tool_input))
        )
        if verdict == "always":
            live.always = True
        if verdict in ("yes", "always"):
            return Decision(True)
        return Decision(False, f"The user said no: {reason}" if reason else "The user said no.")

    def _schedule_progress(self, live: Live) -> None:
        """Update the progress message now, or within 2 seconds if it changed just now."""
        if live.progress_task and not live.progress_task.done():
            return
        wait = max(0.0, 2.0 - (time.monotonic() - live.progress_at)) if live.progress_event else 0.0

        async def later() -> None:
            await asyncio.sleep(wait)
            await self._progress(live)

        live.progress_task = asyncio.create_task(later())

    async def _progress(self, live: Live, final: bool = False, segment_only: bool = False) -> None:
        if not live.activity.has_progress():
            return
        if final and live.progress_task and not live.progress_task.done():
            live.progress_task.cancel()
        text = live.activity.render(done=final and not segment_only)
        if segment_only:
            text = text.rsplit("\n", 1)[0] if "\n" in text else text  # drop the "working" line
        live.progress_at = time.monotonic()
        try:
            if live.progress_event:
                await self.t.edit(live.chat.room_id, live.progress_event, text)
            else:
                live.progress_event = await self.t.send(live.chat.room_id, text, notice=True) or ""
        except Exception:
            log.debug("progress update failed", exc_info=True)

    async def _end_turn(self, live: Live) -> None:
        """Claude finished: close the progress message, and answer a voice message by voice."""
        if self.cfg.show_tools and live.activity.has_progress():
            await self._progress(live, final=True)
        elif not live.turn_text and live.activity.turn_tools:
            await self.t.send(live.chat.room_id, "✓ Done.")  # a normal message, so the phone buzzes
        live.progress_event = ""
        if live.voice_turn and live.turn_text and self.speaker and self.cfg.voice_replies:
            self._spawn(self._speak(live, "\n\n".join(live.turn_text)))
        live.voice_turn = False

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
        session, live.session = live.session, None
        live.always = False
        live.stopped_at = time.monotonic()
        _stop_reply(live)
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
