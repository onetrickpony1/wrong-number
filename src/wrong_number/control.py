"""The local control port used by ``wrong-number notify``, ``send``, ``react``, ``fresh``, ``restart``
and ``chats``.

The bridge listens on 127.0.0.1 only, on a random port, and every request
needs the token kept in the private state file. The token is new on every
start, so one seen by anything while the bridge was down is worthless after.
Clients only connect once the bridge's lock file shows it is running, so a
program squatting on an old port never receives the token. Nothing here is
reachable from other machines.
"""

from __future__ import annotations

import asyncio
import hmac
import http.client
import json
import logging
import os
import secrets
import socket
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .config import State, config_dir, private_dir
from .posts import clean

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
MAX_CONNECTIONS = 16
HEADER_TIMEOUT = 5  # seconds to send the request line and headers
BODY_TIMEOUT = 10
NOT_RUNNING = "wrong-number isn't running (start it with: wrong-number run)"


# single instance: an OS lock on a file, released by the OS even if the bridge is killed


def _lock_path() -> Path:
    return config_dir() / "run.lock"


def _try_lock(fh) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def acquire_run_lock():
    """Take the lock for a running bridge. Returns the open lock file, or None when
    another wrong-number already runs with these settings."""
    import time

    private_dir(config_dir())
    fh = open(_lock_path(), "a+b")
    if sys.platform == "win32":
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
    # A few tries: a notify checking the lock holds it for an instant
    for _ in range(10):
        if _try_lock(fh):
            return fh
        time.sleep(0.1)
    fh.close()
    return None


def bridge_running() -> bool:
    path = _lock_path()
    if not path.exists():
        return False
    try:
        with open(path, "a+b") as fh:
            if _try_lock(fh):
                _unlock(fh)
                return False
            return True
    except OSError:
        return False


# server


async def start_control(bridge: "Bridge", state: State):
    state.control_token = secrets.token_urlsafe(32)  # new on every start
    slots = asyncio.Semaphore(MAX_CONNECTIONS)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if slots.locked():
            writer.close()  # too many connections at once
            return
        async with slots:
            try:
                status, body = await asyncio.wait_for(_serve(reader), HEADER_TIMEOUT + BODY_TIMEOUT + 60)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, ConnectionError):
                writer.close()
                return
            except Exception:
                log.exception("control request failed")
                status, body = 500, {"error": "internal error"}
            data = json.dumps(body).encode()
            head = (f"HTTP/1.1 {status} {http.client.responses.get(status, '')}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n")
            try:
                writer.write(head.encode() + data)
                await asyncio.wait_for(writer.drain(), 10)
            except (asyncio.TimeoutError, ConnectionError):
                pass
            finally:
                writer.close()

    async def _serve(reader: asyncio.StreamReader) -> tuple[int, Any]:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEADER_TIMEOUT)
        lines = raw.decode("latin-1").split("\r\n")
        method, path, _ = (lines[0].split(" ") + ["", "", ""])[:3]
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        token = headers.get("authorization", "").removeprefix("Bearer ").encode("latin-1")
        if not hmac.compare_digest(token, state.control_token.encode()):
            return 401, {"error": "bad token"}
        length = int(headers.get("content-length") or 0)
        if length < 0 or length > MAX_BODY:
            return 413, {"error": "request too big"}
        data = await asyncio.wait_for(reader.readexactly(length), BODY_TIMEOUT) if length else b""
        if (method, path) == ("GET", "/chats"):
            return 200, [{"name": c.name, "room": c.room_id, "cwd": c.cwd} for c in state.open_chats()]
        if method != "POST" or path not in ("/notify", "/send", "/open", "/say", "/events", "/fresh", "/restart",
                                           "/post", "/react"):
            return 404, {"error": "unknown request"}
        try:
            body = json.loads(data)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return 400, {"error": "send a JSON object"}
        chat = str(body.get("chat") or "")
        if path == "/open":
            try:
                return 200, await bridge.open_from_terminal(str(body.get("name") or ""), str(body.get("cwd") or ""), chat)
            except LookupError as exc:
                return 404, {"error": str(exc)}
        if path == "/say":
            try:
                await bridge.from_terminal(str(body.get("room") or ""), str(body.get("text") or ""))
            except LookupError as exc:
                return 404, {"error": str(exc)}
            return 200, {"ok": True}
        if path == "/events":
            room = str(body.get("room") or "")
            c = state.chats.get(room)
            if c is None or c.closed:
                return 200, {"closed": True, "items": []}
            items = await bridge.feed(room).after(int(body.get("after") or 0), wait=min(float(body.get("wait") or 25), 25))
            return 200, {"closed": False, "items": [list(i) for i in items]}
        if path in ("/fresh", "/restart"):
            try:
                return 200, {"ok": True, "now": await bridge.fresh_from_program(chat, restart=path == "/restart")}
            except LookupError as exc:
                return 404, {"error": str(exc)}
        if path == "/react":
            try:
                await bridge.set_reactions(str(body.get("post") or ""), clean(body.get("reactions")))
            except LookupError as exc:
                return 404, {"error": str(exc)}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except RuntimeError as exc:
                return 502, {"error": str(exc)}
            return 200, {"ok": True}
        if path == "/post":
            # /notify and /send with reactions. A path of its own: an older bridge refuses it, rather than post
            # without them
            try:
                react = clean(body.get("react") or [])
                more = {"react": react, "fallback": str(body.get("fallback") or "")}
                if "path" in body:
                    made = await bridge.post_file(chat, str(body["path"]), str(body.get("caption") or ""), **more)
                elif "text" in body:
                    made = await bridge.post(chat, str(body["text"]), bool(body.get("wake")), wait_wake=False,
                                             voice=bool(body.get("voice")), **more)
                else:
                    return 400, {"error": "send JSON with a text or a path field"}
            except (LookupError, FileNotFoundError) as exc:
                return 404, {"error": str(exc)}
            except PermissionError as exc:
                return 403, {"error": str(exc)}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except RuntimeError as exc:
                return 502, {"error": str(exc)}
            return 200, {"ok": True, **made}
        if path == "/notify":
            if "text" not in body:
                return 400, {"error": "send JSON with a text field"}
            try:
                # The wake runs on its own: starting Claude can take longer than the client waits
                room = await bridge.notify(chat, str(body["text"]), bool(body.get("wake")), wait_wake=False,
                                          voice=bool(body.get("voice")))
            except LookupError as exc:
                return 404, {"error": str(exc)}
            except ValueError as exc:  # else the connection would close without an answer
                return 400, {"error": str(exc)}
            except RuntimeError as exc:
                return 502, {"error": str(exc)}
            return 200, {"ok": True, "room": room}
        if "path" not in body:
            return 400, {"error": "send JSON with a path field"}
        try:
            room = await bridge.send_file(chat, str(body["path"]), str(body.get("caption") or ""))
        except (LookupError, FileNotFoundError) as exc:
            return 404, {"error": str(exc)}
        except PermissionError as exc:
            return 403, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except RuntimeError as exc:
            return 502, {"error": str(exc)}
        return 200, {"ok": True, "room": room}

    server = await asyncio.start_server(handle, "127.0.0.1", 0, limit=16 * 1024)
    state.control_port = server.sockets[0].getsockname()[1]
    state.save()
    return server


# client


class TooOld(RuntimeError):
    """The wrong-number that is running doesn't know this request: it was updated but not restarted."""


class UnknownPost(LookupError):
    pass


def _request(state: State, path: str, body: dict | None = None, timeout: float = 15):
    if not state.control_port or not state.control_token or not bridge_running():
        raise ConnectionError(NOT_RUNNING)
    data = json.dumps(body).encode() if body is not None else b""
    # http.client straight to 127.0.0.1: never through an HTTP proxy from the environment
    conn = http.client.HTTPConnection("127.0.0.1", state.control_port, timeout=timeout)
    try:
        conn.request(
            "POST" if body is not None else "GET",
            path,
            body=data or None,
            headers={"Authorization": f"Bearer {state.control_token}", "Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        raw = resp.read()
    except (ConnectionRefusedError, socket.gaierror):
        raise ConnectionError(NOT_RUNNING) from None
    except (TimeoutError, socket.timeout):
        raise RuntimeError("wrong-number didn't answer within 15 seconds. The message may still have been sent.") from None
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"talking to wrong-number failed ({exc}). The message may still have been sent.") from None
    finally:
        conn.close()
    try:
        result = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"unexpected answer from wrong_number (HTTP {resp.status})") from None
    if resp.status == 404 and isinstance(result, dict) and result.get("error") == "unknown request":
        raise TooOld("the wrong-number that is running is older and can't do --react, --json or react yet: restart it")
    if resp.status == 404 and path == "/react":
        raise UnknownPost(result.get("error", "no such post"))
    if resp.status != 200:
        raise RuntimeError(result.get("error", f"HTTP {resp.status}") if isinstance(result, dict) else f"HTTP {resp.status}")
    return result


def send_notify(state: State, text: str, chat: str = "", wake: bool = False, voice: bool = False,
                react: list[str] | None = None, fallback: str = "", details: bool = False) -> dict:
    body = {"text": text, "chat": chat, "wake": wake}
    if voice:  # only when asked, so an older bridge sees the same request as before
        body["voice"] = True
    if react or details:
        return _request(state, "/post", {**body, "react": react or [], "fallback": fallback}, timeout=30)
    return _request(state, "/notify", body)


def send_file(state: State, path: str, chat: str = "", caption: str = "", react: list[str] | None = None,
              fallback: str = "", details: bool = False) -> dict:
    if react or details:
        return _request(state, "/post", {"path": path, "chat": chat, "caption": caption, "react": react or [],
                                         "fallback": fallback}, timeout=30)
    return _request(state, "/send", {"path": path, "chat": chat, "caption": caption})


def set_reactions(state: State, post: str, reactions: list[str]) -> dict:
    return _request(state, "/react", {"post": post, "reactions": reactions}, timeout=30)


def start_fresh(state: State, chat: str = "", restart: bool = False) -> dict:
    return _request(state, "/restart" if restart else "/fresh", {"chat": chat})


def list_chats(state: State) -> list[dict]:
    return _request(state, "/chats")


def open_chat(state: State, name: str, cwd: str, chat: str = "") -> dict:
    return _request(state, "/open", {"name": name, "cwd": cwd, "chat": chat}, timeout=30)


def say(state: State, room: str, text: str) -> dict:
    return _request(state, "/say", {"room": room, "text": text}, timeout=30)


def events(state: State, room: str, after: int) -> dict:
    return _request(state, "/events", {"room": room, "after": after, "wait": 25}, timeout=40)
