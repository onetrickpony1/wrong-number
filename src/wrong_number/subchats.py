"""Subagent chats: each subagent Claude starts gets its own view-only chat, named after its parent.

A chat's progress message shows a line per subagent. With ``subagent_chats`` on, each one also gets a
room of its own (``Site fix › 2. Find the auth code``) that shows the task Claude gave it, its steps
(batched into one message edited in place, like the progress message), the text it writes, its report
and a finished line. Everything there is a notice, so nothing in these rooms buzzes the phone.

All writes to these rooms go through one worker that paces them (``PACE`` between any two, a message
edited at most every ``EDIT_EVERY`` seconds, a pause after making a room), so a burst of parallel
subagents can't hammer the server. The rooms are kept in ``state.json`` (``subagent_rooms``) and closed
with their chat, or by hand with ``!agents close``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import render
from .activity import AGENT_TOOLS, Subagent, _duration
from .config import SubRoom, write_new
from .render import tool_summary

if TYPE_CHECKING:
    from .core import Bridge, Live

log = logging.getLogger(__name__)

PACE = 0.5  # seconds between any two writes to subagent chats, all of them together
EDIT_EVERY = 2.0  # a steps message is edited at most this often, as the progress message is
CREATE_GAP = 1.0  # extra pause after making a room
MAX_OPEN = 20  # subagent chats one chat may have open; later subagents only show in the progress message
MAX_LINES = 12  # steps shown in one steps message; older ones are counted
PART = 6000  # characters per notice for a long task or report
MAX_SHOWN = 24000  # beyond this a task or report is saved on the computer instead of posted in full
LEAVE_TRIES = 3  # tries at leaving a subagent chat before it is forgotten anyway
LEAVE_RETRY = 60.0  # seconds between them
NAME_MAX = 60  # characters in a subagent chat's name, so it fits a phone's chat list


def room_name(parent: str, number: int, description: str) -> str:
    """`Site fix › 2. Find the auth code`, kept short for a phone's chat list."""
    clean = lambda s: re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", s)).strip()  # noqa: E731
    parent, description = clean(parent) or "Chat", clean(description) or "subagent"
    if len(parent) > 36:
        parent = parent[:35].rstrip() + "…"
    head = f"{parent} › {number}. "
    room = NAME_MAX - len(head)
    if len(description) > room:
        description = description[: max(1, room - 1)].rstrip() + "…"
    return head + description


@dataclass
class _Item:
    """One message in a subagent chat, in order: a text, or a steps message edited in place."""

    kind: str  # "text" or "steps"
    text: str = ""
    save: str = ""  # text: the whole of a long task or report, saved on the computer when this is posted
    sent: bool = False  # text: posted
    lines: list[str] = field(default_factory=list)  # steps
    dropped: int = 0
    event_id: str = ""
    dirty: bool = False  # steps: changed since it was last written
    open: bool = True  # steps: still the current one (later steps go into it)


class View:
    """A subagent chat while its subagent runs and until everything for it is posted."""

    def __init__(self, chat_room: str, agent: Subagent, name: str, topic: str, number: int, picture: int):
        self.chat_room = chat_room
        self.agent = agent
        self.name = name
        self.topic = topic
        self.number = number
        self.picture = picture
        self.rec: SubRoom | None = None  # set once its room exists
        self.items: list[_Item] = []
        self.finished = False  # its result and finished line are queued
        self.closing: str | None = None  # a note to post before leaving, once it is being closed
        self.failed = False
        self.last_edit = 0.0

    # what came in

    def _steps(self) -> _Item:
        if not self.items or self.items[-1].kind != "steps" or not self.items[-1].open:
            self.items.append(_Item("steps"))
        return self.items[-1]

    def step(self, line: str) -> None:
        item = self._steps()
        item.lines.append(line)
        if len(item.lines) > MAX_LINES:
            item.lines.pop(0)
            item.dropped += 1
        item.dirty = True

    def touch(self) -> None:
        """The subagent's state changed (its working time): refresh the open steps message, if any."""
        if self.items and self.items[-1].kind == "steps" and self.items[-1].open and self.items[-1].lines:
            self.items[-1].dirty = True

    def close_steps(self) -> None:
        if self.items and self.items[-1].kind == "steps" and self.items[-1].open:
            self.items[-1].open = False
            self.items[-1].dirty = bool(self.items[-1].lines)

    def say(self, text: str, save_as: str = "") -> None:
        """A text message: Claude's words in the subagent, its task or its report. Long text goes in several
        notices; beyond MAX_SHOWN the rest is saved on the computer and its path given."""
        self.close_steps()
        if len(text) > MAX_SHOWN and save_as:
            shown = render.split_message(render.cut_text(text, MAX_SHOWN), PART)
            for part in shown[:-1]:
                self.items.append(_Item("text", text=part))
            self.items.append(_Item("text", text=shown[-1], save=text))
            return
        for part in render.split_message(text, PART):
            self.items.append(_Item("text", text=part))

    def render_steps(self, item: _Item) -> str:
        out = []
        if item.dropped:
            out.append(f"… {item.dropped} earlier step{'s' if item.dropped != 1 else ''}")
        out += item.lines
        if out and item.open and self.agent.running:
            out.append(f"⏳ Working, {self.agent.elapsed()}")
        return "\n".join(out)

    def flushed(self) -> bool:
        return all((i.sent if i.kind == "text" else not i.dirty) for i in self.items)


def readable_report(text: str) -> str:
    """A subagent's report without the frame some setups wrap it in (a `<tools-used-before-summary>` note and
    a "[Subagent hand-back] ... The report follows:" paragraph, then the report indented), for reading on a
    phone. Anything else is left as it is."""
    text = re.sub(r"<tools-used-before-summary>.*?</tools-used-before-summary>\s*", "", text, flags=re.S)
    m = re.search(r"^\[Subagent hand-back\][^\n]*?The report follows:[ \t]*\n", text, flags=re.M)
    if m is None:
        return text.strip()
    body = text[m.end():].split("\n")
    if all(not line.strip() or line.startswith("  ") for line in body):
        body = [line[2:] for line in body]
    return "\n".join(body).strip()


def finished_line(agent: Subagent) -> str:
    tools = f"{agent.tools} tool{'s' if agent.tools != 1 else ''}"
    if agent.status == "completed":
        line = f"✓ Done in {agent.elapsed()}, {tools}."
    elif agent.status == "failed":
        line = f"✗ Failed after {agent.elapsed()}, {tools}."
    else:
        line = f"■ Stopped after {agent.elapsed()}, {tools}."
    if agent.output_file:
        line += f"\nFull log on the computer: {render.code_line(agent.output_file, 300)}"
    return line


class SubagentChats:
    def __init__(self, bridge: "Bridge"):
        self.b = bridge
        self.views: dict[str, View] = {}  # by the Agent tool use's ID
        self._chores: list[tuple[str, str, bool]] = []  # (room, note, then leave) for rooms without a view
        self._full: set[str] = set()  # chats told they have MAX_OPEN subagent chats open
        self._wake = asyncio.Event()
        self.closed = False  # shutting down
        self._tries: dict[str, int] = {}  # rooms the bot couldn't leave yet
        self._worker: asyncio.Task | None = None
        self._turn = 0

    @property
    def state(self):
        return self.b.state

    def by_room(self, room_id: str) -> SubRoom | None:
        return self.state.subrooms.get(room_id)

    def _view_of_room(self, room_id: str) -> View | None:
        return next((v for v in self.views.values() if v.rec and v.rec.room_id == room_id), None)

    # the chat's events

    def feed(self, live: "Live", event: dict[str, Any]) -> None:
        """Take one stream-json event of a chat (after its Activity has)."""
        if not self.b.cfg.subagent_chats:
            return
        agents = live.activity.agents
        kind = event.get("type")
        parent = event.get("parent_tool_use_id") or ""
        view = self.views.get(parent) if parent else None
        changed = False
        if kind == "assistant":
            content = (event.get("message") or {}).get("content") or []
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    name, tool_input = block.get("name", "?"), block.get("input") or {}
                    started = agents.get(block.get("id", "")) if name in AGENT_TOOLS else None
                    if view is not None:
                        if started is not None:
                            view.step(f"🤖 {render.plain(started.kind, 60)}: {render.plain(started.description, 100)}")
                        else:
                            view.step("→ " + tool_summary(name, tool_input, 120))
                        changed = True
                    if started is not None:
                        changed = self._start(live, started) or changed
                elif block.get("type") == "text" and view is not None and str(block.get("text", "")).strip():
                    view.say(str(block["text"]).strip())
                    changed = True
        elif kind == "user":
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    done = self.views.get(block.get("tool_use_id", ""))
                    if done is not None and not done.agent.background and not done.agent.running:
                        self._finish(done)
                        changed = True
        elif kind == "system" and str(event.get("subtype", "")).startswith("task_"):
            tid, task = event.get("tool_use_id", ""), event.get("task_id", "")
            for v in self.views.values():
                if v.chat_room != live.chat.room_id or v.finished:
                    continue
                if (tid and v.agent.tool_use_id == tid) or (task and v.agent.task_id == task):
                    v.touch()
                    if event.get("subtype") == "task_notification" and v.agent.background and not v.agent.running:
                        self._finish(v)  # the CLI sends task_updated (completed) first, then this, with the summary
                    changed = True
        if view is not None and not changed:
            view.touch()  # its working time moved on
        if changed or view is not None:
            self._kick()

    def _start(self, live: "Live", agent: Subagent) -> bool:
        if agent.tool_use_id in self.views:
            return False
        chat = live.chat
        open_here = sum(1 for r in self.state.subrooms.values() if r.chat_room == chat.room_id)
        open_here += sum(1 for v in self.views.values() if v.chat_room == chat.room_id and v.rec is None)
        if open_here >= MAX_OPEN:
            if chat.room_id not in self._full:
                self._full.add(chat.room_id)
                self.b._spawn(self.b.t.send(chat.room_id, f"This chat has {MAX_OPEN} subagent chats open, so new "
                                            "subagents only show here. `!agents close` closes the finished ones.",
                                            notice=True, quiet=True))
            return False
        number = live.activity.number_of(agent)
        above = self.views.get(agent.parent) if agent.parent else None
        base = above.name if above is not None else chat.name
        name = room_name(base, number, agent.description)
        topic = f"{agent.kind} subagent of {base}: {agent.description}"
        view = View(chat.room_id, agent, name, topic, number, chat.picture)
        task = agent.prompt.strip() or agent.description
        bg = ", in the background" if agent.background else ""
        view.say(f"**Task from Claude** ({render.plain(agent.kind, 40)} subagent of {render.plain(base, 80)}{bg})"
                 f"\n\n{task}", save_as="subagent-task.md")
        self.views[agent.tool_use_id] = view
        return True

    def _finish(self, view: View) -> None:
        if view.finished:
            return
        view.finished = True
        # Saved now, so a restart before it is all posted doesn't call it stopped. Not when wrong-number is
        # shutting down and stopped it: then the restart says it stopped.
        if view.rec is not None and not view.rec.done and not (self.closed and view.agent.status == "stopped"):
            view.rec.done = True
            self.b._save()
        view.close_steps()
        a = view.agent
        if a.result:
            view.say(f"**Report**\n\n{readable_report(a.result)}", save_as="subagent-report.md")
        view.say(finished_line(a))

    def parent_stopped(self, chat_room: str) -> None:
        """The chat's Claude stopped (closed, restarted, crashed): its subagents still running stopped with it."""
        changed = False
        for v in self.views.values():
            if v.chat_room == chat_room and not v.finished:
                if v.agent.running:
                    v.agent.status, v.agent.ended = "stopped", time.monotonic()
                self._finish(v)
                changed = True
        if changed:
            self._kick()

    # closing

    def close_room(self, room_id: str, note: str) -> None:
        """Close one subagent chat: post the note, then leave marked as closed. The room is kept (marked closing)
        until the bot is out, and leaving is tried again, also after a restart."""
        rec = self.state.subrooms.get(room_id)
        if rec is not None and not rec.closing:
            rec.closing = True
            self.b._save()
        view = self._view_of_room(room_id)
        if view is not None:
            view.closing = note
        elif room_id in self.state.subrooms and not any(c[0] == room_id for c in self._chores):
            self._chores.append((room_id, note, True))
        self._kick()

    def close_chat(self, chat_room: str, name: str) -> None:
        """The chat closed: so do its subagent chats, the way a closed chat is (marked closed, and with
        auto-join they leave your list). Ones not made yet are never made."""
        for v in list(self.views.values()):
            if v.chat_room == chat_room and v.rec is None:
                self.views.pop(v.agent.tool_use_id, None)
        note = f"Closed with **{render.plain(name, 80)}**."
        for rec in [r for r in self.state.subrooms.values() if r.chat_room == chat_room]:
            self.close_room(rec.room_id, note)
        self._full.discard(chat_room)

    def close_finished(self, chat_room: str) -> tuple[int, int, int]:
        """`!agents close`: close the chat's subagent chats whose subagent finished.
        Returns (closed, still running, finished but still posting)."""
        closed = running = posting = 0
        for rec in [r for r in self.state.subrooms.values() if r.chat_room == chat_room]:
            view = self._view_of_room(rec.room_id)
            if rec.closing or (view is not None and view.closing is not None) or rec.room_id in self._tries \
                    or any(c[0] == rec.room_id for c in self._chores):
                continue  # already being closed
            if view is not None and not view.flushed():
                if view.finished:
                    posting += 1  # its report is still being posted
                else:
                    running += 1
            elif rec.done:
                self.close_room(rec.room_id, "Closed with `!agents close`.")
                closed += 1
            else:
                running += 1
        if closed:
            self._full.discard(chat_room)
        return closed, running, posting

    def close_done(self, minutes: int, now: float | None = None, everything: bool = False) -> int:
        """Close subagent chats whose subagent finished more than `minutes` ago and whose report is
        posted. Its report is in the parent chat too, so nothing is lost. everything: every finished
        one now (lobby `close idle`). Returns how many it closed."""
        if minutes <= 0 and not everything:
            return 0
        now = time.time() if now is None else now
        closed = 0
        changed = False
        for rec in list(self.state.subrooms.values()):
            if not rec.done or rec.closing:
                continue
            if rec.done_at <= 0:
                rec.done_at = now  # first seen finished (or finished before this setting existed)
                changed = True
                if not everything:
                    continue
            if not everything and now - rec.done_at < minutes * 60:
                continue
            view = self._view_of_room(rec.room_id)
            if (view is not None and (view.closing is not None or not view.flushed())) \
                    or rec.room_id in self._tries or any(c[0] == rec.room_id for c in self._chores):
                continue  # still posting, or already being closed
            self.close_room(rec.room_id, "This subagent finished a while ago, so I'm closing its chat. "
                            "Its report is in the main chat.")
            closed += 1
        if changed and not closed:
            self.b._save()
        return closed

    def forget(self, room_id: str) -> None:
        """The room is gone for us (you left it): drop it without posting there."""
        view = self._view_of_room(room_id)
        if view is not None:
            self.views.pop(view.agent.tool_use_id, None)
        self._chores = [c for c in self._chores if c[0] != room_id]
        if self.state.subrooms.pop(room_id, None) is not None:
            self.b._save()

    def restore(self) -> None:
        """After a restart: subagent chats of closed chats are closed, and ones whose subagent was still
        running get a line saying it stopped (the restart stopped every chat's Claude)."""
        changed = False
        for rec in list(self.state.subrooms.values()):
            chat = self.state.chats.get(rec.chat_room)
            if chat is None or chat.closed:
                self._chores.append((rec.room_id, "Closed with its chat.", True))
            elif rec.closing:
                self._chores.append((rec.room_id, "", True))  # leaving failed before the restart: try again
            elif not rec.done:
                rec.done = True
                changed = True
                self._chores.append((rec.room_id, "■ Stopped when wrong-number restarted.", False))
        if changed:
            self.b._save()
        if self._chores:
            self._kick()

    def shutdown(self) -> None:
        self.closed = True  # nothing more is written, not even what stopping the chats queues
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None

    # the room's own messages from you

    def view_only_note(self, rec: SubRoom) -> str:
        chat = self.state.chats.get(rec.chat_room)
        parent = f"**{render.plain(chat.name, 80)}**" if chat else "its chat"
        return (f"This chat only shows subagent {rec.number} of {parent}: messages here don't reach it. "
                f"Write in {parent} instead. `/btw QUESTION` here asks that chat's Claude about this subagent, "
                "`!stop` stops it, and `!close` closes this view.")

    async def on_message(self, room_id: str, text: str, event_id: str = "") -> bool:
        """Your message in a subagent chat. Returns False when the room isn't one."""
        rec = self.by_room(room_id)
        if rec is None:
            return False
        question = render.btw_question(text)
        chat = self.state.chats.get(rec.chat_room)
        if question is not None:
            if chat is None or chat.closed:
                await self.b.t.send(room_id, "Its chat is closed, so there is no Claude to ask.", notice=True)
            else:
                await self.b.side_question(self.b._live(chat), question, event_id, room=room_id, about=rec)
        elif render.is_exit(text) or text.strip().casefold() == "!close":
            self.close_room(room_id, "Closed.")
        elif text.strip().casefold() == "!stop":
            # Only the owner gets here (Bridge.on_message checks the sender, and never passes the terminal's lines)
            live = self.b.live.get(rec.chat_room) if chat is not None and not chat.closed else None
            agent = live.activity.agents.get(rec.tool_use_id) if live is not None else None
            if agent is None:
                await self.b.t.send(room_id, "Nothing to stop: this subagent isn't running in its chat any more.",
                                    notice=True)
            else:
                await self.b.stop_agent(live, agent, room_id)
        else:
            await self.b.t.send(room_id, self.view_only_note(rec), notice=True)
        return True

    # the worker that writes to the rooms, paced

    def _kick(self) -> None:
        if self.closed:
            return
        if self._worker is None or self._worker.done():
            try:
                self._worker = asyncio.get_running_loop().create_task(self._run())
            except RuntimeError:
                return  # no event loop (only in tests that feed events by hand)
        self._wake.set()

    async def _run(self) -> None:
        while True:
            try:
                job, wait = self._pick()
                if job is None:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), None if math.isinf(wait) else wait)
                    except asyncio.TimeoutError:
                        pass
                    continue
                gap = await job()
                await asyncio.sleep(PACE + (gap or 0.0))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("writing to a subagent chat failed")
                await asyncio.sleep(PACE)

    def _pick(self):
        """The next write to make, or (None, how long until one is due)."""
        if self._chores:
            room, note, leave = self._chores.pop(0)
            return (lambda: self._chore(room, note, leave)), 0.0
        views = list(self.views.values())
        if not views:
            return None, math.inf
        now = time.monotonic()
        wait = math.inf
        new = next((v for v in views if v.rec is None and v.closing is None and not v.failed), None)
        if new is not None:
            return (lambda: self._create(new)), 0.0  # rooms are made in the order the subagents started
        self._turn = (self._turn + 1) % len(views)
        for view in views[self._turn:] + views[: self._turn]:
            job, due = self._job(view, now)
            if job is not None:
                return job, 0.0
            wait = min(wait, due)
        return None, wait

    def _job(self, view: View, now: float):
        if view.failed:
            self.views.pop(view.agent.tool_use_id, None)
            return None, math.inf
        if view.closing is not None:
            if view.rec is None:
                self.views.pop(view.agent.tool_use_id, None)
                return None, math.inf
            return (lambda: self._leave(view)), 0.0
        if view.rec is None:
            return (lambda: self._create(view)), 0.0
        for item in view.items:
            if item.kind == "text":
                if not item.sent:
                    return (lambda: self._send(view, item)), 0.0
                continue
            if not item.dirty:
                continue
            if item.event_id and item.open:
                due = EDIT_EVERY - (now - view.last_edit)
                if due > 0:
                    return None, due  # later items wait too, so the chat stays in order
            return (lambda: self._write_steps(view, item)), 0.0
        # Everything is posted
        view.items = [i for i in view.items if i.kind == "steps" and i.open]
        if view.finished:
            self.views.pop(view.agent.tool_use_id, None)
            if not view.rec.done:
                view.rec.done = True
                self.b._save()
        return None, math.inf

    async def _create(self, view: View) -> float:
        chat = self.state.chats.get(view.chat_room)
        if chat is None or chat.closed:
            view.failed = True
            return 0.0
        create = self.b.t.create_room
        try:
            try:
                room = await create(view.name, topic=view.topic, from_invite=True)
            except TypeError:  # a transport without from_invite
                room = await create(view.name, topic=view.topic)
        except Exception:
            log.exception("making a subagent chat failed")
            room = ""
        if not room:
            view.failed = True
            return CREATE_GAP
        a = view.agent
        view.rec = SubRoom(room_id=room, chat_room=view.chat_room, name=view.name, tool_use_id=a.tool_use_id,
                           number=view.number, kind=a.kind, description=a.description,
                           done=view.finished and not (self.closed and a.status == "stopped"))
        self.state.subrooms[room] = view.rec
        self.b._save()
        chat = self.state.chats.get(view.chat_room)
        if chat is None or chat.closed or self.views.get(a.tool_use_id) is not view:
            # The chat closed while the room was being made
            self.views.pop(a.tool_use_id, None)
            self._chores.append((room, "Closed with its chat.", True))
            return CREATE_GAP
        set_look = getattr(self.b.t, "set_look", None)
        if set_look is not None and self.b.cfg.chat_pictures and view.picture:
            from .core import PICTURES

            path = PICTURES / f"{view.picture:02}.png"
            try:
                await set_look(room, f"{a.kind} subagent"[:60], path if path.is_file() else None)
            except Exception:
                log.debug("dressing a subagent chat failed", exc_info=True)
        return CREATE_GAP

    async def _send(self, view: View, item: _Item) -> float:
        text = item.text
        if item.save:
            try:
                path = self.b._outgoing(None, "subagent.md")
                await asyncio.to_thread(write_new, path, item.save.encode("utf-8"))
                text += f"\n\n[Cut short here. The whole text is saved on the computer at `{path}`]"
            except OSError:
                log.warning("saving a long subagent text failed", exc_info=True)
                text += "\n\n[Cut short here.]"
        item.sent = True
        await self.b.t.send(view.rec.room_id, text, notice=True)
        return 0.0

    async def _write_steps(self, view: View, item: _Item) -> float:
        item.dirty = False
        text = view.render_steps(item)
        if not text:
            return 0.0
        view.last_edit = time.monotonic()
        room = view.rec.room_id
        if item.event_id and await self.b.t.edit(room, item.event_id, text):
            return 0.0
        item.event_id = await self.b.t.send(room, text, notice=True, keep=False) or ""  # the next write has these too
        return 0.0

    async def _leave(self, view: View) -> float:
        self.views.pop(view.agent.tool_use_id, None)
        return await self._chore(view.rec.room_id, view.closing or "", True)

    async def _chore(self, room: str, note: str, leave: bool) -> float:
        if room not in self.state.subrooms:
            return 0.0
        if note:
            try:
                await self.b.t.send(room, note, notice=True)
            except Exception:
                log.debug("posting in a subagent chat failed", exc_info=True)
        if leave:
            # marked as closed: with auto-join it leaves your list too. Forgotten only once the bot is out
            if await self.b.archive_room(room):
                self._tries.pop(room, None)
                self.state.subrooms.pop(room, None)
                self.b._save()
            else:
                tries = self._tries[room] = self._tries.get(room, 0) + 1
                if tries < LEAVE_TRIES:
                    self.b._spawn(self._retry_leave(room))
                else:
                    log.warning("giving up leaving the subagent chat %s", room)
                    self._tries.pop(room, None)
                    self.state.subrooms.pop(room, None)
                    self.b._save()
        return 0.0

    async def _retry_leave(self, room: str) -> None:
        await asyncio.sleep(LEAVE_RETRY)
        if room in self.state.subrooms and not any(c[0] == room for c in self._chores):
            self._chores.append((room, "", True))
            self._kick()
