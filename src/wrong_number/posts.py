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

A file always buzzes, so one that a program sends while nothing may (quiet hours, `!mute all`) waits: a quiet message
says so, with a reaction to tap to have it at once.

``Posts`` is mixed into the Bridge, so this stays out of core.py.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import IO, Any

from . import own_commands, quotes, render
from .config import safe_name

log = logging.getLogger(__name__)

KEEP = 90 * 86400  # seconds a post's reactions are remembered
MOST = 500  # posts remembered
KEYS = 12  # reactions under one post, at most
TIMEOUT = 5 * 60  # seconds the program gets
HOLD = "📥"  # under the message about a file that waits: a tap gets it now
HOLD_TRIES = 5  # times a waiting file is tried when the chat server doesn't take it
OFFERED = 20  # files with Claude's questions kept for a tap, over all chats
WAITED = 5  # seconds a message may take to reach Claude before it is told when the message came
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
    """Mixed into Bridge: needs cfg, state, live, t, closing, _spawn, _save, _outgoing, _attach, post_file, note_away and
    buzzes."""

    cfg: Any
    state: Any
    t: Any
    closing: bool

    def _init_posts(self) -> None:
        self._posts_lock = asyncio.Lock()  # one change to reactions at a time
        self._tap_locks: dict[str, asyncio.Lock] = {}
        self._fetching: set[str] = set()  # messages about files that are being posted right now
        # Files with Claude's questions, not posted as nothing might buzz: the message's event ID -> room, name, text,
        # caption, tap. In memory only: the question doesn't outlive a restart, and here nobody can change the text
        self._offered: dict[str, dict[str, str]] = {}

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

    def timed(self, live: Any, text: Any, arrived: float | None) -> Any:
        """A message as Claude gets it in a resident chat: with the time it came, when it waits behind the turn or took a
        while (a voice message). Programs post in such a chat and Claude asks things there, so without it a "yes" to
        something earlier reads like the answer to what was posted since."""
        if arrived is None or not self._entry_of(live.chat):
            return text
        waited = time.monotonic() - arrived
        return quotes.with_time(text, time.time() - waited) if live.session.busy or waited > WAITED else text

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

    # files that wait until something may buzz

    async def hold_file(self, room: str, chat: Any, fh: IO[bytes], name: str, caption: str) -> str:
        """Keeps a copy of a program's file, as the program may delete its own, and posts a message that says it is
        waiting. Returns that message's event ID, "" when the chat server didn't take it."""
        path = self._outgoing(None, safe_name(name))
        try:
            await asyncio.to_thread(_copy, fh, path)
        except OSError as exc:
            _remove(path)
            raise RuntimeError(f"nothing may buzz now, and the file can't be kept for later: {exc.strerror}") from None
        when = ("This chat is on `!mute all`, so it comes after `!unmute`" if getattr(chat, "mute", "") == "all"
                else "It's quiet hours, so it comes when they end")
        live = self.live.get(room)
        text = (f"📎 **A file from a program on your computer**: {_code(name)}. {when}. Tap {HOLD} to get it now."
                + (f"\n\n{caption}" if caption else "")
                + ("\n\n_A question above is still waiting for your answer._" if live and live.waiting else ""))
        post = ""
        for part in render.split_message(text):
            post = await self.t.send(room, part, notice=True, keep=False)  # the file isn't kept without it
            if not post:
                _remove(path)
                return ""
        entry = {"room": room, "post": post, "path": str(path), "name": name, "caption": caption, "tap": "", "tries": 0}
        self.state.files_waiting.append(entry)
        self.note_away(chat, "notified")
        self._save()  # before the reaction is up: a quick tap counts
        entry["tap"] = await self._offer_tap(room, post)
        self._save()
        return post

    async def offer_file(self, live: Any, name: str, text: str, caption: str) -> str:
        """Instead of a file that belongs to Claude's question: a message with a reaction to tap for it. Returns its event
        ID, "" when the chat server didn't take it."""
        room = live.chat.room_id
        post = await self.t.send(room, f"📎 {render.plain(caption, 200)}: {_code(name)}. A file would buzz your phone, so "
                                 f"tap {HOLD} to get it.", notice=True, keep=False)
        if post:
            while len(self._offered) >= OFFERED:
                await self._let_go(next(iter(self._offered.values())))
            entry = self._offered[post] = {"room": room, "post": post, "name": name, "text": text, "caption": caption, "tap": ""}
            entry["tap"] = await self._offer_tap(room, post)
        return post

    async def _offer_tap(self, room: str, post: str) -> str:
        try:
            tap = await self.t.react(room, post, HOLD)
        except Exception:
            log.debug("adding a reaction failed", exc_info=True)
            tap = ""
        return tap if isinstance(tap, str) else ""

    async def fetch_file(self, room: str, post: str, key: str) -> bool:
        """You tapped a message. True when it was for the file it is about, which is then posted."""
        entry = self._offered.get(post) or next((e for e in self.state.files_waiting if e["post"] == post), None)
        if entry is None or entry["room"] != room or not same(key, HOLD):
            return False
        await self._post_waiting(entry, tapped=True)
        return True

    async def release_files(self) -> None:
        """Posts the files that waited, in the chats where something may buzz again. One that came with a question of
        Claude's only when that question still waits."""
        for entry in [*self._offered.values(), *self.state.files_waiting]:
            chat = self.state.chats.get(entry["room"])
            if not self.buzzes(chat if chat is not None and not chat.closed else None, "question"):
                continue
            live = self.live.get(entry["room"])
            if "text" in entry and not (live and live.waiting and entry["post"] in live.prompt_files):
                await self._let_go(entry)
            else:
                await self._post_waiting(entry)

    async def _post_waiting(self, entry: dict[str, Any], tapped: bool = False) -> None:
        if entry["post"] in self._fetching:
            return  # tapped twice, or just as quiet hours end
        self._fetching.add(entry["post"])
        try:
            room = entry["room"]
            chat = self.state.chats.get(room)
            gone = room != self.state.lobby and (chat is None or chat.closed)
            problem = ""
            try:
                if "text" in entry:
                    live = self.live.get(room)
                    if live is not None and not gone and not await self._attach(
                            live, entry["name"], entry["text"], entry["caption"], now=True):
                        raise RuntimeError("the chat server didn't take the file")
                else:
                    was = f"(For {render.plain(chat.name, 100)}, which has closed.) " if gone and chat else ""
                    await self.post_file("" if gone or room == self.state.lobby else room, entry["path"],
                                         was + entry["caption"], now=True, name=entry["name"])
            except FileNotFoundError:
                problem = f"{_code(entry['name'])} waited so long that its copy on this computer is gone, so I can't post it."
            except PermissionError as exc:
                problem = f"I can't post {_code(entry['name'])}: {exc}."
            except Exception as exc:
                log.warning("posting a file that waited failed", exc_info=True)
                entry["tries"] = entry.get("tries", 0) + 1
                if entry["tries"] < HOLD_TRIES:
                    self._save()
                    if tapped:
                        await self.t.send(self.state.lobby if gone else room, f"I couldn't post {_code(entry['name'])} just "
                                          f"now: {render.plain(str(exc), 200)}. It still waits: tap {HOLD} again later.",
                                          notice=True)
                    return
                problem = (f"I couldn't post {_code(entry['name'])}: {render.plain(str(exc), 200)}."
                           + (f" It is on this computer at {_code(entry['path'])}." if "path" in entry else ""))
            if problem and not await self.t.send(self.state.lobby if gone else room, problem, notice=True, keep=False):
                return  # the server is away: the file waits on
            await self._let_go(entry)
        finally:
            self._fetching.discard(entry["post"])

    async def _let_go(self, entry: dict[str, Any]) -> None:
        """This file waits no longer: nothing is left to tap."""
        self._offered.pop(entry["post"], None)
        if entry in self.state.files_waiting:
            self.state.files_waiting.remove(entry)
            self._save()
        if entry["tap"]:
            try:
                await self.t.unreact(entry["room"], entry["tap"])
            except Exception:
                log.debug("taking a reaction away failed", exc_info=True)


def _code(text: str) -> str:
    """A name or path as one piece of code."""
    return "`" + re.sub(r"[\x00-\x1f\x7f`]", "'", text)[:300] + "`"


def _copy(fh: IO[bytes], path: Path) -> None:
    fh.seek(0)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as out:
        shutil.copyfileobj(fh, out)


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.debug("removing %s failed", path, exc_info=True)
