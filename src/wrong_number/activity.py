"""What Claude is doing right now: the live progress message and its subagents.

One ``Activity`` belongs to one chat. The bridge feeds it every stream-json
event and turns its ``render()`` into a single progress message that is
edited in place, so a busy turn shows as one updating message instead of a
line per tool.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .context import clean
from .render import code_line, one_line, plain, tool_summary

AGENT_TOOLS = ("Agent", "Task")
MAX_LINES = 12
MAX_AGENTS = 50  # subagents kept for !agents; running ones are never dropped


@dataclass
class Subagent:
    tool_use_id: str
    kind: str
    description: str
    started: float = field(default_factory=time.monotonic)
    ended: float = 0.0
    status: str = "running"  # running, completed, failed, stopped
    tools: int = 0
    last_action: str = ""
    result: str = ""
    output_file: str = ""
    background: bool = False
    task_id: str = ""
    announced: bool = False  # its finish was posted to the chat
    prompt: str = ""  # the task Claude gave it
    parent: str = ""  # the subagent that started this one ("": the chat's Claude)
    number: int = 0  # its number in the chat, which doesn't change as old ones are dropped

    @property
    def running(self) -> bool:
        return self.status == "running"

    def elapsed(self) -> str:
        return _duration((self.ended or time.monotonic()) - self.started)

    def line(self) -> str:
        mark = {"running": "⏳", "completed": "✓", "failed": "✗", "stopped": "■"}.get(self.status, "·")
        detail = f"{self.tools} tool{'s' if self.tools != 1 else ''}, {self.elapsed()}"
        if self.running and self.last_action:
            detail += f", now {self.last_action}"
        return f"🤖 {plain(self.kind, 60)}: {plain(self.description, 120)} {mark} ({detail})"


class BackgroundTask(Subagent):
    """A background task that isn't a subagent (a background Bash command). Numbered with the subagents, so
    `!agent N stop` stops either, but kept apart from them: it gets no chat of its own and doesn't keep the
    chat from counting as idle."""

    def line(self) -> str:
        mark = {"running": "⏳", "completed": "✓", "failed": "✗", "stopped": "■"}.get(self.status, "·")
        return f"⚙ {plain(self.kind, 60)}: {plain(self.description, 120)} {mark} ({self.elapsed()})"


END_STATUS = {"completed": "completed", "failed": "failed", "stopped": "stopped", "killed": "stopped"}


class Activity:
    def __init__(self) -> None:
        self.agents: dict[str, Subagent] = {}
        self.order: list[str] = []
        self.tasks: dict[str, BackgroundTask] = {}  # background tasks that aren't subagents, by task ID
        self.finished_in_background: list[Subagent] = []  # for the bridge to announce
        self.count = 0  # subagents numbered so far in this chat (kept across restarts by the bridge)
        self.reset_turn()

    def reset_turn(self) -> None:
        self.turn_started = time.monotonic()
        self.turn_tools = 0
        self.lines: list[str] = []  # top-level steps of the current progress segment
        # Background subagents still running are announced when they finish, not carried along.
        self.segment_agents: list[str] = []
        self.dropped = 0

    def new_segment(self) -> None:
        """Claude wrote text: the next steps start a new progress message below it."""
        self.lines = []
        self.segment_agents = [
            a for a in self.segment_agents if a in self.agents and self.agents[a].running and not self.agents[a].background
        ]
        self.dropped = 0

    # feeding

    def feed(self, event: dict[str, Any]) -> bool:
        """Take one stream-json event. Returns True when the progress text changed."""
        kind = event.get("type")
        parent = event.get("parent_tool_use_id")
        if kind == "assistant":
            changed = False
            for block in event.get("message", {}).get("content", []):
                if block.get("type") != "tool_use":
                    continue
                name, tool_input = block.get("name", "?"), block.get("input") or {}
                if parent and parent in self.agents:
                    agent = self.agents[parent]
                    agent.tools += 1
                    agent.last_action = tool_summary(name, tool_input, 60)
                    if name in AGENT_TOOLS and block.get("id"):
                        self._start_agent(block["id"], tool_input, parent=parent)  # a subagent's own subagent
                    changed = True
                elif not parent:
                    self.turn_tools += 1
                    if name in AGENT_TOOLS:
                        self._start_agent(block.get("id", ""), tool_input)
                    elif name not in ("AskUserQuestion", "ExitPlanMode"):
                        self._add_line("→ " + tool_summary(name, tool_input, 120))
                    changed = True
            return changed
        if kind == "user":
            # A subagent's result comes in its parent's user event: the chat's (no parent) or a subagent's
            changed = False
            content = event.get("message", {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result" and block.get("tool_use_id") in self.agents:
                    agent = self.agents[block["tool_use_id"]]
                    text = _result_text(block.get("content"))
                    if text.startswith("Async agent launched"):
                        # Started in the background: it finishes later (task_notification).
                        agent.background = True
                        changed = True
                        continue
                    if text:
                        agent.result = text
                    if agent.running and not agent.background:
                        agent.status = "failed" if block.get("is_error") else "completed"
                        agent.ended = time.monotonic()
                    changed = True  # keep going: one event can carry several results
            return changed
        if kind == "system":
            sub = event.get("subtype")
            # An unknown ID (a task that isn't a subagent, or odd input) finds nothing and changes nothing
            tid, task = event.get("tool_use_id"), event.get("task_id")
            agent = (self.agents.get(tid) if isinstance(tid, str) else None) or self._by_task(
                task if isinstance(task, str) else "")
            if agent is None:
                self._feed_task(event)
                return False  # not shown in the progress message
            if sub == "task_started" and agent:
                agent.description = one_line(event.get("description") or agent.description, 120)
                agent.task_id = event.get("task_id") or agent.task_id
                agent.background = agent.background or bool(event.get("is_backgrounded"))
                return True
            if sub == "task_notification" and agent:
                # The CLI sends task_updated (completed) first, then this one.
                if agent.background and agent not in self.finished_in_background and not agent.announced:
                    self.finished_in_background.append(agent)
                status = event.get("status")
                agent.status = END_STATUS.get(status, "completed") if isinstance(status, str) else "completed"
                agent.ended = time.monotonic()
                agent.output_file = event.get("output_file") or agent.output_file
                summary = event.get("summary") or event.get("result") or ""
                if summary and not agent.result:
                    agent.result = str(summary)
                return True
            if sub == "task_updated" and agent and agent.running:
                patch = event.get("patch")
                status = END_STATUS.get(patch.get("status")) if isinstance(patch, dict) and isinstance(
                    patch.get("status"), str) else None
                if status:
                    agent.status, agent.ended = status, time.monotonic()
                    if agent.background and not agent.announced and agent not in self.finished_in_background:
                        self.finished_in_background.append(agent)
                    return True
            return False
        return False

    def _feed_task(self, event: dict[str, Any]) -> None:
        """A task event for something that isn't a subagent: a background command started or ended."""
        sub, task_id = event.get("subtype"), event.get("task_id")
        if not task_id or not isinstance(task_id, str):
            return
        task = self.tasks.get(task_id)
        if sub == "task_started" and task is None:
            kind = str(event.get("task_type") or "")
            if "agent" in kind:
                return  # a subagent whose start wasn't seen
            self.count += 1
            task = BackgroundTask(
                tool_use_id=str(event.get("tool_use_id") or ""),
                kind="background command" if kind in ("", "local_bash") else one_line(kind.replace("_", " "), 60),
                description=one_line(event.get("description") or "background task", 120),
                background=True, task_id=task_id, number=self.count,
            )
            self.tasks[task_id] = task
            while len(self.tasks) > MAX_AGENTS:  # keep the list bounded
                # Drop the oldest finished one. One still running stays, so it can be listed and stopped.
                old = next((t for t, x in self.tasks.items() if not x.running), None)
                if old is None:
                    break
                del self.tasks[old]
            return
        if task is None or not task.running:
            return
        if sub == "task_updated":
            patch = event.get("patch")
            status = END_STATUS.get(str(patch.get("status"))) if isinstance(patch, dict) else None
        elif sub == "task_notification":
            status = END_STATUS.get(str(event.get("status")), "completed")
            task.output_file = str(event.get("output_file") or task.output_file)
        else:
            return
        if status:
            task.status, task.ended = status, time.monotonic()

    def find(self, number: int) -> Subagent | None:
        """Subagent or background task ``number``, as `!agents` numbers them."""
        a = next((self.agents[t] for t in self.order if self.agents[t].number == number), None)
        return a or next((t for t in self.tasks.values() if t.number == number), None)

    def _by_task(self, task_id: str) -> Subagent | None:
        if not task_id:
            return None
        return next((a for a in self.agents.values() if a.task_id == task_id), None)

    def _start_agent(self, tool_use_id: str, tool_input: dict[str, Any], parent: str = "") -> None:
        if tool_use_id in self.agents:
            return
        agent = Subagent(
            tool_use_id=tool_use_id,
            # Claude's own words: one line, hidden characters shown (they also name the subagent's chat)
            kind=one_line(tool_input.get("subagent_type") or "agent", 60),
            description=one_line(tool_input.get("description") or "subagent", 120),
            background=bool(tool_input.get("run_in_background")),
            prompt=str(tool_input.get("prompt") or ""),
            parent=parent,
        )
        self.count += 1
        agent.number = self.count
        self.agents[tool_use_id] = agent
        self.order.append(tool_use_id)
        if not parent:
            self.segment_agents.append(tool_use_id)  # nested ones show in their parent's own chat
        while len(self.order) > MAX_AGENTS:  # keep the list bounded
            # Drop the oldest finished one. One still running stays, or its end would never be seen.
            old = next((t for t in self.order if not self.agents[t].running), None)
            if old is None:
                break
            self.order.remove(old)
            self.agents.pop(old, None)
            if old in self.segment_agents:
                self.segment_agents.remove(old)

    def stop_running(self) -> None:
        """The chat's Claude stopped (any way): its subagents, background ones too, and its background
        commands stopped with it."""
        now = time.monotonic()
        for agent in list(self.agents.values()) + list(self.tasks.values()):  # background commands too
            if agent.running:
                agent.status, agent.ended = "stopped", now

    def _add_line(self, line: str) -> None:
        self.lines.append(line)
        if len(self.lines) > MAX_LINES:
            self.lines.pop(0)
            self.dropped += 1

    # showing

    def background_running(self) -> bool:
        """A background subagent is still working: the chat isn't idle."""
        return any(a.background and a.running for a in self.agents.values())

    def has_progress(self) -> bool:
        return bool(self.lines or self.segment_agents)

    def render(self, done: bool = False, segment_end: bool = False, extra: str = "") -> str:
        """The progress text. segment_end: the steps so far, without a status line. extra: added to the Done line."""
        out = []
        if self.dropped:
            out.append(f"… {self.dropped} earlier step{'s' if self.dropped != 1 else ''}")
        out += self.lines
        out += [self.agents[a].line() for a in self.segment_agents if a in self.agents]
        out = [clean(line) for line in out]  # the Done line's placeholder (context.MARK) is the only one
        if segment_end:
            return "\n".join(out)
        if done:
            out.append(f"✓ Done in {_duration(time.monotonic() - self.turn_started)}, {self.turn_tools} step{'s' if self.turn_tools != 1 else ''}{extra}")
        else:
            out.append(f"⏳ Working, {_duration(time.monotonic() - self.turn_started)}")
        return "\n".join(out)

    def number_of(self, agent: Subagent) -> int:
        return agent.number if agent.tool_use_id in self.agents else 0

    def agent_list(self) -> str:
        if not self.order and not self.tasks:
            return "No subagents in this chat yet."
        lines = ["**Subagents**"]
        for a in sorted([self.agents[t] for t in self.order] + list(self.tasks.values()), key=lambda a: a.number):
            # The dot is escaped, or this becomes a list, which apps number 1, 2, 3 whatever is dropped in between
            lines.append(f"{a.number}\\. {a.line()}")
        lines.append("\n`!agent N` shows what one of them reported. `!agent N stop` stops one that is running.")
        return "\n".join(lines)

    def agent_detail(self, number: int) -> tuple[str, str] | None:
        """(heading, full report) for subagent ``number``, as `!agents` numbers them."""
        a = self.find(number)
        if a is None:
            return None
        if isinstance(a, BackgroundTask):
            head = f"**{number}. {plain(a.kind, 60)}: {plain(a.description, 120)}**, {a.status}, {a.elapsed()}"
        else:
            head = f"**{number}. {plain(a.kind, 60)}: {plain(a.description, 120)}**, {a.status}, {a.tools} tools, {a.elapsed()}"
        if a.output_file:
            head += f"\nFull log: {code_line(a.output_file, 300)}"
        if a.result:
            body = a.result
        elif a.running:
            body = "Still running." + (f" Now: {a.last_action}" if a.last_action else "")
        else:
            body = "It reported nothing."
        return head, body


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text").strip()
    return ""


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"
