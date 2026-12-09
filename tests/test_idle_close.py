"""Chats nobody uses close by themselves, finished subagent chats close, and `close idle` clears the rest."""

import asyncio
import json
import os
import time

from wrong_number.config import Mirror, State, SubRoom
from wrong_number.mirror import Mirrors, project_folder

OWNER = "@me:test"
LOBBY = "!lobby:test"
DAY = 86400


def test_a_chat_unused_for_the_set_days_closes_and_leaves_your_list(make_bridge):
    async def go():
        b, t, s = make_bridge()
        old = await b._new_chat("old", None)
        new = await b._new_chat("new", None)
        s.chats[old].last_used = time.time() - 4 * DAY
        s.chats[new].last_used = time.time() - 2 * DAY
        await b.close_stale()
        assert s.chats[old].closed and not s.chats[new].closed
        assert t.archived == [old]  # marked closed, so the auto-join helper takes you out too
        assert any("Nobody used this chat for 3 days" in x for x in t.texts(old))
        assert any("unused for 3 days: **old**" in x for x in t.texts(LOBBY))

    asyncio.run(go())


def test_closing_idle_chats_can_be_turned_off(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.cfg.close_idle_days = 0
        room = await b._new_chat("old", None)
        s.chats[room].last_used = time.time() - 400 * DAY
        await b.close_stale()
        assert not s.chats[room].closed and t.archived == []

    asyncio.run(go())


def test_an_older_chat_goes_by_its_session_file_or_counts_from_now(make_bridge, tmp_path, monkeypatch):
    async def go():
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Python reads the home folder from USERPROFILE on Windows
        b, t, s = make_bridge()
        known = await b._new_chat("known", None)
        unknown = await b._new_chat("unknown", None)
        for room, sid in ((known, "11111111-1111-1111-1111-111111111111"),
                          (unknown, "22222222-2222-2222-2222-222222222222")):
            s.chats[room].session_id = sid
            s.chats[room].last_used = 0.0  # from before last_used was kept
        f = tmp_path / ".claude" / "projects" / "-x" / "11111111-1111-1111-1111-111111111111.jsonl"
        f.parent.mkdir(parents=True)
        f.write_text("{}\n")
        stamp = time.time() - 10 * DAY
        os.utime(f, (stamp, stamp))
        await b.close_stale()
        assert s.chats[known].closed
        assert not s.chats[unknown].closed and s.chats[unknown].last_used > time.time() - 60

    asyncio.run(go())


def test_a_chat_waiting_for_your_answer_is_never_closed_for_being_idle(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("asking", None)
        s.chats[room].last_used = time.time() - 30 * DAY
        live = b._live(s.chats[room])
        live.reply = asyncio.get_running_loop().create_future()  # a question is up
        await b.close_stale()
        assert not s.chats[room].closed
        live.reply.set_result(None)

    asyncio.run(go())


def test_your_message_counts_as_using_the_chat(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("a", None)
        s.chats[room].last_used = time.time() - 30 * DAY
        await b.on_message(room, OWNER, "!status")
        assert s.chats[room].last_used > time.time() - 60
        assert State(s.path).chats[room].last_used > time.time() - 60  # saved
        await b.close_stale()
        assert not s.chats[room].closed

    asyncio.run(go())


def test_close_idle_in_the_lobby_closes_chats_unused_for_an_hour(make_bridge):
    async def go():
        b, t, s = make_bridge()
        old = await b._new_chat("old", None)
        recent = await b._new_chat("recent", None)
        s.chats[old].last_used = time.time() - 2 * 3600
        s.chats[recent].last_used = time.time() - 60
        await b.on_message(LOBBY, OWNER, "close idle")
        assert s.chats[old].closed and not s.chats[recent].closed
        assert any("Closed 1 chat unused for an hour or more: **old**" in x for x in t.texts(LOBBY))
        await b.on_message(LOBBY, OWNER, "close idle")
        assert any("No chat has been unused for an hour" in x for x in t.texts(LOBBY))

    asyncio.run(go())


def test_a_chat_called_idle_can_still_be_closed_by_name(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("idle game", None)
        await b.on_message(LOBBY, OWNER, "close idle game")
        assert s.chats[room].closed

    asyncio.run(go())


def test_finished_subagent_chats_close_after_the_set_minutes(make_bridge):
    async def go():
        b, t, s = make_bridge()
        parent = await b._new_chat("p", None)
        s.subrooms["!done:test"] = SubRoom(room_id="!done:test", chat_room=parent, name="p › 1", done=True)
        s.subrooms["!run:test"] = SubRoom(room_id="!run:test", chat_room=parent, name="p › 2")
        await b.close_stale()  # first seen finished: the clock starts now
        assert not s.subrooms["!done:test"].closing and s.subrooms["!done:test"].done_at > 0
        s.subrooms["!done:test"].done_at = time.time() - 61 * 60
        await b.close_stale()
        await t.until(lambda: "!done:test" in t.archived)
        assert "!run:test" not in t.archived and not s.chats[parent].closed

    asyncio.run(go())


def test_close_idle_closes_finished_subagent_chats_and_stopped_mirrors_at_once(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.mirrors = Mirrors(b, ["claude"], projects=tmp_path)
        parent = await b._new_chat("p", None)
        s.chats[parent].last_used = time.time()
        s.subrooms["!done:test"] = SubRoom(room_id="!done:test", chat_room=parent, name="p › 1", done=True)
        s.mirrors["ended"] = Mirror(session_id="ended", room_id="!m1:test", name="x", cwd="/", ended_at=time.time())
        s.mirrors["live"] = Mirror(session_id="live", room_id="!m2:test", name="y", cwd="/")
        await b.on_message(LOBBY, OWNER, "close idle")
        await t.until(lambda: "!done:test" in t.archived)
        assert "!m1:test" in t.archived and "ended" not in s.mirrors
        assert "live" in s.mirrors and "!m2:test" not in t.left
        assert any("1 finished subagent chat" in x and "1 mirror chat" in x for x in t.texts(LOBBY))

    asyncio.run(go())


def test_a_mirror_closed_after_a_day_leaves_your_list_too(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        m = Mirrors(b, ["claude"], projects=tmp_path)
        b.mirrors = m

        async def none():
            return []

        m.list_sessions = none
        s.mirrors["old"] = Mirror(session_id="old", room_id="!m:test", name="x", cwd="/", ended_at=time.time() - 2 * DAY)
        await m.poll()
        assert "old" not in s.mirrors and t.archived == ["!m:test"]

    asyncio.run(go())


def test_putting_a_quiet_session_to_sleep_keeps_when_claude_last_worked(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("a", None)
        s.chats[room].last_used = time.time() - 5 * DAY  # your last message
        live = b._live(s.chats[room])

        class Quiet:
            running = True
            busy = False
            last_active = time.monotonic() - 3600  # Claude finished an hour ago

            async def stop(self):
                self.running = False

        live.session = Quiet()
        await b.reap_idle()
        assert time.time() - s.chats[room].last_used < 3700
        await b.close_stale()
        assert not s.chats[room].closed

    asyncio.run(go())


# regressions found by review

SID = "33333333-3333-3333-3333-333333333333"


class QuietSession:
    """A running session that last worked a minute ago."""
    running = True
    busy = False
    session_id = ""

    def __init__(self):
        self.last_active = time.monotonic() - 60

    async def stop(self):
        self.running = False


def test_a_resumed_old_session_is_not_closed_again_on_the_next_tick(make_bridge, tmp_path, monkeypatch):
    async def go():
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Python reads the home folder from USERPROFILE on Windows
        f = tmp_path / ".claude" / "projects" / project_folder(str(tmp_path)) / f"{SID}.jsonl"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"cwd": str(tmp_path)}) + "\n")
        stamp = time.time() - 4 * DAY
        os.utime(f, (stamp, stamp))
        b, t, s = make_bridge()
        await b.on_message(LOBBY, OWNER, f"resume {SID} back in {tmp_path}")
        chat = s.find("back")
        assert chat is not None and chat.last_used > time.time() - 60
        await b.close_stale()
        assert not chat.closed

    asyncio.run(go())


def test_a_session_stopped_any_way_keeps_claudes_recent_work(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.cfg.max_running = 1
        room = await b._new_chat("worker", None)
        s.chats[room].last_used = time.time() - 5 * DAY
        live = b._live(s.chats[room])
        live.session = QuietSession()
        other = await b._new_chat("other", None)
        await b._make_room_for_one(b._live(s.chats[other]))  # asleep for lack of room
        assert live.session is None
        await b.close_stale()
        assert not s.chats[room].closed
        assert time.time() - s.chats[room].last_used < 120

    asyncio.run(go())


def test_a_restart_keeps_claudes_recent_work(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("worker", None)
        s.chats[room].last_used = time.time() - 5 * DAY
        b._live(s.chats[room]).session = QuietSession()
        await b.shutdown()
        s.save()
        b2, t2, s2 = make_bridge()  # reloads state.json
        await b2.close_stale()
        assert not s2.chats[room].closed

    asyncio.run(go())


def test_a_message_during_a_close_sweep_saves_its_chat(make_bridge):
    async def go():
        b, t, s = make_bridge()
        a = await b._new_chat("a", None)
        c = await b._new_chat("c", None)
        for r in (a, c):
            s.chats[r].last_used = time.time() - 4 * DAY
        gate = asyncio.Event()
        orig = t.send

        async def slow_send(room_id, text, **kw):
            if room_id == a and "Chat closed" in text:
                await gate.wait()  # the server is slow for a moment
            return await orig(room_id, text, **kw)

        t.send = slow_send
        sweep = asyncio.create_task(b.close_stale())
        await asyncio.sleep(0.05)
        await b.on_message(c, OWNER, "!status")  # you write in c now
        gate.set()
        await sweep
        assert s.chats[a].closed and not s.chats[c].closed

    asyncio.run(go())


def test_the_closing_notes_tell_how_to_bring_a_chat_back(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("old", None, session_id=SID)
        s.chats[room].last_used = time.time() - 4 * DAY
        await b.close_stale()
        assert any(f"resume {SID}" in x for x in t.texts(room))
        lobby = " ".join(t.texts(LOBBY))
        assert SID in lobby and "`resume SESSION-ID` opens one again" in lobby
        assert "`find` brings" not in lobby

    asyncio.run(go())


def test_a_file_in_transit_counts_as_using_the_chat(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("pics", None)
        s.chats[room].last_used = time.time() - 4 * DAY
        gate = asyncio.Event()
        f = tmp_path / "p.txt"
        f.write_text("hi")

        async def download(name):
            await gate.wait()
            return str(f)

        task = asyncio.create_task(b.on_media(room, OWNER, "file", download, "p.txt", "text/plain"))
        await asyncio.sleep(0.05)
        assert time.time() - s.chats[room].last_used < 60
        await b.close_stale()
        assert not s.chats[room].closed
        gate.set()
        await task

    asyncio.run(go())


def test_a_taken_mirror_chat_counts_as_just_used(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.mirrors = Mirrors(b, ["claude"], projects=tmp_path)
        m = Mirror(session_id=SID, room_id="!m:test", name="m", cwd=str(tmp_path), ended_at=time.time() - 5 * DAY)
        s.mirrors[SID] = m
        await b.mirrors.take(m)
        assert s.chats["!m:test"].last_used > time.time() - 60

    asyncio.run(go())


def test_the_project_folder_is_named_the_way_claude_code_names_it():
    from pathlib import PureWindowsPath
    assert project_folder(str(PureWindowsPath("C:/Users/me/x"))) == "C--Users-me-x"
    assert project_folder("/home/me/x") == "-home-me-x"
