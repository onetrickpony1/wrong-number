"""Auto-join: accepts the bot's invites to you, so new chats appear without a tap.

This file runs on its own, as a separate system user, from a root-owned copy
(see `wrong-number auto-join setup`). It holds a sign-in for your own Matrix
account, so it is kept where your user account, and so any Claude session
running as you, can't read it. It uses only the standard library, imports
nothing from wrong-number, and does two things: join rooms the bot invited you
to, and leave chats the bot closed (it leaves them with CLOSED_REASON), since
leaving is the only thing that takes a room off your chat list. It never sends
a message, so it can't answer a question for you.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Only invites, and the last few membership changes (to see the bot leaving a closed chat), come back from the server:
# no messages, presence or account data. No include_leave: with it, continuwuity sends every room you ever left on
# every sync, so the long-poll never waits and the helper spins. A withdrawn invite still comes in rooms.leave.
SYNC_FILTER = {
    "presence": {"types": []},
    "account_data": {"types": []},
    "room": {
        "timeline": {"limit": 5, "types": ["m.room.member"]},
        "state": {"types": []},
        "ephemeral": {"types": []},
        "account_data": {"types": []},
    },
}
CLOSED_REASON = "wrong-number: chat closed"  # the bot leaves a chat you closed with this reason
LEAVE_DELAY = 3.0  # seconds, so the "Chat closed" note shows before the chat goes
EXIT_SIGNED_OUT = 3  # the service file tells systemd not to restart on this one
NO_PROGRESS_WAIT = 5.0  # seconds to wait when a sync comes back at once without moving on, so nothing can spin


def invites_to_accept(sync: dict, owner: str, bot: str) -> list[str]:
    """Rooms in a /sync response that the bot invited the owner to.

    invite_state is not signed: for an invite from another server, your server copies that server's room
    summary into it and then adds the real invite event. So a room is accepted only when every m.room.member
    event about you in it is an invite sent by the bot. A forged "the bot invited you" event can't hide the
    real invite next to it, whose sender is whoever really invited you."""
    rooms = sync.get("rooms") if isinstance(sync, dict) else None
    invites = rooms.get("invite") if isinstance(rooms, dict) else None
    if not isinstance(invites, dict):
        return []
    found = []
    for room_id, room in invites.items():
        state = room.get("invite_state") if isinstance(room, dict) else None
        events = state.get("events") if isinstance(state, dict) else None
        if not isinstance(events, list):
            continue
        mine = [e for e in events if isinstance(e, dict) and e.get("type") == "m.room.member"
                and e.get("state_key") == owner]
        if mine and all(e.get("sender") == bot and isinstance(e.get("content"), dict)
                        and e["content"].get("membership") == "invite" for e in mine):
            found.append(room_id)
    return found


def bots_changes(sync: dict, bot: str) -> dict[str, dict]:
    """Rooms in a /sync response you are in where the bot's membership changed, with its newest change."""
    rooms = sync.get("rooms") if isinstance(sync, dict) else None
    joined = rooms.get("join") if isinstance(rooms, dict) else None
    if not isinstance(joined, dict):
        return {}
    found = {}
    for room_id, room in joined.items():
        if not isinstance(room, dict):
            continue
        events = []
        for section in ("state", "timeline"):
            part = room.get(section)
            got = part.get("events") if isinstance(part, dict) else None
            if isinstance(got, list):
                events += [e for e in got if isinstance(e, dict)]
        bots = [e for e in events if e.get("type") == "m.room.member" and e.get("state_key") == bot]
        if bots:
            found[room_id] = bots[-1]
    return found


def rooms_to_leave(sync: dict, owner: str, bot: str) -> list[str]:
    """Rooms in a /sync response that the bot left as a closed chat (its leave carries CLOSED_REASON) while
    the owner is still in them. Leaving them yourself is what takes them off your chat list."""
    found = []
    for room_id, last in bots_changes(sync, bot).items():  # the bot's newest membership change decides
        content = last.get("content") or {}
        if (last.get("sender") == bot and content.get("membership") == "leave"
                and content.get("reason") == CLOSED_REASON):
            found.append(room_id)
    return found


def made_by(state: list, bot: str) -> bool:
    """Whether a room's state (GET /rooms/{id}/state) says the bot made it. Only such rooms are ever left for
    you, so someone holding the bot's sign-in can't use a marked leave to take you out of your own rooms."""
    if not isinstance(state, list):
        return False
    for event in state:
        if isinstance(event, dict) and event.get("type") == "m.room.create" and event.get("state_key", "") == "":
            creator = (event.get("content") or {}).get("creator")  # room versions up to 10
            return event.get("sender") == bot and (creator is None or creator == bot)
    return False


class SignedOut(Exception):
    pass


def _call(server: str, token: str, method: str, path: str, body: dict | None = None, timeout: float = 60) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(server + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    # No proxies: the server is on this computer or reached directly
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read(16 * 1024 * 1024) or b"{}")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SignedOut() from exc
        raise


def run(config_path: str) -> int:
    with open(config_path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    server, token = cfg["homeserver"].rstrip("/"), cfg["access_token"]
    owner, bot = cfg["owner"], cfg["bot"]
    flt = urllib.parse.quote(json.dumps(SYNC_FILTER, separators=(",", ":")))
    since = ""
    pending: set[str] = set()  # invites whose join failed: retried, because the next sync won't repeat them
    closing: set[str] = set()  # closed chats still to leave: retried for the same reason
    backoff = 1.0
    print(f"auto-join: accepting invites from {bot} to {owner}", flush=True)
    while True:
        try:
            query = f"?timeout=30000&filter={flt}" + (f"&since={urllib.parse.quote(since)}" if since else "")
            started = time.monotonic()
            sync = _call(server, token, "GET", "/_matrix/client/v3/sync" + query, timeout=60)
            pending.update(invites_to_accept(sync, owner, bot))
            left = ((sync.get("rooms") or {}).get("leave") or {}) if isinstance(sync, dict) else {}
            pending.difference_update(left)  # invite withdrawn
            closed = rooms_to_leave(sync, owner, bot)
            closing.difference_update(left)  # you left it yourself
            closing.difference_update(bots_changes(sync, bot))  # the bot came back, unless it is in closed
            if closed:
                time.sleep(LEAVE_DELAY)
            closing.update(closed)
            for room_id in sorted(closing):
                try:
                    q = urllib.parse.quote(room_id)
                    state = _call(server, token, "GET", f"/_matrix/client/v3/rooms/{q}/state", timeout=30)
                    if not made_by(state, bot):
                        closing.discard(room_id)
                        print(f"auto-join: {room_id} wasn't made by the bot, so you stay in it", flush=True)
                        continue
                    _call(server, token, "POST", f"/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/leave", {})
                    closing.discard(room_id)
                    print(f"auto-join: left closed chat {room_id}", flush=True)
                except SignedOut:
                    raise
                except urllib.error.HTTPError as exc:
                    if exc.code in (403, 404):
                        closing.discard(room_id)  # you aren't in it any more
                    print(f"auto-join: leaving {room_id} failed: {exc}", flush=True)
                except Exception as exc:
                    print(f"auto-join: leaving {room_id} failed: {exc}; trying again", flush=True)
            for room_id in sorted(pending):
                try:
                    _call(server, token, "POST", f"/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/join", {})
                    pending.discard(room_id)
                    print(f"auto-join: joined {room_id}", flush=True)
                except SignedOut:
                    raise
                except urllib.error.HTTPError as exc:
                    if exc.code in (403, 404):
                        pending.discard(room_id)  # not invited any more
                    print(f"auto-join: joining {room_id} failed: {exc}", flush=True)
                except Exception as exc:
                    print(f"auto-join: joining {room_id} failed: {exc}; trying again", flush=True)
            # Never ask again at once: wait a while when the sync didn't move on (no token, or the same one),
            # and make every round take at least a second even when it did
            elapsed = time.monotonic() - started
            if not sync.get("next_batch") or sync.get("next_batch") == since:
                if elapsed < 1.0:
                    time.sleep(NO_PROGRESS_WAIT)
            elif elapsed < 1.0:
                time.sleep(1.0 - elapsed)
            since = sync.get("next_batch") or since
            backoff = 1.0
        except SignedOut:
            print("auto-join: the sign-in was removed; run `wrong-number auto-join setup` again", flush=True)
            return EXIT_SIGNED_OUT
        except Exception as exc:
            print(f"auto-join: {exc}; trying again in {backoff:.0f} s", flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60.0)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: joiner.py CONFIG.json", file=sys.stderr)
        sys.exit(2)
    sys.exit(run(sys.argv[1]))
