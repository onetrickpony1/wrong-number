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
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

from nio import (
    RoomPutStateResponse,
    Api,
    AsyncClient,
    AsyncClientConfig,
    BadEvent,
    CallInviteEvent,
    Event,
    InviteMemberEvent,
    JoinResponse,
    MatrixRoom,
    MegolmEvent,
    RoomCreateError,
    RoomEncryptionEvent,
    RoomLeaveResponse,
    RoomMemberEvent,
    RoomMessageAudio,
    RoomMessageEmote,
    RoomMessageFile,
    RoomMessageNotice,
    RoomMessageUnknown,
    StickerEvent,
    UnknownEvent,
    RoomMessageImage,
    RoomMessageText,
    RoomMessageVideo,
    UnknownBadEvent,
    UploadResponse,
    ReactionEvent,
    RedactionEvent,
    RoomMessage,
    RoomNameEvent,
    RoomPreset,
    SyncError,
    SyncResponse,
)

from . import polls, render
from .config import Config, State, private_dir, write_new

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
            # Give up on a send after a few retries instead of forever, so a question that
            # can't be delivered is answered no rather than leaving Claude waiting.
            config=AsyncClientConfig(store_sync_tokens=False, encryption_enabled=False,
                                     max_limit_exceeded=5, max_timeouts=5),
        )
        self.client.restore_login(cfg.user_id, cfg.device_id, cfg.access_token)
        self.bridge = None
        # On the very first run, the first sync brings old messages: ignore those.
        self._skip_backlog = not state.since
        self._synced = False
        self._tasks: set[asyncio.Task] = set()
        self._backoff = 0.0
        self._saved_at = 0.0
        # What the bridge itself sent, to tell its own edits and posts from ones made with its token by
        # someone else (the token is in config.toml, which every program running as you can read).
        self._own_events: deque[str] = deque(maxlen=5000)
        self._own_txns: deque[str] = deque(maxlen=5000)

    # Transport protocol

    async def send(self, room_id: str, text: str, *, notice: bool = False, reply_to: str = "") -> str:
        """Send a message. Returns its event ID ("" when it failed). Notices don't buzz the phone.
        reply_to: post it as a reply to that event."""
        # Rendering long text is slow (Markdown), so it runs off the event loop
        content = await asyncio.to_thread(_message, text, notice)
        if reply_to:
            content["m.relates_to"] = {"m.in_reply_to": {"event_id": reply_to}}
        if _size(content) > MAX_EVENT_BYTES and len(text) > 1:
            first, second = _halve(text)
            ok = await self.send(room_id, first, notice=notice, reply_to=reply_to)
            last = await self.send(room_id, second, notice=notice)
            return last if ok and last else ""
        return await self._room_send(room_id, "m.room.message", content)

    async def edit(self, room_id: str, event_id: str, text: str, *, notice: bool = True) -> bool:
        """Replace an earlier message's text (edits never buzz the phone)."""
        new = await asyncio.to_thread(_message, text, notice)
        if _size(new) * 2 > MAX_EVENT_BYTES:  # the edit carries the text twice
            return False
        content = dict(new, body="* " + text, formatted_body="* " + new["formatted_body"])
        content["m.new_content"] = new
        content["m.relates_to"] = {"rel_type": "m.replace", "event_id": event_id}
        return bool(await self._room_send(room_id, "m.room.message", content))

    async def send_poll(self, room_id: str, question: str, answers: list[str]) -> str:
        """Post a single-choice poll (the unstable MSC3381 kind, which Element and Element X show). Answer IDs
        are "1", "2", ... Returns its event ID."""
        fallback = question + "".join(f"\n{n}. {a}" for n, a in enumerate(answers, 1))
        content = {
            "org.matrix.msc3381.poll.start": {
                "question": {"org.matrix.msc1767.text": question},
                "kind": "org.matrix.msc3381.poll.disclosed",
                "max_selections": 1,
                "answers": [{"id": str(n), "org.matrix.msc1767.text": a} for n, a in enumerate(answers, 1)],
            },
            "org.matrix.msc1767.text": fallback,
            "body": fallback,
        }
        return await self._room_send(room_id, polls.START[1], content)

    async def end_poll(self, room_id: str, poll_id: str, text: str = "The poll has ended.") -> None:
        await self._room_send(room_id, polls.END[1], {
            "org.matrix.msc3381.poll.end": {}, "org.matrix.msc1767.text": text, "body": text,
            "m.relates_to": {"rel_type": "m.reference", "event_id": poll_id}})

    async def vote(self, room_id: str, poll_id: str, answer_ids: list[str], unstable: bool) -> bool:
        """Vote in a poll: m.poll.response, plus the unstable form when the poll was the unstable kind."""
        relates = {"rel_type": "m.reference", "event_id": poll_id}
        ok = True
        if unstable:
            ok = bool(await self._room_send(room_id, polls.RESPONSE[1], {
                "org.matrix.msc3381.poll.response": {"answers": answer_ids}, "m.relates_to": relates}))
        ok = bool(await self._room_send(room_id, polls.RESPONSE[0], {
            "m.selections": answer_ids, "m.relates_to": relates})) and ok
        return ok

    async def mark_read(self, room_id: str, event_id: str) -> None:
        """A read receipt, so a message the bot handles without replying doesn't look undelivered."""
        try:
            await self.client.room_read_markers(room_id, fully_read_event=event_id, read_event=event_id)
        except Exception:
            log.debug("read receipt failed", exc_info=True)

    async def react(self, room_id: str, event_id: str, key: str) -> None:
        await self._room_send(room_id, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}})

    async def _room_send(self, room_id: str, kind: str, content: dict) -> str:
        # Our own transaction ID comes back with the event in the sync (to this device only), so the
        # bridge knows its own events even when the sync brings them before the send has returned.
        tx_id = uuid.uuid4().hex
        self._own_txns.append(tx_id)
        try:
            resp = await self.client.room_send(room_id, kind, content, tx_id=tx_id, ignore_unverified_devices=True)
        except Exception:
            log.exception("send to %s failed", room_id)
            return ""
        event_id = getattr(resp, "event_id", "")
        if not event_id:
            log.warning("send to %s failed: %s", room_id, resp)
        else:
            self._own_events.append(event_id)
        return event_id

    def _ours(self, event) -> bool:
        """Whether the bridge itself sent this event."""
        if getattr(event, "event_id", "") in self._own_events:
            return True
        unsigned = (getattr(event, "source", None) or {}).get("unsigned") or {}
        tx_id = unsigned.get("transaction_id") or getattr(event, "transaction_id", None)
        return bool(tx_id) and tx_id in self._own_txns

    async def send_file(self, room_id: str, path: str, caption: str = "", voice_seconds: float | None = None,
                        fileobj=None) -> str:
        """Upload and post a file. fileobj: the file already opened and checked by the bridge."""
        p = Path(path)
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if fileobj is not None:
            size = os.fstat(fileobj.fileno()).st_size
            fileobj.seek(0)
            resp, _keys = await self.client.upload(fileobj, content_type=mime, filename=p.name, filesize=size)
        else:
            size = p.stat().st_size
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

    async def create_room(self, name: str, topic: str = "", from_invite: bool = False) -> str:
        """from_invite: you can read it from your invite on, not only from when you join (subagent chats,
        which fill up at once, before you or the auto-join helper accept the invite)."""
        resp = await self.client.room_create(
            name=name,
            topic=topic or None,
            invite=[self.cfg.owner],
            is_direct=True,
            preset=RoomPreset.trusted_private_chat,
            # Someone invited later can't read what came before they joined
            initial_state=[{"type": "m.room.history_visibility", "state_key": "", "content": {"history_visibility": "invited" if from_invite else "joined"}}],
        )
        if isinstance(resp, RoomCreateError):
            raise RuntimeError(resp.message)
        return resp.room_id

    async def leave(self, room_id: str, reason: str = "") -> None:
        """Leave a room. Raises when the server didn't take it (not when the bot is already out)."""
        resp = await self.room_leave(room_id, reason)
        if not isinstance(resp, RoomLeaveResponse):
            code = getattr(resp, "status_code", "") or ""
            if code in ("M_FORBIDDEN", "M_NOT_FOUND"):
                return  # not in the room any more: nothing left to leave
            raise RuntimeError(f"leaving {room_id} failed: {getattr(resp, 'message', resp)}")

    async def tombstone(self, room_id: str, replacement: str, body: str) -> bool:
        """Mark a room the bot made as replaced by another (m.room.tombstone). Element X then hides it from
        your chat list once it knows the other room, even though continuwuity's sliding sync never tells it
        about a later leave. False for a room the bot didn't make, or when the server refused."""
        from nio import RoomGetStateResponse

        from .joiner import made_by

        state = await self.client.room_get_state(room_id)
        if not isinstance(state, RoomGetStateResponse) or not made_by(state.events, self.cfg.user_id):
            return False
        resp = await self.client.room_put_state(room_id, "m.room.tombstone",
                                                {"body": body, "replacement_room": replacement})
        if not isinstance(resp, RoomPutStateResponse):
            log.info("marking %s as replaced failed: %s", room_id, resp)
            return False
        return True

    async def rename_room(self, room_id: str, name: str) -> None:
        resp = await self.client.room_put_state(room_id, "m.room.name", {"name": name})
        if not isinstance(resp, RoomPutStateResponse):
            log.warning("renaming %s failed: %s", room_id, resp)

    async def set_look(self, room_id: str, name: str, picture: Path | None) -> None:
        """Give Claude this chat's name and picture inside the room (so "typing" shows the chat's
        name), and give the room the same picture."""
        url = await self._picture_url(picture) if picture else ""
        member: dict = {"membership": "join", "displayname": name}
        if url:
            member["avatar_url"] = url
        resp = await self.client.room_put_state(room_id, "m.room.member", member, state_key=self.cfg.user_id)
        if not isinstance(resp, RoomPutStateResponse):
            log.warning("setting Claude's name in %s failed: %s", room_id, resp)
        if url:
            resp = await self.client.room_put_state(room_id, "m.room.avatar", {"url": url})
            if not isinstance(resp, RoomPutStateResponse):
                log.warning("setting the picture of %s failed: %s", room_id, resp)

    async def _picture_url(self, picture: Path) -> str:
        url = self.state.picture_urls.get(picture.name, "")
        if url:
            return url
        with picture.open("rb") as fh:
            resp, _keys = await self.client.upload(fh, content_type="image/png", filename=picture.name,
                                                   filesize=picture.stat().st_size)
        if not isinstance(resp, UploadResponse):
            log.warning("upload of the chat picture %s failed: %s", picture.name, resp)
            return ""
        self.state.picture_urls[picture.name] = resp.content_uri
        return resp.content_uri

    # nio sends join and leave with no body at all. Some servers (continuwuity,
    # conduwuit) reject that as bad JSON, so send an empty JSON object as
    # Element does.

    async def join(self, room_id: str):
        method, path = Api.join(self.client.access_token, room_id)
        return await self.client._send(JoinResponse, method, path, "{}")

    async def room_leave(self, room_id: str, reason: str = ""):
        method, path = Api.room_leave(self.client.access_token, room_id)
        return await self.client._send(RoomLeaveResponse, method, path, json.dumps({"reason": reason} if reason else {}))

    # running

    async def run(self, bridge) -> None:
        self.bridge = bridge
        c = self.client
        c.add_event_callback(self._event(self._on_message), RoomMessageText)
        c.add_event_callback(self._event(self._on_bot_message), RoomMessage)
        c.add_event_callback(self._event(self._on_redaction), RedactionEvent)
        c.add_event_callback(self._event(self._on_bad_event), (BadEvent, UnknownBadEvent))
        c.add_event_callback(self._event(self._on_media), (RoomMessageImage, RoomMessageAudio, RoomMessageVideo, RoomMessageFile))
        c.add_event_callback(self._event(self._on_reaction), ReactionEvent)
        c.add_event_callback(self._event(self._on_bot_other), Event)
        c.add_event_callback(self._event(self._on_owner_other),
                             (UnknownEvent, StickerEvent, RoomMessageUnknown, RoomMessageEmote, RoomMessageNotice,
                              CallInviteEvent))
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
        if tasks:
            # Let messages already received be handled (briefly), so none are lost
            await asyncio.wait(tasks, timeout=5)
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
        rooms = resp.rooms
        if self._synced:
            # A cut-short timeline means the server skipped events, perhaps an edit of a waiting question
            for room_id, room in rooms.join.items():
                if getattr(room.timeline, "limited", False):
                    self._spawn(self.bridge.on_sync_gap(room_id))
        events = any(r.timeline.events for r in rooms.join.values()) or bool(rooms.invite) or bool(rooms.leave)
        # Saved straight away when anything arrived, so a crash never handles it twice
        self._save_since(force=not self._synced or events)
        self._synced = True

    def _spawn(self, coro) -> None:
        async def safe():
            try:
                await coro
            except Exception:
                log.exception("handling a sync gap failed")

        task = asyncio.create_task(safe())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _on_sync_error(self, resp: SyncError) -> None:
        if resp.status_code in ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN"):
            raise SignedOut("the server signed the bot out. Run: wrong-number setup")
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
        reply_to = (relates.get("m.in_reply_to") or {}).get("event_id", "") if isinstance(relates.get("m.in_reply_to"), dict) else ""
        if reply_to:
            body = render.strip_reply_fallback(body)
        await self.bridge.on_message(room.room_id, event.sender, body, reply_to=reply_to, event_id=event.event_id)

    async def _on_bot_message(self, room: MatrixRoom, event) -> None:
        """A message or edit from the bot's own account that the bridge didn't send: someone used its token."""
        if event.sender != self.cfg.user_id or self._ours(event):
            return
        content = event.source.get("content") or {}
        relates = content.get("m.relates_to") or {}
        if isinstance(relates, dict) and relates.get("rel_type") == "m.replace":
            await self.bridge.on_tampered(room.room_id, str(relates.get("event_id") or ""), "edit")
        else:
            await self.bridge.on_impostor_post(room.room_id)

    async def _on_redaction(self, room: MatrixRoom, event: RedactionEvent) -> None:
        """A message deleted. The bridge never deletes its own, so deleting the waiting question is tampering."""
        if self._ours(event):
            return
        await self.bridge.on_tampered(room.room_id, event.redacts or "", "redaction")

    async def _on_bad_event(self, room: MatrixRoom, event) -> None:
        """Events nio couldn't read: a redaction with `redacts` only in its content (newer rooms), or an
        odd-looking edit, still count when they touch the waiting question."""
        source = getattr(event, "source", None) or {}
        content = source.get("content") or {}
        if not isinstance(content, dict) or self._ours(event):
            return
        if source.get("type") == "m.room.redaction":
            target = source.get("redacts") or content.get("redacts") or ""
            await self.bridge.on_tampered(room.room_id, str(target), "redaction")
        elif source.get("sender") == self.cfg.user_id and "state_key" not in source:
            relates = content.get("m.relates_to") or {}
            target = relates.get("event_id") if isinstance(relates, dict) else None
            if (isinstance(relates, dict) and relates.get("rel_type") == "m.replace"  # an edit of any kind of event
                    and isinstance(target, str) and target):
                await self.bridge.on_tampered(room.room_id, target, "edit")
            else:
                await self.bridge.on_impostor_post(room.room_id, str(source.get("type") or "event"))

    async def _on_bot_other(self, room: MatrixRoom, event) -> None:
        """Any other event from the bot's account that the bridge didn't send (a sticker, a poll, a call, a
        type nobody knows): it could pass for a question, so it counts like an impostor post. Messages,
        deletions and reactions have their own handlers, and state events (names, pictures) aren't posts."""
        source = getattr(event, "source", None) or {}
        if (getattr(event, "sender", "") != self.cfg.user_id or "state_key" in source or self._ours(event)
                or source.get("type") in ("m.room.message", "m.room.redaction", "m.reaction")
                or isinstance(event, (BadEvent, UnknownBadEvent))):
            return
        content = source.get("content") if isinstance(source.get("content"), dict) else {}
        relates = content.get("m.relates_to")
        target = relates.get("event_id") if isinstance(relates, dict) else None
        if isinstance(relates, dict) and relates.get("rel_type") == "m.replace" and isinstance(target, str) and target:
            # An edit of a poll or another non-message event (Claude's question poll among them)
            await self.bridge.on_tampered(room.room_id, target, "edit")
            return
        await self.bridge.on_impostor_post(room.room_id, str(source.get("type") or type(event).__name__))

    async def _on_owner_other(self, room: MatrixRoom, event) -> None:
        """Polls, votes and the kinds of message the bridge doesn't read (stickers, locations and the like)
        from you. Each gets a read receipt, so it doesn't look undelivered in your app."""
        if event.sender != self.cfg.owner:
            return
        source = getattr(event, "source", None) or {}
        if "state_key" in source:
            return
        kind = str(source.get("type") or "")
        content = source.get("content") if isinstance(source.get("content"), dict) else {}
        if isinstance(content.get("m.relates_to"), dict) and content["m.relates_to"].get("rel_type") == "m.replace":
            return  # an edit
        event_id = getattr(event, "event_id", "") or ""
        if isinstance(event, RoomMessageEmote):
            await self.bridge.on_message(room.room_id, event.sender, f"* {event.body}", event_id=event_id)
            return
        if kind in ("m.reaction", "m.room.redaction", "m.room.encrypted"):
            return  # handled elsewhere
        ring = kind.startswith(polls.RINGS)
        if kind.startswith(("m.call.", "org.matrix.msc3401.")) and kind != "m.call.invite" and not ring:
            return  # call signalling after the invite
        if event_id:
            await self.mark_read(room.room_id, event_id)
        msgtype = str(content.get("msgtype") or "")
        if kind.startswith(polls.QUIET) or msgtype.startswith("m.key.verification."):
            return  # live location updates, device verification: read, nothing to say
        poll = polls.parse_start(kind, content, event_id)
        if poll is not None:
            await self.bridge.on_poll(room.room_id, event.sender, poll)
            return
        vote = polls.parse_response(kind, content)
        if vote is not None:
            await self.bridge.on_poll_vote(room.room_id, event.sender, vote[0], vote[1])
            return
        if kind in polls.START:
            await self.bridge.on_unreadable(room.room_id, event.sender, "this poll")
            return
        if kind in polls.END or kind in polls.RESPONSE:
            return  # a poll ended, or a vote that can't be read: nothing to tell
        what = "calls" if ring else {"m.sticker": "stickers", "m.call.invite": "calls"}.get(kind)
        if what is None and isinstance(event, (RoomMessageUnknown, RoomMessageNotice)):
            msgtype = str(content.get("msgtype") or "")
            what = {"m.location": "locations", "m.notice": "notices"}.get(msgtype, f"`{render.plain(msgtype, 40)}` messages")
        if what is None:
            what = f"`{render.plain(kind, 60)}` events"
        await self.bridge.on_unreadable(room.room_id, event.sender, what)

    async def _on_reaction(self, room: MatrixRoom, event: ReactionEvent) -> None:
        if event.sender != self.cfg.user_id:
            await self.bridge.on_reaction(room.room_id, event.sender, event.reacts_to, event.key)
        elif not self._ours(event):
            await self.bridge.on_impostor_post(room.room_id, "reaction")  # someone else used the bot's token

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
            folder = self.cfg.files / _safe(chat_name)
            private_dir(folder)
            stem = f"{datetime.now():%Y-%m-%d %H%M%S} {event_id[-6:].strip('$')} "
            filename = _safe(name, 200 - len(stem.encode()))
            if not Path(filename).suffix:
                filename += mimetypes.guess_extension(info.get("mimetype") or "") or ""
            path = folder / (stem + filename)
            # Streamed to disk and stopped at the size limit, whatever size the event claimed
            await asyncio.wait_for(self._download_to(url, path, limit), DOWNLOAD_TIMEOUT)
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

    async def _download_to(self, mxc: str, path: Path, limit: int) -> None:
        import aiohttp
        from urllib.parse import quote, urlparse

        u = urlparse(mxc or "")
        if u.scheme != "mxc" or not u.netloc or not u.path.strip("/"):
            raise RuntimeError("the file has no valid address")
        url = (f"{self.cfg.homeserver.rstrip('/')}/_matrix/client/v1/media/download/"
               f"{quote(u.netloc, safe='')}/{quote(u.path.strip('/'), safe='')}")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        done = False
        try:
            with os.fdopen(fd, "wb") as fh:
                async with aiohttp.ClientSession() as http:
                    async with http.get(url, headers={"Authorization": f"Bearer {self.client.access_token}"}) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"the server answered {resp.status}")
                        got = 0
                        async for chunk in resp.content.iter_chunked(256 * 1024):
                            got += len(chunk)
                            if got > limit:
                                raise RuntimeError(f"it is over the {self.cfg.max_file_mb} MB limit")
                            await asyncio.to_thread(fh.write, chunk)
            done = True
        finally:
            if not done:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    async def _on_invite(self, room: MatrixRoom, event: InviteMemberEvent) -> None:
        if event.state_key != self.cfg.user_id or event.membership != "invite":
            return
        if not await self.bridge.on_invite(room.room_id, event.sender, room.name or "", register=False):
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
        others = await self._others_in(room.room_id)
        if others is None or others:
            # Everything Claude does in a chat is visible to everyone in its room
            who = f"other people in it ({', '.join(sorted(others))})" if others else "members I couldn't check"
            await self.send(room.room_id, f"This room has {who}, and everything Claude does in a chat is visible to "
                            "everyone in it, so I won't use it. Invite me to a room with only you in it.", notice=True)
            await self.bridge.on_owner_left(room.room_id)
            await self.room_leave(room.room_id)
            return
        await self.bridge.on_invite(room.room_id, event.sender, (joined.name if joined else "") or room.name or "")
        if joined is not None and joined.encrypted:
            await self.bridge.on_encrypted(room.room_id)
        else:
            if joined is not None and joined.name:
                await self.bridge.on_room_renamed(room.room_id, joined.name)
            await self.bridge.on_joined(room.room_id)

    async def _others_in(self, room_id: str) -> set[str] | None:
        """Members (joined or invited) other than the owner and the bot, as the server sees them.
        None when the server couldn't say: the room is then treated as shared."""
        from nio import JoinedMembersResponse

        for attempt in range(3):
            resp = await self.client.joined_members(room_id)
            if isinstance(resp, JoinedMembersResponse):
                break
            await asyncio.sleep(1 + attempt)
        else:
            return None
        members = {m.user_id for m in resp.members}
        joined = self.client.rooms.get(room_id)
        if joined is not None:
            members |= set(joined.invited_users)
        return members - {self.cfg.owner, self.cfg.user_id}

    async def _on_member(self, room: MatrixRoom, event: RoomMemberEvent) -> None:
        if event.state_key == self.cfg.owner and event.membership in ("leave", "ban"):
            await self.bridge.on_owner_left(room.room_id)
        elif event.state_key not in (self.cfg.owner, self.cfg.user_id) and event.membership in ("join", "invite"):
            await self.bridge.on_stranger(room.room_id, event.state_key, event.membership)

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


def _size(content: dict) -> int:
    """The bytes the event content takes on the wire (UTF-8, not escaped)."""
    return len(json.dumps(content, ensure_ascii=False).encode())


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


def _safe(name: str, max_bytes: int = 120) -> str:
    """A file or folder name that is safe on every OS, cut to fit in max_bytes of UTF-8."""
    # Brackets too: the saved path is quoted to Claude inside [ ... ]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\[\]]', "_", name).strip(" .")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", name):
        name = "_" + name  # names Windows reserves for devices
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
