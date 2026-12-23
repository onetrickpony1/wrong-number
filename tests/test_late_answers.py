"""An answer counts only when it was sent after the question was in the room, however late the sync brings it (#80)."""
import asyncio
import time

import nio
import pytest

from wrong_number import core
from wrong_number.matrix import PLACES_KEEP, MatrixTransport

OWNER = "@me:test"
BOT = "@bot:test"
ROOM = "!room1:test"
T0 = 1_000_000_000_000  # the server's clock, years behind this computer's: only the server's own times are compared


def run(coro):
    return asyncio.run(coro)


class Transcriber:
    def __init__(self, text):
        self.text = text
        self.gate = None

    async def transcribe(self, path):
        if self.gate is not None:
            await self.gate.wait()
        return self.text


def text(event_id, body, ts, sender=OWNER, **content):
    return {"type": "m.room.message", "event_id": event_id, "sender": sender, "origin_server_ts": ts,
            "content": {"msgtype": "m.text", "body": body, **content}}


def voice(event_id, ts, **content):
    return text(event_id, "Voice message", ts, msgtype="m.audio", url="mxc://test/v", filename="v.ogg",
                **{"org.matrix.msc3245.voice": {}}, **content)


def reply(event_id):
    return {"m.relates_to": {"m.in_reply_to": {"event_id": event_id}}}


class Chat:
    """A chat on the fake transport whose events come in through the real Matrix one's sync."""

    def __init__(self, make_bridge, cfg, gap=1.5):
        self.b, self.t, self.s = make_bridge()
        self.b.answer_gap = gap
        self.s.since = "s0"
        self.tr = MatrixTransport(cfg, self.s)
        self.t.seconds_after = self.tr.seconds_after
        self.syncs = asyncio.Queue()
        self.n = 0

        async def download(url, path, limit):
            path.write_bytes(b"OggS")

        async def mark_read(room_id, event_id):
            pass

        async def sync_forever(**kw):
            while (resp := await self.syncs.get()) is not None:
                await self.tr.client.receive_response(resp)
                await self.tr.client.run_response_callbacks([resp])
                self.syncs.task_done()

        self.tr._download_to = download
        self.tr.mark_read = mark_read
        self.tr.client.sync_forever = sync_forever

    async def __aenter__(self):
        await self.b.on_message(self.s.lobby, OWNER, "new c")
        self.runner = asyncio.create_task(self.tr.run(self.b))
        return self

    async def __aexit__(self, *exc):
        self.syncs.put_nowait(None)
        await self.runner
        await self.b.shutdown()
        await self.tr.close()

    @property
    def live(self):
        return self.b.live[ROOM]

    async def sync(self, *events, wait=True, **timeline):
        self.n += 1
        self.tr._own_events.extend(e["event_id"] for e in events if e["sender"] == BOT)  # the bridge sent them
        self.syncs.put_nowait(nio.SyncResponse.from_dict({"next_batch": f"s{self.n}", "rooms": {"join": {ROOM: {
            "timeline": {"events": list(events), "limited": False, "prev_batch": "p", **timeline},
            "state": {"events": []}, "ephemeral": {"events": []}, "account_data": {"events": []}}}}}))
        await self.syncs.join()
        if wait:
            await self.handled()

    async def handled(self):
        await self.t.until(lambda: not self.tr._tasks)

    async def ask(self, words="ask", up="Allow Bash?"):
        """Claude asks. Returns the question's event ID."""
        await self.b.on_message(ROOM, OWNER, words, origin="terminal")
        await self.t.wait_for(lambda: any(up in x for x in self.t.texts(ROOM)))
        await self.t.until(lambda: self.live.waiting)
        self.given, send = [], self.live.session.send

        async def record(content):
            self.given.append(content)
            await send(content)

        self.live.session.send = record
        return self.live.prompt_event

    def echo(self, ts=T0):
        """The waiting question as the sync brings it back."""
        return text(self.live.prompt_event, "the question", ts, sender=BOT)

    async def denied(self):
        """Ends the question with a no, so the chat can close."""
        await self.b.on_reaction(ROOM, OWNER, self.live.prompt_event, "👎")

    def late_notes(self):
        return [x for x in self.t.texts(ROOM) if x.startswith("That reached me late")]


async def went_to_claude(c, words):
    """The question still waits, Claude got the message, and one note says what to do."""
    assert c.live.waiting
    assert len(c.given) == 1 and words in c.given[0]
    assert len(c.late_notes()) == 1 and "tap it, reply to it" in c.late_notes()[0]
    await c.denied()
    await c.t.wait_for(lambda: any(x.startswith("deny:") for x in c.t.texts(ROOM)))


def test_a_late_yes_goes_to_claude(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            await c.ask()
            await asyncio.sleep(1.6)  # up long enough here to have been read
            await c.sync(text("$old", "yes", T0 - 300_000), c.echo())
            await went_to_claude(c, "yes")
    run(go())


def test_a_late_voice_yes_goes_to_claude(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            c.b.transcriber = Transcriber("Yes.")
            await c.ask()
            await asyncio.sleep(1.6)
            await c.sync(voice("$old", T0 - 300_000), c.echo())
            await went_to_claude(c, "Yes.")
    run(go())


@pytest.mark.parametrize("ts", [T0 - 1, 0])
def test_the_rooms_order_and_the_servers_time_each_tell_a_late_yes(make_bridge, cfg, ts):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            await c.ask()
            if ts:  # stamped before the question, though the room has it after
                await c.sync(c.echo(), text("$old", "yes", ts))
            else:  # no time given: the order alone tells
                await c.sync(text("$old", "yes", ts), c.echo())
            await went_to_claude(c, "yes")
    run(go())


def test_a_late_number_does_not_answer_claudes_question(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            await c.ask("question", "Red")
            await c.sync(text("$old", "2", T0 - 60_000), c.echo())
            assert c.live.waiting and len(c.late_notes()) == 1
            await c.sync(text("$new", "2", T0 + 5000))
            assert not c.live.waiting
    run(go())


def test_a_yes_skipped_by_a_cut_short_sync_does_not_answer_a_later_question(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            c.s._extra["last_seen"] = {ROOM: ["$seen", T0 - 400_000]}
            fetched = asyncio.Event()

            async def room_messages(room_id, start=None, **kw):
                await fetched.wait()
                return nio.RoomMessagesResponse.from_dict({"chunk": [
                    text("$old", "yes", T0 - 300_000), text("$seen", "hello", T0 - 400_000)], "start": start}, room_id)

            c.tr.client.room_messages = room_messages
            await c.sync(limited=True, wait=False)
            await asyncio.sleep(0.05)
            await c.ask()  # while the skipped messages are being fetched
            await c.sync(c.echo(), wait=False)
            fetched.set()
            await c.handled()
            await went_to_claude(c, "yes")
    run(go())


def test_a_yes_before_the_question_was_asked_again_does_not_count(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            first = await c.ask()
            await c.sync(c.echo())
            await c.b.t.send(ROOM, "something posted below")
            await c.sync(text("$y1", "yes", T0 + 5000))
            assert c.live.waiting and c.live.prompt_event != first  # asked again at the bottom
            await c.sync(text("$y2", "yes", T0 + 6000), c.echo(T0 + 7000))
            assert c.live.waiting and len(c.late_notes()) == 1
            await c.sync(text("$y3", "yes", T0 + 9000))
            await c.t.wait_for(lambda: "allow:" in c.t.texts(ROOM))
    run(go())


def test_a_second_yes_brought_late_still_comes_too_soon(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            await c.ask()
            await asyncio.sleep(1.6)
            await c.sync(c.echo(), text("$quick", "yes", T0 + 400))  # 0.4 s after the question on the server
            assert c.live.waiting and any("straight after a new question" in x for x in c.t.texts(ROOM))
            await c.denied()
    run(go())


def test_an_edited_voice_message_does_not_answer(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            c.b.transcriber = Transcriber("Yes.")
            await c.ask()
            edit = voice("$edit", T0 + 5000, **{"m.relates_to": {"rel_type": "m.replace", "event_id": "$old"}})
            await c.sync(c.echo(), edit)
            assert c.live.waiting and not c.given  # an edit reaches neither the question nor Claude
            assert "Edits don't reach Claude" in c.t.texts(ROOM)[-1]
            await c.denied()
            await c.t.wait_for(lambda: any(x.startswith("deny:") for x in c.t.texts(ROOM)))
    run(go())


def test_an_edited_yes_or_a_message_without_a_place_does_not_answer(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            await c.ask()
            await c.sync(c.echo(), text("$edit", "* yes", T0 + 5000, **{
                "m.new_content": {"msgtype": "m.text", "body": "yes"},
                "m.relates_to": {"rel_type": "m.replace", "event_id": "$old"}}))
            assert c.live.waiting
            await c.b.on_message(ROOM, OWNER, "yes")  # the transport can't say where it comes
            await went_to_claude(c, "yes")
    run(go())


# ordinary answers


@pytest.mark.parametrize("body, more", [("yes", {}), ("👍", {}), ("yes", {"msgtype": "m.emote"})])
def test_an_ordinary_yes_counts_whatever_the_computers_clock_says(make_bridge, cfg, body, more):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            await c.ask()
            await c.sync(c.echo())
            await c.sync(text("$new", body, T0 + 5000, **more))
            await c.t.wait_for(lambda: "allow:" in c.t.texts(ROOM))
            assert not c.late_notes()
    run(go())


def test_an_answer_brought_together_with_the_question_counts(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            await c.ask()
            await c.sync(c.echo(), text("$new", "yes", T0 + 5000))  # both after an outage
            await c.t.wait_for(lambda: "allow:" in c.t.texts(ROOM))
    run(go())


def test_a_voice_yes_counts_also_when_transcribing_takes_long(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            c.b.transcriber = Transcriber("Yes please.")
            c.b.transcriber.gate = asyncio.Event()
            await c.ask()
            await c.sync(c.echo())
            await c.sync(voice("$new", T0 + 5000), wait=False)
            await c.sync(*(text(f"$b{n}", "a step", T0 + 6000 + n, sender=BOT) for n in range(50)), wait=False)
            c.b.transcriber.gate.set()
            await c.t.wait_for(lambda: "allow:" in c.t.texts(ROOM))
    run(go())


def test_a_reply_to_the_question_counts_typed_or_spoken(make_bridge, cfg):
    async def go():
        for event in (text("$r", "yes", 0, **reply("$q")), voice("$r", 0, **reply("$q"))):
            async with Chat(make_bridge, cfg) as c:
                c.b.transcriber = Transcriber("Yes.")
                event["content"].update(reply(await c.ask()))
                await c.sync(event)  # it names the question, so it came after, with no time or order known
                await c.t.wait_for(lambda c=c: "allow:" in c.t.texts(ROOM))
    run(go())


def test_a_tap_and_a_vote_count_without_times(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            question = await c.ask()
            await c.sync({"type": "m.reaction", "event_id": "$tap", "sender": OWNER, "origin_server_ts": 0, "content": {
                "m.relates_to": {"rel_type": "m.annotation", "event_id": question, "key": "👍"}}})
            await c.t.wait_for(lambda: "allow:" in c.t.texts(ROOM))
        async with Chat(make_bridge, cfg) as c:
            await c.ask("question", "Red")
            await c.t.until(lambda: c.live.prompt_poll)
            await c.sync({"type": "org.matrix.msc3381.poll.response", "event_id": "$vote", "sender": OWNER,
                          "origin_server_ts": 0, "content": {
                              "org.matrix.msc3381.poll.response": {"answers": ["2"]},
                              "m.relates_to": {"rel_type": "m.reference", "event_id": c.live.prompt_poll}}})
            assert not c.live.waiting
    run(go())


def test_the_terminal_can_answer_when_it_is_let(make_bridge, cfg):
    cfg.terminal_answers = True

    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            await c.ask()
            await c.b.from_terminal(ROOM, "yes")
            await c.t.wait_for(lambda: "allow:" in c.t.texts(ROOM))
    run(go())


def test_an_owner_on_another_server_answers_whatever_its_clock_says(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg, gap=0) as c:
            question = await c.ask()
            c.tr.cfg.owner = "@me:elsewhere"
            for event in (c.echo(), text("$new", "yes", T0 - 120_000, sender="@me:elsewhere")):
                c.tr._note_place(ROOM, nio.Event.parse_event(event))
            assert c.tr.seconds_after(ROOM, "$new", question) >= 0
            assert c.tr.seconds_after(ROOM, question, "$new") is None
            await c.denied()
    run(go())


def test_the_places_remembered_stay_few(make_bridge, cfg):
    async def go():
        async with Chat(make_bridge, cfg) as c:
            for n in range(PLACES_KEEP + 5):
                c.tr._note_place(ROOM, nio.Event.parse_event(text(f"$m{n}", "x", T0 + n)))
            assert len(c.tr._places[ROOM]) == PLACES_KEEP
            c.tr._note_place(ROOM, nio.Event.parse_event(text("$x", "x", T0, sender="@stranger:test")))
            assert "$x" not in c.tr._places[ROOM]
    run(go())


# a transport that can't tell the order in the room


def test_without_the_rooms_order_the_time_given_decides(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.transcriber = Transcriber("Yes.")
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        await b.on_message(s.lobby, OWNER, "new c")
        await b.on_message(ROOM, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(ROOM)))
        await b.on_message(ROOM, OWNER, "yes", sent=time.time() - 300)
        await b.on_media(ROOM, OWNER, "voice", str(clip), "v.ogg", "audio/ogg", sent=time.time() - 300)
        assert b.live[ROOM].waiting
        await b.on_message(ROOM, OWNER, "yes", sent=time.time())
        await t.wait_for(lambda: "allow:" in t.texts(ROOM))
        await b.shutdown()
    run(go())


def test_a_yes_from_before_the_question_never_counts_even_at_the_same_time_on_the_clock(make_bridge, monkeypatch):
    """Without the room's order. The computer's clock can stand still: on Windows it moves in steps of about 15 ms."""
    class StoppedClock:
        def __getattr__(self, name):
            return getattr(time, name)

        def monotonic(self):
            return 1000.0

    async def go():
        monkeypatch.setattr(core, "time", StoppedClock())
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        inbox = b._inbox.setdefault(ROOM, asyncio.Lock())
        await inbox.acquire()  # a file is still coming in, so the "yes" waits its turn
        early = asyncio.create_task(b.on_message(ROOM, OWNER, "yes"))
        live = b._live(s.chats[ROOM])
        await t.until(lambda: live.coming)
        question = asyncio.create_task(b._ask_permission(live, "Bash", {"command": "echo hi"}))
        await t.until(lambda: live.waiting)
        inbox.release()
        await early
        assert live.waiting and not question.done()
        await t.wait_for(lambda: "echo:yes" in t.texts(ROOM))  # it went to Claude as a message
        live.prompt_buried = False
        await b.on_message(ROOM, OWNER, "yes")  # one sent after the question does count
        assert (await question).allow
        await b.shutdown()
    run(go())
