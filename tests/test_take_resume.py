"""!take and lobby `resume` of a session that still runs on the computer, and lobby chat names."""
import asyncio
import json
import re
import uuid

from wrong_number.mirror import Mirrors

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


def _live_mirror(b, tmp_path, sid):
    x = tmp_path / "x"
    x.mkdir(exist_ok=True)
    folder = tmp_path / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(x))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sid}.jsonl").write_text("")
    m = Mirrors(b, ["claude"], projects=tmp_path / "projects")
    b.mirrors = m
    sessions = [{"sessionId": sid, "cwd": str(x), "name": "x", "pid": 2}]

    async def listing():
        return sessions

    m.list_sessions = listing
    m.sessions_list = sessions
    m.transcript = folder / f"{sid}.jsonl"
    return m, x


def test_take_then_fork_keeps_one_chat_for_the_original(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        m, x = _live_mirror(b, tmp_path, "sid-2")
        await m.poll()
        await m.poll()
        room = s.mirrors["sid-2"].room_id
        await b.on_message(room, OWNER, "!take")
        await m.poll()  # you haven't typed yet: the new chat still holds the original's ID
        assert s.mirrors["sid-2"].taken
        rooms = t.rooms
        s.chats[room].session_id, s.chats[room].fork = "fork-new", False  # the first message started the copy
        await m.poll()
        await m.poll()
        await m.poll()
        assert t.rooms == rooms and s.mirrors["sid-2"].taken
    run(go())


def test_take_closes_the_waiting_alert(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        m, x = _live_mirror(b, tmp_path, "sid-3")
        await m.poll()
        await m.poll()
        mirror = s.mirrors["sid-3"]
        mirror.waiting_event, mirror.waiting_key = "$alert", "k"
        await b.on_message(mirror.room_id, OWNER, "!take")
        assert mirror.waiting_event == "" and mirror.waiting_key == ""
    run(go())


def test_lobby_resume_of_a_running_session_forks_and_refuses_a_second_chat(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        sid = str(uuid.uuid4())
        m, x = _live_mirror(b, tmp_path, sid)
        await m.poll()
        await m.poll()
        mroom = s.mirrors[sid].room_id
        await b.on_message(s.lobby, OWNER, f"resume {sid} one in {x}")
        assert [c.fork for c in s.chats.values() if c.session_id == sid] == [True]
        await b.on_message(s.lobby, OWNER, f"resume {sid} two in {x}")
        assert len([c for c in s.chats.values() if c.session_id == sid]) == 1
        assert any("already open in **one**" in line for line in t.texts(s.lobby))
        await m.poll()
        assert not any("stopped on the computer" in line for line in t.texts(mroom))
    run(go())


def test_lobby_names_are_cleaned(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new --model")
        assert not s.chats and any("can't start with a dash" in line for line in t.texts(s.lobby))
        await b.on_message(s.lobby, OWNER, "new " + "a" * 300)
        await b.on_message(s.lobby, OWNER, "new bad\x07name")
        names = sorted(c.name for c in s.chats.values())
        assert names == ["a" * 100, "bad name"]
    run(go())


def _say(m, text):
    with m.transcript.open("a") as f:
        f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}) + "\n")


def test_mirror_keeps_following_while_a_resumed_copy_is_pending(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        sid = str(uuid.uuid4())
        m, x = _live_mirror(b, tmp_path, sid)
        await m.poll()
        await m.poll()
        mroom = s.mirrors[sid].room_id
        await b.on_message(s.lobby, OWNER, f"resume {sid} one in {x}")
        _say(m, "HELLO FROM TERMINAL")
        await m.poll()
        await m.poll()
        assert any("HELLO FROM TERMINAL" in line for line in t.texts(mroom))
    run(go())


def test_closed_unstarted_copy_does_not_freeze_the_mirror(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        sid = str(uuid.uuid4())
        m, x = _live_mirror(b, tmp_path, sid)
        await m.poll()
        await m.poll()
        mroom = s.mirrors[sid].room_id
        await b.on_message(s.lobby, OWNER, f"resume {sid} one in {x}")
        room = next(r for r, c in s.chats.items() if c.session_id == sid)
        await b.on_message(room, OWNER, "!close")
        _say(m, "AFTER CLOSE")
        for _ in range(3):
            await m.poll()
        assert any("AFTER CLOSE" in line for line in t.texts(mroom))
    run(go())


def test_resume_forks_when_claude_agents_fails(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        sid = str(uuid.uuid4())
        m, x = _live_mirror(b, tmp_path, sid)

        async def fail(timeout=30):
            return None

        m.list_sessions = fail  # no poll yet, so nothing cached: unsure means copy
        _age(m.transcript)  # not written just now, so only the failed listing makes it unsure
        await b.on_message(s.lobby, OWNER, f"resume {sid} one in {x}")
        assert [c.fork for c in s.chats.values() if c.session_id == sid] == [True]
    run(go())


def _age(path, seconds=3600):
    import os
    import time

    os.utime(path, (time.time() - seconds, time.time() - seconds))


def test_resume_of_a_session_started_a_moment_ago_forks(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        sid = str(uuid.uuid4())
        m, x = _live_mirror(b, tmp_path, sid)
        m.sessions_list.clear()  # the last `claude agents` list is from before it started
        await m.poll()
        # its transcript was just written: it may be running, so the chat is a copy
        await b.on_message(s.lobby, OWNER, f"resume {sid} one in {x}")
        assert [c.fork for c in s.chats.values() if c.session_id == sid] == [True]
        # written long ago and not listed: stopped, so the chat carries it on
        other = str(uuid.uuid4())
        old = m.transcript.with_name(f"{other}.jsonl")
        old.write_text(json.dumps({"cwd": str(x)}) + "\n")
        _age(old)
        await b.on_message(s.lobby, OWNER, f"resume {other} two in {x}")
        assert [c.fork for c in s.chats.values() if c.session_id == other] == [False]
    run(go())
