"""/btw side questions: a control request, answered as a reply, never an answer to a waiting question."""
import asyncio

import pytest

from wrong_number import core, subchats
from wrong_number.config import Mirror
from wrong_number.mirror import Mirrors

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def answers(t, room):
    return [x for x in t.texts(room) if x.startswith("💬 **Side answer**")]


def test_btw_in_an_idle_chat_is_answered_as_a_reply(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await b.on_message(room, OWNER, "/btw what is the secret word?", event_id="$q1")
        await t.wait_for(lambda: answers(t, room))
        assert "side:what is the secret word?|history:0" in answers(t, room)[0]
        assert t.replies[-1][0] == room and t.replies[-1][2] == "$q1"
        # the next one carries the first as history, and !btw works too
        await b.on_message(room, OWNER, "!btw and again?", event_id="$q2")
        await t.wait_for(lambda: len(answers(t, room)) == 2)
        assert "side:and again?|history:1" in answers(t, room)[1]
        # nothing went to Claude as a message
        assert not any("echo:/btw" in x or "echo:!btw" in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_btw_mid_turn_does_not_stop_or_join_the_turn(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_message(room, OWNER, "/btw quick one", event_id="$q")
        await t.wait_for(lambda: answers(t, room))
        assert b.live[room].session.busy  # the turn carries on
        await b.on_message(room, OWNER, "release")
        await t.wait_for(lambda: "held done" in t.texts(room))
        await b.shutdown()
    run(go())


def test_btw_never_answers_a_waiting_permission_question(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "/btw yes", event_id="$q")
        await t.wait_for(lambda: answers(t, room))
        assert "side:yes" in answers(t, room)[0]
        assert b.live[room].waiting  # still waiting for a real answer
        assert b.live[room].prompt_buried  # an answer below it means a typed yes asks the question again first
        await b.on_reaction(room, OWNER, b.live[room].prompt_event, "👎")
        await t.wait_for(lambda: any(x.startswith("deny:") for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_btw_errors_are_said_plainly(make_bridge, monkeypatch):
    monkeypatch.setattr(core, "BTW_TIMEOUT", 0.5)

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "/btw fail now")
        await t.wait_for(lambda: any("couldn't answer that side question: it broke" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "/btw busy")
        await t.wait_for(lambda: any("still answering another side question" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "/btw null")
        await t.wait_for(lambda: any("gave no answer" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "/btw silent")
        await t.wait_for(lambda: any("No side answer came within" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "/btw")
        await t.wait_for(lambda: any("Ask it like `/btw" in x for x in t.texts(room)))
        assert not b.live[room].btw  # failures aren't passed on as history
        # the chat still works
        await b.on_message(room, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(room))
        await b.shutdown()
    run(go())


def test_btw_wakes_a_sleeping_chat(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await b._stop_session(b.live[room])  # asleep
        assert b.live[room].session is None
        await b.on_message(room, OWNER, "/btw still there?")
        await t.wait_for(lambda: answers(t, room))
        assert b.live[room].session and b.live[room].session.running and b.live[room].session.resume
        await b.shutdown()
    run(go())


def test_btw_after_fresh_starts_with_no_history(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        for n in ("one", "two"):
            await b.on_message(room, OWNER, f"/btw {n}")
            await t.wait_for(lambda n=n: any(f"side:{n}" in x for x in answers(t, room)))
        assert "side:two|history:1" in answers(t, room)[-1]
        await b.on_message(room, OWNER, "!fresh")
        await b.on_message(room, OWNER, "/btw three")
        await t.wait_for(lambda: any("side:three" in x for x in answers(t, room)))
        assert "side:three|history:0" in answers(t, room)[-1]
        await b.shutdown()
    run(go())


def test_a_side_answer_from_before_fresh_isnt_passed_on_after_it(make_bridge):
    """The answer comes at the very moment the conversation ends."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        live = b.live[room]
        asked, answered = asyncio.Event(), asyncio.Event()

        async def slow(question, history=None, timeout=90):
            asked.set()
            await answered.wait()
            return "late answer"
        live.session.side_question = slow
        await b.on_message(room, OWNER, "/btw what was it called?")
        await asked.wait()
        await b.on_message(room, OWNER, "!fresh")
        answered.set()
        await t.wait_for(lambda: any("late answer" in x for x in answers(t, room)))
        await b.on_message(room, OWNER, "/btw next")
        await t.wait_for(lambda: any("side:next" in x for x in answers(t, room)))
        assert "side:next|history:0" in answers(t, room)[-1]
        await b.shutdown()
    run(go())


def test_btw_in_a_subagent_chat_asks_the_parent_about_it(make_bridge, monkeypatch):
    monkeypatch.setattr(subchats, "PACE", 0.01)
    monkeypatch.setattr(subchats, "CREATE_GAP", 0.01)

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s, "Site fix")
        await b.on_message(room, OWNER, "agents2")
        await t.until(lambda: len(s.subrooms) == 3 and all(r.done for r in s.subrooms.values()) and not b.subchats.views)
        sub = next(r for r, name, _ in t.created if name == "Site fix › 2. Check the tests")
        await b.on_message(sub, OWNER, "/btw why did it fail?", event_id="$s")
        await t.wait_for(lambda: answers(t, sub))
        text = answers(t, sub)[0]
        assert 'about your subagent 2, general-purpose: "Check the tests"' in text
        assert "why did it fail?" in text and t.replies[-1][2] == "$s"
        assert not answers(t, room)  # answered where it was asked
        await b.shutdown()
    run(go())


def test_btw_in_a_mirror_chat_is_refused(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.mirrors = Mirrors(b, ["claude"], projects=tmp_path / "p", sessions=tmp_path / "s")
        s.mirrors["sid"] = Mirror(session_id="sid", room_id="!m:test", name="🖥 x", cwd=str(tmp_path))
        await b.on_message("!m:test", OWNER, "/btw what now?")
        assert "can't reach a session running on the computer" in t.texts("!m:test")[-1]
        await b.shutdown()
    run(go())


@pytest.mark.parametrize("text,want", [("/btw x", "x"), ("!BTW  y z", "y z"), ("/btwx", None), ("say /btw", None)])
def test_btw_parsing(text, want):
    from wrong_number.render import btw_question

    assert btw_question(text) == want
