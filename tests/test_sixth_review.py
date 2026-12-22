"""Sixth review: changes made before a question is up, sync gaps, posts made with the bot's token, lobby clear."""
import asyncio
import logging
from types import SimpleNamespace

from test_fourth_review import OWNER, chat, waiting_prompt

BIG = {"old_string": "a\n", "new_string": "".join(f"line {i}\n" for i in range(400))}


def run(coro):
    return asyncio.run(coro)


# 1. edits that arrive before the question is up


def test_attachment_edited_before_the_question_is_up_is_answered_no(make_bridge, tmp_path):
    """The reviewer's proof: the attached diff is edited while the prompt is still being sent."""
    from wrong_number.core import TAMPERED_NOTE

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(b.state.chats[room])
        real = t.typing
        fired = []

        async def typing(room_id, on):
            if not on and live.prompt_files and not fired:
                fired.append(1)
                await b.on_tampered(room_id, next(iter(live.prompt_files)), "edit")
            return await real(room_id, on)

        t.typing = typing
        task = asyncio.create_task(b._ask_permission(live, "Edit", dict(BIG, file_path=str(tmp_path / "x.txt"))))
        d = await asyncio.wait_for(task, 5)
        assert fired and t.files
        assert not d.allow and "changed by someone else" in d.message
        assert TAMPERED_NOTE in t.texts(room)
        await b.shutdown()
    run(go())


def test_prompt_edited_before_its_send_returns_is_answered_no(make_bridge):
    """The reviewer's proof: the sync brings the edit of the question before the send has returned."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(b.state.chats[room])
        real = t.send

        async def send(room_id, text, *, notice=False):
            eid = await real(room_id, text, notice=notice)
            if text.startswith("**Allow Bash"):
                await b.on_tampered(room_id, eid, "edit")
            return eid

        t.send = send
        task = asyncio.create_task(b._ask_permission(live, "Bash", {"command": "rm -rf ~/x"}))
        d = await asyncio.wait_for(task, 5)
        assert not d.allow
        await b.on_message(room, OWNER, "yes")  # answers nothing
        await b.shutdown()
    run(go())


def test_a_file_edited_before_it_was_known_as_the_questions_file_still_counts(make_bridge, tmp_path):
    """The edit of an attached file arrives before send_file has returned its event ID."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(b.state.chats[room])
        await b.on_tampered(room, "$file", "redaction")  # the fake transport posts every file as $file
        d = await asyncio.wait_for(b._ask_permission(live, "Edit", dict(BIG, file_path=str(tmp_path / "x.txt"))), 5)
        assert not d.allow
        await b.shutdown()
    run(go())


def test_the_answer_is_checked_again_for_typed_and_tapped_answers(make_bridge):
    """A change found only when the answer comes in still turns a yes into a no."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        for answer in ("typed", "reaction"):
            live, task = await waiting_prompt(b, t, room)
            b._touched[(room, live.prompt_event)] = None  # seen, but not matched to the question at the time
            if answer == "typed":
                await b.on_message(room, OWNER, "yes")
            else:
                await b.on_reaction(room, OWNER, live.prompt_event, "👍")
            assert not (await asyncio.wait_for(task, 5)).allow, answer
        await b.shutdown()
    run(go())


def test_the_list_of_changed_messages_is_bounded(make_bridge):
    from wrong_number.core import TOUCHED_KEEP

    async def go():
        b, t, s = make_bridge()
        for i in range(TOUCHED_KEEP + 50):
            await b.on_tampered("!r:test", f"$e{i}", "edit")
        assert len(b._touched) == TOUCHED_KEEP and ("!r:test", "$e0") not in b._touched
        assert ("!r:test", f"$e{TOUCHED_KEEP + 49}") in b._touched
        await b.shutdown()
    run(go())


def test_changes_to_other_messages_still_let_a_yes_through(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_tampered(room, "$old-message", "edit")
        live, task = await waiting_prompt(b, t, room)
        await b.on_message(room, OWNER, "yes")
        assert (await asyncio.wait_for(task, 5)).allow
        await b.shutdown()
    run(go())


# 2. sync gaps and other posts made with the bot's token


def test_a_sync_gap_answers_a_waiting_question_no(make_bridge):
    from wrong_number.core import GAP_MARK, GAP_NOTE

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        prompt = live.prompt_event
        await b.on_sync_gap("!other:test")
        await b.on_sync_gap(s.lobby)
        assert live.waiting
        await b.on_sync_gap(room)
        d = await asyncio.wait_for(task, 5)
        assert not d.allow and "missed changes" in d.message
        assert GAP_NOTE in t.texts(room)
        await t.until(lambda: any(e[1] == prompt and GAP_MARK in e[2] for e in t.edits))
        # the next question is asked as usual
        live, task = await waiting_prompt(b, t, room)
        await b.on_message(room, OWNER, "yes")
        assert (await asyncio.wait_for(task, 5)).allow
        await b.shutdown()
    run(go())


def test_a_sync_gap_while_a_question_is_being_asked_answers_it_no(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(b.state.chats[room])
        real = t.send_file

        async def send_file(room_id, path, caption="", voice_seconds=None, fileobj=None):
            eid = await real(room_id, path, caption, voice_seconds, fileobj)
            await b.on_sync_gap(room_id)
            return eid

        t.send_file = send_file
        d = await asyncio.wait_for(b._ask_permission(live, "Edit", dict(BIG, file_path=str(tmp_path / "x.txt"))), 5)
        assert not d.allow and "missed changes" in d.message
        await b.shutdown()
    run(go())


def _event(kind, **source):
    import nio

    base = {"event_id": source.pop("event_id", "$e"), "sender": source.pop("sender", "@bot:test"),
            "origin_server_ts": 1}
    return nio.Event.parse_event(dict(base, type=kind, **source))


class _Recorder:
    def __init__(self):
        self.calls = []

    async def on_tampered(self, room, event_id, how):
        self.calls.append(("tampered", room, event_id))

    async def on_impostor_post(self, room, what="message"):
        self.calls.append(("post", room, what))

    async def on_sync_gap(self, room):
        self.calls.append(("gap", room))

    async def on_unreact(self, room, sender, reaction):
        pass

    async def on_reaction(self, room, sender, event_id, key, **more):
        self.calls.append(("reaction", room, sender))


def _transport(cfg, tmp_path):
    from wrong_number.config import State
    from wrong_number.matrix import MatrixTransport

    tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
    tr.bridge = _Recorder()
    return tr


def test_a_cut_short_sync_is_reported_for_each_room(cfg, tmp_path):
    def sync(limited):
        rooms = SimpleNamespace(join={"!a:test": SimpleNamespace(timeline=SimpleNamespace(events=[], limited=limited)),
                                      "!b:test": SimpleNamespace(timeline=SimpleNamespace(events=[], limited=False))},
                                invite={}, leave={})
        return SimpleNamespace(next_batch="s1", rooms=rooms)

    async def deliver(tr, resp):
        tr._on_sync_arrived(resp)
        await tr._on_sync(resp)

    async def go():
        tr = _transport(cfg, tmp_path)

        async def room_send(room_id, kind, content, tx_id=None, ignore_unverified_devices=False):
            return SimpleNamespace(event_id="$n")

        tr.client.room_send = room_send
        await deliver(tr, sync(True))  # the very first sync of a new setup: old messages, ignored anyway
        await deliver(tr, sync(False))
        await asyncio.sleep(0)
        assert tr.bridge.calls == []
        await deliver(tr, sync(True))
        await asyncio.gather(*tr._tasks)
        assert tr.bridge.calls == [("gap", "!a:test")]
        await tr.client.close()
    run(go())


def test_reactions_and_other_events_from_the_bots_account_count_as_impostor_posts(cfg, tmp_path):
    async def go():
        tr = _transport(cfg, tmp_path)
        rec = tr.bridge
        room = SimpleNamespace(room_id="!r:test")
        react = {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$q", "key": "👍"}}
        tr._own_events.append("$mine")
        await tr._on_reaction(room, _event("m.reaction", event_id="$mine", content=react))
        assert rec.calls == []  # our own reaction
        await tr._on_reaction(room, _event("m.reaction", event_id="$evil", content=react))
        assert rec.calls == [("post", "!r:test", "reaction")]
        await tr._on_reaction(room, _event("m.reaction", event_id="$you", sender=OWNER, content=react))
        assert rec.calls[-1] == ("reaction", "!r:test", OWNER)
        rec.calls.clear()
        sticker = _event("m.sticker", event_id="$st", content={"body": "Allow Bash?", "url": "mxc://a/b", "info": {}})
        await tr._on_bot_other(room, sticker)
        poll = _event("org.example.poll", event_id="$p", content={"body": "Allow Bash?"})
        await tr._on_bot_other(room, poll)
        assert rec.calls == [("post", "!r:test", "m.sticker"), ("post", "!r:test", "org.example.poll")]
        rec.calls.clear()
        # not posts: state events (names, pictures), handled types, our own, and other senders
        await tr._on_bot_other(room, _event("m.room.member", state_key="@bot:test", content={"membership": "join"}))
        await tr._on_bot_other(room, _event("m.room.message", content={"body": "x", "msgtype": "m.text"}))
        await tr._on_bot_other(room, _event("org.example.poll", event_id="$mine", content={}))
        await tr._on_bot_other(room, _event("org.example.poll", sender=OWNER, content={}))
        assert rec.calls == []
        # an unreadable event from the bot's account that is neither an edit nor a deletion
        bad = SimpleNamespace(source={"type": "m.room.message", "sender": "@bot:test", "event_id": "$b",
                                      "content": {"body": 5}})
        await tr._on_bad_event(room, bad)
        assert rec.calls == [("post", "!r:test", "m.room.message")]
        await tr.client.close()
    run(go())


# 7. lobby clear when the new lobby can't be saved


def test_clear_keeps_the_old_lobby_when_the_new_one_cant_be_saved(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        old = s.lobby

        def broken():
            raise OSError("disk full")

        monkeypatch.setattr(s, "save", broken)
        await b.on_message(old, OWNER, "clear")
        assert s.lobby == old and old not in t.left
        assert "!room1:test" in t.left and "!room1:test" in t.archived  # the new one is left as closed
        assert "couldn't save the new lobby" in t.texts(old)[-1] and "so this one stays" in t.texts(old)[-1]
        assert not t.texts("!room1:test")
    run(go())


# 8. debug logs


def test_changes_and_impostor_posts_are_logged(make_bridge, caplog):
    async def go():
        b, t, s = make_bridge()
        with caplog.at_level(logging.DEBUG, logger="wrong_number.core"):
            await b.on_tampered("!r:test", "$x", "edit")
            await b.on_impostor_post("!r:test", "reaction")
        assert any("$x" in r.getMessage() and "edit" in r.getMessage() for r in caplog.records)
        assert any("reaction" in r.getMessage() for r in caplog.records)
    run(go())
