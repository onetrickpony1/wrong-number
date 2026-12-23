"""!agent N stop (#37), !mcp (#38) and !effort (#39)."""
import asyncio

import pytest

from wrong_number import core, session, subchats
from wrong_number.config import State

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(subchats, "PACE", 0.01)
    monkeypatch.setattr(subchats, "EDIT_EVERY", 0.05)
    monkeypatch.setattr(subchats, "CREATE_GAP", 0.01)
    monkeypatch.setattr(core, "STOP_CONFIRM", 1)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


async def idle(t, b, room):
    await t.until(lambda: b.live[room].session and not b.live[room].session.busy)


# !agent N stop


def test_agent_stop_stops_a_background_command_and_confirms_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgbash")
        await t.wait_for(lambda: "started" in t.texts(room))
        await b.on_message(room, OWNER, "!agents")
        assert "1\\. ⚙ background command: Sleep for 120 seconds ⏳" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!agent 1 stop")
        await t.wait_for(lambda: any(x.startswith("■ Stopped 1.") for x in t.texts(room)))
        assert b.live[room].activity.find(1).status == "stopped"
        assert b.live[room].session.running  # the chat's Claude carries on
        await b.on_message(room, OWNER, "!agent 1 stop")
        assert "isn't running any more (stopped)" in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_agent_stop_says_not_stopped_when_no_end_event_comes(make_bridge):
    """The CLI answers success to stop_task even for an ID it doesn't act on: no end event means not stopped."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "deafbash")
        await t.wait_for(lambda: "started" in t.texts(room))
        await b.on_message(room, OWNER, "!agent 1 stop")
        await t.wait_for(lambda: any(x.startswith("Not stopped") for x in t.texts(room)), timeout=5)
        assert not any(x.startswith("■ Stopped") for x in t.texts(room))
        assert b.live[room].activity.find(1).running
        await b.shutdown()
    run(go())


def test_agent_stop_stops_a_background_subagent(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgsub")
        await t.wait_for(lambda: "started it" in t.texts(room))
        await b.on_message(room, OWNER, "!agent 2 stop")
        assert "number from `!agents`" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!agent 1 stop")
        await t.wait_for(lambda: any(x.startswith("■ Stopped 1. general-purpose: Watch the logs") for x in t.texts(room)))
        assert b.live[room].activity.find(1).status == "stopped"
        await b.shutdown()
    run(go())


def test_stop_in_a_subagent_chat_stops_that_subagent_only_for_the_owner(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgsub")
        await t.until(lambda: len(s.subrooms) == 1)
        sub = next(iter(s.subrooms))
        await b.on_message(sub, "@stranger:x", "!stop")  # not the owner: ignored
        await asyncio.sleep(0.2)
        assert b.live[room].activity.find(1).running
        assert not any("Stopped" in x for x in t.texts(sub))
        await b.on_message(sub, OWNER, "!stop")
        await t.wait_for(lambda: any(x.startswith("■ Stopped 1.") for x in t.texts(sub)))
        assert b.live[room].session.running
        await b.shutdown()
    run(go())


def test_agent_stop_from_the_terminal_is_allowed(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgbash")
        await t.wait_for(lambda: "started" in t.texts(room))
        await b.from_terminal(room, "!agent 1 stop")
        await t.wait_for(lambda: any(x.startswith("■ Stopped 1.") for x in t.texts(room)))
        await b.shutdown()
    run(go())


# !mcp


def test_mcp_lists_name_status_and_transport_never_config(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MCP", "docs=connected,local tool=failed,cal=needs-auth,unreachable=connected")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(room))
        notes = [x for x in t.texts(room) if x.startswith("⚠ Not working")]
        assert len(notes) == 1 and "cal (needs-auth)" in notes[0] and "local tool (failed)" in notes[0]
        assert "docs" not in notes[0]
        await b.on_message(room, OWNER, "!mcp")
        listing = t.texts(room)[-1]
        assert "- docs: connected (stdio)" in listing and "- local tool: failed (stdio)" in listing
        assert "SECRET" not in listing and "secret.example" not in listing and "--token" not in listing and "API_KEY" not in listing
        await b.on_message(room, OWNER, "!mcp reconnect local tool")
        assert t.texts(room)[-1] == "Reconnected local tool: now connected."
        await b.on_message(room, OWNER, "!mcp reconnect nope")
        assert "couldn't reconnect nope. Server not found: nope" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!mcp reconnect unreachable")
        assert "couldn't reconnect unreachable. `!mcp` shows its status." in t.texts(room)[-1]
        assert "10.1.2.3" not in t.texts(room)[-1] and "9999" not in t.texts(room)[-1]
        # A restart with the same servers failing doesn't repeat the note
        await b.on_message(room, OWNER, "!restart")
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "resumed echo:again" in t.texts(room))
        assert len([x for x in t.texts(room) if x.startswith("⚠ Not working")]) == 1
        await b.shutdown()
    run(go())


def test_mcp_without_servers_and_before_start(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!mcp")
        assert "isn't running in this chat right now" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(room))
        assert not any(x.startswith("⚠ Not working") for x in t.texts(room))
        await b.on_message(room, OWNER, "!mcp")
        assert t.texts(room)[-1] == "No MCP servers in this chat."
        await b.on_message(room, OWNER, "!mcp bogus")
        assert "`!mcp reconnect NAME`" in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_mcp_and_effort_changes_refused_from_the_terminal(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.from_terminal(room, "!effort max")
        assert "came from the computer" in t.texts(room)[-1] and s.chats[room].effort == ""
        await b.from_terminal(room, "!mcp reconnect docs")
        assert "came from the computer" in t.texts(room)[-1]
        await b.from_terminal(room, "!effort")
        assert "Effort: `Claude Code's default`." in t.texts(room)[-1]
        await b.shutdown()
    run(go())


# !effort


def test_build_argv_passes_effort():
    argv = session.build_argv("claude", session_id="x", resume=False, effort="high")
    assert argv[argv.index("--effort") + 1] == "high"
    assert "--effort" not in session.build_argv("claude", session_id="x", resume=False)


def test_effort_is_checked_saved_and_restarts_an_idle_chat(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!effort")
        assert t.texts(room)[-1] == "Effort: `Claude Code's default`."
        await b.on_message(room, OWNER, "!effort huge")
        assert "`low`, `medium`, `high`, `xhigh`, `max`" in t.texts(room)[-1] and s.chats[room].effort == ""
        await b.on_message(room, OWNER, "effort?")
        await t.wait_for(lambda: "echo:effort?" in t.texts(room) or "effort:none" in t.texts(room))
        assert "effort:none" in t.texts(room)
        await idle(t, b, room)
        first = b.live[room].session
        await b.on_message(room, OWNER, "!effort MAX")
        assert "Effort is now `max`" in t.texts(room)[-1]
        assert s.chats[room].effort == "max" and State(s.path).chats[room].effort == "max"
        assert b.live[room].session is None and not first.running  # restarted at once: it was idle
        await b.on_message(room, OWNER, "effort?")
        await t.wait_for(lambda: "effort:max" in t.texts(room))
        await b.on_message(room, OWNER, "!effort default")
        assert "`Claude Code's default`" in t.texts(room)[-1] and s.chats[room].effort == ""
        await b.shutdown()
    run(go())


def test_effort_waits_for_the_turn_to_end_before_restarting(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        running = b.live[room].session
        await b.on_message(room, OWNER, "!effort low")
        assert "restarts with it when it has finished" in t.texts(room)[-1]
        assert b.live[room].session is running and running.running and b.live[room].effort_pending
        await b.on_message(room, OWNER, "release")
        await t.wait_for(lambda: any("restarted with effort `low`" in x for x in t.texts(room)))
        assert not running.running and not b.live[room].effort_pending
        await b.on_message(room, OWNER, "effort?")
        await t.wait_for(lambda: "effort:low" in t.texts(room))
        await b.shutdown()
    run(go())


def test_effort_waits_for_a_background_command(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgbash")
        await t.wait_for(lambda: "started" in t.texts(room))
        await idle(t, b, room)
        running = b.live[room].session
        await b.on_message(room, OWNER, "!effort high")
        assert b.live[room].effort_pending and running.running
        await b.on_message(room, OWNER, "!agent 1 stop")
        await t.wait_for(lambda: any("restarted with effort `high`" in x for x in t.texts(room)))
        assert not running.running
        await b.shutdown()
    run(go())


def test_old_state_without_effort_still_loads(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"chats": [{"room_id": "!a:t", "name": "a", "cwd": "/", "model": "opus"}]}')
    st = State(path)
    assert st.chats["!a:t"].effort == "" and st.chats["!a:t"].model == "opus"


def test_effort_and_mcp_in_a_subagent_chat_get_the_view_only_note(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgsub")
        await t.until(lambda: len(s.subrooms) == 1)
        sub = next(iter(s.subrooms))
        for line in ("!effort max", "!mcp"):
            await b.on_message(sub, OWNER, line)
            assert "only shows subagent 1" in t.texts(sub)[-1]
        assert s.chats[room].effort == ""
        await b.shutdown()
    run(go())


# critic repros: background commands stop with their Claude, and running ones are never dropped


def test_background_command_counts_as_stopped_after_a_restart(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgbash")
        await t.wait_for(lambda: "started" in t.texts(room))
        await b.on_message(room, OWNER, "!restart")
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "resumed echo:hello" in t.texts(room))
        await idle(t, b, room)
        assert b.live[room].activity.find(1).status == "stopped"
        await b.on_message(room, OWNER, "!agents")
        assert "Sleep for 120 seconds ■" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!agent 1 stop")
        assert "isn't running any more (stopped)" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!effort high")  # idle, nothing running: restarts at once
        assert "Your next message carries on the conversation with it." in t.texts(room)[-1]
        assert not b.live[room].effort_pending and b.live[room].session is None
        await b.shutdown()
    run(go())


def test_running_background_commands_are_never_dropped_from_the_list():
    from wrong_number.activity import Activity

    a = Activity()
    for i in range(51):
        a.feed({"type": "system", "subtype": "task_started", "task_id": f"t{i}", "description": f"d{i}",
                "task_type": "local_bash"})
    assert a.find(1) is not None and a.find(1).running
    a.feed({"type": "system", "subtype": "task_notification", "task_id": "t5", "status": "completed"})
    a.feed({"type": "system", "subtype": "task_started", "task_id": "t51", "description": "d51",
            "task_type": "local_bash"})
    assert a.find(6) is None and a.find(1) is not None and len(a.tasks) == 51  # the finished one went
