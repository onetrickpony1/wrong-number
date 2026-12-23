"""!fresh and `wrong-number fresh`: a new conversation in the same chat, never cutting off a reply under way."""
import asyncio
import threading

import pytest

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


async def release(b):
    """Ends the turn that "hold" began. Not a message of yours: after `!fresh` those wait for the new conversation."""
    await b.live[ROOM].session.send("release")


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
        await release(b)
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
        await release(b)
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


def echoes(t):
    return [x for x in t.texts(ROOM) if "echo:" in x or x in ("held done", "Starting fresh once this reply is done.")
            or x.startswith("Fresh session.")]


async def busy(b, t, words="hold"):
    await b.on_message(ROOM, OWNER, words)
    await t.until(lambda: b.live[ROOM].session and b.live[ROOM].session.busy)


def test_a_message_sent_after_fresh_opens_the_new_conversation(make_bridge):
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        await busy(b, t)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.on_message(ROOM, OWNER, "Plan a week of dinners")
        await b.on_message(ROOM, OWNER, "without fish")
        notes = [x for x in t.texts(ROOM) if x == "That opens the new conversation, once Claude is done here."]
        assert len(notes) == 1  # not silence, and not one for each
        await b.on_message(ROOM, OWNER, "!status")  # commands still work
        assert "session `" in t.texts(ROOM)[-1]
        await release(b)
        await t.wait_for(lambda: "echo:without fish" in t.texts(ROOM))
        assert echoes(t)[1:] == ["Starting fresh once this reply is done.", "held done", fresh_notes(t)[0],
                                 "echo:Plan a week of dinners", "echo:without fish"]
        await t.until(lambda: s.chats[ROOM].session_id)
        assert s.chats[ROOM].session_id != old and not b.live[ROOM].held
        await b.shutdown()
    run(go())


def test_a_message_after_a_crash_opens_the_new_conversation_that_was_asked_for(make_bridge, monkeypatch):
    """Without the check every few seconds, and also when it comes before the crash is reported."""
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        await busy(b, t)
        await b.on_message(ROOM, OWNER, "!fresh")
        reported, send = asyncio.Event(), t.send

        async def slow(room, text, **kw):
            if text.startswith("Claude stopped"):
                await reported.wait()
            return await send(room, text, **kw)
        monkeypatch.setattr(t, "send", slow)
        b.live[ROOM].session.proc.kill()
        await t.until(lambda: b.live[ROOM].session is None)
        await b.on_message(ROOM, OWNER, "hello again")
        await t.wait_for(lambda: any("echo:hello again" in x for x in t.texts(ROOM)))
        reported.set()
        await t.wait_for(lambda: any(x.startswith("Claude stopped") for x in t.texts(ROOM)))
        await t.until(lambda: not b.live[ROOM].session.busy and not b._tasks)
        assert "echo:hello again" in t.texts(ROOM) and len(fresh_notes(t)) == 1  # not "resumed", and fresh once
        assert s.chats[ROOM].session_id != old and b.live[ROOM].session.running
        await b.shutdown()
    run(go())


def test_a_crash_while_fresh_waits_starts_fresh_by_itself(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await chat_with_session(b, t, s)
        await busy(b, t)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.on_message(ROOM, OWNER, "next")
        b.live[ROOM].session.proc.kill()
        await t.wait_for(lambda: "echo:next" in t.texts(ROOM))
        assert len(fresh_notes(t)) == 1
        await b.shutdown()
    run(go())


def test_stop_drops_what_waits_for_the_new_conversation_and_answers_still_count(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await chat_with_session(b, t, s)
        await b.on_message(ROOM, OWNER, "ask")
        await t.until(lambda: ROOM in b.live and b.live[ROOM].waiting)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.on_message(ROOM, OWNER, "yes")  # the question's answer, not a message for later
        await t.wait_for(lambda: any(x.startswith("allow:") for x in t.texts(ROOM)))
        await t.wait_for(lambda: fresh_notes(t))
        await busy(b, t)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.on_message(ROOM, OWNER, "plan the trip")
        await b.on_message(ROOM, OWNER, "!stop")
        await t.wait_for(lambda: any(x.startswith("Not sent to Claude") for x in t.texts(ROOM)))
        assert not b.live[ROOM].held and "plan the trip" not in " ".join(echoes(t))
        await release(b)
        await t.wait_for(lambda: len(fresh_notes(t)) == 2)
        await b.shutdown()
    run(go())


def test_messages_at_the_very_end_of_the_turn_go_once_and_in_order(make_bridge, monkeypatch):
    """The turn has ended, and the fresh start stops the old Claude just as another message comes."""
    async def go():
        b, t, s = make_bridge()
        await chat_with_session(b, t, s)
        await busy(b, t)
        old = b.live[ROOM].session
        stopping, stopped, stop = asyncio.Event(), asyncio.Event(), old.stop

        async def slow_stop(*a):
            stopping.set()
            await stopped.wait()
            await stop(*a)
        monkeypatch.setattr(old, "stop", slow_stop)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.on_message(ROOM, OWNER, "one")
        await release(b)
        await stopping.wait()
        two = asyncio.create_task(b.on_message(ROOM, OWNER, "two"))
        checks = [asyncio.create_task(b.apply_fresh()) for _ in range(3)]
        await t.until(lambda: len(b.live[ROOM].held) == 2)
        stopped.set()
        await asyncio.gather(two, *checks)
        await t.wait_for(lambda: "echo:two" in t.texts(ROOM))
        await t.until(lambda: not b.live[ROOM].session.busy and not b._tasks)
        assert echoes(t)[-3:] == [fresh_notes(t)[0], "echo:one", "echo:two"] and len(fresh_notes(t)) == 1
        await b.shutdown()
    run(go())


def test_restart_lets_a_waiting_fresh_start_and_message_go(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await chat_with_session(b, t, s)
        await busy(b, t)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.on_message(ROOM, OWNER, "next")
        await b.on_message(ROOM, OWNER, "!restart")
        await t.wait_for(lambda: "echo:next" in t.texts(ROOM))
        assert len(fresh_notes(t)) == 1
        await b.shutdown()
    run(go())


@pytest.mark.parametrize("message_first", [False, True])
def test_a_fresh_start_that_waits_survives_a_restart(make_bridge, message_first):
    async def go():
        b, t, s = make_bridge()
        old = await chat_with_session(b, t, s)
        await busy(b, t)
        await b.on_message(ROOM, OWNER, "!fresh")
        await b.shutdown()
        assert s.chats[ROOM].session_id == old  # not in the middle of stopping
        b, t, s = make_bridge()
        if message_first:  # it comes in before the bridge has looked at what waited
            await b.on_message(ROOM, OWNER, "next")
            await b.after_restart()
        else:
            await b.after_restart()
            await t.wait_for(lambda: fresh_notes(t))
            await b.on_message(ROOM, OWNER, "next")
        await t.wait_for(lambda: "echo:next" in t.texts(ROOM))
        await t.until(lambda: not b.live[ROOM].session.busy and not b._tasks)
        assert old in fresh_notes(t)[0] and len(fresh_notes(t)) == 1
        assert t.texts(ROOM).index(fresh_notes(t)[0]) < t.texts(ROOM).index("echo:next")
        assert s.chats[ROOM].session_id != old and not s.chats[ROOM].fresh_pending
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
            await release(b)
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
        await release(b)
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
