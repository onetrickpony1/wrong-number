"""Claude account switches, mirror chats of outside sessions, and chats used from a terminal."""
import asyncio
import json
from pathlib import Path

from wrong_number.accounts import AccountWatcher, identity
from wrong_number.mirror import Mirrors, shown

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


# account switches


def test_identity_ignores_token_refreshes():
    a = {"loggedIn": True, "authMethod": "claude.ai", "email": "a@x", "orgId": "o1", "loginExpiresAt": 1}
    assert identity(a) == identity(dict(a, loginExpiresAt=2))
    assert identity(a) != identity(dict(a, email="b@x"))


def test_idle_chat_moves_now_busy_chat_after_its_turn(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await b.on_account_switch("b@x (max)")
        assert b.live[room].session is None
        assert any("Moved to the new Claude account" in x for x in t.texts(room))
        assert any("changed to b@x" in x for x in t.texts(s.lobby))
        # busy: waits for the turn
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_account_switch("c@x")
        assert b.live[room].session is not None and b.live[room].account_pending
        await b.on_message(room, OWNER, "no")
        await t.wait_for(lambda: sum("Moved to the new Claude account" in x for x in t.texts(room)) == 2)
        assert b.live[room].session is None
        await b.shutdown()
    run(go())


def test_watcher_reports_only_real_switches(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        creds = tmp_path / ".credentials.json"
        creds.write_text("1")
        w = AccountWatcher(b, ["claude"], credentials=creds)
        statuses = [{"loggedIn": True, "email": "a@x"}, {"loggedIn": True, "email": "a@x"}, {"loggedIn": True, "email": "b@x"}]

        async def fake():
            return statuses.pop(0)

        w.read_status = fake
        seen = []

        async def switched(who, signed_in=True):
            seen.append(who)

        b.on_account_switch = switched
        await w.start()
        assert not await w.check()  # file unchanged: not even asked
        creds.write_text("22")  # a token refresh: same account
        assert not await w.check()
        creds.write_text("333")
        assert await w.check() and seen == ["b@x"]
    run(go())


# mirror chats


def transcript(tmp_path, cwd, sid):
    import re

    folder = tmp_path / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    folder.mkdir(parents=True)
    return folder / f"{sid}.jsonl"


def line(obj):
    return json.dumps(obj) + "\n"


def test_outside_session_gets_a_read_only_chat(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        site = tmp_path / "site"
        site.mkdir()
        path = transcript(tmp_path, str(site), "sid-1")
        path.write_text(line({"type": "user", "message": {"content": "old history"}}))
        m = Mirrors(b, ["claude"], projects=tmp_path / "projects")
        b.mirrors = m
        sessions = [{"sessionId": "sid-1", "cwd": str(site), "name": "site", "kind": "interactive", "pid": 1}]

        async def listing():
            return sessions

        m.list_sessions = listing
        await m.poll()
        await m.poll()  # followed from the second sighting
        room = s.mirrors["sid-1"].room_id
        assert "old history" not in " ".join(t.texts(room))  # from now on, not the past
        with path.open("a") as fh:
            fh.write(line({"type": "user", "message": {"content": "fix the form"}}))
            fh.write(line({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "grep submit"}},
                {"type": "text", "text": "Found it: attached twice."}]}}))
            fh.write(line({"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent noise"}]}}))
            fh.write('{"type": "assistant", "message": ')  # half-written line: waits
        await m.poll()
        texts = t.texts(room)
        assert any("You, on the computer:** fix the form" in x for x in texts)
        assert any("→ Bash: grep submit" in x for x in texts) and "Found it: attached twice." in texts
        assert not any("subagent noise" in x for x in texts)
        # typing in it can't reach the session
        await b.on_message(room, OWNER, "hello?")
        assert "can't reach it" in t.texts(room)[-1]
        # the session ends
        sessions.clear()
        await m.poll()
        assert "stopped on the computer" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!take")
        assert room in s.chats and s.chats[room].session_id == "sid-1" and not s.chats[room].fork
        await b.on_message(room, OWNER, "carry on")
        await t.wait_for(lambda: any("echo:carry on" in x for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_take_while_running_makes_a_copy_and_stops_following(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        x = tmp_path / "x"
        x.mkdir()
        transcript(tmp_path, str(x), "sid-2").write_text("")
        m = Mirrors(b, ["claude"], projects=tmp_path / "projects")
        b.mirrors = m
        sessions = [{"sessionId": "sid-2", "cwd": str(x), "name": "x", "pid": 2}]

        async def listing():
            return sessions

        m.list_sessions = listing
        await m.poll()
        await m.poll()  # followed from the second sighting
        room = s.mirrors["sid-2"].room_id
        await b.on_message(room, OWNER, "!take")
        assert s.chats[room].fork and s.mirrors["sid-2"].taken
        rooms_before = t.rooms
        await m.poll()
        assert t.rooms == rooms_before  # no second mirror chat for the original
    run(go())


def test_own_sessions_are_not_mirrored(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        live = b.live[room]
        m = Mirrors(b, ["claude"], projects=tmp_path / "projects")

        async def listing():
            return [{"sessionId": live.session.session_id, "cwd": "/", "pid": live.session.proc.pid}]

        m.list_sessions = listing
        await m.poll()
        assert not s.mirrors
        await b.shutdown()
    run(go())


def test_command_echoes_and_notes_are_not_shown():
    assert shown({"type": "user", "message": {"content": "<command-name>/clear</command-name>"}}) == []
    assert shown({"type": "user", "isMeta": True, "message": {"content": "note"}}) == []
    summary = {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
               "message": {"content": "This session is being continued from a previous conversation"}}
    assert shown(summary) == []


# chats used from a terminal


def test_terminal_and_phone_see_each_other(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        info = await b.open_from_terminal("", str(tmp_path))
        room = info["room"]
        assert info["name"] == tmp_path.name
        feed = b.feed(room)
        await b.from_terminal(room, "hello from the terminal")
        assert any("You, on the computer:** hello from the terminal" in x for x in t.texts(room))
        await t.wait_for(lambda: "echo:hello from the terminal" in t.texts(room))
        await b.on_message(room, OWNER, "and from the phone")
        await t.wait_for(lambda: "echo:and from the phone" in t.texts(room))
        kinds = [(k, x) for _, k, x, _ in await feed.after(0, wait=0)]
        assert ("you", "and from the phone") in kinds and ("terminal", "hello from the terminal") in kinds
        assert ("message", "echo:hello from the terminal") in kinds
        # answering a question from the terminal
        await b.from_terminal(room, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.from_terminal(room, "yes")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await b.shutdown()
    run(go())
