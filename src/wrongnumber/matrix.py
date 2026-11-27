"""Matrix transport, built on matrix-nio.

The bot is one Matrix account. Every chat is a direct-message room with its
own name, so each session shows up as its own conversation in the chat app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from nio import (
    Api,
    AsyncClient,
    AsyncClientConfig,
    InviteMemberEvent,
    JoinResponse,
    MatrixRoom,
    MegolmEvent,
    RoomCreateError,
    RoomEncryptionEvent,
    RoomLeaveResponse,
    RoomMemberEvent,
    RoomMessageText,
    RoomNameEvent,
    RoomPreset,
    SyncError,
    SyncResponse,
)

from . import render
from .config import Config, State

log = logging.getLogger(__name__)

MAX_EVENT_BYTES = 48_000  # Matrix allows 65,536 for the whole event, envelope included


class SignedOut(RuntimeError):
    """The server no longer accepts the bot's access token."""


class MatrixTransport:
    def __init__(self, cfg: Config, state: State):
        self.cfg = cfg
        self.state = state
        self.client = AsyncClient(
            cfg.homeserver,
            cfg.user_id,
            device_id=cfg.device_id or None,
            config=AsyncClientConfig(store_sync_tokens=False, encryption_enabled=False),
        )
        self.client.restore_login(cfg.user_id, cfg.device_id, cfg.access_token)
        self.bridge = None
        # On the very first run, the first sync brings old messages: ignore those.
        self._skip_backlog = not state.since
        self._synced = False
        self._tasks: set[asyncio.Task] = set()
        self._backoff = 0.0
        self._saved_at = 0.0

    # Transport protocol

    async def send(self, room_id: str, text: str, *, notice: bool = False) -> bool:
        content = {
            "msgtype": "m.notice" if notice else "m.text",
            "body": text,
            "format": "org.matrix.custom.html",
            "formatted_body": render.to_html(text),
        }
        if len(json.dumps(content)) > MAX_EVENT_BYTES and len(text) > 1:
            first, second = _halve(text)
            ok = await self.send(room_id, first, notice=notice)
            return await self.send(room_id, second, notice=notice) and ok
        try:
            resp = await self.client.room_send(room_id, "m.room.message", content, ignore_unverified_devices=True)
        except Exception:
            log.exception("send to %s failed", room_id)
            return False
        if not hasattr(resp, "event_id"):
            log.warning("send to %s failed: %s", room_id, resp)
            return False
        return True

    async def typing(self, room_id: str, on: bool) -> None:
        await self.client.room_typing(room_id, typing_state=on, timeout=30000)

    async def create_room(self, name: str, topic: str = "") -> str:
        resp = await self.client.room_create(
            name=name,
            topic=topic or None,
            invite=[self.cfg.owner],
            is_direct=True,
            preset=RoomPreset.trusted_private_chat,
        )
        if isinstance(resp, RoomCreateError):
            raise RuntimeError(resp.message)
        return resp.room_id

    async def leave(self, room_id: str) -> None:
        await self.room_leave(room_id)

    # nio sends join and leave with no body at all. Some servers (continuwuity,
    # conduwuit) reject that as bad JSON, so send an empty JSON object as
    # Element does.

    async def join(self, room_id: str):
        method, path = Api.join(self.client.access_token, room_id)
        return await self.client._send(JoinResponse, method, path, "{}")

    async def room_leave(self, room_id: str):
        method, path = Api.room_leave(self.client.access_token, room_id)
        return await self.client._send(RoomLeaveResponse, method, path, "{}")

    # running

    async def run(self, bridge) -> None:
        self.bridge = bridge
        c = self.client
        c.add_event_callback(self._event(self._on_message), RoomMessageText)
        c.add_event_callback(self._event(self._on_invite, backlog=True), InviteMemberEvent)
        c.add_event_callback(self._event(self._on_member), RoomMemberEvent)
        c.add_event_callback(self._event(self._on_name), RoomNameEvent)
        c.add_event_callback(self._event(self._on_encrypted), (MegolmEvent, RoomEncryptionEvent))
        c.add_response_callback(self._on_sync, SyncResponse)
        c.add_response_callback(self._on_sync_error, SyncError)
        if self.state.since:
            # nio passes `since` to the first request only. If that request fails, it
            # falls back to client.next_batch, so set that too, or a failed first sync
            # turns into a fresh one that replays old messages.
            c.next_batch = self.state.since
        await c.sync_forever(timeout=30000, since=self.state.since or None, full_state=not self.state.since)

    async def stop_events(self) -> None:
        """Stop handling events, and wait for the handlers that are running."""
        self.client.stop_sync_forever()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        await self.stop_events()
        self._save_since(force=True)
        await self.client.close()

    def _event(self, handler, backlog: bool = False):
        """Run each event's handler as its own task, so one failure or slow step
        never stops the sync loop. The bridge keeps each room's messages in order."""

        async def safe(room, event):
            try:
                await handler(room, event)
            except Exception:
                log.exception("handling %s in %s failed", type(event).__name__, room.room_id)

        def callback(room, event):
            # Decided here, before the sync's own callback marks it done.
            if self._skip_backlog and not self._synced and not backlog:
                return
            task = asyncio.create_task(safe(room, event))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        return callback

    def _save_since(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._saved_at > 30:
            try:
                self.state.save()
                self._saved_at = now
            except OSError:
                log.warning("could not save state.json", exc_info=True)

    async def _on_sync(self, resp: SyncResponse) -> None:
        self._backoff = 0
        self.state.since = resp.next_batch
        self._save_since(force=not self._synced)
        self._synced = True

    async def _on_sync_error(self, resp: SyncError) -> None:
        if resp.status_code in ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN"):
            raise SignedOut("the server signed the bot out. Run: wrongnumber setup")
        self._backoff = min(60.0, max(2.0, self._backoff * 2))
        log.warning("sync failed (%s), retrying in %.0f s", resp.message, self._backoff)
        await asyncio.sleep(self._backoff)

    async def _on_message(self, room: MatrixRoom, event: RoomMessageText) -> None:
        if event.sender == self.cfg.user_id:
            return
        content = event.source.get("content") or {}
        relates = content.get("m.relates_to") or {}
        if relates.get("rel_type") == "m.replace":
            return  # edits of earlier messages
        body = event.body
        if relates.get("m.in_reply_to"):
            body = render.strip_reply_fallback(body)
        await self.bridge.on_message(room.room_id, event.sender, body)

    async def _on_invite(self, room: MatrixRoom, event: InviteMemberEvent) -> None:
        if event.state_key != self.cfg.user_id or event.membership != "invite":
            return
        if not await self.bridge.on_invite(room.room_id, event.sender, room.name or ""):
            await self.room_leave(room.room_id)
            return
        for attempt in range(3):
            resp = await self.join(room.room_id)
            if isinstance(resp, JoinResponse):
                break
            log.warning("joining %s failed: %s", room.room_id, resp)
            await asyncio.sleep(2 * (attempt + 1))
        else:
            return
        await asyncio.sleep(2)  # let the next sync bring the room's state in
        joined = self.client.rooms.get(room.room_id)
        if joined is not None and joined.encrypted:
            await self.bridge.on_encrypted(room.room_id)
        else:
            if joined is not None and joined.name:
                await self.bridge.on_room_renamed(room.room_id, joined.name)
            await self.bridge.on_joined(room.room_id)

    async def _on_member(self, room: MatrixRoom, event: RoomMemberEvent) -> None:
        if event.state_key == self.cfg.owner and event.membership in ("leave", "ban"):
            await self.bridge.on_owner_left(room.room_id)

    async def _on_name(self, room: MatrixRoom, event: RoomNameEvent) -> None:
        await self.bridge.on_room_renamed(room.room_id, event.name)

    async def _on_encrypted(self, room: MatrixRoom, event) -> None:
        await self.bridge.on_encrypted(room.room_id, event.sender)


def _halve(text: str) -> tuple[str, str]:
    mid = len(text) // 2
    cut = text.rfind("\n", 0, mid)
    if cut < mid // 2:
        cut = mid
    first, second = text[:cut], text[cut:].lstrip("\n")
    if first.count("```") % 2:
        first += "\n```"
        second = "```\n" + second
    return first, second or " "
