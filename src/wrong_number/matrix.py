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
from collections import OrderedDict, deque
from datetime import datetime
from pathlib import Path

from nio import (
    RoomPutStateResponse,
    RoomRedactResponse,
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
    RoomMessagesResponse,
    RoomNameEvent,
    RoomPreset,
    SyncError,
    SyncResponse,
)

from . import polls, render, saved
from .config import Config, State, safe_name, sendable_name, write_new

log = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT = 600  # seconds
MAX_EVENT_BYTES = 48_000  # Matrix allows 65,536 for the whole event, envelope included
# Events per room a sync brings before it cuts the timeline short (servers default to 10 to 30)
SYNC_FILTER = {"room": {"timeline": {"limit": 100}}}
CATCH_UP_MAX = 500  # events fetched back per room when a sync skipped some
CATCH_UP_PAGE = 100
PLACES_KEEP = 1000  # messages per room whose place in the room is remembered, to tell late answers
LAST_SEEN_KEEP = 2000  # rooms whose newest seen event is remembered in state.json
OUTAGE_NOTE = 60  # seconds without the server before the lobby is told it is back
GAP_NOT_SEEN = ("The server skipped some earlier messages in this chat while I was out of touch, and I couldn't "
                "fetch them all, so I didn't see them. If you sent something that got no answer, send it again.")


# Waits before a send the server answered with an error of its own (5xx, as a proxy does while the server behind it
# restarts) is tried again. Refused connections are tried again by nio, for about as long
ERROR_WAITS = (0.2, 0.4, 0.8, 1.6)
UNSENT_KEEP = 100  # messages kept per room while the server is away; of more, the oldest are lost (and counted)
UNSENT_TRIES = 20  # times a kept message is refused with an error of the server's own before it is given up on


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
        # transaction ID -> (room, event type) of sends still waiting for their event ID
        self._own_txns: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._handlers: list[tuple] = []  # (handler, event types), as given to nio
        self._gates: dict[str, asyncio.Task] = {}  # room -> its catch-up after a cut-short sync
        self._handled: OrderedDict[str, None] = OrderedDict()  # event IDs already handed to handlers
        # room -> message -> (its number in the order the room has them, when it was handled here, server time in
        # ms, whose server gave that time)
        self._places: dict[str, OrderedDict[str, tuple[int, float, int, str]]] = {}
        self._placed = 0
        self._stopping = False
        self._invites: dict[str, str] = {}  # invited room -> "ok", "forged" or "refused", from its invite_state
        self._down_since = 0.0  # when the server stopped answering (monotonic), 0 while it answers
        # room -> its messages that couldn't be sent, oldest first: [content, transaction ID, times refused]
        self._unsent: dict[str, deque[list]] = {}
        self._lost_notes: dict[str, tuple[int, dict, str]] = {}  # room -> (how many it is about, content, txn ID)
        self._send_locks: dict[str, asyncio.Lock] = {}  # one message at a time per room, so none overtakes another
        self._delivering: set[str] = set()

    # Transport protocol

    keeps_unsent = True  # send() takes `keep`

    async def send(self, room_id: str, text: str, *, notice: bool = False, reply_to: str = "",
                   keep: bool = True) -> str:
        """Send a message. Returns its event ID ("" when it failed). Notices don't buzz the phone.
        reply_to: post it as a reply to that event. keep: when the server can't be reached, keep the message and
        send it once it can be. The answer is "" then too. Not for a message whose sender acts on that answer."""
        # Rendering long text is slow (Markdown), so it runs off the event loop
        tx_id = uuid.uuid4().hex
        try:
            content = await asyncio.to_thread(_message, text, notice)
        except asyncio.CancelledError:  # wrong-number is stopping
            if keep:
                self._keep(room_id, _message(text, notice), tx_id)
            raise
        if reply_to:
            content["m.relates_to"] = {"m.in_reply_to": {"event_id": reply_to}}
        if _size(content) > MAX_EVENT_BYTES and len(text) > 1:
            sent = [await self.send(room_id, part, notice=notice, reply_to=reply_to if n == 0 else "", keep=keep)
                    for n, part in enumerate(_halve(text))]
            return sent[-1] if all(sent) else ""
        try:
            async with self._send_locks.setdefault(room_id, asyncio.Lock()):
                if room_id in self.state.undelivered and (keep and self._down_since or not await self._deliver(room_id)):
                    event_id, later = "", True  # earlier ones still wait, and this one must not overtake them
                else:
                    event_id, later = await self._try_send(room_id, "m.room.message", content, tx_id)
                if later and keep:
                    self._keep(room_id, content, tx_id)
        except asyncio.CancelledError:  # wrong-number is stopping
            if keep:
                self._keep(room_id, content, tx_id)
            raise
        return event_id

    # messages kept while the server can't be reached

    def _keep(self, room_id: str, content: dict, tx_id: str) -> None:
        """Keep a message that couldn't be sent. It keeps its transaction ID: the server may have taken it although
        its answer never came, and doesn't post the same ID twice."""
        unsent = self._unsent.setdefault(room_id, deque())
        unsent.append([content, tx_id, 0])
        if len(unsent) > UNSENT_KEEP:
            unsent.popleft()  # still counted in state.undelivered, so the chat is told
        self.state.undelivered[room_id] = self.state.undelivered.get(room_id, 0) + 1
        self._save_since(force=True)

    async def _deliver(self, room_id: str) -> bool:
        """Send a room's kept messages, oldest first, after a line about the ones that are lost. Called with the
        room's send lock held. False when some still can't be sent."""
        unsent = self._unsent.get(room_id, deque())
        count = self.state.undelivered
        try:
            while (lost := count.get(room_id, 0) - len(unsent)) > 0:
                if self._lost_notes.get(room_id, (0,))[0] != lost:
                    self._lost_notes[room_id] = (lost, _message(self._lost_text(room_id, lost), True), uuid.uuid4().hex)
                _lost, content, tx_id = self._lost_notes[room_id]
                if (await self._try_send(room_id, "m.room.message", content, tx_id))[1]:
                    return False
                self._lost_notes.pop(room_id, None)
                count[room_id] = count.get(room_id, 0) - lost
            while unsent:
                content, tx_id, _refused = unsent[0]
                if (await self._try_send(room_id, "m.room.message", content, tx_id))[1]:
                    unsent[0][2] += not self._down_since
                    if unsent[0][2] >= UNSENT_TRIES:
                        unsent.popleft()  # the server answers, but never takes this one: counted as lost
                    return False
                unsent.popleft()
                count[room_id] = count.get(room_id, 0) - 1
        finally:
            if count.get(room_id, 0) <= 0:
                count.pop(room_id, None)
                self._unsent.pop(room_id, None)
            self._save_since(force=True)
        return True

    def _lost_text(self, room_id: str, lost: int) -> str:
        what = f"{lost} message{'s' if lost != 1 else ''} to this chat"
        again = " If you miss a reply, ask Claude to say it again." if room_id in self.state.chats else ""
        return (f"⚠ {what} couldn't be delivered while the Matrix server was out of reach, and "
                f"{'are' if lost != 1 else 'is'} lost.{again}")

    def _deliver_soon(self) -> None:
        """The server answers: send what was kept meanwhile."""
        async def deliver(room_id: str) -> None:
            try:
                async with self._send_locks.setdefault(room_id, asyncio.Lock()):
                    if room_id in self.state.undelivered and await self._deliver(room_id):
                        log.info("sent what was kept for %s while the server was away", room_id)
            finally:
                self._delivering.discard(room_id)

        for room_id in self.state.undelivered.keys() - self._delivering:
            self._delivering.add(room_id)
            self._spawn(deliver(room_id))

    async def edit(self, room_id: str, event_id: str, text: str, *, notice: bool = True) -> bool:
        """Replace an earlier message's text (edits never buzz the phone). False when it is too big or failed."""
        new = await asyncio.to_thread(_message, text, notice)
        content = dict(new, body="* " + new["body"], formatted_body="* " + new["formatted_body"])
        content["m.new_content"] = new
        content["m.relates_to"] = {"rel_type": "m.replace", "event_id": event_id}
        if _size(content) > MAX_EVENT_BYTES:
            # The edit carries its text twice: once for apps that know edits, once for those that don't. When that
            # is too much, the second one gets only the start and the end, so a long question can still be marked.
            gist = _message(f"{render.cut_text(text, 300)}\n\n…\n\n{text[-300:].rpartition(chr(10) * 2)[2]}", notice)
            content.update(body="* " + gist["body"], formatted_body="* " + gist["formatted_body"])
        if _size(content) > MAX_EVENT_BYTES:
            return False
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

    async def get_event(self, room_id: str, event_id: str) -> dict | None:
        """A message from the server (the one you replied to, when the bridge doesn't remember it): its sender,
        msgtype, text (without a reply's quoted fallback) and file name. None when it can't be had."""
        try:
            resp = await self.client.room_get_event(room_id, event_id)
        except Exception:
            log.debug("fetching %s failed", event_id, exc_info=True)
            return None
        source = getattr(getattr(resp, "event", None), "source", None)
        if not isinstance(source, dict):
            return None
        content = source.get("content") if isinstance(source.get("content"), dict) else {}
        body = content.get("body") if isinstance(content.get("body"), str) else ""
        relates = content.get("m.relates_to")
        if isinstance(relates, dict) and _reply_to(relates):
            body = render.strip_reply_fallback(body)
        filename = content.get("filename") if isinstance(content.get("filename"), str) else ""
        return {"sender": str(source.get("sender") or ""), "msgtype": str(content.get("msgtype") or ""),
                "body": body, "filename": filename}

    async def mark_read(self, room_id: str, event_id: str) -> None:
        """A read receipt, so a message the bot handles without replying doesn't look undelivered."""
        try:
            await self.client.room_read_markers(room_id, fully_read_event=event_id, read_event=event_id)
        except Exception:
            log.debug("read receipt failed", exc_info=True)

    async def react(self, room_id: str, event_id: str, key: str) -> str:
        """Returns the reaction's own event ID, "" when it failed."""
        return await self._room_send(room_id, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}})

    async def unreact(self, room_id: str, reaction_id: str) -> bool:
        """Take one of the bot's own reactions away."""
        try:
            resp = await self.client.room_redact(room_id, reaction_id)
        except Exception:
            log.exception("taking a reaction away in %s failed", room_id)
            return False
        if not isinstance(resp, RoomRedactResponse):
            log.warning("taking a reaction away in %s failed: %s", room_id, resp)
            return False
        self._own_events.append(resp.event_id)
        return True

    async def _room_send(self, room_id: str, kind: str, content: dict) -> str:
        return (await self._try_send(room_id, kind, content, uuid.uuid4().hex))[0]

    async def _try_send(self, room_id: str, kind: str, content: dict, tx_id: str) -> tuple[str, bool]:
        """Returns the event ID ("" when it failed), and whether it failed only because the server is away, so that
        the same can go through later."""
        # Our own transaction ID comes back with the event in the sync (to this device only), so the
        # bridge knows its own events even when the sync brings them before the send has returned.
        # The room and event type are kept with it: the same token can reuse a transaction ID on another
        # endpoint (another type, a redaction), which makes a new event that echoes the same ID.
        self._own_txns[tx_id] = (room_id, kind)
        while len(self._own_txns) > 5000:
            self._own_txns.popitem(last=False)
        for wait in (*ERROR_WAITS, None):
            try:
                resp = await self.client.room_send(room_id, kind, content, tx_id=tx_id, ignore_unverified_devices=True)
            except Exception as exc:
                away = _unreachable(exc)
                log.warning("send to %s failed: %s: %s", room_id, type(exc).__name__, exc, exc_info=not away)
                return "", away
            event_id = getattr(resp, "event_id", "")
            if event_id:
                self._own_events.append(event_id)
                self._own_txns.pop(tx_id, None)  # known by its event ID from now on
                return event_id, False
            status = getattr(getattr(resp, "transport_response", None), "status", 0) or 0
            if status < 500 or wait is None:
                break
            await asyncio.sleep(wait)
        log.warning("send to %s failed: %s", room_id, resp)
        # Signed out: the bridge stops too, and what is counted now is said after a new sign-in
        return "", status >= 500 or status == 429 or getattr(resp, "status_code", "") in (
            "M_LIMIT_EXCEEDED", "M_UNKNOWN_TOKEN", "M_MISSING_TOKEN")

    def _ours(self, event, room_id: str) -> bool:
        """Whether the bridge itself sent this event (in this room)."""
        if getattr(event, "event_id", "") in self._own_events:
            return True
        source = getattr(event, "source", None) or {}
        kind = source.get("type")
        if kind == "m.room.redaction":
            return False  # the bridge only takes its own reactions away, and knows those by the event ID it got back
        unsigned = source.get("unsigned") or {}
        tx_id = unsigned.get("transaction_id") if isinstance(unsigned, dict) else None
        tx_id = tx_id or getattr(event, "transaction_id", None)
        return bool(tx_id) and isinstance(tx_id, str) and self._own_txns.get(tx_id) == (room_id, kind)

    async def send_file(self, room_id: str, path: str, caption: str = "", voice_seconds: float | None = None,
                        fileobj=None, name: str = "") -> str:
        """Upload and post a file. fileobj: the file already opened and checked by the bridge. name: what to call it,
        when that isn't its name on the computer."""
        p = Path(path)
        name = name or sendable_name(p)
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if fileobj is not None:
            size = os.fstat(fileobj.fileno()).st_size
            fileobj.seek(0)
            resp, _keys = await self.client.upload(fileobj, content_type=mime, filename=name, filesize=size)
        else:
            size = p.stat().st_size
            with p.open("rb") as fh:
                resp, _keys = await self.client.upload(fh, content_type=mime, filename=name, filesize=size)
        if not isinstance(resp, UploadResponse):
            log.warning("upload of %s failed: %s", name, resp)
            return ""
        kind = mime.split("/")[0]
        msgtype = {"image": "m.image", "audio": "m.audio", "video": "m.video"}.get(kind, "m.file")
        info: dict = {"mimetype": mime, "size": size}
        if kind == "image":
            dims = _image_size(p)
            if dims:
                info["w"], info["h"] = dims
        content = {"msgtype": msgtype, "body": name, "filename": name, "url": resp.content_uri, "info": info}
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

    async def owner_joined(self, room_id: str) -> bool | None:
        """Whether the owner has joined the room (not just been invited), as the server says. None when it
        couldn't say."""
        from nio import JoinedMembersResponse

        resp = await self.client.joined_members(room_id)
        if not isinstance(resp, JoinedMembersResponse):
            return None
        return self.cfg.owner in {m.user_id for m in resp.members}

    async def rename_room(self, room_id: str, name: str) -> None:
        resp = await self.client.room_put_state(room_id, "m.room.name", {"name": name})
        if not isinstance(resp, RoomPutStateResponse):
            log.warning("renaming %s failed: %s", room_id, resp)

    async def set_look(self, room_id: str, name: str, picture: Path | None) -> bool:
        """Give Claude this chat's name and picture inside the room (so "typing" shows the chat's
        name), and give the room the same picture. False when the picture couldn't be set."""
        url = await self._picture_url(picture) if picture else ""
        member: dict = {"membership": "join", "displayname": name}
        if url:
            member["avatar_url"] = url
        resp = await self.client.room_put_state(room_id, "m.room.member", member, state_key=self.cfg.user_id)
        ok = isinstance(resp, RoomPutStateResponse)
        if not ok:
            log.warning("setting Claude's name in %s failed: %s", room_id, resp)
        if url:
            resp = await self.client.room_put_state(room_id, "m.room.avatar", {"url": url})
            if not isinstance(resp, RoomPutStateResponse):
                log.warning("setting the picture of %s failed: %s", room_id, resp)
                ok = False
        return ok and (picture is None or bool(url))

    async def _picture_url(self, picture: Path) -> str:
        key = picture.name
        if picture.resolve().parent != Path(__file__).resolve().parent / "pictures":
            import hashlib  # your own picture: keyed by its contents, so a changed file is uploaded again

            key = f"{hashlib.sha256(picture.read_bytes()).hexdigest()[:16]}-{picture.name}"
        url = self.state.picture_urls.get(key, "")
        if url:
            return url
        with picture.open("rb") as fh:
            resp, _keys = await self.client.upload(fh, content_type="image/png", filename=picture.name,
                                                   filesize=picture.stat().st_size)
        if not isinstance(resp, UploadResponse):
            log.warning("upload of the chat picture %s failed: %s", picture.name, resp)
            return ""
        self.state.picture_urls[key] = resp.content_uri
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
        """Sync until stopped. A server that can't be reached (restarting, the network down) is retried, from
        the saved position, for as long as it takes: chats and their Claude sessions carry on meanwhile. Only a
        sign-out (SignedOut) or cancellation ends it."""
        self.bridge = bridge
        c = self.client
        self._handlers = [
            (self._on_message, RoomMessageText, False),
            (self._on_bot_message, RoomMessage, False),
            (self._on_redaction, RedactionEvent, False),
            (self._on_bad_event, (BadEvent, UnknownBadEvent), False),
            (self._on_media, (RoomMessageImage, RoomMessageAudio, RoomMessageVideo, RoomMessageFile), False),
            (self._on_reaction, ReactionEvent, False),
            (self._on_bot_other, Event, False),
            (self._on_owner_other, (UnknownEvent, StickerEvent, RoomMessageUnknown, RoomMessageEmote,
                                    RoomMessageNotice, CallInviteEvent), False),
            (self._on_invite, InviteMemberEvent, True),
            (self._on_member, RoomMemberEvent, False),
            (self._on_name, RoomNameEvent, False),
            (self._on_encrypted, (MegolmEvent, RoomEncryptionEvent), False),
        ]
        for handler, kinds, backlog in self._handlers:
            c.add_event_callback(self._event(handler, backlog=backlog), kinds)
        c.add_response_callback(self._on_sync, SyncResponse)
        c.add_response_callback(self._on_sync_error, SyncError)
        # Look at each sync before nio hands its events out, so the events of a room whose timeline was cut
        # short wait for the skipped ones to be fetched and handled first.
        receive = c.receive_response

        async def receive_response(resp):
            if isinstance(resp, SyncResponse):
                try:
                    self._on_sync_arrived(resp)
                except Exception:
                    log.exception("checking a sync for skipped events failed")
            return await receive(resp)

        c.receive_response = receive_response
        first = True
        while not self._stopping:
            since = self.state.since or None
            if since:
                # nio passes `since` to the first request only. If that request fails, it
                # falls back to client.next_batch, so set that too, or a failed first sync
                # turns into a fresh one that replays old messages.
                c.next_batch = since
            try:
                await c.sync_forever(timeout=30000, since=since, full_state=(not since) if first else None,
                                     sync_filter=SYNC_FILTER)
                return  # stopped (stop_events)
            except (SignedOut, asyncio.CancelledError):
                raise
            except Exception as exc:
                if self._stopping:
                    return
                if not self._down_since:
                    self._down_since = time.monotonic()
                self._backoff = min(60.0, max(2.0, self._backoff * 2))
                log.warning("the Matrix server can't be reached (%s: %s), trying again in %.0f s",
                            type(exc).__name__, exc, self._backoff, exc_info=not _network_error(exc))
                await asyncio.sleep(self._backoff)
            first = first and not self._synced

    async def stop_events(self) -> None:
        """Stop handling events, and wait for the handlers that are running."""
        self._stopping = True
        self.client.stop_sync_forever()
        for gate in list(self._gates.values()):
            gate.cancel()  # a catch-up fetches more: not worth waiting for when stopping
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

        def callback(room, event):
            # Decided here, before the sync's own callback marks it done.
            if self._skip_backlog and not self._synced and not backlog:
                self._note_place(room.room_id, event)
                return
            self._note_handled(getattr(event, "event_id", "") or "")
            gate = self._gates.get(room.room_id)
            self._handle(handler, room, event, gate if gate is not None and not gate.done() else None)

        return callback

    def _handle(self, handler, room, event, gate=None) -> None:
        """Start a handler on an event as its own task. Tasks start in the order they are made, and each
        handler hands its event to the bridge before it waits for anything, so a room's events keep their
        order. gate: a room's catch-up, which its later events wait for (it only fetches and starts tasks)."""

        async def safe():
            try:
                if gate is not None:
                    await asyncio.wait([gate])  # the room's skipped events go first
                self._note_place(room.room_id, event)
                await handler(room, event)
            except Exception:
                log.exception("handling %s in %s failed", type(event).__name__, room.room_id)

        task = asyncio.create_task(safe())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _note_place(self, room_id: str, event) -> None:
        """Remember where a message of yours or the bridge's comes in its room. Events are handled in the room's
        order, so counting them gives it. Edits have no place of their own: one can't answer a question."""
        source = getattr(event, "source", None)
        if not isinstance(source, dict) or source.get("type") != "m.room.message":
            return
        event_id, sender = source.get("event_id"), source.get("sender")
        content = source.get("content")
        relates = content.get("m.relates_to") if isinstance(content, dict) else None
        if (not isinstance(event_id, str) or sender not in (self.cfg.owner, self.cfg.user_id)
                or isinstance(relates, dict) and relates.get("rel_type") == "m.replace"):
            return
        places = self._places.setdefault(room_id, OrderedDict())
        if event_id in places:
            return  # each kind of handler gets the event
        self._placed += 1
        ts = source.get("origin_server_ts")
        places[event_id] = (self._placed, time.monotonic(), ts if isinstance(ts, int) else 0, sender.partition(":")[2])
        while len(places) > PLACES_KEEP:
            places.popitem(last=False)

    def seconds_after(self, room_id: str, event_id: str, earlier: str) -> float | None:
        """How long after `earlier` (one of the bridge's messages) your message was sent, as the server has it.
        None when it was sent before it, or when that can't be told. A message the sync hasn't brought back yet
        comes after everything it has brought, so a question not seen here is later than your message.

        The times compared are the server's own. If your account is on another server than the bot, the two clocks
        can differ, so then only the room's order counts, and the time between is taken from when each came in."""
        places = self._places.get(room_id, {})
        mine, question = places.get(event_id), places.get(earlier)
        if mine is None or question is None or mine[0] < question[0]:
            return None
        if mine[2] and question[2] and mine[3] == question[3]:
            return (mine[2] - question[2]) / 1000 if mine[2] >= question[2] else None
        return mine[1] - question[1]

    def _note_handled(self, event_id: str) -> bool:
        """Remember an event as handed to the handlers. False when it already was."""
        if not event_id:
            return True
        if event_id in self._handled:
            return False
        self._handled[event_id] = None
        while len(self._handled) > 5000:
            self._handled.popitem(last=False)
        return True

    def _save_since(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._saved_at > 30:
            try:
                self.state.save()
                self._saved_at = now
            except OSError:
                log.warning("could not save state.json", exc_info=True)

    def _last_seen(self) -> dict:
        """Each room's newest event seen in a sync, as [event ID, server time in ms], and under "" the newest
        server time seen in any room. Kept in state.json (older versions keep it as an unknown key)."""
        seen = self.state._extra.get("last_seen")
        if not isinstance(seen, dict):
            seen = self.state._extra["last_seen"] = {}
        return seen

    def _on_sync_arrived(self, resp: SyncResponse) -> None:
        """A sync came in, before its events are handled. A room whose timeline was cut short (the server
        skipped events, as after the bridge was offline) gets a catch-up: the skipped events are fetched and
        handled before the sync's own. The very first sync of a new setup brings old messages, which are
        ignored anyway, so it is not checked."""
        rooms = resp.rooms
        for room_id, info in rooms.invite.items():
            trusted = self._invite_trusted(getattr(info, "invite_state", None) or [])
            self._invites[room_id] = "ok" if trusted else "forged"
        while len(self._invites) > 1000:
            del self._invites[next(iter(self._invites))]
        seen = self._last_seen()
        first_ever = self._skip_backlog and not self._synced
        for room_id, room in rooms.join.items():
            timeline = room.timeline
            if getattr(timeline, "limited", False) and not first_ever:
                prior = self._gates.get(room_id)
                boundary = seen.get(room_id) or seen.get("")
                task = asyncio.create_task(self._catch_up(room_id, getattr(timeline, "prev_batch", None) or "",
                                                          boundary, prior))
                self._gates[room_id] = task
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                task.add_done_callback(lambda t, r=room_id: self._gates.pop(r) if self._gates.get(r) is t else None)
        newest = 0
        for room_id, room in rooms.join.items():
            for event in reversed(room.timeline.events):
                event_id = getattr(event, "event_id", "") or ""
                ts = getattr(event, "server_timestamp", 0)
                if event_id and isinstance(ts, int) and ts > 0:
                    seen.pop(room_id, None)
                    seen[room_id] = [event_id, ts]  # moved to the end: the most recently active last
                    newest = max(newest, ts)
                    break
        if newest:
            old = seen.get("")
            before = old[1] if isinstance(old, list) and len(old) == 2 and isinstance(old[1], int) else 0
            seen[""] = ["", max(newest, before)]
        for room_id in rooms.leave:
            seen.pop(room_id, None)
            self._places.pop(room_id, None)
            self._unsent.pop(room_id, None)  # the bot is out: nothing can be sent there any more
            self.state.undelivered.pop(room_id, None)
        while len(seen) > LAST_SEEN_KEEP:
            del seen[next(k for k in seen if k != "")]

    def _invite_trusted(self, invite_state: list) -> bool:
        """invite_state isn't signed: for an invite from another server, your server copies that server's room
        summary into it and adds the real invite event. So an invite counts only when every m.room.member event
        about the bot in it is an invite sent by the owner: a forged "the owner invited you" event can't hide the
        real invite next to it (the auto-join helper's rule, the other way round)."""
        about_bot = []
        for event in invite_state:
            source = getattr(event, "source", None) or {}
            if source.get("type") != "m.room.member":
                continue
            if (getattr(event, "state_key", None) or source.get("state_key")) != self.cfg.user_id:
                continue
            # nio keeps the content on the event, not in its source
            content = getattr(event, "content", None) or source.get("content")
            membership = content.get("membership") if isinstance(content, dict) else None
            about_bot.append((getattr(event, "sender", None) or source.get("sender"), membership))
        return bool(about_bot) and all(sender == self.cfg.owner and membership == "invite"
                                       for sender, membership in about_bot)

    async def _catch_up(self, room_id: str, start: str, boundary, prior) -> None:
        """Fetch and handle, oldest first, what a cut-short sync skipped in a room: back to the newest event
        seen there before, or for a room not seen before, back to the newest event seen anywhere. When that
        can't be done in full, say so in the room."""
        if prior is not None:
            await asyncio.wait([prior])
        try:
            await self.bridge.on_sync_gap(room_id)
        except Exception:
            log.exception("handling a sync gap failed")
        try:
            events, complete = await self._missed(room_id, start, boundary)
        except Exception:
            log.warning("fetching the events skipped in %s failed", room_id, exc_info=True)
            events, complete = [], False
        if self._stopping:
            return
        if events:
            log.info("catching up on %d skipped events in %s", len(events), room_id)
        if not complete and not self._view_only(room_id):
            await self.send(room_id, GAP_NOT_SEEN, notice=True)
        room = self.client.rooms.get(room_id) or MatrixRoom(room_id, self.cfg.user_id)
        # Handed out as tasks, as a sync's events are, not awaited one by one: so the room's live events (a
        # !stop, the answer to a question) are not held up behind downloads of skipped files.
        for event in events:
            if not self._note_handled(getattr(event, "event_id", "") or ""):
                continue
            for handler, kinds, _backlog in self._handlers:
                if isinstance(event, kinds):
                    self._handle(handler, room, event)

    def _view_only(self, room_id: str) -> bool:
        """A mirror or subagent chat: nothing you send there is read, so nothing to send again."""
        return room_id in self.state.subrooms or any(m.room_id == room_id for m in self.state.mirrors.values())

    async def _missed(self, room_id: str, start: str, boundary) -> tuple[list, bool]:
        """The events before `start` and after `boundary` ([event ID, server time]), oldest first, and
        whether that is all of them. Pages back with /messages and stops at the boundary itself: the `to`
        token isn't used, since some servers (continuwuity) ignore it."""
        if not start or not (isinstance(boundary, list) and len(boundary) == 2 and isinstance(boundary[1], int)):
            return [], False
        stop_id, stop_ts = boundary
        found: list = []
        token = start
        while len(found) < CATCH_UP_MAX and not self._stopping:
            resp = await self.client.room_messages(room_id, start=token, limit=CATCH_UP_PAGE)
            if not isinstance(resp, RoomMessagesResponse):
                return found[::-1], False
            for event in resp.chunk:
                ts = getattr(event, "server_timestamp", None)  # None in events nio couldn't read at all
                if (stop_id and getattr(event, "event_id", "") == stop_id) or (isinstance(ts, int) and ts < stop_ts):
                    return found[::-1], True
                found.append(event)
            if not resp.chunk or not resp.end or resp.end == token:
                return found[::-1], True  # the start of the room
            token = resp.end
        return found[:CATCH_UP_MAX][::-1], False

    async def _on_sync(self, resp: SyncResponse) -> None:
        self._backoff = 0
        if self._down_since:
            down = time.monotonic() - self._down_since
            self._down_since = 0.0
            if down > OUTAGE_NOTE and self.bridge is not None:
                minutes = max(1, round(down / 60))
                self._spawn(self.bridge.announce(
                    f"Back in touch: the Matrix server couldn't be reached for {minutes} minute"
                    f"{'s' if minutes != 1 else ''}. Chats kept running."
                    + (" What they said meanwhile comes now." if self.state.undelivered else "")))
        self._deliver_soon()
        self.state.since = resp.next_batch
        rooms = resp.rooms
        events = any(r.timeline.events for r in rooms.join.values()) or bool(rooms.invite) or bool(rooms.leave)
        # Saved straight away when anything arrived, so a crash never handles it twice
        self._save_since(force=not self._synced or events)
        self._synced = True

    def _spawn(self, coro) -> None:
        async def safe():
            try:
                await coro
            except Exception:
                log.exception("a sync task failed")

        task = asyncio.create_task(safe())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _on_sync_error(self, resp: SyncError) -> None:
        if resp.status_code in ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN"):
            raise SignedOut("the server signed the bot out. Run: wrong-number setup")
        if not self._down_since:
            self._down_since = time.monotonic()
        self._backoff = min(60.0, max(2.0, self._backoff * 2))
        log.warning("sync failed (%s), retrying in %.0f s", resp.message, self._backoff)
        await asyncio.sleep(self._backoff)

    async def _on_message(self, room: MatrixRoom, event: RoomMessageText) -> None:
        if event.sender == self.cfg.user_id:
            return
        content = event.source.get("content") or {}
        relates = content.get("m.relates_to") or {}
        if relates.get("rel_type") == "m.replace":
            # An edit of an earlier message: commands in it run, anything else gets a note
            new = content.get("m.new_content")
            if isinstance(new, dict) and isinstance(new.get("body"), str):
                await self.bridge.on_owner_edit(room.room_id, event.sender, new["body"])
            return
        body = event.body
        reply_to = _reply_to(relates)
        if reply_to:
            body = render.strip_reply_fallback(body)
        await self.bridge.on_message(room.room_id, event.sender, body, reply_to=reply_to, event_id=event.event_id,
                                     sent=(getattr(event, "server_timestamp", 0) or 0) / 1000)

    async def _on_bot_message(self, room: MatrixRoom, event) -> None:
        """A message or edit from the bot's own account that the bridge didn't send: someone used its token."""
        if event.sender != self.cfg.user_id or self._ours(event, room.room_id):
            return
        content = event.source.get("content") or {}
        relates = content.get("m.relates_to") or {}
        if isinstance(relates, dict) and relates.get("rel_type") == "m.replace":
            await self.bridge.on_tampered(room.room_id, str(relates.get("event_id") or ""), "edit")
        else:
            await self.bridge.on_impostor_post(room.room_id)

    async def _on_redaction(self, room: MatrixRoom, event: RedactionEvent) -> None:
        """A message deleted, or a reaction taken away. The bridge never deletes its own messages, so deleting the
        waiting question is tampering."""
        if self._ours(event, room.room_id):
            return
        if event.sender == self.cfg.owner:
            await self.bridge.on_unreact(room.room_id, event.sender, event.redacts or "")
        await self.bridge.on_tampered(room.room_id, event.redacts or "", "redaction")

    async def _on_bad_event(self, room: MatrixRoom, event) -> None:
        """Events nio couldn't read: a redaction with `redacts` only in its content (newer rooms), or an
        odd-looking edit, still count when they touch the waiting question."""
        source = getattr(event, "source", None) or {}
        content = source.get("content") or {}
        if not isinstance(content, dict) or self._ours(event, room.room_id):
            return
        if source.get("type") == "m.room.redaction":
            target = source.get("redacts") or content.get("redacts") or ""
            if source.get("sender") == self.cfg.owner:
                await self.bridge.on_unreact(room.room_id, self.cfg.owner, str(target))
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
        if (getattr(event, "sender", "") != self.cfg.user_id or "state_key" in source or self._ours(event, room.room_id)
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
            what = {"m.location": "locations", "m.notice": "notices"}.get(msgtype, f"{render.code_line(msgtype, 40)} messages")
        if what is None:
            what = f"{render.code_line(kind, 60)} events"
        await self.bridge.on_unreadable(room.room_id, event.sender, what)

    async def _on_reaction(self, room: MatrixRoom, event: ReactionEvent) -> None:
        if event.sender != self.cfg.user_id:
            await self.bridge.on_reaction(room.room_id, event.sender, event.reacts_to, event.key,
                                          reaction=event.event_id,
                                          sent=(getattr(event, "server_timestamp", 0) or 0) / 1000)
        elif not self._ours(event, room.room_id):
            await self.bridge.on_impostor_post(room.room_id, "reaction")  # someone else used the bot's token

    async def _on_media(self, room: MatrixRoom, event) -> None:
        if event.sender != self.cfg.owner:
            return
        content = event.source.get("content") or {}
        relates = content.get("m.relates_to")
        if isinstance(relates, dict) and relates.get("rel_type") == "m.replace":
            await self.bridge.on_caption_edit(room.room_id, event.sender)  # it carries the same file again
            return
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

        async def download(folder_name: str) -> str:
            folder = self.cfg.files / _safe(folder_name)
            saved.make_dir(self.cfg.files)
            saved.make_dir(folder)
            tail = re.sub(r"[^A-Za-z0-9_-]", "_", event_id[-6:].strip("$"))  # some servers' IDs can hold a "/"
            stem = f"{datetime.now():%Y-%m-%d %H%M%S} {tail} "
            filename = _safe(name, 200 - len(stem.encode()), leading_dot=True)
            mimetype = info.get("mimetype") or ""
            # A photo without an ending gets its own. These two types say too little: they are what a Makefile has
            if (not Path(filename).suffix and not filename.startswith(".")
                    and mimetype not in ("text/plain", "application/octet-stream")):
                filename += mimetypes.guess_extension(mimetype) or ""
            path = folder / (stem + filename)
            # Streamed to disk and stopped at the size limit, whatever size the event claimed
            await asyncio.wait_for(self._download_to(url, path, limit), DOWNLOAD_TIMEOUT)
            saved.record(path)
            return str(path)

        # The download starts now, outside the room's queue, so a big or stalled file
        # never holds up commands. The bridge awaits it in the room's order. It goes into the
        # chat's own folder, the one the bridge lets that chat's Claude read.
        task = (asyncio.create_task(download(self.bridge.files_folder_name(chat)))
                if chat and not chat.closed else None)

        async def fetch(_folder_name: str) -> str:  # the folder was chosen when the download started
            if task is None:
                raise RuntimeError("this room isn't an open chat")
            try:
                return await task
            except asyncio.TimeoutError:
                raise RuntimeError(f"the download took longer than {DOWNLOAD_TIMEOUT // 60} minutes") from None

        mime = info.get("mimetype") or mimetypes.guess_type(name)[0] or ""
        reply_to = _reply_to(relates) if isinstance(relates, dict) else ""
        await self.bridge.on_media(room.room_id, event.sender, kind, fetch, name, mime, caption,
                                   reply_to=reply_to, event_id=event_id,
                                   sent=(getattr(event, "server_timestamp", 0) or 0) / 1000)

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
        verdict = self._invites.get(room.room_id)
        if verdict in ("forged", "refused"):
            if verdict == "forged":
                self._invites[room.room_id] = "refused"
                log.warning("refusing the invite to %s: its invite_state doesn't show the owner inviting the bot",
                            room.room_id)
                await self.room_leave(room.room_id)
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
        elif event.state_key == self.cfg.owner and event.membership == "join":
            await self.bridge.on_owner_joined(room.room_id)
        elif event.state_key not in (self.cfg.owner, self.cfg.user_id) and event.membership in ("join", "invite"):
            await self.bridge.on_stranger(room.room_id, event.state_key, event.membership)

    async def _on_name(self, room: MatrixRoom, event: RoomNameEvent) -> None:
        if event.sender in (self.cfg.owner, self.cfg.user_id):
            await self.bridge.on_room_renamed(room.room_id, event.name)

    async def _on_encrypted(self, room: MatrixRoom, event) -> None:
        await self.bridge.on_encrypted(room.room_id, event.sender)


def _reply_to(relates: dict) -> str:
    """The event a message replies to, from its m.relates_to, or ""."""
    if relates.get("is_falling_back") is True:
        return ""  # a message in a thread: its m.in_reply_to only points at the thread's latest message
    reply = relates.get("m.in_reply_to")
    event_id = reply.get("event_id", "") if isinstance(reply, dict) else ""
    return event_id if isinstance(event_id, str) else ""


def _network_error(exc: BaseException) -> bool:
    """A failure that only means the server couldn't be reached or answered badly."""
    return _unreachable(exc) or isinstance(exc, ValueError)


def _unreachable(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, OSError, TimeoutError, asyncio.TimeoutError))


def _message(text: str, notice: bool) -> dict:
    return {
        "msgtype": "m.notice" if notice else "m.text",
        "body": render.plain_body(text),
        "format": "org.matrix.custom.html",
        "formatted_body": render.to_html(text),
    }


def _size(content: dict) -> int:
    """The bytes the event content takes on the wire (UTF-8, not escaped)."""
    return len(json.dumps(content, ensure_ascii=False).encode())


def _halve(text: str) -> list[str]:
    """The text in two (sometimes three) parts, split like any long message: a code block across a cut is closed
    and opened again."""
    parts = render.split_message(text, len(text) // 2 + 1)
    if len(parts) > 1 and max(map(len, parts)) <= len(text) * 3 // 4:
        return parts
    # Fence lines so long that repeating them makes the parts hardly smaller: cut in the middle, so this ends
    return [text[:len(text) // 2], text[len(text) // 2:]]


_safe = safe_name  # kept under its old name: tests and older code use it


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
