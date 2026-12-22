"""`!steps off` hides the messages with Claude's steps in one chat, until `!steps on` or for a while."""
import asyncio
import json
import time

import pytest

from wrong_number.config import State
from wrong_number.mirror import Mirrors
from wrong_number.notifying import parse_span

OWNER = "@me:test"


@pytest.mark.parametrize("text, seconds", [
    ("30m", 1800), ("2h", 7200), ("2 hours", 7200), ("1.5 h", 5400), ("3d", 259200), ("1 week", 604800),
    ("0m", None), ("30", None), ("soon", None), ("99999d", None), ("2hx", None)])
def test_lengths_of_time(text, seconds):
    assert parse_span(text) == seconds


async def chat(b, s, name="c"):
    before = set(s.chats)
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return (set(s.chats) - before).pop()


def steps(t, room):
    return [x for r, x, _ in t.sent if r == room and x.startswith("→")] + [e[2] for e in t.edits
                                                                           if e[0] == room and "→" in e[2]]


async def turn(b, t, room, text):
    await b.on_message(room, OWNER, text)
    await t.until(lambda: b.live[room].session and b.live[room].session.busy)
    await t.until(lambda: not b.live[room].session.busy)
    await asyncio.sleep(0.2)


def test_hidden_in_one_chat_until_shown_again(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room, other = await chat(b, s, "c"), await chat(b, s, "d")
        await b.on_message(room, OWNER, "!steps off")
        assert "until" not in t.texts(room)[-1] and "`!steps on`" in t.texts(room)[-1]
        assert State(s.path).chats[room].steps == "off"
        await turn(b, t, room, "tools")
        assert steps(t, room) == [] and any(x.startswith("✓ Done") for x in t.texts(room))
        await turn(b, t, other, "tools")
        assert steps(t, other)
        await b.on_message(room, OWNER, "!status")
        assert "steps are hidden here" in t.texts(room)[-1]
        await b.on_message(s.lobby, OWNER, "status")
        assert t.texts(s.lobby)[-1].count("steps hidden") == 1
        await b.on_message(room, OWNER, "ask")  # a question still comes
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "yes")
        await t.until(lambda: not b.live[room].session.busy)
        await b.on_message(room, OWNER, "!steps on")
        await turn(b, t, room, "tools")
        assert steps(t, room)
        await b.shutdown()
    asyncio.run(go())


def test_for_a_while_and_what_it_doesnt_understand(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        for words in ("!steps off for 2 hours", "!steps hide 2h"):
            await b.on_message(room, OWNER, words)
            assert "hidden here until " in t.texts(room)[-1]
        c = s.chats[room]
        assert 7100 < c.steps_end - time.time() <= 7200 and not b.shows_steps(c)
        for words in ("!steps off soon", "!steps maybe"):
            await b.on_message(room, OWNER, words)
            assert t.texts(room)[-1].startswith("Use `!steps off`") and not b.shows_steps(c)
        now = time.time()
        monkeypatch.setattr("wrong_number.notifying.time.time", lambda: now + 7300)
        assert b.shows_steps(c) and b.steps_line(c) == ""
        await b.shutdown()
    asyncio.run(go())


def test_steps_can_be_shown_in_one_chat_when_the_config_hides_them(make_bridge, cfg):
    cfg.show_tools = False

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!steps on")
        await turn(b, t, room, "tools")
        assert steps(t, room)
        await b.shutdown()
    asyncio.run(go())


def test_hiding_them_in_the_middle_of_a_turn(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].progress_event)
        await b.on_message(room, OWNER, "!steps off")
        await b.on_message(room, OWNER, "release")
        await t.wait_for(lambda: "held done" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await asyncio.sleep(0.2)
        assert len([x for x in t.texts(room) if x.startswith("→")]) == 1  # the one that was up, and nothing after it
        assert not b.live[room].progress_event and not any("✓ Done" in x for x in t.texts(room))
        await b.shutdown()
    asyncio.run(go())


def test_mirror_chats_too(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        site = tmp_path / "site"
        site.mkdir()
        folder = tmp_path / "projects" / "".join(c if c.isalnum() else "-" for c in str(site))
        folder.mkdir(parents=True)
        path = folder / "sid-1.jsonl"
        path.write_text("")
        m = b.mirrors = Mirrors(b, ["claude"], projects=tmp_path / "projects")

        async def listing():
            return [{"sessionId": "sid-1", "cwd": str(site), "name": "site", "kind": "interactive", "pid": 1}]
        m.list_sessions = listing
        await m.poll()
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        await b.on_message(room, OWNER, "!steps off 1d")
        assert "hidden here until" in t.texts(room)[-1]
        with path.open("a") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}, {"type": "text", "text": "Found."}]}}) + "\n")
        await m.poll()
        assert "Found." in t.texts(room) and not steps(t, room)
    asyncio.run(go())
