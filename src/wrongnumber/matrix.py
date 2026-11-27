"""Matrix transport, built on matrix-nio.

The bot is one Matrix account. Every chat is a direct-message room with its
own name, so each session shows up as its own conversation in the chat app.
"""

from __future__ import annotations

import asyncio
import logging

from nio import (
    Api,
    AsyncClient,
    AsyncClientConfig,
    InviteMemberEvent,
    JoinResponse,
    MatrixRoom,
    RoomCreateError,
    RoomLeaveResponse,
    RoomMemberEvent,
    RoomMessageText,
    RoomNameEvent,
    RoomPreset,
    SyncResponse,
)

from . import render
from .config import Config, State

log = logging.getLogger(__name__)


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
        self._ready = False  # ignore the backlog of a first-ever sync

    # Transport protocol

    async def send(self, room_id: str, text: str, *, notice: bool = False) -> None:
        content = {
            "msgtype": "m.notice" if notice else "m.text",
            "body": text,
            "format": "org.matrix.custom.html",
            "formatted_body": render.to_html(text),
        }
        resp = await self.client.room_send(room_id, "m.room.message", content, ignore_unverified_devices=True)
        if not hasattr(resp, "event_id"):
            log.warning("send to %s failed: %s", room_id, resp)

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
            raise RuntimeError(f"could not create the room: {resp.message}")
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
        c.add_event_callback(self._on_message, RoomMessageText)
        c.add_event_callback(self._on_invite, InviteMemberEvent)
        c.add_event_callback(self._on_member, RoomMemberEvent)
        c.add_event_callback(self._on_name, RoomNameEvent)
        c.add_response_callback(self._on_sync, SyncResponse)
        if self.state.since:
            self._ready = True
        await c.sync_forever(timeout=30000, since=self.state.since or None, full_state=True)

    async def close(self) -> None:
        await self.client.close()

    async def _on_sync(self, resp: SyncResponse) -> None:
        self.state.since = resp.next_batch
        self.state.save()
        self._ready = True

    async def _on_message(self, room: MatrixRoom, event: RoomMessageText) -> None:
        if not self._ready or event.sender == self.cfg.user_id:
            return
        relates = (event.source.get("content") or {}).get("m.relates_to") or {}
        if relates.get("rel_type") == "m.replace":
            return  # edits of earlier messages
        await self.bridge.on_message(room.room_id, event.sender, event.body)

    async def _on_invite(self, room: MatrixRoom, event: InviteMemberEvent) -> None:
        if event.state_key != self.cfg.user_id or event.membership != "invite":
            return
        if await self.bridge.on_invite(room.room_id, event.sender, room.name or ""):
            for attempt in range(3):
                resp = await self.join(room.room_id)
                if hasattr(resp, "room_id"):
                    await self.bridge.on_joined(room.room_id)
                    break
                await asyncio.sleep(2 * (attempt + 1))
        else:
            await self.room_leave(room.room_id)

    async def _on_member(self, room: MatrixRoom, event: RoomMemberEvent) -> None:
        if not self._ready:
            return
        if event.state_key == self.cfg.owner and event.membership in ("leave", "ban"):
            await self.bridge.on_owner_left(room.room_id)

    async def _on_name(self, room: MatrixRoom, event: RoomNameEvent) -> None:
        if self._ready:
            await self.bridge.on_room_renamed(room.room_id, event.name)
