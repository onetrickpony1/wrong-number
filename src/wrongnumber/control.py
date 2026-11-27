"""The local control port used by ``wrongnumber notify``.

The bridge listens on 127.0.0.1 only, on a random port, and every request
needs the token kept in the private state file. Nothing here is reachable
from other machines.
"""

from __future__ import annotations

import hmac
import json
import secrets
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

from .config import State

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge


async def start_control(bridge: "Bridge", state: State):
    from aiohttp import web

    if not state.control_token:
        state.control_token = secrets.token_urlsafe(32)

    async def notify(request: web.Request) -> web.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(token, state.control_token):
            return web.json_response({"error": "bad token"}, status=401)
        try:
            body = await request.json()
            text = str(body["text"])
        except (KeyError, ValueError, TypeError):
            return web.json_response({"error": "send JSON with a text field"}, status=400)
        try:
            room = await bridge.notify(str(body.get("chat") or ""), text, bool(body.get("wake")))
        except LookupError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        return web.json_response({"ok": True, "room": room})

    async def send(request: web.Request) -> web.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(token, state.control_token):
            return web.json_response({"error": "bad token"}, status=401)
        try:
            body = await request.json()
            path = str(body["path"])
        except (KeyError, ValueError, TypeError):
            return web.json_response({"error": "send JSON with a path field"}, status=400)
        try:
            room = await bridge.send_file(str(body.get("chat") or ""), path, str(body.get("caption") or ""))
        except (LookupError, FileNotFoundError) as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except PermissionError as exc:
            return web.json_response({"error": str(exc)}, status=403)
        except RuntimeError as exc:
            return web.json_response({"error": str(exc)}, status=502)
        return web.json_response({"ok": True, "room": room})

    async def chats(request: web.Request) -> web.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(token, state.control_token):
            return web.json_response({"error": "bad token"}, status=401)
        return web.json_response([{"name": c.name, "room": c.room_id, "cwd": c.cwd} for c in state.open_chats()])

    app = web.Application(client_max_size=1024 * 1024)
    app.router.add_post("/notify", notify)
    app.router.add_post("/send", send)
    app.router.add_get("/chats", chats)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    state.control_port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    state.save()
    return runner


def _request(state: State, path: str, body: dict | None = None):
    if not state.control_port or not state.control_token:
        raise ConnectionError("wrongnumber isn't running (start it with: wrongnumber run)")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.control_port}{path}",
        data=data,
        headers={"Authorization": f"Bearer {state.control_token}", "Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("error", str(exc))
        except ValueError:
            detail = str(exc)
        raise RuntimeError(detail) from None
    except urllib.error.URLError:
        raise ConnectionError("wrongnumber isn't running (start it with: wrongnumber run)") from None


def send_notify(state: State, text: str, chat: str = "", wake: bool = False) -> dict:
    return _request(state, "/notify", {"text": text, "chat": chat, "wake": wake})


def send_file(state: State, path: str, chat: str = "", caption: str = "") -> dict:
    return _request(state, "/send", {"path": path, "chat": chat, "caption": caption})


def list_chats(state: State) -> list[dict]:
    return _request(state, "/chats")
