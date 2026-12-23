"""The Matrix link: server outages, cut-short syncs, the bridge's own events, and the account check."""
import asyncio
import json
import sys
import time
from types import SimpleNamespace

import aiohttp
import nio
import pytest

from wrong_number import render
from wrong_number.config import Chat, State
from wrong_number.matrix import GAP_NOT_SEEN, MAX_EVENT_BYTES, MatrixTransport, SignedOut

OWNER = "@me:test"
BOT = "@bot:test"
ROOM = "!a:test"


def run(coro):
    return asyncio.run(coro)


class _Bridge:
    def __init__(self):
        self.calls = []

    async def on_message(self, room, sender, text, reply_to="", event_id="", sent=0.0):
        self.calls.append(("msg", room, text))

    async def on_sync_gap(self, room):
        self.calls.append(("gap", room))

    async def announce(self, text):
        self.calls.append(("announce", text))

    async def on_tampered(self, room, event_id, how):
        self.calls.append(("tampered", room, event_id, how))

    async def on_impostor_post(self, room, what="message"):
        self.calls.append(("post", room, what))

    async def on_unreact(self, room, sender, reaction):
        self.calls.append(("unreact", room, sender, reaction))

    async def on_reaction(self, room, sender, event_id, key, **more):
        self.calls.append(("reaction", room, sender, event_id, key, more))

    async def on_owner_left(self, room):
        pass

    async def on_stranger(self, room, user, membership):
        pass

    async def on_room_renamed(self, room, name):
        pass


def _transport(cfg, tmp_path, since="s0"):
    state = State(tmp_path / "state.json")
    state.since = since
    tr = MatrixTransport(cfg, state)
    tr.bridge = _Bridge()
    sent = []

    async def room_send(room_id, kind, content, tx_id=None, ignore_unverified_devices=False):
        sent.append((room_id, kind, content, tx_id))
        return SimpleNamespace(event_id=f"$sent{len(sent)}")

    tr.client.room_send = room_send
    tr.sent = sent
    return tr


@pytest.mark.parametrize("fence,language", [("~~~", "python"), ("````", "python"), ("```", "python"), ("```", "")])
def test_a_long_reply_in_a_three_byte_script_keeps_its_code_across_the_split(cfg, tmp_path, fence, language):
    prose = "\n".join(["这个页面已经修好了。"] * 345)
    code = "# load the settings\nself.__init__()\n\n" * 8
    text = f"{prose}\n\n{fence}{language}\n{code}{fence}\n\n{prose}"
    assert len(text) < render.MAX_MESSAGE

    async def go():
        tr = _transport(cfg, tmp_path)
        event_id = await tr.send(ROOM, text, reply_to="$asked")
        parts = [content for _, _, content, _ in tr.sent]
        assert len(parts) >= 2 and event_id == f"$sent{len(parts)}"
        assert [("m.relates_to" in p) for p in parts] == [True] + [False] * (len(parts) - 1)
        for part in parts:
            assert len(json.dumps(part, ensure_ascii=False).encode()) <= MAX_EVENT_BYTES
            assert "<h1>" not in part["formatted_body"] and "<strong>" not in part["formatted_body"]
            assert render.open_fence_at_end(part["body"]) is None
        with_code = [p for p in parts if "load the settings" in p["body"]]
        assert len(with_code) == 2  # the cut is in the code
        for part in with_code:
            assert f"{fence}{language}\n" in part["body"]
        assert sum(p["body"].count("self.__init__()") for p in parts) == 8
    run(go())


def test_neither_body_shows_the_backslashes_that_escape(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        text = f"{render.plain('Clean ~/old | my_logs')} {render.code_line('my_x.py')}"
        await tr.send(ROOM, text)
        await tr.edit(ROOM, "$sent1", text)
        new = tr.sent[1][2]["m.new_content"]
        for content in (tr.sent[0][2], new):
            assert content["body"] == "Clean ~/old | my_logs `my_x.py`"
            assert content["formatted_body"] == "<p>Clean ~/old | my_logs <code>my_x.py</code></p>"
        assert tr.sent[1][2]["body"] == "* " + new["body"]
    run(go())


def test_a_long_question_in_a_three_byte_script_can_be_marked_answered(cfg, tmp_path):
    mark = "**→ Allowed**"

    async def go():
        tr = _transport(cfg, tmp_path)
        for plan in ("Fix the page.\n" * 5, "ページを直します。\n" * 440, "ページを直します。\n" * 600):
            text = f"{render.permission_prompt('ExitPlanMode', {'plan': plan})}\n\n{mark}"
            assert await tr.edit(ROOM, "$question", text, notice=False)
            content = tr.sent[-1][2]
            assert len(json.dumps(content, ensure_ascii=False).encode()) <= MAX_EVENT_BYTES
            assert content["m.relates_to"] == {"rel_type": "m.replace", "event_id": "$question"}
            new = content["m.new_content"]
            assert new["body"] == text and new["formatted_body"].endswith("<strong>→ Allowed</strong></p>")
            # an app that doesn't know edits sees what it is about and how it ended
            assert content["body"].startswith("* **Ready to start on this plan?**") and content["body"].endswith(mark)
            assert content["formatted_body"].endswith("<strong>→ Allowed</strong></p>")
            assert (content["body"] == "* " + text) == (len(plan) < 100)  # a short one carries all of it, as before
        assert not await tr.edit(ROOM, "$question", "直" * 9000)
    run(go())


def _msg(n, ts, sender=OWNER, body=None):
    return {"type": "m.room.message", "event_id": f"$m{n}", "sender": sender, "origin_server_ts": ts,
            "content": {"msgtype": "m.text", "body": body or f"msg {n}"}}


def _sync(next_batch, events, limited=False, prev_batch="p"):
    return nio.SyncResponse.from_dict({
        "next_batch": next_batch,
        "rooms": {"join": {ROOM: {"timeline": {"events": events, "limited": limited, "prev_batch": prev_batch},
                                  "state": {"events": []}, "ephemeral": {"events": []},
                                  "account_data": {"events": []}}}},
    })


async def _run_syncs(tr, responses):
    """Run the transport with nio's sync loop replaced: each response goes through nio as a real sync would."""
    c = tr.client

    async def sync_forever(**kw):
        tr.sync_calls.append(kw)
        while responses:
            item = responses.pop(0)
            if isinstance(item, BaseException):
                raise item
            await c.receive_response(item)
            await c.run_response_callbacks([item])

    tr.sync_calls = []
    c.sync_forever = sync_forever
    await tr.run(tr.bridge)
    while tr._tasks:
        await asyncio.gather(*list(tr._tasks))


def _pages(tr, pages):
    """Fake /messages: each call returns the next page (newest event first)."""
    asked = []

    async def room_messages(room_id, start=None, end=None, direction=None, limit=10, message_filter=None):
        asked.append(start)
        chunk, end_token = pages.pop(0)
        return nio.RoomMessagesResponse.from_dict({"chunk": chunk, "start": start, "end": end_token}, room_id)

    tr.client.room_messages = room_messages
    return asked


# 1. a server outage


def test_a_server_outage_is_waited_out_from_the_saved_position(cfg, tmp_path, monkeypatch):
    sleeps = []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        sleeps.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr("wrong_number.matrix.asyncio.sleep", sleep)

    async def go():
        tr = _transport(cfg, tmp_path)
        responses = [aiohttp.ClientConnectionError("Cannot connect to host"), TimeoutError(),
                     aiohttp.ServerDisconnectedError(), _sync("s1", [_msg(1, 1000)])]
        await _run_syncs(tr, responses)
        # every retry starts from the saved position, and the message after the outage is handled
        assert [k["since"] for k in tr.sync_calls] == ["s0"] * 4
        assert tr.client.next_batch == "s1" and tr.state.since == "s1"
        assert sleeps == [2.0, 4.0, 8.0]
        assert ("msg", ROOM, "msg 1") in tr.bridge.calls
        assert tr._backoff == 0
        await tr.client.close()
    run(go())


def test_a_sign_out_still_ends_the_run(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        with pytest.raises(SignedOut):
            await _run_syncs(tr, [SignedOut("signed out")])
        await tr.client.close()
    run(go())


def test_the_lobby_hears_when_the_server_is_back_after_a_long_outage(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        tr._down_since = time.monotonic() - 10  # a blip: nothing to say
        await tr._on_sync(_sync("s1", []))
        tr._down_since = time.monotonic() - 300
        await tr._on_sync(_sync("s2", []))
        await asyncio.gather(*tr._tasks)
        notes = [c for c in tr.bridge.calls if c[0] == "announce"]
        assert len(notes) == 1 and "5 minutes" in notes[0][1]
        assert tr._down_since == 0
        await tr.client.close()
    run(go())


class _Server:
    """What the Matrix server has in its rooms. `answer` decides each send: None (it works), an exception (it can't be
    reached), a status such as 502, or "taken": it took the message, but its answer never came. As a real server, it
    posts a transaction ID once."""

    def __init__(self, tr):
        self.posted, self.tries, self.answer, self.taken = [], 0, (lambda text: None), {}

        async def room_send(room_id, kind, content, tx_id=None, ignore_unverified_devices=False):
            self.tries += 1
            how = self.answer(content["body"])
            if isinstance(how, BaseException):
                raise how
            if isinstance(how, int):
                return _refusal(how)
            if tx_id not in self.taken:
                self.posted.append((room_id, content["body"]))
                self.taken[tx_id] = f"$got{len(self.posted)}"
            if how == "taken":
                raise TimeoutError
            return SimpleNamespace(event_id=self.taken[tx_id])

        tr.client.room_send = room_send

    def away(self, text=""):
        return aiohttp.ClientConnectionError("Cannot connect to host")

    def bodies(self, room=ROOM):
        return [b for r, b in self.posted if r == room]


def _refusal(status, code=""):
    resp = nio.RoomSendError("no", code or None)
    resp.transport_response = SimpleNamespace(status=status)
    return resp


async def _back(tr):
    """The next sync that works."""
    await tr._on_sync(_sync("s9", []))
    while tr._tasks:
        await asyncio.gather(*list(tr._tasks))


def test_what_couldnt_be_sent_goes_out_in_order_once_the_server_is_back(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        server = _Server(tr)
        await tr.send(ROOM, "before")
        server.answer = server.away
        assert [await tr.send(ROOM, x) for x in ("one", "two")] == ["", ""]
        assert await tr.send("!b:test", "elsewhere", notice=True) == ""
        tries = server.tries
        tr._down_since = time.monotonic()  # the sync knows by now: no more tries for each message
        await tr.send(ROOM, "three")
        assert server.tries == tries
        await _back(tr)  # a sync got through, sending doesn't yet
        assert server.bodies() == ["before"]
        server.answer = lambda text: None
        await _back(tr)
        await _back(tr)  # and nothing goes twice
        assert server.bodies() == ["before", "one", "two", "three"] and server.bodies("!b:test") == ["elsewhere"]
        assert not tr.state.undelivered and not State(tr.state.path).undelivered
        assert not any("couldn't be delivered" in x for _, x in server.posted)
        await tr.client.close()
    run(go())


def test_a_later_message_doesnt_overtake_one_that_still_waits(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        server = _Server(tr)
        server.answer = server.away
        await tr.send(ROOM, "the reply")
        assert await tr.send(ROOM, "Allow Bash?", keep=False) == ""  # a question: not kept, as it is answered no
        server.answer = lambda text: None
        assert await tr.send(ROOM, "Allow Bash again?", keep=False)
        assert server.bodies() == ["the reply", "Allow Bash again?"]
        await _back(tr)
        assert len(server.posted) == 2
        await tr.client.close()
    run(go())


def test_a_message_the_server_took_without_answering_isnt_posted_twice(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        server = _Server(tr)
        server.answer = lambda text: "taken"
        assert await tr.send(ROOM, "the reply") == ""
        server.answer = lambda text: None
        await _back(tr)
        assert server.bodies() == ["the reply"] and server.tries == 2
        await tr.client.close()
    run(go())


def test_a_502_from_a_proxy_is_tried_again_and_a_refusal_isnt_kept(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("wrong_number.matrix.ERROR_WAITS", (0, 0))

    async def go():
        tr = _transport(cfg, tmp_path)
        server = _Server(tr)
        answers = [502, 502, None]
        server.answer = lambda text: answers.pop(0)
        assert await tr.send(ROOM, "a blip")  # over before the tries are
        answers += [502] * 3
        assert await tr.send(ROOM, "longer") == "" and tr.state.undelivered == {ROOM: 1}
        answers += [None]
        await _back(tr)
        answers += [403]
        assert await tr.send(ROOM, "not allowed") == ""  # the server said no: later is no better
        assert not answers and not tr.state.undelivered and server.bodies() == ["a blip", "longer"]
        await tr.client.close()
    run(go())


def test_one_message_the_server_chokes_on_doesnt_hold_up_the_chat_for_ever(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("wrong_number.matrix.ERROR_WAITS", ())

    async def go():
        tr = _transport(cfg, tmp_path)
        server = _Server(tr)
        server.answer = lambda text: 500 if text == "poison" else None
        for x in ("poison", "after it"):
            await tr.send(ROOM, x)
        for _ in range(25):
            await _back(tr)
        assert [x.split(" couldn't")[0] for x in server.bodies()] == ["⚠ 1 message to this chat", "after it"]
        await tr.client.close()
    run(go())


def test_the_chat_hears_of_messages_that_are_lost_for_good(cfg, tmp_path, monkeypatch):
    """More than are kept, and those still waiting when wrong-number stops: their text is never written to disk."""
    monkeypatch.setattr("wrong_number.matrix.UNSENT_KEEP", 2)

    async def go():
        tr = _transport(cfg, tmp_path)
        tr.state.chats[ROOM] = Chat(room_id=ROOM, name="c", cwd=str(tmp_path))
        server = _Server(tr)
        server.answer = server.away
        for n in range(5):
            await tr.send(ROOM, f"secret {n}")
        server.answer = lambda text: None
        await _back(tr)
        note, *rest = server.bodies()
        assert rest == ["secret 3", "secret 4"]
        assert note.startswith("⚠ 3 messages to this chat couldn't be delivered") and "ask Claude" in note
        server.answer = server.away
        await tr.send(ROOM, "secret 5")
        await tr.close()
        assert "secret" not in tr.state.path.read_text()
        tr = _transport(cfg, tmp_path)
        assert tr.state.undelivered == {ROOM: 1}
        server = _Server(tr)
        await _back(tr)
        await tr.send(ROOM, "hello again")
        assert len(server.posted) == 2 and server.bodies()[0].startswith("⚠ 1 message to this chat")
        assert not State(tr.state.path).undelivered
        await tr.client.close()
    run(go())


def test_a_message_being_sent_when_wrong_number_stops_is_counted(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        trying = asyncio.Event()

        async def room_send(*a, **kw):
            trying.set()
            await asyncio.Event().wait()
        tr.client.room_send = room_send
        sending = [asyncio.create_task(tr.send(ROOM, x)) for x in ("one", "two")]  # the second waits its turn
        await trying.wait()
        for task in sending:
            task.cancel()
        await asyncio.gather(*sending, return_exceptions=True)
        assert State(tr.state.path).undelivered == {ROOM: 2}
        await tr.client.close()
    run(go())


def test_a_reply_during_an_outage_comes_after_it_and_a_question_doesnt(make_bridge, cfg, tmp_path):
    async def go():
        b, t, s = make_bridge()
        tr = MatrixTransport(cfg, s)
        tr.bridge = _Bridge()
        server = _Server(tr)
        t.send, t.keeps_unsent = tr.send, True  # the bridge's messages go over the real link
        await b.on_message(s.lobby, OWNER, "new c")
        room = s.find("c").room_id
        server.answer = server.away
        await b.on_message(room, OWNER, "why does the form send twice?")
        await t.until(lambda: b.live[room].session and not b.live[room].session.busy and not b._tasks)
        await b.on_message(room, OWNER, "ask")  # Claude's question can't be shown, so it is answered no
        await t.until(lambda: s.undelivered.get(room) == 2)
        await t.until(lambda: not b.live[room].session.busy and not b._tasks)
        server.answer = lambda text: None
        await _back(tr)
        came = [x for x in server.bodies(room) if "echo:" in x or "Allow" in x or x.startswith("deny")]
        assert came[0] == "echo:why does the form send twice?" and came[1].startswith("deny") and len(came) == 2
        await b.shutdown()
        await tr.client.close()
    run(go())


# 2. cut-short syncs


def test_messages_skipped_by_a_cut_short_sync_are_fetched_and_handled_in_order(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        asked = _pages(tr, [([_msg(4, 4000), _msg(3, 3000)], "p2"), ([_msg(2, 2000), _msg(1, 1000)], "p3")])
        first = _sync("s1", [_msg(1, 1000)])
        gap = _sync("s2", [_msg(5, 5000), _msg(6, 6000)], limited=True, prev_batch="p1")
        await _run_syncs(tr, [first, gap])
        msgs = [c[2] for c in tr.bridge.calls if c[0] == "msg"]
        assert msgs == ["msg 1", "msg 2", "msg 3", "msg 4", "msg 5", "msg 6"]  # each once, in order
        assert asked == ["p1", "p2"]  # paged back from the gap to the last message seen
        assert ("gap", ROOM) in tr.bridge.calls
        assert not tr.sent  # nothing lost, so no notice
        await tr.client.close()
    run(go())


def test_the_first_sync_after_a_restart_is_checked_for_a_gap_too(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        tr.state._extra["last_seen"] = {ROOM: ["$m1", 1000], "": ["", 1000]}  # saved before the restart
        _pages(tr, [([_msg(2, 2000), _msg(1, 1000)], "p2")])
        await _run_syncs(tr, [_sync("s1", [_msg(3, 3000)], limited=True)])
        msgs = [c[2] for c in tr.bridge.calls if c[0] == "msg"]
        assert msgs == ["msg 2", "msg 3"]
        assert ("gap", ROOM) in tr.bridge.calls
        assert tr.state._extra["last_seen"][ROOM] == ["$m3", 3000]
        await tr.client.close()
    run(go())


def test_the_very_first_sync_of_a_new_setup_is_not_a_gap(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path, since="")

        async def no_paging(*a, **kw):
            raise AssertionError("no catch-up expected")

        tr.client.room_messages = no_paging
        await _run_syncs(tr, [_sync("s1", [_msg(1, 1000)], limited=True)])
        assert tr.bridge.calls == [] and not tr.sent
        await tr.client.close()
    run(go())


def test_a_gap_that_cant_be_filled_is_said_in_the_chat(cfg, tmp_path):
    async def go():
        # nothing known about the room or the server's time: nothing to page back to
        tr = _transport(cfg, tmp_path)
        await _run_syncs(tr, [_sync("s1", [_msg(9, 9000)], limited=True)])
        assert [(r, c["body"]) for r, _k, c, _t in tr.sent] == [(ROOM, GAP_NOT_SEEN)]
        assert [c[2] for c in tr.bridge.calls if c[0] == "msg"] == ["msg 9"]

        # more skipped than the catch-up fetches: the newest are handled, and the chat is told
        tr = _transport(cfg, tmp_path)
        tr.state._extra["last_seen"] = {ROOM: ["$m0", 1]}
        pages = [([_msg(n, 10_000 + n) for n in range(start, start - 100, -1)], f"p{start}")
                 for start in range(600, 0, -100)]
        _pages(tr, pages)
        await _run_syncs(tr, [_sync("s1", [_msg(1000, 99_000)], limited=True)])
        msgs = [c[2] for c in tr.bridge.calls if c[0] == "msg"]
        assert len(msgs) == 501 and msgs[0] == "msg 101" and msgs[-2:] == ["msg 600", "msg 1000"]
        assert [c["body"] for _r, _k, c, _t in tr.sent] == [GAP_NOT_SEEN]
        await tr.client.close()
    run(go())


def test_the_sync_asks_for_a_longer_timeline(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        await _run_syncs(tr, [])
        assert tr.sync_calls[0]["sync_filter"]["room"]["timeline"]["limit"] >= 100
        await tr.client.close()
    run(go())


def test_a_catch_up_stops_when_the_bridge_stops(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)

        async def on_text(room, ev):
            await tr.bridge.on_message(room.room_id, OWNER, ev.body)

        tr._handlers = [(on_text, nio.RoomMessageText, False)]
        asked = []

        async def room_messages(room_id, start=None, limit=10, **kw):
            asked.append(start)
            tr._stopping = True  # shutting down while the first page is fetched
            return nio.RoomMessagesResponse.from_dict(
                {"chunk": [_msg(3, 3000), _msg(2, 2000)], "start": start, "end": "p2"}, room_id)

        tr.client.room_messages = room_messages
        await tr._catch_up(ROOM, "p1", ["$m1", 1000], None)
        await asyncio.sleep(0)
        assert asked == ["p1"]  # no second page
        assert [c for c in tr.bridge.calls if c[0] == "msg"] == [] and not tr.sent  # nothing handed out
        # stop_events doesn't wait for a catch-up still fetching
        tr._stopping = False
        hang = asyncio.Event()

        async def slow(room_id, start=None, limit=10, **kw):
            await hang.wait()

        tr.client.room_messages = slow
        task = asyncio.create_task(tr._catch_up(ROOM, "p1", ["$m1", 1000], None))
        tr._gates[ROOM] = task
        tr._tasks.add(task)
        await asyncio.sleep(0)
        started = time.monotonic()
        await tr.stop_events()
        assert time.monotonic() - started < 1 and task.cancelled()
        await tr.client.close()
    run(go())


def test_live_events_are_not_held_behind_a_slow_skipped_one(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        tr.state._extra["last_seen"] = {ROOM: ["$m1", 1000]}
        slow = asyncio.Event()
        order = []
        on_message = tr.bridge.on_message

        async def handle(room, sender, text, reply_to="", event_id="", sent=0.0):
            order.append(text)
            if text == "msg 2":
                await slow.wait()  # a skipped file still downloading, say
            await on_message(room, sender, text)

        tr.bridge.on_message = handle
        _pages(tr, [([_msg(2, 2000), _msg(1, 1000)], "p2")])
        runner = asyncio.create_task(_run_syncs(tr, [_sync("s1", [_msg(3, 3000, body="!stop")], limited=True)]))
        for _ in range(50):
            await asyncio.sleep(0)
        assert order == ["msg 2", "!stop"]  # in order, and the live one isn't waiting for the slow one
        assert ("msg", ROOM, "!stop") in tr.bridge.calls
        slow.set()
        await runner
        await tr.client.close()
    run(go())


def test_view_only_chats_get_no_resend_notice(cfg, tmp_path):
    from wrong_number.config import Mirror

    async def go():
        tr = _transport(cfg, tmp_path)
        tr.state.mirrors["sid"] = Mirror(session_id="sid", room_id=ROOM, name="m", cwd="/")
        await _run_syncs(tr, [_sync("s1", [_msg(9, 9000)], limited=True)])
        assert not tr.sent
        await tr.client.close()
    run(go())


# 3. the bridge's own events


def _event(kind, **source):
    base = {"event_id": source.pop("event_id", "$e"), "sender": BOT, "origin_server_ts": 1}
    return nio.Event.parse_event(dict(base, type=kind, **source))


def test_a_reused_transaction_id_on_another_endpoint_is_not_the_bridges(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        rec = tr.bridge
        room = SimpleNamespace(room_id=ROOM)
        hold = asyncio.Event()

        async def slow_send(room_id, kind, content, tx_id=None, ignore_unverified_devices=False):
            tr.sent.append((room_id, kind, content, tx_id))
            await hold.wait()
            return SimpleNamespace(event_id="$reaction")

        tr.client.room_send = slow_send
        sending = asyncio.create_task(tr.react(ROOM, "$prompt", "👍"))  # the ready-made reaction on the question
        await asyncio.sleep(0)
        txn = tr.sent[0][3]
        react = {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$prompt", "key": "👍"}}
        # the sync brings the reaction before the send returns: still ours
        await tr._on_reaction(room, _event("m.reaction", event_id="$reaction", content=react,
                                           unsigned={"transaction_id": txn}))
        assert rec.calls == []
        edit = {"body": "* ls", "msgtype": "m.notice", "m.new_content": {"body": "Allow Bash? ls", "msgtype": "m.notice"},
                "m.relates_to": {"rel_type": "m.replace", "event_id": "$prompt"}}
        # someone with the bot's token reuses that transaction ID for an edit, a deletion, or in another room
        await tr._on_bot_message(room, _event("m.room.message", event_id="$evil", content=edit,
                                              unsigned={"transaction_id": txn}))
        await tr._on_redaction(room, _event("m.room.redaction", event_id="$evil2", redacts="$prompt", content={},
                                            unsigned={"transaction_id": txn}))
        await tr._on_bad_event(room, SimpleNamespace(source={
            "type": "m.room.redaction", "event_id": "$evil3", "sender": BOT, "content": {"redacts": "$prompt"},
            "unsigned": {"transaction_id": txn}}))
        await tr._on_reaction(SimpleNamespace(room_id="!other:test"),
                              _event("m.reaction", event_id="$evil4", content=react, unsigned={"transaction_id": txn}))
        assert rec.calls == [("tampered", ROOM, "$prompt", "edit"), ("tampered", ROOM, "$prompt", "redaction"),
                             ("tampered", ROOM, "$prompt", "redaction"), ("post", "!other:test", "reaction")]
        hold.set()
        await sending
        # once the event ID is known, the transaction ID counts for nothing
        rec.calls.clear()
        await tr._on_reaction(room, _event("m.reaction", event_id="$evil5", content=react,
                                           unsigned={"transaction_id": txn}))
        await tr._on_reaction(room, _event("m.reaction", event_id="$reaction", content=react))
        assert rec.calls == [("post", ROOM, "reaction")]
        await tr.client.close()
    run(go())


# invites (#45)


def _invite_sync(events):
    return nio.SyncResponse.from_dict({"next_batch": "s1", "rooms": {"invite": {"!i:test": {
        "invite_state": {"events": events}}}}})


def _member(sender, who=BOT, membership="invite"):
    return {"type": "m.room.member", "sender": sender, "state_key": who, "content": {"membership": membership}}


def test_an_invite_whose_invite_state_hides_another_inviter_is_refused(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        joined, left, asked = [], [], []

        async def join(room_id):
            joined.append(room_id)

        async def room_leave(room_id, reason=""):
            left.append(room_id)

        async def on_invite(room_id, sender, name, register=True):
            asked.append(sender)
            return sender == OWNER

        tr.join, tr.room_leave, tr.bridge.on_invite = join, room_leave, on_invite
        # a federated server's forged "the owner invited you" next to the real invite from that server
        await _run_syncs(tr, [_invite_sync([_member(OWNER), _member("@evil:other.test")])])
        assert joined == [] and left == ["!i:test"] and asked == []
        # no member event about the bot at all, or the owner's but not an invite
        for events in ([_member(OWNER, who=OWNER, membership="join")], [_member(OWNER, membership="join")]):
            tr._invites.clear()
            tr._on_sync_arrived(_invite_sync(events))
            assert tr._invites["!i:test"] == "forged"
        tr._on_sync_arrived(_invite_sync([_member(OWNER), _member(OWNER, who=OWNER, membership="join")]))
        assert tr._invites["!i:test"] == "ok"
        await tr.client.close()
    run(go())


def test_a_real_owner_invite_still_goes_ahead(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        asked = []

        async def on_invite(room_id, sender, name, register=True):
            asked.append((sender, register))
            return False  # stop here: only the check before it matters

        async def room_leave(room_id, reason=""):
            pass

        tr.bridge.on_invite, tr.room_leave = on_invite, room_leave
        await _run_syncs(tr, [_invite_sync([_member(OWNER)])])
        assert asked == [(OWNER, False)]
        await tr.client.close()
    run(go())


# 4. the account check


def test_a_failed_account_check_is_tried_again(make_bridge, tmp_path):
    from wrong_number.accounts import AccountWatcher

    async def go():
        b, t, s = make_bridge()
        creds = tmp_path / ".credentials.json"
        creds.write_text("1")
        w = AccountWatcher(b, ["claude"], credentials=creds)
        statuses = [{"loggedIn": True, "email": "a@x"}, None, {"loggedIn": True, "email": "b@x"}]

        async def fake():
            return statuses.pop(0)

        w.read_status = fake
        seen = []

        async def switched(who, signed_in=True):
            seen.append(who)

        b.on_account_switch = switched
        await w.start()
        creds.write_text("22")  # signed in to another account, but the check fails this time
        assert not await w.check()
        assert not await w.check() and len(statuses) == 1  # not retried at once: it waits 10 s first
        assert 9 < w._retry_at - time.monotonic() <= 10
        w._retry_at = 0
        assert await w.check() and seen == ["b@x"]  # the next check still sees the change
        assert not statuses and w._retry_wait == 0
        await b.shutdown()
    run(go())


def test_an_account_check_that_keeps_failing_backs_off(make_bridge, tmp_path):
    from wrong_number.accounts import AccountWatcher

    async def go():
        b, t, s = make_bridge()
        creds = tmp_path / ".credentials.json"
        creds.write_text("1")
        w = AccountWatcher(b, ["claude"], credentials=creds)

        async def failing():
            return None

        w.read_status = failing
        await w.start()
        creds.write_text("22")
        waits = []
        for _ in range(7):
            w._retry_at = 0
            await w.check()
            waits.append(w._retry_wait)
        assert waits == [10, 20, 40, 80, 160, 300, 300]
        await b.shutdown()
    run(go())


def test_a_stuck_account_check_is_stopped(make_bridge, tmp_path, monkeypatch):
    from wrong_number import accounts
    from wrong_number.accounts import AccountWatcher

    monkeypatch.setattr(accounts, "STATUS_TIMEOUT", 0.5)
    procs = []
    real_exec = asyncio.create_subprocess_exec

    async def exec_(*args, **kw):
        proc = await real_exec(*args, **kw)
        procs.append(proc)
        return proc

    monkeypatch.setattr(accounts.asyncio, "create_subprocess_exec", exec_)

    async def go():
        b, t, s = make_bridge()
        w = AccountWatcher(b, [sys.executable, "-c", "import time; time.sleep(60)"], credentials=tmp_path / "none")
        assert await w.read_status() is None
        assert len(procs) == 1 and procs[0].returncode is not None  # killed, not left running
        await b.shutdown()
    run(go())
