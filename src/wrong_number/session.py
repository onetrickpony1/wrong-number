"""One running ``claude`` process, driven over its stream-json interface.

The process stays alive between messages, so a chat behaves like a terminal
session. Permission prompts come back as ``can_use_tool`` control requests,
which the owner of the session (the bridge) answers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

SYSTEM_NOTE = (
    "You are being used through wrong-number, a chat bridge: the user reads your replies "
    "in a chat app, often on a phone, so keep replies short and readable there. "
    "This session runs on the user's computer with the same tools as a terminal session. "
    "To message the user later, for example when a background job or a pull request is ready, "
    'run `wrong-number notify "text"` in a shell: it posts into this chat. '
    "Add --wake to also hand the text to you as a new message, so you can act on it. "
    "To send the user a file, such as a screenshot, chart, PDF or audio, run "
    '`wrong-number send PATH --caption "text"`: images show inline in the chat. '
    "If the user asks to restart or reload the chat, run `wrong-number restart`: it starts you again with this "
    "conversation intact, loading new tools and MCP servers. If they ask to start over, for a new conversation "
    "or a fresh chat, run `wrong-number fresh`. If it is unclear which they mean, restart. Either happens after "
    "your reply, so finish the reply as usual. "
    "Files and photos the user sends are saved on this computer and their paths are given to you; "
    "voice messages arrive already transcribed. "
    "This chat's process is stopped when the chat is quiet for a while, which also stops "
    "your background tasks. So start any watcher that must outlast that as a detached "
    "process (on Linux or macOS: nohup setsid sh -c '...' >/dev/null 2>&1 &), and have it "
    "call wrong-number notify --wake when it is done."
)


@dataclass
class Decision:
    allow: bool
    message: str = ""
    updated_input: dict[str, Any] | None = None
    updated_permissions: list[dict[str, Any]] | None = None  # "don't ask again" rules, sent with an allow


@dataclass
class Handlers:
    """Callbacks the session reports to. All are coroutines."""

    text: Callable[[str], Awaitable[None]]
    tool: Callable[[str, dict[str, Any]], Awaitable[None]]
    permission: Callable[[str, dict[str, Any], dict[str, Any]], Awaitable[Decision]]
    busy: Callable[[bool], Awaitable[None]]
    session_id: Callable[[str], Awaitable[None]]
    ended: Callable[[int | None, str], Awaitable[None]]
    error: Callable[[str], Awaitable[None]] | None = None
    raw: Callable[[dict[str, Any]], Awaitable[None]] | None = None  # every event, for progress and subagents


def _windows_npm_shim(found: str) -> list[str] | None:
    """For an npm ``claude.cmd``, the node command it wraps, so cmd.exe never parses our arguments."""
    folder = Path(found).parent
    script = folder / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    node = folder / "node.exe"
    if not node.exists():
        node_found = shutil.which("node")
        node = Path(node_found) if node_found else node
    if script.exists() and node.exists():
        return [str(node), str(script)]
    return None


def resolve_command(command: str) -> list[str]:
    """Turn the configured command into an argv prefix that runs on this OS."""
    found = shutil.which(command) or command
    if sys.platform == "win32" and found.lower().endswith((".cmd", ".bat")):
        shim = _windows_npm_shim(found)
        if shim:
            return shim
        return [_system32("cmd.exe"), "/c", found]
    return [found]


_CMD_UNSAFE = set('&|<>^%!"()\r\n')


def _system32(exe: str) -> str:
    """A Windows system program by full path, never one found in the current folder."""
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / exe)


def build_argv(
    command: str,
    *,
    session_id: str,
    resume: bool,
    name: str = "",
    permission_mode: str = "default",
    model: str = "",
    effort: str = "",
    extra_args: list[str] | None = None,
) -> list[str]:
    prefix = resolve_command(command)
    via_cmd = Path(prefix[0]).name.lower() in ("cmd", "cmd.exe")
    argv = prefix + [
        "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--permission-prompt-tool", "stdio",
        "--replay-user-messages",  # tells when a sent message is taken (see _unread)
    ]
    if not via_cmd:
        # cmd.exe would read the quotes and symbols in the note as its own syntax
        argv += ["--append-system-prompt", SYSTEM_NOTE]
    argv += ["--resume", session_id] if resume else ["--session-id", session_id]
    if name:
        if via_cmd:
            name = "".join(ch for ch in name if ch not in _CMD_UNSAFE)
        argv += ["--name", name]
    if permission_mode and permission_mode != "default":
        argv += ["--permission-mode", permission_mode]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    argv += list(extra_args or [])
    return argv


def user_message(content: str | list[dict[str, Any]]) -> dict[str, Any]:
    """A user turn: plain text, or a list of content blocks (text and images)."""
    return {"type": "user", "message": {"role": "user", "content": content}}


class ClaudeSession:
    def __init__(
        self,
        handlers: Handlers,
        *,
        cwd: str,
        command: str = "claude",
        session_id: str = "",
        name: str = "",
        permission_mode: str = "default",
        model: str = "",
        effort: str = "",
        extra_args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ):
        self.h = handlers
        self.cwd = cwd
        self.command = command
        self.resume = bool(session_id)
        self.session_id = session_id or str(uuid.uuid4())
        self.name = name
        self.permission_mode = permission_mode
        self.model = model
        self.effort = effort
        self.extra_args = extra_args or []
        self.env = env or {}
        self.proc: asyncio.subprocess.Process | None = None
        self.busy = False
        self.stopping = False
        self.retired = False  # the bridge let go of it on purpose (stopping it), so its end isn't a crash
        self.last_active = time.monotonic()
        self._reader: asyncio.Task | None = None
        self._stderr_tail: list[str] = []
        self._write_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._asks: dict[str, asyncio.Task] = {}
        self._controls: dict[str, asyncio.Future] = {}  # our control requests waiting for an answer
        # Messages sent that the CLI hasn't taken yet (it echoes each one back when it
        # takes it, --replay-user-messages). A message sent during a tool call is folded
        # into the running turn, so there is no result per message (checked with a real
        # run): a result ends the turn only when nothing sent is still waiting.
        self._unread = 0
        # Context use, asked of the CLI (get_context_usage, no model call) after each turn when on
        self.fetch_context = False
        self.context_refused = False  # the CLI said it can't: don't ask again
        self.context: dict[str, Any] = {}  # its last answer ({} after a failed one: never a stale figure)
        self.turn_cost: float | None = None  # what the last turn cost (None: not known)
        # total_cost_usd counts up for the whole process (checked with 2.1.341), so a turn's cost is the difference
        # from the total when the turn before ended. None: not known yet (a resumed process may start from the
        # session's earlier total, so its first turn shows no cost)
        self._cost_seen: float | None = 0.0
        self.api_key_source = ""  # from init: "none" on a subscription

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and not self.stopping

    async def start(self) -> None:
        argv = build_argv(
            self.command,
            session_id=self.session_id,
            resume=self.resume,
            name=self.name,
            permission_mode=self.permission_mode,
            model=self.model,
            effort=self.effort,
            extra_args=self.extra_args,
        )
        env = dict(os.environ)
        env.update(self.env)
        log.info("starting claude in %s (session %s, resume=%s)", self.cwd, self.session_id, self.resume)
        extra: dict[str, Any] = {}
        if sys.platform != "win32":
            extra["start_new_session"] = True  # its own process group, so a stop reaches its children too
        self.proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self.cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=64 * 1024 * 1024,
            **extra,
        )
        self._cost_seen = None if self.resume else 0.0
        # Later starts of this process continue the same conversation.
        self.resume = True
        self._reader = asyncio.create_task(self._read_stdout())
        self._spawn(self._read_stderr())

    async def send(self, text: str | list[dict[str, Any]]) -> None:
        if self.proc is None:
            await self.start()
        if not self.running:
            raise BrokenPipeError("the Claude process has stopped")
        self.last_active = time.monotonic()
        self._unread += 1
        await self._set_busy(True)
        await self._write(user_message(text))

    async def set_model(self, model: str) -> dict[str, Any]:
        """Switch model for the rest of the session (no restart). Raises ValueError if the CLI refuses."""
        answer = await self._control({"subtype": "set_model", "model": model}) if self.running else {}
        self.model = model
        return answer

    async def set_mode(self, mode: str) -> dict[str, Any]:
        """Switch permission mode for the rest of the session (no restart). Raises ValueError if the CLI refuses."""
        answer = await self._control({"subtype": "set_permission_mode", "mode": mode}) if self.running else {}
        self.permission_mode = mode
        return answer

    async def stop_task(self, task_id: str) -> None:
        """Stop one subagent or background task. The CLI answers success even for an unknown ID (checked
        with 2.1.341), so the caller confirms by the task's own end event (task_updated, task_notification)."""
        if not self.running:
            raise BrokenPipeError("the Claude process has stopped")
        await self._control({"subtype": "stop_task", "task_id": task_id})

    async def mcp_status(self) -> tuple[list[dict[str, Any]], bool]:
        """(MCP servers, whether claude.ai connectors are still loading), without a model call. Each server
        entry also holds its config (URLs, commands, env), so callers show only the name, status and transport."""
        if not self.running:
            raise BrokenPipeError("the Claude process has stopped")
        answer = await self._control({"subtype": "mcp_status"})
        servers = answer.get("mcpServers") if isinstance(answer, dict) else None
        servers = [s for s in servers if isinstance(s, dict)] if isinstance(servers, list) else []
        return servers, bool(isinstance(answer, dict) and answer.get("connectorsPending"))

    async def mcp_reconnect(self, name: str, timeout: float = 60) -> None:
        """Retry connecting one MCP server. Raises ValueError when the CLI refuses ("Server not found: ...")."""
        if not self.running:
            raise BrokenPipeError("the Claude process has stopped")
        await self._control({"subtype": "mcp_reconnect", "serverName": name}, timeout)

    async def side_question(self, question: str, history: list[dict[str, str]] | None = None,
                            timeout: float = 90) -> str | None:
        """Claude Code's /btw: a quick question answered without tools, outside the conversation, also while
        a turn runs. history: earlier pairs, as {"question", "response"}. Returns the answer (None: Claude
        gave none). Raises ValueError when the CLI refuses (side_question_busy and the like),
        asyncio.TimeoutError when no answer comes, and BrokenPipeError when the process stops."""
        if not self.running:
            raise BrokenPipeError("the Claude process has stopped")
        self.last_active = time.monotonic()
        request: dict[str, Any] = {"subtype": "side_question", "question": question}
        if history:
            request["history"] = history
        answer = await self._control(request, timeout)
        self.last_active = time.monotonic()
        response = answer.get("response") if isinstance(answer, dict) else None
        return response if isinstance(response, str) else None

    async def context_usage(self, timeout: float = 10) -> dict[str, Any]:
        """How full the context is (totalTokens, maxTokens, percentage, autoCompactThreshold, categories).
        The CLI counts it without a model call. Raises like set_model."""
        self.context = {}  # until the new answer: an old one must not pass for current
        if not self.running:
            raise BrokenPipeError("the Claude process has stopped")
        try:
            answer = await self._control({"subtype": "get_context_usage"}, timeout)
        except ValueError:
            self.context_refused = True  # an older CLI: an explicit no, so stop asking after turns
            raise
        self.context = answer if isinstance(answer, dict) else {}
        return self.context

    async def _control(self, request: dict[str, Any], timeout: float = 15) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        fut = asyncio.get_running_loop().create_future()
        self._controls[rid] = fut
        try:
            await self._write({"type": "control_request", "request_id": rid, "request": request})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._controls.pop(rid, None)

    async def interrupt(self) -> None:
        if self.running:
            # Queued messages may be dropped with the turn. If they run after all,
            # their assistant events mark the session busy again.
            self._unread = 0
            await self._write({
                "type": "control_request",
                "request_id": str(uuid.uuid4()),
                "request": {"subtype": "interrupt"},
            })

    async def stop(self, timeout: float = 10) -> None:
        self.stopping = True
        for task in list(self._asks.values()):
            task.cancel()
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            await asyncio.wait_for(self._exited(), timeout)
        except (asyncio.TimeoutError, ProcessLookupError):
            self._kill(proc)
        except (BrokenPipeError, ConnectionResetError):
            pass
        if self._reader:
            # The reader ends a few seconds after the process at the latest (see _read_stdout)
            await asyncio.wait({self._reader}, timeout=timeout)

    # internals

    def _kill(self, proc: asyncio.subprocess.Process) -> None:
        try:
            if sys.platform == "win32":
                # terminate() would stop only the wrapper, not node under it
                subprocess.run([_system32("taskkill.exe"), "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                try:
                    os.killpg(proc.pid, 9)  # the whole group: helpers holding its output pipe too
                except (ProcessLookupError, PermissionError):
                    proc.kill()
        except (ProcessLookupError, OSError):
            pass

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _set_busy(self, on: bool) -> None:
        if self.busy != on:
            self.busy = on
            await self.h.busy(on)

    async def _write(self, obj: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None or self.proc.returncode is not None:
            raise BrokenPipeError("the Claude process has stopped")
        async with self._write_lock:
            self.proc.stdin.write((json.dumps(obj) + "\n").encode())
            await self.proc.stdin.drain()

    async def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        stream = self.proc.stderr
        while True:
            try:
                raw = await stream.readline()
            except (ValueError, asyncio.LimitOverrunError):
                # A line longer than the buffer: drop what is buffered and carry on
                await stream.read(64 * 1024 * 1024)
                continue
            if not raw:
                return
            line = raw.decode(errors="replace").rstrip()
            if line:
                log.debug("claude stderr: %s", line[:2000])
                self._stderr_tail = (self._stderr_tail + [line[:2000]])[-20:]

    async def _read_lines(self) -> None:
        assert self.proc and self.proc.stdout
        while True:
            try:
                raw = await self.proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                # One line over 64 MB: the stream can't be followed any more, so stop the process
                log.error("claude wrote a line too long to read; stopping it")
                self._stderr_tail.append("wrong-number: Claude wrote a line too long to read, so it was stopped.")
                self._kill(self.proc)
                return
            if not raw:
                return
            self.last_active = time.monotonic()
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                log.debug("not json: %s", line[:200])
                continue
            if not isinstance(event, dict):
                continue
            try:
                await self._handle(event)
            except Exception:  # keep reading whatever one event did
                log.exception("handling event failed")

    async def _read_stdout(self) -> None:
        assert self.proc
        lines = asyncio.create_task(self._read_lines())
        # Not proc.wait(): that only returns once every pipe is closed, which a helper
        # the process left running can keep open for ever. returncode is set at exit.
        exited = asyncio.create_task(self._exited())
        try:
            await asyncio.wait({lines, exited}, return_when=asyncio.FIRST_COMPLETED)
            if not lines.done():
                # The process is gone but something it started still holds the pipe:
                # read what is left for a moment, then stop waiting for the end.
                await asyncio.wait({lines}, timeout=3)
                if not lines.done():
                    self._kill(self.proc)  # its leftover helpers (detached ones, with setsid, are spared)
                    lines.cancel()
                    await asyncio.wait({lines})
                    # Close our ends of the pipes now: left to garbage collection, the transport is closed
                    # after the event loop is (a ResourceWarning and "Event loop is closed")
                    transport = getattr(self.proc, "_transport", None)
                    if transport is not None:
                        transport.close()
        except asyncio.CancelledError:
            # Cancelled while the process still runs (shutdown): stop it, so the wait below ends
            lines.cancel()
            exited.cancel()
            self._kill(self.proc)
            raise
        finally:
            exited.cancel()
            try:
                code = self.proc.returncode if self.proc.returncode is not None else await self._exited()
            except asyncio.CancelledError:
                # Cancelled while the process still runs (shutdown): stop it, don't wait forever.
                self._kill(self.proc)
                raise
            for task in list(self._asks.values()):
                task.cancel()
            for fut in self._controls.values():
                if not fut.done():
                    fut.set_exception(BrokenPipeError("the Claude process has stopped"))
            try:
                # ended first, so a crash is reported as a crash and not as a finished turn
                await self.h.ended(code, "\n".join(self._stderr_tail[-5:]))
                await self._set_busy(False)
            except Exception:
                log.exception("ended handler failed")

    async def _exited(self) -> int | None:
        while self.proc.returncode is None:
            await asyncio.sleep(0.2)
        return self.proc.returncode

    async def _handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if self.h.raw:
            try:
                await self.h.raw(event)
            except Exception:
                log.exception("raw event handler failed")
        if kind == "system" and event.get("subtype") == "init":
            sid = event.get("session_id")
            if sid and sid != self.session_id:
                self.session_id = sid
            self.api_key_source = str(event.get("apiKeySource") or "")
            await self.h.session_id(self.session_id)
        elif kind == "user" and event.get("isReplay"):
            self._unread = max(0, self._unread - 1)  # the CLI took one of our messages
        elif kind == "assistant" and not event.get("parent_tool_use_id"):
            self.last_active = time.monotonic()
            await self._set_busy(True)
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    await self.h.text(block["text"])
                elif block.get("type") == "tool_use":
                    await self.h.tool(block.get("name", "?"), block.get("input") or {})
        elif kind == "control_request":
            request = event.get("request", {})
            rid = event.get("request_id", "")
            if request.get("subtype") == "can_use_tool":
                if rid in self._asks:
                    # The same request twice: answering it twice would be wrong, so refuse the copy
                    await self._reply_control(rid, {"subtype": "error", "error": "duplicate request_id"})
                    return
                # Answer in the background so other events keep flowing.
                task = self._spawn(self._answer_permission(rid, request))
                self._asks[rid] = task
                task.add_done_callback(lambda _t, rid=rid: self._asks.pop(rid, None))
            else:
                await self._reply_control(rid, {"subtype": "error", "error": "unsupported"})
        elif kind == "control_response":
            response = event.get("response") or {}
            fut = self._controls.get(response.get("request_id", ""))
            if fut and not fut.done():
                if response.get("subtype") == "error":
                    fut.set_exception(ValueError(response.get("error") or "refused"))
                else:
                    fut.set_result(response.get("response") or {})
        elif kind == "control_cancel_request":
            task = self._asks.pop(event.get("request_id", ""), None)
            if task:
                task.cancel()
        elif kind == "result":
            self.last_active = time.monotonic()
            if event.get("is_error") and self.h.error:
                detail = event.get("result") or event.get("subtype") or "error"
                await self.h.error(str(detail))
            if self._unread == 0:
                self._turn_cost(event.get("total_cost_usd"))
                await self._set_busy(False)

    def _turn_cost(self, total: Any) -> None:
        """The turn ended: its cost is the process total now less the total when the last turn ended."""
        if not isinstance(total, (int, float)) or isinstance(total, bool):
            self.turn_cost = None
            return
        seen, self._cost_seen = self._cost_seen, float(total)
        self.turn_cost = total - seen if seen is not None and total >= seen else None

    async def _answer_permission(self, request_id: str, request: dict[str, Any]) -> None:
        tool = request.get("tool_name", "?")
        tool_input = request.get("input") or {}
        if self.stopping:
            decision = Decision(False, "The chat is stopping.")
        else:
            try:
                decision = await self.h.permission(tool, tool_input, request)
            except asyncio.CancelledError:
                # Only two things cancel this task: stop(), which sets stopping first,
                # and the CLI withdrawing the request, which expects no answer.
                # The bridge never cancels it; it raises its own error instead.
                if self.stopping or self.proc is None or self.proc.returncode is not None:
                    decision = Decision(False, "The chat was stopped.")
                else:
                    return
            except Exception as exc:
                log.exception("permission handler failed")
                decision = Decision(False, f"wrong-number could not ask the user: {exc}")
        if decision.allow:
            body = {"behavior": "allow", "updatedInput": decision.updated_input or tool_input}
            if decision.updated_permissions:
                body["updatedPermissions"] = decision.updated_permissions
        else:
            body = {"behavior": "deny", "message": decision.message or "The user said no."}
        await self._reply_control(request_id, {"subtype": "success", "response": body})

    async def _reply_control(self, request_id: str, response: dict[str, Any]) -> None:
        response = dict(response, request_id=request_id)
        try:
            await self._write({"type": "control_response", "response": response})
        except (BrokenPipeError, ConnectionResetError, OSError):
            log.debug("could not answer %s: process gone", request_id)
