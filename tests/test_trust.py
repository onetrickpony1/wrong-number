"""!trust: permission prompts allowed by themselves for a while, with exceptions and a record."""
import asyncio
import time

import pytest

from wrong_number import trust
from wrong_number.trust import needs_asking, parse_minutes

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


@pytest.mark.parametrize("args, minutes", [
    ([], 10), (["10m"], 10), (["30"], 30), (["1h"], 60), (["2", "hours"], 120), (["90min"], 90),
    (["0.5h"], 30), (["off"], 0), (["0"], 0), (["soon"], None), (["-5"], None),
])
def test_durations(args, minutes):
    assert parse_minutes(args) == minutes


def test_what_is_never_trusted():
    assert not needs_asking("Bash", {"command": "ls -la"})
    assert not needs_asking("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b"}, cwd="/x")
    assert needs_asking("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b"})  # no folder known
    assert not needs_asking("mcp__thing__do", {"x": 1})
    assert needs_asking("ExitPlanMode", {"plan": "p"})
    assert needs_asking("AskUserQuestion", {"questions": []})
    assert needs_asking("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})
    assert needs_asking("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b", "replace_all": True})
    assert needs_asking("MultiEdit", {"file_path": "/x/a.py", "edits": [{"old_string": "a", "new_string": "b", "replace_all": True}]})
    assert needs_asking("Write", {"file_path": "/x/../etc/passwd", "content": "x"})
    assert needs_asking("Bash", {"command": "echo hi‮"})  # hidden characters
    assert needs_asking("Bash", {"command": "ls" + " " * 60 + "; rm -rf x"})  # padded
    assert needs_asking("Bash", {"command": "ls\n\n\n\n\nrm x"})
    # run_in_background is shown without a warning, so it can be trusted
    assert not needs_asking("Bash", {"command": "sleep 1", "run_in_background": True})


def test_trust_allows_prompts_and_posts_a_record(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 10m")
        assert "Trusted for 10 minutes, until" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        record = [(x, notice) for r, x, notice in t.sent if r == room and "trusted until" in x]
        assert len(record) == 1
        text, notice = record[0]
        assert notice and "rm x" in text and "→ Allowed (trusted until" in text and "Tap 👍" not in text
        assert not t.reactions  # nothing to tap: it wasn't asked
        await b.shutdown()
    run(go())


def test_trusted_chat_still_asks_for_plans_questions_and_warnings(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust")
        live = b.live[room]
        for name, tool_input in [("ExitPlanMode", {"plan": "do it"}),
                                 ("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})]:
            task = asyncio.create_task(b._ask_permission(live, name, tool_input))
            await t.until(lambda: live.waiting)
            assert "Tap 👍" in t.texts(room)[-1]
            live.reply.set_result("no")
            assert not (await task).allow
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: any("Which colour?" in x for x in t.texts(room)))
        assert b.live[room].waiting
        await b.shutdown()
    run(go())


def test_trust_off_and_running_out(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 5")
        await b.on_message(room, OWNER, "!status")
        assert "Trusted: permission prompts are allowed by themselves for 5 minutes more" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!help")
        assert "`!trust off` ends it." in t.texts(room)[-1] and "Trusted:" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!trust off")
        assert t.texts(room)[-1].startswith("Trust is off.")
        assert not b.trust.active(room)
        await b.on_message(room, OWNER, "!status")
        assert "Trusted" not in t.texts(room)[-1]
        # running out by itself, with a note
        b.trust.tick = 0.02
        await b.on_message(room, OWNER, "!trust 1")
        b.trust.until[room] = time.time() + 0.05
        await t.wait_for(lambda: "Trust ran out. Permission prompts are asked again." in t.texts(room))
        assert not b.trust.active(room)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x and "Tap 👍" in x for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_trust_is_capped_per_chat_and_owner_only(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, "@stranger:x", "!trust 1h")
        assert not b.trust.active(room)
        await b.on_message(room, OWNER, "!trust 5h")
        assert "longer than 2 hours" in t.texts(room)[-1]
        assert 7100 < b.trust.active(room) - time.time() <= 7200
        await b.on_message(room, OWNER, "!trust whenever")
        assert "Use `!trust 10m`" in t.texts(room)[-1]
        await b.on_message(s.lobby, OWNER, "new other")
        assert not b.trust.active("!room2:test")  # only the chat it was set in
        await b.on_message(room, OWNER, "!close")
        assert not b.trust.active(room) and not b.trust._timers
        await b.shutdown()
    run(go())


def test_trust_is_not_saved(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 30")
        await b.shutdown()
        assert "until" not in (tmp_path / "state.json").read_text()
        b2, t2, s2 = make_bridge()
        assert not b2.trust.active(room)
    run(go())


def test_left_text():
    assert trust.left(60) == "1 minute"
    assert trust.left(600) == "10 minutes"
    assert trust.left(5400) == "1 hour 30 minutes"
    assert trust.left(7200) == "2 hours"
