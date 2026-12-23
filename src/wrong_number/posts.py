"""Reactions under what a program posts: `notify --react` and `send --react` put them there, your tap on one runs a
program, and `wrong-number react` changes them later.

    [[resident]]
    name = "box"
    folder = "~/Box"
    on_reaction = "~/.local/bin/box tapped"

A program posts "Water the plants" with `--react ✅`. When you tap it, wrong-number runs `box tapped added ✅ POST` in the
chat's folder, and `box tapped removed ✅ POST` when you take your reaction away. POST is the ID that `--json` gave the
program. What it prints is posted as a reply to that message; nothing, when it prints nothing. No shell is involved.
Claude isn't stopped for it.

Only the owner's reactions count, only on such a post, and only the ones that were offered there. A chat without
`on_reaction` gets no reactions, as tapping them would do nothing: the text is then posted as `--fallback` has it. Taps
in one chat are handed over one at a time, in order, and kept in state.json until the program has ended, so one that
comes just as wrong-number restarts is handed over again: a program must be able to take the same one twice.

``Posts`` is mixed into the Bridge, so this stays out of core.py.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from . import own_commands

log = logging.getLogger(__name__)

KEEP = 90 * 86400  # seconds a post's reactions are remembered
MOST = 500  # posts remembered
KEYS = 12  # reactions under one post, at most
TIMEOUT = 5 * 60  # seconds the program gets
_TONE = re.compile("[️\U0001f3fb-\U0001f3ff]")


def same(a: str, b: str) -> bool:
    """Whether two reactions are one: some apps add a skin tone or a variation selector."""
    return _TONE.sub("", a) == _TONE.sub("", b)


def clean(keys: Any) -> list[str]:
    """The reactions asked for, each once. ValueError when they can't be reactions."""
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise ValueError("reactions must be a list of text")
    found = list(dict.fromkeys(k.strip() for k in keys))
    if len(found) > KEYS or any(not k or len(k) > 40 or "\0" in k for k in found):
        raise ValueError(f"at most {KEYS} reactions, each an emoji or a short word")
    return found


# Claude's whole reply when a program of its own has just posted what there is to say
QUIET = re.compile(r"[\s`*]*\[quiet\][\s`*.]*", re.I)


class Posts:
    """Mixed into Bridge: needs cfg, state, t, closing, _spawn, _save and buzzes."""

    cfg: Any
    state: Any
    t: Any
    closing: bool

    def _init_posts(self) -> None:
        self._posts_lock = asyncio.Lock()  # one change to reactions at a time
        self._tap_locks: dict[str, asyncio.Lock] = {}

    def _entry_of(self, chat: Any) -> dict[str, Any]:
        """The chat's [[resident]] table; {} without one."""
        for entry in self.cfg.resident if chat and chat.resident and isinstance(self.cfg.resident, list) else []:
            if isinstance(entry, dict) and str(entry.get("name", "")).strip().casefold() == chat.name.casefold():
                return entry
        return {}

    def on_reaction_of(self, chat: Any) -> list[str]:
        """The program a tap in this chat runs, from its [[resident]] table; [] without one."""
        return own_commands.program_of(self._entry_of(chat).get("on_reaction"), "on_reaction")

    def own_posts(self, chat: Any) -> bool:
        """Whether what programs post in this chat is the chat itself speaking to you (own_posts), so it needs no heading."""
        return self._entry_of(chat).get("own_posts") is True

    async def _put_reactions(self, room: str, post: str, keys: list[str]) -> bool:
        """Puts the reactions under a post that was just made. All of them, or none and False."""
        async with self._posts_lock:
            now = time.time()
            posts = self.state.posts
            for old in [p for p, e in posts.items() if now - e.get("at", 0) > KEEP]:
                del posts[old]
            while len(posts) >= MOST:
                del posts[next(iter(posts))]
            entry = posts[post] = {"room": room, "at": now, "keys": keys, "ours": {}, "taps": {}}
            self._save()  # before the first one is up: a quick tap counts
            ok = await self._show(room, post, entry, keys)
            if not ok:
                await self._show(room, post, entry, [])
                posts.pop(post, None)
            self._save()
            return ok

    async def _show(self, room: str, post: str, entry: dict, keys: list[str]) -> bool:
        """Makes the bot's reactions under a post exactly these. False when the server refused some of it."""
        ok, ours = True, entry["ours"]
        for key in [k for k in ours if k not in keys]:
            try:
                gone = await self.t.unreact(room, ours[key])
            except Exception:
                log.debug("taking a reaction away failed", exc_info=True)
                gone = False
            if gone:
                del ours[key]
            ok = ok and bool(gone)
        for key in [k for k in keys if k not in ours]:
            try:
                event_id = await self.t.react(room, post, key)
            except Exception:
                log.debug("adding a reaction failed", exc_info=True)
                event_id = ""
            if not event_id:
                return False
            ours[key] = event_id
        return ok

    async def set_reactions(self, post: str, keys: list[str]) -> None:
        """`wrong-number react`: the bot's reactions under a post become these. What counts as a tap stays as it was
        when it was posted."""
        async with self._posts_lock:
            entry = self.state.posts.get(post)
            if entry is None:
                raise LookupError("no such post: only one made with --react, in the last 90 days, can be changed")
            ok = await self._show(entry["room"], post, entry, keys)
            self._save()
        if not ok:
            raise RuntimeError("the chat server didn't take the change")

    # taps

    def _tapped(self, room: str, post: str, key: str, reaction: str, sent: float) -> None:
        """You reacted to a message that isn't the waiting question."""
        entry = self.state.posts.get(post)
        if entry is None or entry["room"] != room or reaction and reaction in entry["taps"]:
            return
        offered = next((k for k in entry["keys"] if same(k, key)), None)
        if offered is None:
            return
        if reaction:
            entry["taps"][reaction] = offered
        self._queue_tap(room, post, offered, "added", sent)

    async def on_unreact(self, room_id: str, sender: str, reaction: str) -> None:
        """You took a reaction away."""
        if sender != self.cfg.owner or not reaction:
            return
        for post, entry in self.state.posts.items():
            if entry["room"] == room_id and reaction in entry["taps"]:
                self._queue_tap(room_id, post, entry["taps"].pop(reaction), "removed", time.time())
                return

    def _queue_tap(self, room: str, post: str, key: str, change: str, sent: float) -> None:
        self.state.taps_waiting.append({"room": room, "post": post, "key": key, "change": change,
                                        "sent": sent or time.time()})
        self._save()
        self._spawn(self._hand_over(room))

    def resume_taps(self) -> None:
        """At the start: what wasn't handed over before wrong-number stopped."""
        for tap in self.state.taps_waiting:
            self._spawn(self._hand_over(tap["room"]))

    async def _hand_over(self, room: str) -> None:
        """Runs the chat's program for the first tap waiting there."""
        async with self._tap_locks.setdefault(room, asyncio.Lock()):
            tap = next((t for t in self.state.taps_waiting if t["room"] == room), None)
            if tap is None or self.closing:
                return
            chat = self.state.chats.get(room)
            argv = self.on_reaction_of(chat) if chat and not chat.closed else []
            said = ""
            if argv:
                try:
                    said = await own_commands.run([*argv, tap["change"], tap["key"], tap["post"]], chat.cwd, {
                        "WRONG_NUMBER_CHAT": room, "WRONG_NUMBER_ASKED_AT": f"{tap['sent']:.3f}"}, TIMEOUT,
                        silent=True, stopping=lambda: self.closing)
                except own_commands.CutOff:
                    return  # still waiting: it is handed over again at the next start
            self.state.taps_waiting.remove(tap)  # not when it was cut off: it is handed over again
            self._save()
        if said:
            await self.t.send(room, said, notice=not self.buzzes(chat, "question"), reply_to=tap["post"])
