"""Matrix transport, built on matrix-nio.

The bot is one Matrix account. Every chat is a direct-message room with its
own name, so each session shows up as its own conversation in the chat app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import time
from datetime import datetime
from pathlib import Path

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
    RoomMessageAudio,
    RoomMessageFile,
    RoomMessageImage,
    RoomMessageText,
    RoomMessageVideo,
    UploadResponse,
    ReactionEvent,
    RoomNameEvent,
    RoomPreset,
    SyncError,
    SyncResponse,
)

from . import render
from .config import Config, State

log = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT = 600  # seconds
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

    async def send(self, room_id: str, text: str, *, notice: bool = False) -> str:
        """Send a message. Returns its event ID ("" when it failed). Notices don't buzz the phone."""
        content = _message(text, notice)
        if len(json.dumps(content)) > MAX_EVENT_BYTES and len(text) > 1:
            first, second = _halve(text)
            ok = await self.send(room_id, first, notice=notice)
            last = await self.send(room_id, second, notice=notice)
            return last if ok and last else ""
        return await self._room_send(room_id, "m.room.message", content)

    async def edit(self, room_id: str, event_id: str, text: str, *, notice: bool = True) -> bool:
        """Replace an earlier message's text (edits never buzz the phone)."""
        new = _message(text, notice)
        if len(json.dumps(new)) * 2 > MAX_EVENT_BYTES:
            return False
        content = dict(new, body="* " + text, formatted_body="* " + new["formatted_body"])
        content["m.new_content"] = new
        content["m.relates_to"] = {"rel_type": "m.replace", "event_id": event_id}
        return bool(await self._room_send(room_id, "m.room.message", content))

    async def react(self, room_id: str, event_id: str, key: str) -> None:
        await self._room_send(room_id, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}})

    async def _room_send(self, room_id: str, kind: str, content: dict) -> str:
        try:
            resp = await self.client.room_send(room_id, kind, content, ignore_unverified_devices=True)
        except Exception:
            log.exception("send to %s failed", room_id)
            return ""
        event_id = getattr(resp, "event_id", "")
        if not event_id:
            log.warning("send to %s failed: %s", room_id, resp)
        return event_id

    async def send_file(self, room_id: str, path: str, caption: str = "", voice_seconds: float | None = None) -> str:
        p = Path(path)
        size = p.stat().st_size
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        with p.open("rb") as fh:
            resp, _keys = await self.client.upload(fh, content_type=mime, filename=p.name, filesize=size)
        if not isinstance(resp, UploadResponse):
            log.warning("upload of %s failed: %s", p.name, resp)
            return ""
        kind = mime.split("/")[0]
        msgtype = {"image": "m.image", "audio": "m.audio", "video": "m.video"}.get(kind, "m.file")
        info: dict = {"mimetype": mime, "size": size}
        if kind == "image":
            dims = _image_size(p)
            if dims:
                info["w"], info["h"] = dims
        content = {"msgtype": msgtype, "body": p.name, "filename": p.name, "url": resp.content_uri, "info": info}
        if caption:
            # Matrix captions: body is the caption when filename is set
            content["body"] = caption
        if voice_seconds is not None:
            # Shown as a voice message (play button and waveform), not a file
            content["body"] = caption or "Voice message"
            content["filename"] = "voice-message.ogg"
            info["duration"] = int(voice_seconds * 1000)
            content["org.matrix.msc3245.voice"] = {}
            content["org.matrix.msc1767.audio"] = {"duration": int(voice_seconds * 1000)}
        return await self._room_send(room_id, "m.room.message", content)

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
        c.add_event_callback(self._event(self._on_media), (RoomMessageImage, RoomMessageAudio, RoomMessageVideo, RoomMessageFile))
        c.add_event_callback(self._event(self._on_reaction), ReactionEvent)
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

    async def _on_reaction(self, room: MatrixRoom, event: ReactionEvent) -> None:
        if event.sender != self.cfg.user_id:
            await self.bridge.on_reaction(room.room_id, event.sender, event.reacts_to, event.key)

    async def _on_media(self, room: MatrixRoom, event) -> None:
        if event.sender != self.cfg.owner:
            return
        content = event.source.get("content") or {}
        info = content.get("info") or {}
        name = content.get("filename") or event.body or "file"
        caption = event.body if content.get("filename") and event.body != content.get("filename") else ""
        kind = {RoomMessageImage: "image", RoomMessageAudio: "audio", RoomMessageVideo: "video"}.get(type(event), "file")
        if kind == "audio" and ("org.matrix.msc3245.voice" in content or "org.matrix.msc3245.voice.v2" in content):
            kind = "voice"  # recorded in the app; other audio files go to Claude as files
        limit = self.cfg.max_file_mb * 1024 * 1024
        if info.get("size") and info["size"] > limit:
            await self.send(room.room_id, f"That file is over the {self.cfg.max_file_mb} MB limit (max_file_mb in the settings).", notice=True)
            return
        url, event_id = event.url, event.event_id
        chat = self.state.chats.get(room.room_id)

        async def download(chat_name: str) -> str:
            # nio's download has no timeout of its own
            resp = await asyncio.wait_for(self.client.download(mxc=url), DOWNLOAD_TIMEOUT)
            body = getattr(resp, "body", None)
            if not isinstance(body, (bytes, bytearray)):
                raise RuntimeError(str(getattr(resp, "message", resp)))
            if len(body) > limit:
                raise RuntimeError(f"it is over the {self.cfg.max_file_mb} MB limit")
            folder = self.cfg.files / _safe(chat_name)
            folder.mkdir(parents=True, exist_ok=True)
            stem = f"{datetime.now():%Y-%m-%d %H%M%S} {event_id[-6:].strip('$')} "
            filename = _safe(name, 200 - len(stem.encode()))
            if not Path(filename).suffix:
                filename += mimetypes.guess_extension(info.get("mimetype") or "") or ""
            path = folder / (stem + filename)
            await asyncio.to_thread(_write_new, path, body)
            return str(path)

        # The download starts now, outside the room's queue, so a big or stalled file
        # never holds up commands. The bridge awaits it in the room's order.
        task = asyncio.create_task(download(chat.name)) if chat and not chat.closed else None

        async def fetch(chat_name: str) -> str:
            if task is None:
                raise RuntimeError("this room isn't an open chat")
            try:
                return await task
            except asyncio.TimeoutError:
                raise RuntimeError(f"the download took longer than {DOWNLOAD_TIMEOUT // 60} minutes") from None

        mime = info.get("mimetype") or mimetypes.guess_type(name)[0] or ""
        await self.bridge.on_media(room.room_id, event.sender, kind, fetch, name, mime, caption)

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
        if event.sender in (self.cfg.owner, self.cfg.user_id):
            await self.bridge.on_room_renamed(room.room_id, event.name)

    async def _on_encrypted(self, room: MatrixRoom, event) -> None:
        await self.bridge.on_encrypted(room.room_id, event.sender)


def _message(text: str, notice: bool) -> dict:
    return {
        "msgtype": "m.notice" if notice else "m.text",
        "body": text,
        "format": "org.matrix.custom.html",
        "formatted_body": render.to_html(text),
    }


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


def _write_new(path: Path, data: bytes) -> None:
    """Write a new file, never overwriting one (O_EXCL), readable only by you."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def _safe(name: str, max_bytes: int = 120) -> str:
    """A file or folder name that is safe on every OS, cut to fit in max_bytes of UTF-8."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if len(name.encode()) > max_bytes:
        suffix = Path(name).suffix if len(Path(name).suffix) <= 10 else ""
        stem = name[: len(name) - len(suffix)]
        while stem and len((stem + suffix).encode()) > max_bytes:
            stem = stem[:-1]
        name = stem.rstrip(" .") + suffix
    return name or "file"


def _image_size(path: Path) -> tuple[int, int] | None:
    """Width and height for PNG, GIF and JPEG, without extra packages."""
    try:
        with path.open("rb") as fh:
            head = fh.read(26)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
            if head[:2] == b"\xff\xd8":
                fh.seek(2)
                while True:
                    marker = fh.read(2)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        return None
                    length = int.from_bytes(fh.read(2), "big")
                    if marker[1] in (0xC0, 0xC1, 0xC2):
                        fh.read(1)
                        h = int.from_bytes(fh.read(2), "big")
                        w = int.from_bytes(fh.read(2), "big")
                        return w, h
                    fh.seek(length - 2, os.SEEK_CUR)
    except OSError:
        return None
    return None
