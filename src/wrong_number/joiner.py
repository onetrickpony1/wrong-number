"""Auto-join: accepts the bot's invites to you, so new chats appear without a tap.

This file runs on its own, as a separate system user, from a root-owned copy
(see `wrong-number auto-join setup`). It holds a sign-in for your own Matrix
account, so it is kept where your user account, and so any Claude session
running as you, can't read it. It uses only the standard library, imports
nothing from wrong-number, and does two things: join rooms the bot invited you
to, and forget rooms the bot removed you from (a closed chat), so they leave
your chat list (Element X keeps rooms you were removed from in the list). It
never sends a message, so it can't answer a question for you.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Only invites, and the last few membership changes (to see the bot removing you), come back from the server:
# no messages, presence or account data
SYNC_FILTER = {
    "presence": {"types": []},
    "account_data": {"types": []},
    "room": {
        "timeline": {"limit": 5, "types": ["m.room.member"]},
        "state": {"types": []},
        "ephemeral": {"types": []},
        "account_data": {"types": []},
        "include_leave": True,
    },
}
EXIT_SIGNED_OUT = 3  # the service file tells systemd not to restart on this one


def invites_to_accept(sync: dict, owner: str, bot: str) -> list[str]:
    """Rooms in a /sync response that the bot invited the owner to."""
    rooms = sync.get("rooms") if isinstance(sync, dict) else None
    invites = rooms.get("invite") if isinstance(rooms, dict) else None
    if not isinstance(invites, dict):
        return []
    found = []
    for room_id, room in invites.items():
        events = ((room or {}).get("invite_state") or {}).get("events") or []
        for event in events:
            if (isinstance(event, dict) and event.get("type") == "m.room.member"
                    and event.get("state_key") == owner and event.get("sender") == bot
                    and (event.get("content") or {}).get("membership") == "invite"):
                found.append(room_id)
                break
    return found


def rooms_to_forget(sync: dict, owner: str, bot: str) -> list[str]:
    """Rooms in a /sync response's leave section that the bot removed the owner from (a kick by the bot):
    closed chats. Never rooms the owner left, or that someone else removed them from."""
    rooms = sync.get("rooms") if isinstance(sync, dict) else None
    left = rooms.get("leave") if isinstance(rooms, dict) else None
    if not isinstance(left, dict):
        return []
    found = []
    for room_id, room in left.items():
        if not isinstance(room, dict):
            continue
        events = []
        for section in ("state", "timeline"):
            part = room.get(section)
            got = part.get("events") if isinstance(part, dict) else None
            if isinstance(got, list):
                events += [e for e in got if isinstance(e, dict)]
        mine = [e for e in events if e.get("type") == "m.room.member" and e.get("state_key") == owner]
        if not mine:
            continue
        last = mine[-1]  # the newest change to your membership decides
        if last.get("sender") == bot and (last.get("content") or {}).get("membership") == "leave":
            found.append(room_id)
    return found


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
    backoff = 1.0
    print(f"auto-join: accepting invites from {bot} to {owner}", flush=True)
    while True:
        try:
            query = f"?timeout=30000&filter={flt}" + (f"&since={urllib.parse.quote(since)}" if since else "")
            sync = _call(server, token, "GET", "/_matrix/client/v3/sync" + query, timeout=60)
            pending.update(invites_to_accept(sync, owner, bot))
            left = ((sync.get("rooms") or {}).get("leave") or {}) if isinstance(sync, dict) else {}
            pending.difference_update(left)  # invite withdrawn
            for room_id in rooms_to_forget(sync, owner, bot):
                try:
                    _call(server, token, "POST", f"/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/forget", {})
                    print(f"auto-join: forgot closed chat {room_id}", flush=True)
                except SignedOut:
                    raise
                except Exception as exc:
                    print(f"auto-join: forgetting {room_id} failed: {exc}", flush=True)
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
