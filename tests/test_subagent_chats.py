"""Subagent chats: each subagent gets its own view-only chat, named after its parent, closed with it."""
import asyncio
import json
import re

import pytest

from wrong_number import render, subchats
from wrong_number.activity import Activity
from wrong_number.config import State
from wrong_number.core import Bridge

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(subchats, "PACE", 0.01)
    monkeypatch.setattr(subchats, "EDIT_EVERY", 0.05)
    monkeypatch.setattr(subchats, "CREATE_GAP", 0.01)


async def chat(b, s, name="Site fix"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def room_named(t, start):
    return next(r for r, name, _ in t.created if name.startswith(start))


def everything(t, room):
    """What a room shows: its messages, with each edited message as it was last edited."""
    shown = []
    for i, (r, text, _) in enumerate(t.sent, 1):
        if r != room:
            continue
        edits = [e[2] for e in t.edits if e[0] == room and e[1] == f"$ev{i}"]
        shown.append(edits[-1] if edits else text)
    return shown


def test_two_parallel_subagents_and_a_nested_one_get_their_own_chats(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.wait_for(lambda: "both done" in t.texts(room))
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        names = [name for _, name, _ in t.created[1:]]
        assert names == ["Site fix › 1. Find the auth code", "Site fix › 2. Check the tests",
                         "Site fix › 2. Check the tests › 3. Read the failing test"]
        topics = [topic for _, _, topic in t.created[1:]]
        assert topics[0] == "Explore subagent of Site fix: Find the auth code"
        a, bb, c = (room_named(t, n) for n in names)
        shown = everything(t, a)
        assert shown[0].startswith("**Task from Claude** (Explore subagent of Site fix)") and "Look for the login code." in shown[0]
        assert any("→ Grep" in x for x in shown)
        assert "Found it in auth.py." in shown  # its own words, below its steps
        assert any("**Report**" in x and "auth.py:3" in x for x in shown)
        assert shown[-1].startswith("✓ Done in") and "1 tool" in shown[-1]
        # the failed one says so, and shows its nested subagent as a step
        shown_b = everything(t, bb)
        assert any("🤖 Explore: Read the failing test" in x for x in shown_b)
        assert shown_b[-1].startswith("✗ Failed after")
        assert any("→ Read" in x for x in everything(t, c)) and everything(t, c)[-1].startswith("✓ Done")
        # nothing there buzzes
        assert all(notice for r, _, notice in t.sent if r in (a, bb, c))
        # the parent chat is as before
        assert not any("Look for the login code." in x for x in t.texts(room))
        # it is all in state.json
        saved = json.loads(s.path.read_text())["subagent_rooms"]
        assert {r["room_id"] for r in saved} == {a, bb, c} and all(r["chat_room"] == room for r in saved)
        await b.shutdown()
    run(go())


def test_background_subagent_finishes_after_task_notification(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bgagent")
        await t.until(lambda: any(r.done for r in s.subrooms.values()) and not b.subchats.views)
        sub = next(iter(s.subrooms))
        shown = everything(t, sub)
        assert "in the background" in shown[0]
        assert any("→ Bash: `make" in x for x in shown)
        assert any("The build passed." in x for x in shown) and shown[-1].startswith("✓ Done")
        await b.shutdown()
    run(go())


def test_closing_the_chat_closes_its_subagent_chats(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        subs = list(s.subrooms)
        await b.on_message(room, OWNER, "!close")
        await t.until(lambda: not s.subrooms)
        assert all(r in t.archived for r in subs)  # marked closed: the auto-join helper leaves them for you
        assert all(any("Closed with **Site fix**" in x for x in t.texts(r)) for r in subs)
        assert json.loads(s.path.read_text())["subagent_rooms"] == []
        await b.shutdown()
    run(go())


def test_agents_close_closes_only_finished_ones(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        running = next(iter(s.subrooms.values()))
        running.done = False  # as if it were still working
        await b.on_message(room, OWNER, "!agents close")
        assert "Closing 2 subagent chats. 1 still running stays open." in t.texts(room)[-1]
        await t.until(lambda: list(s.subrooms) == [running.room_id])
        await b.on_message(room, OWNER, "!agents close")
        assert "No finished subagent chats to close. 1 still running stays open." in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_subagent_chats_are_view_only(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        sub = room_named(t, "Site fix › 1.")
        before = len(t.texts(room))
        await b.on_message(sub, OWNER, "please also check x")
        assert "only shows subagent 1 of **Site fix**" in t.texts(sub)[-1]
        await b.on_message(sub, "@stranger:x", "hello")  # not the owner: ignored
        assert "only shows" in t.texts(sub)[-1] and len(t.texts(room)) == before  # nothing reached Claude
        await b.on_media(sub, OWNER, "image", "/nowhere.png", "x.png", "image/png")
        assert "only shows subagent 1" in t.texts(sub)[-1]
        await b.on_message(sub, OWNER, "!close")
        await t.until(lambda: sub not in s.subrooms)
        assert sub in t.archived
        await b.shutdown()
    run(go())


def test_someone_else_in_a_subagent_chat_closes_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        sub = room_named(t, "Site fix › 1.")
        await b.on_stranger(sub, "@eve:x", "join")
        await t.until(lambda: sub not in s.subrooms)
        assert sub in t.left and "@eve:x joined" in t.texts(sub)[-1]
        other = room_named(t, "Site fix › 2. Check the tests")
        await b.on_owner_left(other)
        assert other not in s.subrooms and other in t.left
        assert not s.chats[room].closed  # the chat itself carries on
        await b.shutdown()
    run(go())


def test_switch_off_keeps_only_the_progress_lines(make_bridge, cfg):
    async def go():
        cfg.subagent_chats = False
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.wait_for(lambda: "both done" in t.texts(room))
        await asyncio.sleep(0.2)
        assert t.rooms == 1 and not s.subrooms
        await b.shutdown()
    run(go())


def test_subagent_chats_survive_a_restart(make_bridge, tmp_path, cfg):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        # One more is still running when wrong-number stops
        await b.on_message(room, OWNER, "hold")
        live = b.live[room]
        await t.until(lambda: live.session and live.session.busy)
        ev = agent_event("toolu_long", "long job")
        live.activity.feed(ev)
        b.subchats.feed(live, ev)
        await t.until(lambda: len(s.subrooms) == 4)
        first = room_named(t, "Site fix › 4. long job")
        await asyncio.sleep(0.2)
        assert not s.subrooms[first].done
        await b.shutdown()
        assert not State(s.path).subrooms[first].done  # stopping it at shutdown doesn't count as done

        state = State(s.path)
        assert set(state.subrooms) == set(s.subrooms)
        from conftest import FakeTransport

        t2 = FakeTransport()
        b2 = Bridge(cfg, state, t2)
        b2.subchats.restore()
        await t2.until(lambda: any("Stopped when wrong-number restarted" in x for x in t2.texts(first)))
        assert state.subrooms[first].done
        # Later the chat closes, and they close with it
        assert not any("Stopped when" in x for r in state.subrooms if r != first for x in t2.texts(r))
        await b2.on_message(state.lobby, OWNER, "close Site fix")
        await t2.until(lambda: not state.subrooms)
        assert len(t2.archived) >= 4
        await b2.shutdown()
    run(go())


def test_subagent_chats_of_a_chat_closed_while_stopped_are_closed_on_start(tmp_path, cfg):
    async def go():
        from conftest import FakeTransport

        path = tmp_path / "state.json"
        path.write_text(json.dumps({
            "lobby": "!lobby:test", "future_key": {"kept": 1},
            "chats": [{"room_id": "!c:test", "name": "Gone", "cwd": str(tmp_path), "closed": True}],
            "subagent_rooms": [{"room_id": "!s:test", "chat_room": "!c:test", "name": "Gone › 1. x", "done": True,
                                "later_field": 5}, {"broken": True}, "nonsense"],
        }))
        state = State(path)
        assert list(state.subrooms) == ["!s:test"]
        t = FakeTransport()
        b = Bridge(cfg, state, t)
        b.subchats.restore()
        await t.until(lambda: "!s:test" in t.archived)
        data = json.loads(path.read_text())
        assert data["subagent_rooms"] == [] and data["future_key"] == {"kept": 1}
        await b.shutdown()
    run(go())


def test_old_state_files_without_subagent_rooms_load(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"lobby": "!l:x", "chats": []}))
    state = State(path)
    assert state.subrooms == {}
    state.save()
    assert json.loads(path.read_text())["subagent_rooms"] == []


def test_room_names_fit_a_phone():
    assert subchats.room_name("Site fix", 2, "Find the auth code") == "Site fix › 2. Find the auth code"
    long = subchats.room_name("A very long chat name that goes on and on", 12, "Investigate why every test " * 4)
    assert len(long) <= subchats.NAME_MAX and long.startswith("A very long chat name that goes on…") and "› 12. Investigate" in long
    assert subchats.room_name("x\nevil", 1, "\x1bdesc") == "x evil › 1. desc"


def test_a_burst_of_subagents_is_paced(make_bridge, monkeypatch):
    """Five subagents at once: the writes to their chats are spaced out, never all at once."""
    monkeypatch.setattr(subchats, "PACE", 0.05)
    stamps = []

    async def go():
        b, t, s = make_bridge()
        real_send, real_create = t.send, t.create_room

        async def send(room_id, text, *, notice=False, reply_to=""):
            if room_id in s.subrooms:
                stamps.append(asyncio.get_running_loop().time())
            return await real_send(room_id, text, notice=notice, reply_to=reply_to)

        async def create(name, topic=""):
            if t.rooms:
                stamps.append(asyncio.get_running_loop().time())
            return await real_create(name, topic)

        t.send, t.create_room = send, create
        room = await chat(b, s)
        live = b._live(s.chats[room])
        for i in range(5):
            live.activity.feed({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"x{i}", "name": "Agent", "input": {"description": f"job {i}", "prompt": "p"}}]}})
            b.subchats.feed(live, {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"x{i}", "name": "Agent", "input": {"description": f"job {i}", "prompt": "p"}}]}})
        await t.until(lambda: len(stamps) >= 10)
        gaps = [b2 - a for a, b2 in zip(stamps, stamps[1:])]
        assert min(gaps) >= 0.04
        await b.shutdown()
    run(go())


def test_the_log_path_is_shown_as_it_is():
    activity = Activity()
    activity.feed(agent_event("a1"))
    agent = activity.find(1)
    agent.status, agent.output_file = "completed", "/tmp/my_logs/agent`1`_out.log"
    for text in (subchats.finished_line(agent), activity.agent_detail(1)[0]):
        assert text.endswith("``/tmp/my_logs/agent`1`_out.log``")


def test_reports_lose_the_hand_back_frame():
    framed = ("<tools-used-before-summary>Read</tools-used-before-summary>\n  \n"
              "[Subagent hand-back] The text below is the final report. The report follows:\n"
              "  The secret word is **pineapple**.\n  \n  - one\n")
    assert subchats.readable_report(framed) == "The secret word is **pineapple**.\n\n- one"
    assert subchats.readable_report("  plain report ") == "plain report"


def agent_event(aid, description="d"):
    return {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
        {"type": "tool_use", "id": aid, "name": "Agent", "input": {"description": description, "subagent_type": "Explore", "prompt": "p"}}]}}


def test_a_report_cut_short_in_a_code_block_stays_code(make_bridge):
    view = subchats.View("!c", None, "n", "t", 1, 0)
    long = "Report\n\n```python\n" + "# load the settings\nself.__init__()\n\n" * 1000 + "```\nend"
    assert len(long) > subchats.MAX_SHOWN
    view.say(long, save_as="subagent-report.md")
    assert view.items[-1].save == long and len(view.items) > 1
    for item in view.items:
        out = render.to_html(item.text + "\n\n[Cut short here.]")
        assert "<h1>" not in out and "<strong>" not in out and "Cut short" in out.split("</pre>")[-1]
    view.items.clear()
    view.say("```\nx\n```\nshort", save_as="subagent-report.md")
    assert [i.text for i in view.items] == ["```\nx\n```\nshort"]


def test_nothing_is_written_after_shutdown(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hold")
        live = b.live[room]
        await t.until(lambda: live.session and live.session.busy)
        b.subchats._kick = lambda: None  # no worker yet: the view waits for its room
        ev = agent_event("toolu_x")
        live.activity.feed(ev)
        b.subchats.feed(live, ev)
        del b.subchats._kick
        await b.shutdown()
        await asyncio.sleep(0.2)
        assert b.subchats._worker is None or b.subchats._worker.done()
        assert len(t.created) == 1  # only the chat itself
    run(go())


def test_finished_but_unposted_is_not_called_stopped_after_a_restart(make_bridge, cfg):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        ev = agent_event("toolu_y")
        live.activity.feed(ev)
        b.subchats.feed(live, ev)
        await t.until(lambda: s.subrooms)
        b.subchats.shutdown()  # the worker stops before the end is posted
        agent = live.activity.agents["toolu_y"]
        agent.status = "completed"
        b.subchats._finish(b.subchats.views["toolu_y"])
        assert next(iter(s.subrooms.values())).done  # saved when it ended, not when posted
        from conftest import FakeTransport

        state = State(s.path)
        t2 = FakeTransport()
        b2 = Bridge(cfg, state, t2)
        b2.subchats.restore()
        await asyncio.sleep(0.2)
        assert not any("Stopped when wrong-number restarted" in x for x in t2.texts())
        await b.shutdown()
        await b2.shutdown()
    run(go())


def test_a_failed_leave_keeps_the_room_and_tries_again(make_bridge, monkeypatch):
    monkeypatch.setattr(subchats, "LEAVE_RETRY", 0.05)

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        sub = room_named(t, "Site fix › 1.")
        real = t.leave
        fails = {"n": 0}

        async def leave(room_id, reason=""):
            if room_id == sub and fails["n"] < 1:
                fails["n"] += 1
                raise RuntimeError("server said no")
            await real(room_id, reason)

        t.leave = leave
        await b.on_message(sub, OWNER, "!close")
        await t.until(lambda: fails["n"] == 1)
        assert sub in s.subrooms  # kept while the bot is still in it
        await t.until(lambda: sub not in s.subrooms)
        assert sub in t.archived
        await b.shutdown()
    run(go())


def test_agents_shows_the_numbers_agent_n_uses_when_some_are_dropped():
    activity = Activity()
    activity.feed({"type": "system", "subtype": "task_started", "task_id": "dev", "task_type": "local_bash",
                   "description": "dev server"})
    for i in range(55):  # past the 50 the list keeps; the last one is still running
        activity.feed(agent_event(f"a{i}", f"job {i}"))
        if i < 54:
            activity.feed({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"a{i}", "content": "ok"}]}})
    shown = render.to_html(activity.agent_list())
    assert "<ol" not in shown and "<li>" not in shown  # an app would number a list itself
    rows = re.findall(r"^(?:<p>)?(\d+)\. (?:🤖 Explore|⚙ background command): (.*?) [⏳✓]", shown, re.M)
    assert len(rows) == 51 and rows[0] == ("1", "dev server") and rows[-1] == ("56", "job 54")
    assert all(activity.find(int(number)).description == what for number, what in rows)


def test_numbers_stay_stable_and_go_on_after_a_restart(make_bridge, cfg):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        for i in range(55):  # past the 50 the list keeps
            ev = agent_event(f"a{i}", f"job {i}")
            live.activity.feed(ev)
            live.activity.feed({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"a{i}", "content": "ok"}]}})  # finished: may be dropped
        assert live.activity.number_of(live.activity.agents["a54"]) == 55
        assert live.activity.agent_detail(55)[0].startswith("**55. Explore: job 54**")
        assert live.activity.agent_detail(1) is None  # dropped from the list
        assert "55. 🤖 Explore: job 54" in render.to_html(live.activity.agent_list())
        await b.on_message(room, OWNER, "agents2")  # numbering goes on from 55
        await t.until(lambda: len(s.subrooms) == 3)
        assert any(name == "Site fix › 56. Find the auth code" for _, name, _ in t.created)
        assert s.chats[room].subagents == 58
        await b.shutdown()
        state = State(s.path)
        assert state.chats[room].subagents == 58
        from conftest import FakeTransport

        b2 = Bridge(cfg, state, FakeTransport())
        assert b2._live(state.chats[room]).activity.count == 58
        await b2.shutdown()
    run(go())


def test_agents_close_doesnt_count_rooms_already_closing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        b.subchats._kick = lambda: None  # hold the queue
        assert b.subchats.close_finished(room) == (3, 0, 0)
        assert b.subchats.close_finished(room) == (0, 0, 0)
        del b.subchats._kick
        b.subchats._kick()
        await t.until(lambda: not s.subrooms)
        await b.shutdown()
    run(go())


def test_someone_else_joining_keeps_the_room_until_the_bot_is_out(make_bridge, monkeypatch, cfg):
    monkeypatch.setattr(subchats, "LEAVE_RETRY", 0.05)

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and not b.subchats.views)
        sub = room_named(t, "Site fix › 1.")
        real = t.leave

        async def no(room_id, reason=""):
            raise RuntimeError("no")

        t.leave = no
        await b.on_stranger(sub, "@x:evil", "join")  # doesn't raise
        await t.until(lambda: sub in b.subchats._tries)
        assert sub in s.subrooms and s.subrooms[sub].closing
        # a restart meanwhile: leaving is tried again
        b.subchats.shutdown()
        from conftest import FakeTransport

        state = State(s.path)
        assert state.subrooms[sub].closing
        t2 = FakeTransport()
        b2 = Bridge(cfg, state, t2)
        b2.subchats.restore()
        await t2.until(lambda: sub not in state.subrooms)
        assert sub in t2.archived and not t2.texts(sub)  # no second note
        t.leave = real
        await b.shutdown()
        await b2.shutdown()
    run(go())


def test_agents_close_doesnt_repeat_for_a_room_waiting_to_be_left(make_bridge, monkeypatch):
    monkeypatch.setattr(subchats, "LEAVE_RETRY", 0.3)

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and not b.subchats.views)
        sub = room_named(t, "Site fix › 1.")

        async def no(room_id, reason=""):
            raise RuntimeError("no")

        t.leave = no
        await b.on_message(room, OWNER, "!agents close")
        await t.until(lambda: sub in b.subchats._tries)
        await b.on_message(room, OWNER, "!agents close")
        assert "No finished subagent chats to close." in t.texts(room)[-1]
        assert sum("Closed with `!agents close`" in x for x in t.texts(sub)) == 1
        await b.shutdown()
    run(go())


def test_agents_close_says_which_are_still_posting(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        ev = agent_event("toolu_p")
        live.activity.feed(ev)
        b.subchats.feed(live, ev)
        await t.until(lambda: s.subrooms)
        b.subchats._kick = lambda: None  # hold the queue
        live.activity.agents["toolu_p"].status = "completed"
        b.subchats._finish(b.subchats.views["toolu_p"])
        await b.on_message(room, OWNER, "!agents close")
        assert "1 finished but still posting its report stays open for now." in t.texts(room)[-1]
        del b.subchats._kick
        await b.shutdown()
    run(go())
