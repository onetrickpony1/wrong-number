"""Matrix polls: Claude votes in yours, and Claude's questions come as a poll you can vote in."""
import asyncio

from wrong_number import polls
from wrong_number.polls import Poll

OWNER = "@me:test"

UNSTABLE = {
    "org.matrix.msc3381.poll.start": {
        "question": {"org.matrix.msc1767.text": "Which colour?"},
        "kind": "org.matrix.msc3381.poll.disclosed", "max_selections": 1,
        "answers": [{"id": "a1", "org.matrix.msc1767.text": "Red"}, {"id": "a2", "org.matrix.msc1767.text": "Blue"}],
    },
    "org.matrix.msc1767.text": "Which colour?\n1. Red\n2. Blue",
}
STABLE = {
    "m.poll": {
        "question": {"m.text": [{"body": "Lunch?"}]}, "kind": "m.disclosed", "max_selections": 2,
        "answers": [{"m.id": "x", "m.text": [{"body": "Soup"}]}, {"m.id": "y", "m.text": [{"body": "Bread"}]},
                    {"m.id": "z", "m.text": [{"mimetype": "text/html", "body": "<b>Tea</b>"}, {"body": "Tea"}]}],
    },
}


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def test_poll_starts_are_read_in_both_forms():
    p = polls.parse_start("org.matrix.msc3381.poll.start", UNSTABLE, "$p")
    assert p.question == "Which colour?" and p.answers == [("a1", "Red"), ("a2", "Blue")] and p.unstable
    q = polls.parse_start("m.poll.start", STABLE, "$q")
    assert q.question == "Lunch?" and q.answers[2] == ("z", "Tea") and q.max_selections == 2 and not q.unstable
    assert polls.parse_start("m.poll.start", {"m.poll": {"question": {}}}) is None
    assert polls.parse_start("m.room.message", UNSTABLE) is None
    text = polls.for_claude(q)
    assert "Poll: Lunch?" in text and "3. Tea" in text and "up to 2 numbers" in text


def test_poll_responses_are_read_in_both_forms():
    rel = {"m.relates_to": {"rel_type": "m.reference", "event_id": "$p"}}
    assert polls.parse_response("org.matrix.msc3381.poll.response",
                                {"org.matrix.msc3381.poll.response": {"answers": ["2"]}, **rel}) == ("$p", ["2"])
    assert polls.parse_response("m.poll.response", {"m.selections": ["1"], **rel}) == ("$p", ["1"])
    assert polls.parse_response("m.poll.response", {"m.selections": ["1"]}) is None


def test_votes_are_read_strictly():
    p = Poll("$p", "Which?", [("a", "Red"), ("b", "Blue"), ("c", "Green")], max_selections=2)
    assert polls.parse_vote("2", p) == ([2], "")
    assert polls.parse_vote("**2**", p) == ([2], "")
    assert polls.parse_vote("2. Blue", p) == ([2], "")
    assert polls.parse_vote("1, 3", p) == ([1, 3], "")
    assert polls.parse_vote("2 - it is calm\nAlso nice.", p) == ([2], "it is calm\nAlso nice.")
    assert polls.parse_vote("Answer: 3", p) == ([3], "")
    assert polls.parse_vote("2. Blue, because it is calm", p) == ([2], "because it is calm")
    assert polls.parse_vote("3 files changed", p) is None  # a sentence, not a vote
    assert polls.parse_vote("4", p) is None and polls.parse_vote("1, 1", p) is None
    assert polls.parse_vote("1, 2, 3", p) is None  # more than max_selections
    assert polls.parse_vote("I can't pick.", p) is None


def test_claude_votes_in_your_poll(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        poll = polls.parse_start("org.matrix.msc3381.poll.start",
                                 {**UNSTABLE, "org.matrix.msc3381.poll.start": {**UNSTABLE["org.matrix.msc3381.poll.start"],
                                                                                "question": {"org.matrix.msc1767.text": "pick2"}}}, "$poll")
        await b.on_poll(room, OWNER, poll)
        await t.wait_for(lambda: t.votes)
        assert t.votes == [(room, "$poll", ["a2"], True)]
        await t.until(lambda: not b.live[room].session.busy)
        assert not any("pick2" in x or x == "2" for x in t.texts(room))  # the vote alone, no text
        await b.shutdown()
    run(go())


def test_a_reason_comes_as_a_reply_to_the_poll(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        poll = Poll("$poll", "reason", [("x", "Soup"), ("y", "Bread")])
        await b.on_poll(room, OWNER, poll)
        await t.wait_for(lambda: t.votes and t.replies)
        assert t.votes[0][2] == ["x"] and t.votes[0][3] is False
        assert "it is the cheapest\nAnd quick." in t.texts(room) and t.replies[-1][2] == "$poll"
        await b.shutdown()
    run(go())


def test_no_valid_pick_is_posted_as_a_reply_to_the_poll(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_poll(room, OWNER, Poll("$poll", "words", [("x", "Soup"), ("y", "Bread")]))
        await t.wait_for(lambda: "I can't choose." in t.texts(room))
        assert not t.votes and t.replies[-1][2] == "$poll"
        await t.until(lambda: not b.live[room].session.busy)
        assert not b.live[room].polls  # the turn ended: nothing waits for a vote
        await b.on_message(room, OWNER, "1")
        await t.wait_for(lambda: "echo:1" in t.texts(room))  # a later reply is normal again
        assert not t.votes
        await b.shutdown()
    run(go())


def test_polls_from_others_and_in_the_lobby(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_poll(room, "@eve:x", Poll("$p", "pick2", [("a", "A"), ("b", "B")]))
        await b.on_poll(s.lobby, OWNER, Poll("$p", "pick2", [("a", "A"), ("b", "B")]))
        assert "Post polls in a chat" in t.texts(s.lobby)[-1]
        await asyncio.sleep(0.2)
        assert not t.votes and room not in b.live
        await b.shutdown()
    run(go())


def test_claudes_question_comes_as_a_poll_and_a_vote_answers_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: t.polls)
        assert t.polls[0] == (room, "Which colour?", ["Red", "Blue"])
        live = b.live[room]
        await b.on_poll_vote(room, "@eve:x", "$poll1", ["2"])  # not you
        await b.on_poll_vote(room, OWNER, "$other", ["2"])  # another poll
        assert live.waiting
        await b.on_poll_vote(room, OWNER, "$poll1", ["2"])
        await t.wait_for(lambda: "answer:Blue" in t.texts(room))
        await t.until(lambda: t.ended)
        assert t.ended == [(room, "$poll1")] and not live.prompt_poll
        await b.shutdown()
    run(go())


def test_a_poll_shows_claudes_words_without_escapes(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        asked = asyncio.create_task(b._ask_permission(live, "AskUserQuestion", {"questions": [{
            "question": "Keep my_module.py?", "options": [{"label": "keep_it"}, {"label": "[drop] it"}]}]}))
        await t.wait_for(lambda: t.polls)
        assert t.polls[0] == (room, "Keep my_module.py?", ["keep_it", "[drop] it"])
        await b.on_poll_vote(room, OWNER, "$poll1", ["1"])
        assert (await asked).updated_input["answers"] == {"Keep my_module.py?": "keep_it"}
        await b.shutdown()
    run(go())


def test_a_typed_answer_ends_the_question_poll(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: t.polls)
        await b.on_message(room, OWNER, "1")
        await t.wait_for(lambda: "answer:Red" in t.texts(room))
        await t.until(lambda: t.ended)
        await b.on_poll_vote(room, OWNER, "$poll1", ["2"])  # too late: nothing waits
        await b.shutdown()
    run(go())


def test_question_polls_switch_off(make_bridge, cfg):
    async def go():
        cfg.question_polls = False
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: any("Which colour?" in x for x in t.texts(room)))
        await asyncio.sleep(0.1)
        assert not t.polls and t.reactions  # the number reactions as before
        await b.on_message(room, OWNER, "2")
        await t.wait_for(lambda: "answer:Blue" in t.texts(room))
        await b.shutdown()
    run(go())


def test_things_the_bridge_cant_read_are_said(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_unreadable(room, OWNER, "stickers")
        assert "I can't read stickers yet" in t.texts(room)[-1]
        n = len(t.sent)
        await b.on_unreadable(room, "@eve:x", "stickers")
        await b.on_unreadable("!unknown:x", OWNER, "stickers")
        assert len(t.sent) == n
        await b.shutdown()
    run(go())


def test_matrix_side_marks_read_and_routes(cfg, tmp_path):
    import nio

    from wrong_number.config import State
    from wrong_number.matrix import MatrixTransport

    calls = []

    class Rec:
        def __getattr__(self, name):
            async def f(*a, **k):
                calls.append((name, a))
            return f

    tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
    tr.bridge = Rec()

    async def read(room, event_id):
        calls.append(("read", (room, event_id)))

    tr.mark_read = read
    room = nio.MatrixRoom("!r:test", cfg.user_id)

    def ev(kind, content, sender=OWNER, **extra):
        return nio.Event.parse_event({"type": kind, "event_id": "$e", "sender": sender, "origin_server_ts": 1,
                                      "content": content, **extra})

    async def go():
        await tr._on_owner_other(room, ev("org.matrix.msc3381.poll.start", UNSTABLE))
        assert calls[0] == ("read", ("!r:test", "$e")) and calls[1][0] == "on_poll"
        calls.clear()
        await tr._on_owner_other(room, ev("m.poll.response", {"m.selections": ["1"],
                                                               "m.relates_to": {"rel_type": "m.reference", "event_id": "$p"}}))
        assert calls[1] == ("on_poll_vote", ("!r:test", OWNER, "$p", ["1"]))
        calls.clear()
        await tr._on_owner_other(room, ev("org.matrix.msc3381.poll.end", {"m.relates_to": {"rel_type": "m.reference", "event_id": "$p"}}))
        assert [c[0] for c in calls] == ["read"]  # ended: read, nothing said
        calls.clear()
        await tr._on_owner_other(room, ev("m.sticker", {"body": "cat", "url": "mxc://x/y", "info": {}}))
        assert calls[-1] == ("on_unreadable", ("!r:test", OWNER, "stickers"))
        calls.clear()
        await tr._on_owner_other(room, ev("m.room.message", {"msgtype": "m.location", "body": "here", "geo_uri": "geo:1,2"}))
        assert calls[-1] == ("on_unreadable", ("!r:test", OWNER, "locations"))
        calls.clear()
        await tr._on_owner_other(room, ev("m.room.message", {"msgtype": "m.emote", "body": "waves"}))
        assert calls[-1][0] == "on_message" and calls[-1][1][2] == "* waves"
        calls.clear()
        await tr._on_owner_other(room, ev("m.poll.start", STABLE, sender="@eve:x"))
        await tr._on_owner_other(room, ev("m.call.candidates", {}))
        await tr._on_owner_other(room, ev("m.room.topic", {"topic": "x"}, state_key=""))
        assert calls == []
    run(go())


def test_text_from_before_the_cli_took_the_poll_is_not_a_vote(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "numbered")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_poll(room, OWNER, polls.parse_start(polls.START[1], UNSTABLE, "$poll"))
        await t.wait_for(lambda: "1. I ran the tests\n2. They pass" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy, timeout=15)
        assert t.votes == []
        assert not any(r[2] == "$poll" and "I ran the tests" in t.sent[int(r[1][3:]) - 1][1] for r in t.replies)
        await b.shutdown()
    run(go())


def test_only_the_first_text_after_the_poll_is_read_for_the_vote(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        poll = Poll("$poll", "q", [("a", "A"), ("b", "B")], taken=True)
        live.polls.append(poll)
        assert await b._poll_reply(live, "Let me think.")
        assert t.replies[-1][2] == "$poll" and not live.polls
        assert not t.votes  # a later "2" in the turn goes out as a normal message (the text handler checks live.polls)
        await b.shutdown()
    run(go())


def test_a_crash_or_stop_forgets_the_poll(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "sleepcrash")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_poll(room, OWNER, polls.parse_start(polls.START[1], UNSTABLE, "$poll"))
        await t.wait_for(lambda: any("Claude stopped" in x for x in t.texts(room)), timeout=15)
        assert not b.live[room].polls
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: any("echo:hello" in x for x in t.texts(room)), timeout=15)
        assert not any(r[2] == "$poll" for r in t.replies)
        live = b.live[room]
        live.polls.append(Poll("$p2", "q", [("a", "A")]))
        await b._stop_session(live)
        assert not live.polls
        await b.shutdown()
    run(go())


def test_bad_polls_are_refused_not_crashed():
    assert polls.parse_start(polls.START[1], {polls.START[1]: {"question": {"org.matrix.msc1767.text": "Q"}, "answers": 5}}) is None
    p = polls.parse_start(polls.START[1], {polls.START[1]: {
        "question": {"org.matrix.msc1767.text": "Q"}, "max_selections": float("inf"),
        "answers": [{"id": "a", "org.matrix.msc1767.text": "A"}, {"id": "a", "org.matrix.msc1767.text": "dup"},
                    {"id": "b", "org.matrix.msc1767.text": "B"}]}})
    assert p.max_selections == 1 and p.answers == [("a", "A"), ("b", "B")]
    q = polls.parse_start("m.poll.start", {"m.poll": {"question": {"m.text": [{"mimetype": "text/plain"}, {"body": "Real"}]},
                                                      "answers": [{"m.id": "x", "m.text": [{"body": "X"}]}]}})
    assert q.question == "Real"


def test_vote_wording_nits():
    p = Poll("$p", "Which?", [("a", "Red"), ("b", "Blue")])
    for text in ("2 - calm", "2 \u2013 calm", "2 \u2014 calm"):
        assert polls.parse_vote(text, p) == ([2], "calm"), text
    assert polls.parse_vote("**2. Blue**", p) == ([2], "")
    assert polls.parse_vote("2 (Blue)", p) == ([2], "")
    assert polls.parse_vote("2 (it is calm)", p) == ([2], "(it is calm)")
    assert polls.parse_vote("2 (Blue). It is the calmest.", p) == ([2], "It is the calmest.")  # seen live


def test_an_edit_of_the_question_poll_by_the_bots_account_answers_no(cfg, tmp_path):
    import nio

    from wrong_number.config import State
    from wrong_number.matrix import MatrixTransport

    calls = []

    class Rec:
        def __getattr__(self, name):
            async def f(*a, **k):
                calls.append((name, a))
            return f

    tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
    tr.bridge = Rec()
    room = nio.MatrixRoom("!r:test", cfg.user_id)
    edit = nio.Event.parse_event({"type": polls.START[1], "event_id": "$x", "sender": cfg.user_id, "origin_server_ts": 1,
                                  "content": {**UNSTABLE, "m.relates_to": {"rel_type": "m.replace", "event_id": "$poll"}}})

    async def go():
        await tr._on_bot_other(room, edit)
        assert calls == [("on_tampered", ("!r:test", "$poll", "edit"))]
        calls.clear()
        bad = nio.UnknownBadEvent({"type": "org.matrix.msc3381.poll.start", "sender": cfg.user_id,
                                   "content": {"m.relates_to": {"rel_type": "m.replace", "event_id": "$poll"}}}, "")
        await tr._on_bad_event(room, bad)
        assert calls == [("on_tampered", ("!r:test", "$poll", "edit"))]
    run(go())


def test_quiet_events_and_calls_from_you(cfg, tmp_path):
    import nio

    from wrong_number.config import State
    from wrong_number.matrix import MatrixTransport

    calls = []

    class Rec:
        def __getattr__(self, name):
            async def f(*a, **k):
                calls.append((name, a))
            return f

    tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
    tr.bridge = Rec()

    async def read(room, event_id):
        calls.append(("read", (room, event_id)))

    tr.mark_read = read
    room = nio.MatrixRoom("!r:test", cfg.user_id)

    def ev(kind, content):
        return nio.Event.parse_event({"type": kind, "event_id": "$e", "sender": OWNER, "origin_server_ts": 1, "content": content})

    async def go():
        for kind in ("m.beacon", "org.matrix.msc3672.beacon", "m.key.verification.request"):
            calls.clear()
            await tr._on_owner_other(room, ev(kind, {"m.relates_to": {"rel_type": "m.reference", "event_id": "$b"}}))
            assert [c[0] for c in calls] == ["read"], kind
        calls.clear()
        invite = ev("m.call.invite", {"call_id": "c", "version": 0, "lifetime": 60000,
                                      "offer": {"type": "offer", "sdp": "v=0"}})
        assert isinstance(invite, nio.CallInviteEvent)
        await tr._on_owner_other(room, invite)
        assert calls[-1] == ("on_unreadable", ("!r:test", OWNER, "calls"))
        calls.clear()
        await tr._on_owner_other(room, ev(polls.START[1], {polls.START[1]: {"answers": 5}}))
        assert calls[-1] == ("on_unreadable", ("!r:test", OWNER, "this poll"))
    run(go())


def test_the_same_note_isnt_repeated_and_doesnt_bury_a_question(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        for _ in range(3):
            await b.on_unreadable(room, OWNER, "stickers")
        assert sum("can't read stickers" in x for x in t.texts(room)) == 1
        assert not b.live[room].prompt_buried
        await b.on_unreadable(room, OWNER, "locations")
        assert "can't read locations" in t.texts(room)[-1]
        await b.on_reaction(room, OWNER, b.live[room].prompt_event, "👎")
        await b.shutdown()
    run(go())


import pytest  # noqa: E402


def test_a_reason_starting_with_the_answer_keeps_it():
    p = Poll("$p", "q", [("m", "Mars"), ("o", "Moon")])
    assert polls.parse_vote("1 - Mars is a planet; the Moon isn't.", p) == ([1], "Mars is a planet; the Moon isn't.")  # seen live
    assert polls.parse_vote("1 - Mars, because it orbits the Sun", p) == ([1], "because it orbits the Sun")


@pytest.mark.parametrize("text,want", [
    ("2, because it is cheaper", ([2], "because it is cheaper")),
    ("2 - Nothing else works", ([2], "Nothing else works")),
    ("1 - Yesterday it failed", ([1], "Yesterday it failed")),
    ("2.5 stars", None),
    ("1. I ran the tests\n2. They pass", None),
    ("**2** \u2013 No", ([2], "")),
    ("2 (No)", ([2], "")),
    ("Option 2: No.", ([2], "")),
    ("2\n\nBecause.", ([2], "Because.")),
    ("I vote 2", ([2], "")),
    ("I'll go with 2", ([2], "")),
    ("I pick **2. No**", ([2], "")),
    ("Poll: 1 - it is calm", ([1], "it is calm")),
    ("2 and 1", None),
])
def test_more_vote_wordings(text, want):
    assert polls.parse_vote(text, Poll("$p", "q", [("y", "Yes"), ("n", "No")])) == want


def test_a_vote_inside_a_longer_reply_is_found():
    p = Poll("$p", "q", [("r", "Red"), ("b", "Blue")])
    v = polls.find_vote("Done. The sleep finished. On your poll: I'll go with **2. Blue**", p)
    assert v.picks == [2] and v.reason == "" and v.rest == "Done. The sleep finished."
    v = polls.find_vote("Here is the summary.\nPoll: 1 - warmer\nMore text.", p)
    assert v.picks == [1] and v.reason == "warmer" and v.rest == "Here is the summary.\nMore text."
    assert polls.find_vote("1. I ran the tests\n2. They pass", p) is None
    assert "`Poll: 2`" in polls.for_claude(p)


def test_a_folded_poll_votes_and_the_rest_goes_out_normally(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        live.polls.append(Poll("$poll", "q", [("r", "Red"), ("b", "Blue")], taken=True))
        assert await b._poll_reply(live, "Done. The sleep finished. On your poll: I'll go with **2. Blue**")
        assert t.votes == [(room, "$poll", ["b"], False)]
        assert t.texts(room)[-1] == "Done. The sleep finished." and not any(r[2] == "$poll" for r in t.replies)
        await b.shutdown()
    run(go())


def test_a_poll_waiting_to_be_sent_survives_the_turn_ending(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        live = b.live[room]
        await b.on_message(room, OWNER, "numbered")
        await t.until(lambda: live.session.busy)
        await live.life_lock.acquire()  # the poll waits behind a start
        task = asyncio.create_task(b.on_poll(room, OWNER, Poll("$poll", "pick2", [("a", "A"), ("b", "B")])))
        await t.until(lambda: live.polls)
        await t.until(lambda: not live.session.busy, timeout=10)  # that turn ends meanwhile
        assert live.polls
        live.life_lock.release()
        await task
        await t.wait_for(lambda: t.votes, timeout=10)
        assert t.votes[0][2] == ["b"]
        await b.shutdown()
    run(go())


def test_a_poll_that_waits_for_a_fresh_start_still_gets_its_vote(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_message(room, OWNER, "!fresh")
        await b.on_poll(room, OWNER, Poll("$poll", "pick2", [("a", "A"), ("b", "B")]))
        assert b.live[room].held and not t.votes
        await b.live[room].session.send("release")
        await t.wait_for(lambda: t.votes)
        assert t.votes[0][2] == ["b"]
        await b.shutdown()
    run(go())


def test_verification_rings_and_bot_edits_without_a_target(cfg, tmp_path):
    import nio

    from wrong_number.config import State
    from wrong_number.matrix import MatrixTransport

    calls = []

    class Rec:
        def __getattr__(self, name):
            async def f(*a, **k):
                calls.append((name, a))
            return f

    tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
    tr.bridge = Rec()

    async def read(room, event_id):
        calls.append(("read", (room, event_id)))

    tr.mark_read = read
    room = nio.MatrixRoom("!r:test", cfg.user_id)

    def ev(kind, content, sender=OWNER):
        return nio.Event.parse_event({"type": kind, "event_id": "$e", "sender": sender, "origin_server_ts": 1,
                                      "content": content})

    async def go():
        calls.clear()
        await tr._on_owner_other(room, ev("m.room.message", {"msgtype": "m.key.verification.request", "body": "x",
                                                             "from_device": "D", "methods": ["m.sas.v1"], "to": cfg.user_id}))
        assert [c[0] for c in calls] == ["read"]
        for kind in ("m.call.notify", "org.matrix.msc4075.call.notify", "org.matrix.msc4075.rtc.notification",
                     "m.rtc.notification"):
            calls.clear()
            await tr._on_owner_other(room, ev(kind, {"notify_type": "ring"}))
            assert calls == [("read", ("!r:test", "$e")), ("on_unreadable", ("!r:test", OWNER, "calls"))], kind
        calls.clear()
        await tr._on_bot_other(room, ev(polls.START[1], {"m.relates_to": {"rel_type": "m.replace"}}, sender=cfg.user_id))
        assert calls[0][0] == "on_impostor_post"
    run(go())
