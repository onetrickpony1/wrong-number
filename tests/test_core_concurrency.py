"""Starting and stopping sessions at once: max_running, crashes, background subagents, late notifications."""
import asyncio
import time

import pytest

from wrong_number import core
from wrong_number.activity import Activity

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("to_a", ["again A", "/btw what was it?"])
def test_putting_a_chat_to_sleep_while_it_gets_a_message_does_not_hang(make_bridge, cfg, to_a):
    """max_running=1: chat B's start puts idle chat A to sleep. A message (or side question) for A arriving while
    that stop waits on the network used to hang both chats for good (_start_lock against A's life_lock)."""
    async def go():
        cfg.max_running = 1
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        await b.on_message(s.lobby, OWNER, "new B")
        A, B = "!room1:test", "!room2:test"
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        inner = t.typing
        gate = asyncio.Event()

        async def slow_typing(room, on):
            if room == A and not on and b.live[A].session is None:
                gate.set()
                await asyncio.sleep(0.3)  # a network round trip
            await inner(room, on)

        t.typing = slow_typing
        tb = asyncio.create_task(b.on_message(B, OWNER, "hello B"))
        await gate.wait()
        ta = asyncio.create_task(b.on_message(A, OWNER, to_a))
        done, pending = await asyncio.wait({ta, tb}, timeout=8)
        assert not pending, "both chats hang"
        await t.wait_for(lambda: "echo:hello B" in t.texts(B))
        if to_a.startswith("/btw"):
            await t.wait_for(lambda: any("Side answer" in x for x in t.texts(A)))
        else:
            await t.wait_for(lambda: "resumed echo:again A" in t.texts(A))
        await asyncio.wait_for(b.shutdown(), 15)
    run(go())


def test_two_sleeping_chats_starting_at_once_keep_max_running(make_bridge, cfg, caplog):
    """The process is spawned under _start_lock, so the second start sees the first as running. It used to see
    nothing (the first had no process yet) and start without checking max_running."""
    async def go():
        cfg.max_running = 1
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        await b.on_message(s.lobby, OWNER, "new B")
        await b.on_message(s.lobby, OWNER, "new C")
        A, B, C = "!room1:test", "!room2:test", "!room3:test"
        await b.on_message(C, OWNER, "hi C")
        await t.wait_for(lambda: "echo:hi C" in t.texts(C))
        await t.until(lambda: not b.live[C].session.busy)
        caplog.set_level("INFO", logger="wrong_number.core")
        await asyncio.gather(b.on_message(A, OWNER, "hi A"), b.on_message(B, OWNER, "hi B"))
        await t.wait_for(lambda: "echo:hi A" in t.texts(A) and "echo:hi B" in t.texts(B))
        said = [r.getMessage() for r in caplog.records if "max_running reached" in r.getMessage()]
        # The first start put C to sleep; the second saw the first one running (busy, so it started one more)
        assert len(said) == 2 and "putting C to sleep" in said[0]
        assert b.live[C].session is None
        await b.shutdown()
    run(go())


@pytest.mark.parametrize("subagent_chats", [False, True])
def test_background_subagent_stops_with_its_claude(make_bridge, cfg, subagent_chats):
    """Without a subagent chat (turned off, or past the 20-chat limit) a stopped Claude's background subagent
    used to count as running for ever: the chat was never put to sleep or closed."""
    async def go():
        cfg.subagent_chats = subagent_chats
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "bgstuck")
        await t.wait_for(lambda: "started bg" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        live = b.live[A]
        assert live.activity.background_running()
        await b.on_message(A, OWNER, "!restart")
        assert not live.activity.background_running()
        assert live.activity.agents["toolu_s"].status == "stopped"
        assert not b._in_use(s.chats[A])
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: "resumed echo:hi" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        b.live[A].session.last_active -= 10_000
        await b.reap_idle()
        assert b.live[A].session is None  # put to sleep
        s.chats[A].last_used = time.time() - 30 * 86400
        assert await b.close_idle(3 * 86400, "x")
        await b.shutdown()
    run(go())


def test_background_subagent_crash_marks_it_stopped(make_bridge, cfg):
    async def go():
        cfg.subagent_chats = False
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "bgstuck")
        await t.wait_for(lambda: "started bg" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        live = b.live[A]
        await b.on_message(A, OWNER, "crash")
        await t.wait_for(lambda: any("exit code 3" in x for x in t.texts(A)))
        assert not live.activity.background_running()
        await b.shutdown()
    run(go())


def _agent(aid, bg=False):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": aid, "name": "Agent",
            "input": {"description": aid, "run_in_background": bg}}]}}


def _result(aid, text="ok"):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": aid, "content": text}]}}


def test_running_background_subagent_is_never_dropped_from_the_list():
    a = Activity()
    a.feed(_agent("bg", True))
    a.feed({"type": "system", "subtype": "task_started", "task_id": "tbg", "tool_use_id": "bg"})
    a.feed(_result("bg", "Async agent launched successfully."))
    for i in range(60):
        a.feed(_agent(f"fg{i}"))
        a.feed(_result(f"fg{i}"))
    assert "bg" in a.agents and len(a.order) == 50  # the oldest finished ones went instead
    assert a.background_running()
    a.feed({"type": "system", "subtype": "task_updated", "task_id": "tbg", "patch": {"status": "completed"}})
    a.feed({"type": "system", "subtype": "task_notification", "task_id": "tbg", "tool_use_id": "bg",
            "status": "completed", "summary": "done"})
    assert a.agents["bg"].status == "completed" and a.agents["bg"].result == "done"
    assert a.finished_in_background == [a.agents["bg"]]
    assert a.number_of(a.agents["bg"]) == 1
    assert not a.background_running()


def test_many_running_subagents_are_all_kept():
    a = Activity()
    for i in range(55):
        a.feed(_agent(f"a{i}"))
    assert len(a.order) == 55  # none finished, so none dropped
    a.stop_running()
    a.feed(_agent("last"))
    assert len(a.order) == 50 and "last" in a.agents


def test_events_for_unknown_tasks_change_nothing():
    a = Activity()
    a.feed(_agent("x", True))
    a.feed(_result("x", "Async agent launched successfully."))
    for ev in (
        {"type": "system", "subtype": "task_updated", "task_id": "nope", "patch": {"status": "completed"}},
        {"type": "system", "subtype": "task_notification", "task_id": "nope", "status": "completed"},
        {"type": "system", "subtype": "task_notification", "tool_use_id": ["odd"], "task_id": 7},
        {"type": "system", "subtype": "task_updated", "tool_use_id": "x", "patch": "odd"},
    ):
        assert a.feed(ev) is False
    assert a.agents["x"].running and not a.finished_in_background
    a.feed({"type": "system", "subtype": "task_notification", "tool_use_id": "x", "status": {"odd": 1}})
    assert a.agents["x"].status == "completed"


def test_notify_wake_to_a_closed_chat_goes_to_the_lobby(make_bridge):
    """Chats close by themselves after 3 idle days; a detached watcher's notify --wake used to be lost (404)."""
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        sid = s.chats[A].session_id
        s.chats[A].last_used = time.time() - 4 * 86400
        b.live[A].session.last_active -= 4 * 86400
        await b.close_stale()
        assert s.chats[A].closed
        n, m = len(t.texts(s.lobby)), len(t.texts(A))
        assert await b.notify(A, "PR #12 merged", wake=True) == s.lobby
        shown = "\n".join(t.texts(s.lobby)[n:])
        assert "PR #12 merged" in shown and "**A**" in shown and f"resume {sid}" in shown
        assert "hasn't seen it" in shown
        assert len(t.texts(A)) == m and A not in b.live
        assert await b.notify("a", "by name") == s.lobby  # by its name too
        with pytest.raises(LookupError):
            await b.notify("never-was", "x")
        await b.shutdown()
    run(go())


def test_notify_to_a_closed_chat_over_the_control_port(make_bridge, monkeypatch):
    from wrong_number import control

    monkeypatch.setattr(control, "bridge_running", lambda: True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "!close")
        server = await control.start_control(b, s)
        try:
            reply = await asyncio.to_thread(control.send_notify, s, "late news", A, True)
        finally:
            server.close()
            await server.wait_closed()
        assert reply == {"ok": True, "room": s.lobby}
        await t.wait_for(lambda: any("late news" in x for x in t.texts(s.lobby)))
        await b.shutdown()
    run(go())


def test_crash_is_reported_when_a_message_starts_a_new_session_first(make_bridge):
    """Claude exits (code 4) but a helper it left holds stdout, so its reader waits ~3 s before saying so. A
    message in that window starts a new process; the crash note used to be lost."""
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(A))
        old = b.live[A].session
        await b.on_message(A, OWNER, "orphan")
        await t.until(lambda: old.proc.returncode is not None)
        await b.on_message(A, OWNER, "after")
        await t.wait_for(lambda: "resumed echo:after" in t.texts(A))
        new = b.live[A].session
        await t.wait_for(lambda: any("exit code 4" in x for x in t.texts(A)), timeout=10)
        assert b.live[A].session is new and new.running  # the new one is left alone
        await b.on_message(A, OWNER, "more")
        await t.wait_for(lambda: "resumed echo:more" in t.texts(A))
        await b.shutdown()
    run(go())


def test_stopping_on_purpose_is_not_reported_as_a_crash(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(A))
        await b.on_message(A, OWNER, "!restart")
        await b.on_message(A, OWNER, "x")
        await t.wait_for(lambda: "resumed echo:x" in t.texts(A))
        await asyncio.sleep(0.5)
        assert not any("exit code" in x for x in t.texts(A))
        await b.shutdown()
    run(go())


def test_reply_to_another_message_note_comes_once(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(A)))
        await b.on_message(A, OWNER, "what does rm do", reply_to="$ev1")
        assert sum("That reply is to another message" in x for x in t.texts(A)) == 1
        await b.on_message(A, OWNER, "no")
        await b.shutdown()
    run(go())


def test_agent_with_a_superscript_digit_gets_an_answer(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        await b.on_message(room, OWNER, "!agent ²")
        assert "Use `!agent N`" in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_pipes_are_closed_when_a_helper_held_the_output(make_bridge):
    """Left to garbage collection, the subprocess transport was closed after the event loop ("Event loop is
    closed" in BaseSubprocessTransport.__del__)."""
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "orphan")
        old = b.live[A].session
        await t.wait_for(lambda: any("exit code 4" in x for x in t.texts(A)), timeout=10)
        assert old.proc._transport.is_closing()
        await b.shutdown()
    run(go())


def test_send_failing_while_claude_still_counts_as_running_tidies_up(make_bridge, cfg):
    """The write fails before the process is known to have exited: its subagents stop, typing ends, and the
    chat says so."""
    async def go():
        cfg.subagent_chats = False
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "bgstuck")
        await t.wait_for(lambda: "started bg" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        live = b.live[A]
        sess = live.session

        async def boom(obj):
            raise ConnectionResetError("pipe closed")

        sess._write = boom
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: any("Couldn't reach Claude" in x for x in t.texts(A)))
        assert live.session is None and sess.retired
        assert not live.activity.background_running() and not b._in_use(s.chats[A])
        assert live.typing_task is None and t.typing_log[-1] == (A, False)
        await t.until(lambda: sess.proc.returncode is not None)
        await b.on_message(A, OWNER, "again")
        await t.wait_for(lambda: "resumed echo:again" in t.texts(A))
        await b.shutdown()
    run(go())


async def _starting(b, t, s, monkeypatch):
    """A chat whose Claude is about to start, but waits for a place (max_running). Returns its room, an event set once
    it waits and one that lets it start."""
    await b.on_message(s.lobby, OWNER, "new c")
    room = s.find("c").room_id
    waits, place = asyncio.Event(), asyncio.Event()

    async def make_room(live):
        waits.set()
        await place.wait()
    monkeypatch.setattr(b, "_make_room_for_one", make_room)
    return room, waits, place


@pytest.mark.parametrize("wake", [False, True])
def test_stop_while_claude_is_being_started_drops_the_message(make_bridge, monkeypatch, wake):
    async def go():
        b, t, s = make_bridge()
        room, waits, place = await _starting(b, t, s, monkeypatch)
        if wake:
            sending = asyncio.create_task(b.notify(room, "delete the old branches", wake=True))
        else:
            sending = asyncio.create_task(b.on_message(room, OWNER, "delete the old branches"))
        await waits.wait()
        await b.on_message(room, OWNER, "!stop")
        assert t.texts(room)[-1] == "Stopping."
        after = asyncio.create_task(b.on_message(room, OWNER, "list them instead"))
        await asyncio.sleep(0)
        place.set()
        await asyncio.gather(sending, after)
        await t.wait_for(lambda: "echo:list them instead" in t.texts(room))
        dropped = [x for x in t.texts(room) if x.startswith("Not sent to Claude, because you sent !stop after it")]
        assert len(dropped) == 1 and dropped[0].endswith("delete the old branches")
        assert not any(x.startswith("echo:") and "branches" in x for x in t.texts(room))
        live = b.live[room]
        await t.until(lambda: not live.session.busy)
        await b.on_message(room, OWNER, "!stop")
        assert t.texts(room)[-1] == "Nothing is running." and not live.coming and not live.held
        await b.shutdown()
    run(go())


def test_stop_while_a_file_is_still_coming_in_says_stopping(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = s.find("c").room_id
        coming, there = asyncio.Event(), asyncio.Event()

        async def download(folder):
            coming.set()
            await there.wait()
            (tmp_path / "list.txt").write_text("x")
            return str(tmp_path / "list.txt")
        sending = asyncio.create_task(b.on_media(room, OWNER, "file", download, "list.txt", "text/plain"))
        await coming.wait()
        await b.on_message(room, OWNER, "!stop")
        assert t.texts(room)[-1] == "Stopping."
        there.set()
        await sending
        assert t.texts(room)[-1].startswith("Not sent to Claude") and b.live[room].session is None
        await b.shutdown()
    run(go())


class StoppedClock:
    """The time module, with a monotonic clock that stands still: on Windows it moves in steps of about 15 ms, so
    things that come quickly after each other get the same time."""

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return 1000.0


def test_on_a_clock_that_stands_still_stop_drops_what_came_before_it_only(make_bridge, monkeypatch):
    async def go():
        monkeypatch.setattr(core, "time", StoppedClock())
        b, t, s = make_bridge()
        room, waits, place = await _starting(b, t, s, monkeypatch)
        sending = [asyncio.create_task(b.on_message(room, OWNER, "one"))]
        await waits.wait()
        sending.append(asyncio.create_task(b.on_message(room, OWNER, "two")))
        await t.until(lambda: len(b.live[room].coming) == 2)
        await b.on_message(room, OWNER, "!stop")
        sending.append(asyncio.create_task(b.on_message(room, OWNER, "three")))
        await t.until(lambda: len(b.live[room].coming) == 3)
        place.set()
        await asyncio.gather(*sending)
        await t.wait_for(lambda: "echo:three" in t.texts(room))
        dropped = [x.rsplit(" ", 1)[1] for x in t.texts(room) if x.startswith("Not sent to Claude")]
        assert dropped == ["one", "two"] and [x for x in t.texts(room) if x.startswith("echo:")] == ["echo:three"]
        await b.shutdown()
    run(go())


def test_on_a_clock_that_stands_still_a_question_after_stop_is_asked(make_bridge, monkeypatch):
    async def go():
        monkeypatch.setattr(core, "time", StoppedClock())
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = s.find("c").room_id
        await b.on_message(room, OWNER, "!stop")
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await b.shutdown()
    run(go())


def test_messages_sent_while_claude_starts_arrive_in_order_and_once(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        room, waits, place = await _starting(b, t, s, monkeypatch)
        sending = [asyncio.create_task(b.on_message(room, OWNER, "one"))]
        await waits.wait()
        sending += [asyncio.create_task(b.notify(room, "two", wake=True)),  # doesn't wait for your messages' turn
                    asyncio.create_task(b.on_message(room, OWNER, "three"))]
        await t.until(lambda: len(b.live[room].held) == 2)
        place.set()
        await asyncio.gather(*sending)
        await t.wait_for(lambda: "echo:three" in t.texts(room))
        assert [x for x in t.texts(room) if x.startswith("echo:")] == ["echo:one", "echo:[notification] two", "echo:three"]
        await b.shutdown()
    run(go())


def test_a_claude_that_wont_start_is_tried_once_per_message(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = s.find("c").room_id
        starts = []

        async def start(live):  # it stops as soon as it has started
            starts.append(live)
            live.session = None
        monkeypatch.setattr(b, "_start_session", start)
        await b.on_message(room, OWNER, "one")
        await b.on_message(room, OWNER, "two")
        notes = [x for x in t.texts(room) if x.startswith("Couldn't reach Claude")]
        assert len(starts) == 2 and len(notes) == 2 and "!retry" in notes[0] and not b.live[room].held
        await b.shutdown()
    run(go())


def test_a_chat_answering_a_side_question_is_not_put_to_sleep(make_bridge, cfg):
    async def go():
        cfg.max_running = 1
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        await b.on_message(s.lobby, OWNER, "new B")
        A, B = "!room1:test", "!room2:test"
        await b.on_message(A, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(A))
        await t.until(lambda: not b.live[A].session.busy)
        b.live[A].asking_side += 1  # as while a /btw waits for its answer
        await b.on_message(B, OWNER, "hello B")
        await t.wait_for(lambda: "echo:hello B" in t.texts(B))
        assert b.live[A].session is not None and b.live[A].session.running
        b.live[A].asking_side -= 1
        await b.shutdown()
    run(go())


def test_a_late_crash_report_leaves_the_new_sessions_typing_alone(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new A")
        A = "!room1:test"
        await b.on_message(A, OWNER, "orphan")
        old = b.live[A].session
        await t.until(lambda: old.proc.returncode is not None)
        gate = asyncio.Event()
        real = b._abandon_progress

        async def slow(live, mark):
            await real(live, mark)
            if live.session is None and not gate.is_set():
                gate.set()
                await asyncio.sleep(0.5)  # a new message starts a new session meanwhile

        b._abandon_progress = slow
        await gate.wait()
        task = asyncio.create_task(b.on_message(A, OWNER, "numbered"))  # works for 1 s
        await t.until(lambda: b.live[A].session is not None and b.live[A].session.busy)
        await asyncio.sleep(0.6)
        assert b.live[A].typing_task is not None and not b.live[A].typing_task.done()
        await task
        await b.shutdown()
    run(go())
