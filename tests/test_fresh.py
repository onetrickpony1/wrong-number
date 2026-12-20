"""!fresh and `wrong-number fresh`: a new conversation in the same chat, never cutting off a reply under way."""
import asyncio
import threading

from wrong_number import cli, session
from wrong_number.config import State

OWNER = "@me:test"
ROOM = "!room1:test"


def run(coro):
    return asyncio.run(coro)


async def chat_with_session(b, t, s):
    """A chat whose Claude has answered once, so it has a session ID."""
    await b.on_message(s.lobby, OWNER, "new c")
    await b.on_message(ROOM, OWNER, "hello")
    await t.wait_for(lambda: "echo:hello" in t.texts(ROOM))
    await t.until(lambda: s.chats[ROOM].session_id and not b.live[ROOM].session.busy)
    return s.chats[ROOM].session_id


def fresh_notes(t):
    return [x for x in t.texts(ROOM) if x.startswith("Fresh session.")]


def test_fresh_when_idle_starts_a_new_conversation_and_posts_the_old_id(make_bridge):
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        running = b.live[ROOM].session
        await b.on_message(ROOM, OWNER, "!fresh")
        assert not running.running and b.live[ROOM].session is None
        assert s.chats[ROOM].session_id == ""
        assert fresh_notes(t) == [f"Fresh session. The last one is saved: `claude --resume {old}` opens it in a "
                                  "terminal."]
        await b.on_message(ROOM, OWNER, "again")
        await t.wait_for(lambda: "echo:again" in t.texts(ROOM))
        await t.until(lambda: s.chats[ROOM].session_id)
        assert s.chats[ROOM].session_id != old
        await b.shutdown()
    run(go())


def test_fresh_while_working_waits_until_the_reply_is_done(make_bridge):
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        await b.on_message(ROOM, OWNER, "hold")
        await t.until(lambda: b.live[ROOM].session and b.live[ROOM].session.busy)
        running = b.live[ROOM].session
        await b.on_message(ROOM, OWNER, "!fresh")
        assert t.texts(ROOM)[-1] == "Starting fresh once this reply is done."
        assert running.running and running.busy and b.live[ROOM].fresh_pending
        assert s.chats[ROOM].session_id == old and not fresh_notes(t)
        await b.on_message(ROOM, OWNER, "release")
        await t.wait_for(lambda: fresh_notes(t))
        assert old in fresh_notes(t)[0] and not running.running
        assert s.chats[ROOM].session_id == "" and not b.live[ROOM].fresh_pending
        await b.shutdown()
    run(go())


def test_fresh_in_a_chat_that_never_started_says_it_is_already_fresh(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        await b.on_message(ROOM, OWNER, "!fresh")
        assert t.texts(ROOM)[-1] == "Fresh session: your next message starts a new conversation."
        await b.shutdown()
    run(go())


def test_the_lobby_refuses_fresh(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "!fresh")
        assert "works in a chat" in t.texts(s.lobby)[-1]
        for target in ("", s.lobby, "nope"):
            try:
                await b.fresh_from_program(target)
            except LookupError:
                pass
            else:
                raise AssertionError(target)
        await b.shutdown()
    run(go())


def test_a_program_mark_mid_turn_takes_effect_only_after_the_turn(make_bridge):
    """What `wrong-number fresh` does when Claude runs it in its own chat: the turn that asked carries on."""
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        await b.on_message(ROOM, OWNER, "hold")
        await t.until(lambda: b.live[ROOM].session and b.live[ROOM].session.busy)
        running = b.live[ROOM].session
        assert await b.fresh_from_program(ROOM) is False
        await asyncio.sleep(0.2)
        await b.apply_fresh()  # the 10-second check while the turn still runs: nothing yet
        assert running.running and running.busy and s.chats[ROOM].session_id == old
        await b.on_message(ROOM, OWNER, "release")
        await t.wait_for(lambda: fresh_notes(t))
        texts = t.texts(ROOM)
        assert texts.index(fresh_notes(t)[0]) > texts.index("held done")  # after the reply, not before
        assert s.chats[ROOM].session_id == "" and not running.running
        await b.on_message(ROOM, OWNER, "next")
        await t.wait_for(lambda: "echo:next" in t.texts(ROOM))
        await t.until(lambda: s.chats[ROOM].session_id)
        assert s.chats[ROOM].session_id != old
        await b.shutdown()
    run(go())


def test_claude_is_told_about_wrong_number_fresh():
    assert "`wrong-number fresh`" in session.SYSTEM_NOTE and "after your reply" in session.SYSTEM_NOTE


def test_the_fresh_command_reaches_the_running_bridge_from_inside_a_chat(home, make_bridge, monkeypatch, capsys):
    from wrong_number.control import acquire_run_lock, start_control

    results = {}
    ready = threading.Event()
    marked = threading.Event()
    done = threading.Event()

    def serve():
        async def go():
            b, t, _ = make_bridge()
            state = State()
            state.lobby = "!lobby:test"
            b.state = state
            lock = acquire_run_lock()
            runner = await start_control(b, state)
            await chat_with_session(b, t, state)
            await b.on_message(ROOM, OWNER, "hold")
            await t.until(lambda: b.live[ROOM].session and b.live[ROOM].session.busy)
            running = b.live[ROOM].session
            ready.set()
            while not marked.is_set():
                await asyncio.sleep(0.05)
            results["during"] = (running.running, running.busy, state.chats[ROOM].session_id)
            await b.on_message(ROOM, OWNER, "release")
            await t.wait_for(lambda: fresh_notes(t))
            results["after"] = state.chats[ROOM].session_id
            while not done.is_set():
                await asyncio.sleep(0.05)
            await b.shutdown()
            runner.close()
            await runner.wait_closed()
            lock.close()
        asyncio.run(go())

    th = threading.Thread(target=serve)
    th.start()
    assert ready.wait(20)
    monkeypatch.setenv("WRONG_NUMBER_CHAT", ROOM)  # what a Claude session in that chat has
    assert cli.main(["fresh"]) == 0
    assert "once the current reply is done" in capsys.readouterr().out
    marked.set()
    monkeypatch.delenv("WRONG_NUMBER_CHAT")
    try:
        assert cli.main(["fresh"]) == 1  # outside any chat: the lobby, refused
        assert "lobby" in capsys.readouterr().err
    finally:
        done.set()
        th.join(20)
    running, busy, sid = results["during"]
    assert running and busy and sid
    assert results["after"] == ""


# `wrong-number restart`: Claude asked to "restart the chat" in plain words


def test_a_program_restart_mid_turn_restarts_after_the_turn_and_keeps_the_conversation(make_bridge):
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        await b.on_message(ROOM, OWNER, "hold")
        await t.until(lambda: b.live[ROOM].session and b.live[ROOM].session.busy)
        running = b.live[ROOM].session
        assert await b.fresh_from_program(ROOM, restart=True) is False
        assert "once this reply is done" in t.texts(ROOM)[-1]
        await b.apply_fresh()  # the 10-second check while the turn still runs: nothing yet
        assert running.running and running.busy and b.live[ROOM].restart_pending
        await b.on_message(ROOM, OWNER, "release")
        await t.wait_for(lambda: any(x.startswith("Restarted.") for x in t.texts(ROOM)))
        texts = t.texts(ROOM)
        assert texts.index("held done") < next(i for i, x in enumerate(texts) if x.startswith("Restarted."))
        assert not running.running and not b.live[ROOM].restart_pending
        assert s.chats[ROOM].session_id == old and not fresh_notes(t)
        await b.on_message(ROOM, OWNER, "next")
        await t.wait_for(lambda: "resumed echo:next" in t.texts(ROOM))
        assert s.chats[ROOM].session_id == old
        await b.shutdown()
    run(go())


def test_a_program_restart_of_an_idle_chat_happens_at_once_and_the_lobby_refuses(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await chat_with_session(b, t, s)
        running = b.live[ROOM].session
        assert await b.fresh_from_program(ROOM, restart=True) is True
        assert not running.running and t.texts(ROOM)[-1].startswith("Restarted.")
        for target in ("", s.lobby):
            try:
                await b.fresh_from_program(target, restart=True)
            except LookupError as exc:
                assert "lobby" in str(exc)
            else:
                raise AssertionError(target)
        await b.shutdown()
    run(go())


def test_claude_is_told_to_restart_when_unsure():
    note = session.SYSTEM_NOTE
    assert "`wrong-number restart`" in note and "unclear which they mean, restart" in note


def test_the_restart_command_line_exists():
    args = cli.build_parser().parse_args(["restart", "--chat", "c"])
    assert args.func is cli.cmd_fresh and args.command == "restart" and args.chat == "c"
