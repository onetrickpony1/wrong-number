import asyncio

from wrong_number.config import Chat

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


def test_strangers_are_ignored(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, "@someone:else", "new hack")
        assert t.sent == [] and t.rooms == 0
    run(go())


def test_new_chat_echo_and_resume(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, f"new Site fixes in {tmp_path}")
        room = "!room1:test"
        assert s.chats[room].name == "Site fixes"
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        sid = s.chats[room].session_id
        assert sid
        await b.on_message(room, OWNER, "!restart")
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "resumed echo:again" in t.texts(room))
        assert s.chats[room].session_id == sid
        await b.shutdown()
    run(go())


def test_permission_yes_no_reason_and_always(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new perms")
        room = "!room1:test"

        async def ask_and_answer(answer):
            n = len(t.texts(room))
            await b.on_message(room, OWNER, "ask")
            await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)[n:]))
            await b.on_message(room, OWNER, answer)

        await ask_and_answer("yes")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await ask_and_answer("use trash instead")
        await t.wait_for(lambda: "deny:The user said no: use trash instead" in t.texts(room))
        await ask_and_answer("always")
        await t.wait_for(lambda: t.texts(room).count("allow:") == 2)
        n = sum("Allow Bash?" in x for x in t.texts(room))
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: t.texts(room).count("allow:") == 3)
        assert sum("Allow Bash?" in x for x in t.texts(room)) == n
        await b.shutdown()
    run(go())


def test_question_by_number(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new q")
        room = "!room1:test"
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: any("Which colour?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "2")
        await t.wait_for(lambda: "answer:Blue" in t.texts(room))
        await b.shutdown()
    run(go())


def test_crash_is_reported_and_next_message_restarts(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        await b.on_message(room, OWNER, "crash")
        await t.wait_for(lambda: any("exit code 3" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "hi")
        await t.wait_for(lambda: "resumed echo:hi" in t.texts(room))
        await b.shutdown()
    run(go())


def test_invite_creates_chat_and_owner_leaving_closes_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        assert await b.on_invite("!dm:test", "@stranger:x", "x") is False
        assert await b.on_invite("!dm:test", OWNER, "Notes") is True
        await b.on_joined("!dm:test")
        assert s.chats["!dm:test"].name == "Notes"
        assert any("New session" in x for x in t.texts("!dm:test"))
        await b.on_owner_left("!dm:test")
        assert s.chats["!dm:test"].closed and "!dm:test" in t.left
    run(go())


def test_notify_and_wake(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new pr watch")
        room = "!room1:test"
        await b.notify("", "lobby note")
        assert any(x.endswith("\n\nlobby note") and x.startswith("📣") for x in t.texts(s.lobby))
        await b.notify("PR watch", "PR #12 is ready", wake=True)
        assert any(x.endswith("PR #12 is ready") for x in t.texts(room))
        await t.wait_for(lambda: "echo:[notification] PR #12 is ready" in t.texts(room))
        try:
            await b.notify("nope", "x")
        except LookupError:
            pass
        else:
            raise AssertionError("expected LookupError")
        await b.shutdown()
    run(go())


def test_max_running_puts_oldest_idle_to_sleep(make_bridge, cfg):
    cfg.max_running = 1

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new one")
        await b.on_message(s.lobby, OWNER, "new two")
        await b.on_message("!room1:test", OWNER, "a")
        await t.wait_for(lambda: "echo:a" in t.texts("!room1:test"))
        await t.until(lambda: not b.live["!room1:test"].session.busy)
        await b.on_message("!room2:test", OWNER, "b")
        await t.wait_for(lambda: "echo:b" in t.texts("!room2:test"))
        assert not b.live["!room1:test"].session
        assert b.live["!room2:test"].session.running
        await b.shutdown()
    run(go())


def test_idle_reaper(make_bridge, cfg):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new idle")
        room = "!room1:test"
        await b.on_message(room, OWNER, "a")
        await t.wait_for(lambda: "echo:a" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        b.live[room].session.last_active -= cfg.idle_minutes * 60 + 1
        await b.reap_idle()
        assert b.live[room].session is None
        assert not any("exit code" in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_list_and_close_from_lobby(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new alpha")
        await b.on_message(s.lobby, OWNER, "list")
        assert any("**alpha**: asleep" in x for x in t.texts(s.lobby))
        await b.on_message(s.lobby, OWNER, "close alpha")
        assert s.chats["!room1:test"].closed
        await b.on_message(s.lobby, OWNER, "close alpha")
        assert any("No open chat" in x for x in t.texts(s.lobby))
    run(go())


def test_resume_finds_session_folder(make_bridge, tmp_path, monkeypatch):
    import json
    from wrong_number import core

    proj = tmp_path / "projects" / "-x"
    proj.mkdir(parents=True)
    (proj / "1234abcd-0000.jsonl").write_text(json.dumps({"cwd": str(tmp_path)}) + "\n")
    assert core.find_session_cwd("1234abcd-0000", tmp_path / "projects") == str(tmp_path)
    assert core.find_session_cwd("missing", tmp_path / "projects") is None


def test_shutdown_right_after_a_lobby_message_stops_the_new_claude(make_bridge):
    # The claude being started for `new: MESSAGE` is let finish starting, then stopped: cancelled halfway, Python
    # 3.11 and 3.12 hung at the end of asyncio.run and the process could be left behind
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new: hello there")
        assert b._starting
        await b.shutdown()
        assert not b._starting
        assert all(live.session is None or not live.session.running for live in b.live.values())
    run(go())


def test_a_wake_during_shutdown_starts_no_claude(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new pr watch")
        room = "!room1:test"
        await b.shutdown()
        await b.notify("PR watch", "PR #12 is ready", wake=True)
        assert any(x.endswith("PR #12 is ready") for x in t.texts(room))
        live = b.live.get(room)
        assert live is None or live.session is None or not live.session.running
    run(go())
