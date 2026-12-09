"""Closed chats are marked as replaced by the lobby (m.room.tombstone), so Element X hides them, and the bot's
marked leave (which the auto-join helper follows) waits close_leave_delay_hours."""

import asyncio
import json
import time

from wrong_number.config import Config, Mirror, State, SubRoom
from wrong_number.mirror import Mirrors

OWNER = "@me:test"
LOBBY = "!lobby:test"


def run(coro):
    asyncio.run(coro)


def delayed(make_bridge, hours=72):
    b, t, s = make_bridge()
    b.cfg.close_leave_delay_hours = hours
    return b, t, s


def test_closing_marks_the_chat_replaced_by_the_lobby_and_leaves_later(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "!close")
        assert s.chats[room].closed
        assert t.tombstones == [(room, LOBBY, "This chat is closed.")]
        assert room not in t.left and room not in t.archived  # still in it, so Element X gets the mark
        due = State(s.path).leave_due[room]  # saved, so a restart keeps it
        assert abs(due - (time.time() + 72 * 3600)) < 60
        await b.leave_closed()
        assert room not in t.left  # not due yet
        await b.leave_closed(now=due + 1)
        assert t.archived == [room] and room in t.left  # the marked leave: the helper leaves it for you
        assert room not in State(s.path).leave_due

    run(go())


def test_no_delay_marks_and_leaves_at_once(make_bridge):
    async def go():
        b, t, s = make_bridge()  # the fixture sets close_leave_delay_hours = 0
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "/exit")
        assert t.tombstones == [(room, LOBBY, "This chat is closed.")]
        assert t.archived == [room] and s.leave_due == {}

    run(go())


def test_the_default_delay_is_on():
    assert Config().close_leave_delay_hours == 72


def test_a_room_that_cant_be_marked_is_left_at_once(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        room = await b._new_chat("a", None)
        t.not_ours.add(room)  # the server refused the mark
        await b.on_message(room, OWNER, "!close")
        assert t.tombstones == [] and t.archived == [room] and s.leave_due == {}

    run(go())


def test_a_room_you_made_is_never_marked(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        await b.on_invite("!yours:test", OWNER, "Mine")
        assert s.chats["!yours:test"].invited
        await b.on_message("!yours:test", OWNER, "!close")
        assert t.tombstones == [] and "!yours:test" in t.left and s.leave_due == {}

    run(go())


def test_archiving_off_means_no_mark(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        b.cfg.archive_closed = False
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "/exit")
        assert t.tombstones == [] and room in t.left and t.archived == []

    run(go())


def test_clear_marks_the_old_lobby_replaced_by_the_new_one(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        await b.on_message(LOBBY, OWNER, "clear")
        new = s.lobby
        assert new != LOBBY and t.tombstones == [(LOBBY, new, "This chat is closed.")]
        assert LOBBY in s.leave_due and LOBBY not in t.left
        # the old lobby doesn't take commands any more
        await b.on_message(LOBBY, OWNER, "list")
        assert t.texts(LOBBY)[-1].startswith("This chat is closed.") and "Open chats" not in t.texts(LOBBY)[-1]
        # a chat closed after that points at the new lobby
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "!close")
        assert t.tombstones[-1] == (room, new, "This chat is closed.")

    run(go())


def test_never_points_a_room_at_itself(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        assert await b.archive_room(LOBBY)  # the lobby itself (no new one to point at)
        assert t.tombstones == [] and LOBBY in t.archived and s.leave_due == {}

    run(go())


def test_writing_in_a_closed_chat_before_the_leave(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        room = await b._new_chat("a", None)
        s.chats[room].session_id = "123e4567-e89b-12d3-a456-426614174000"
        await b.on_message(room, OWNER, "!close")
        await b.on_message(room, OWNER, "are you there?")
        assert t.texts(room)[-1] == "This chat is closed. `resume 123e4567-e89b-12d3-a456-426614174000` in the " \
                                    "lobby opens it again."
        assert room not in b.live  # nothing reached Claude
        await b.on_media(room, OWNER, "image", "/nowhere.png", "x.png", "image/png")
        assert t.texts(room)[-1].startswith("This chat is closed.")
        n = len(t.sent)
        await b.on_message(room, "@stranger:test", "hi")
        assert len(t.sent) == n

    run(go())


def test_leaving_it_yourself_or_a_stranger_joining_leaves_at_once(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        a = await b._new_chat("a", None)
        c = await b._new_chat("c", None)
        await b.on_message(a, OWNER, "!close")
        await b.on_message(c, OWNER, "!close")
        await b.on_owner_left(a)
        assert a in t.left and a not in s.leave_due
        await b.on_stranger(c, "@stranger:test", "join")
        assert c in t.left and c not in s.leave_due
        assert State(s.path).leave_due == {}

    run(go())


def test_mirror_chats_are_marked_too(make_bridge, tmp_path):
    async def go():
        b, t, s = delayed(make_bridge)
        b.mirrors = Mirrors(b, ["claude"], projects=tmp_path)
        s.mirrors["sid"] = Mirror(session_id="sid", room_id="!m:test", name="x", cwd="/")
        await b.on_message("!m:test", OWNER, "/exit")
        assert "sid" not in s.mirrors and t.tombstones == [("!m:test", LOBBY, "This chat is closed.")]
        assert "!m:test" in s.leave_due and "!m:test" not in t.left

    run(go())


def test_subagent_chats_are_marked_and_forgotten(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        room = await b._new_chat("a", None)
        s.subrooms["!s:test"] = SubRoom(room_id="!s:test", chat_room=room, name="a › 1. x", done=True)
        await b.on_message(room, OWNER, "!close")
        await t.until(lambda: "!s:test" not in s.subrooms)
        assert ("!s:test", LOBBY, "This chat is closed.") in t.tombstones
        assert "!s:test" in s.leave_due and "!s:test" not in t.left

    run(go())


def test_delayed_leaves_survive_a_restart_and_old_files_load(make_bridge, cfg, tmp_path):
    async def go():
        from conftest import FakeTransport
        from wrong_number.core import Bridge

        path = tmp_path / "old.json"
        path.write_text(json.dumps({"lobby": LOBBY, "chats": []}))
        assert State(path).leave_due == {}  # a state.json from before this
        path.write_text(json.dumps({"lobby": LOBBY, "leave_due": {"!a:test": 5, "!b:test": time.time() + 3600,
                                                                    "!c:test": "nonsense"}}))
        state = State(path)
        assert set(state.leave_due) == {"!a:test", "!b:test"}
        cfg.close_leave_delay_hours = 72
        t = FakeTransport()
        b = Bridge(cfg, state, t)
        await b.close_stale()  # the minute check
        assert t.archived == ["!a:test"] and set(State(path).leave_due) == {"!b:test"}

    run(go())


def test_a_failed_delayed_leave_is_tried_again(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        s.leave_due["!x:test"] = 1.0
        real = t.leave

        async def broken(room_id, reason=""):
            raise RuntimeError("server down")

        t.leave = broken
        await b.leave_closed()
        assert "!x:test" in s.leave_due
        t.leave = real
        await b.leave_closed()
        assert t.archived == ["!x:test"] and s.leave_due == {}

    run(go())


def test_turning_the_delay_off_leaves_waiting_rooms_now(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        s.leave_due["!x:test"] = time.time() + 3600
        b.cfg.close_leave_delay_hours = 0
        await b.leave_closed()
        assert t.archived == ["!x:test"]

    run(go())


def test_matrix_transport_marks_only_rooms_the_bot_made(cfg, tmp_path):
    from nio import RoomGetStateResponse, RoomPutStateResponse

    from wrong_number.matrix import MatrixTransport

    def create(sender):
        return [{"type": "m.room.create", "state_key": "", "sender": sender, "content": {}}]

    class Client:
        def __init__(self):
            self.put = []
            self.creator = {}

        async def room_get_state(self, room_id):
            return RoomGetStateResponse(create(self.creator[room_id]), room_id)

        async def room_put_state(self, room_id, kind, content, state_key=""):
            self.put.append((room_id, kind, content))
            return RoomPutStateResponse("$e", room_id)

    async def go():
        tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
        tr.client = client = Client()
        client.creator = {"!ours:test": "@bot:test", "!yours:test": OWNER}
        assert await tr.tombstone("!ours:test", LOBBY, "This chat is closed.")
        assert not await tr.tombstone("!yours:test", LOBBY, "This chat is closed.")
        assert client.put == [("!ours:test", "m.room.tombstone",
                               {"body": "This chat is closed.", "replacement_room": LOBBY})]

    run(go())


def test_a_leave_that_keeps_failing_backs_off_and_is_given_up(make_bridge, caplog):
    import logging

    from wrong_number.core import LEAVE_RETRY_WAITS

    async def go():
        b, t, s = delayed(make_bridge)
        s.leave_due["!x:test"] = 1.0
        tries = []

        async def broken(room_id, reason=""):
            tries.append(room_id)
            raise RuntimeError("server down")

        t.leave = broken
        now = 1000.0
        with caplog.at_level(logging.WARNING, logger="wrong_number"):
            for _ in range(5 * 24 * 60):  # five days of minute checks
                await b.leave_closed(now=now)
                now += 60
        assert len(tries) == len(LEAVE_RETRY_WAITS) + 1  # not every minute
        assert sum(LEAVE_RETRY_WAITS) >= 3 * 86400  # a server down for days is waited out
        assert "!x:test" not in s.leave_due and "!x:test" not in State(s.path).leave_due
        traces = [r for r in caplog.records if r.exc_info]
        assert len(traces) == 1  # the traceback once, then one line per try
        assert sum("giving up on leaving !x:test" in r.getMessage() for r in caplog.records) == 1

    run(go())


def joinable(t, joined: set):
    """The transport tells whether you joined a room, like MatrixTransport.owner_joined."""
    async def owner_joined(room_id):
        return room_id in joined
    t.owner_joined = owner_joined


def test_clear_marks_the_old_lobby_only_once_you_joined_the_new_one(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        joined = {LOBBY}
        joinable(t, joined)
        await b.on_message(LOBBY, OWNER, "clear")
        new = s.lobby
        # only invited to the new lobby: Element X would keep listing the old one, so it isn't marked yet
        assert t.tombstones == [] and LOBBY in s.leave_due and LOBBY not in t.left
        assert State(s.path).lobby_joined is False and LOBBY not in State(s.path).replaced_by
        await b.on_message(LOBBY, OWNER, "list")
        assert t.texts(LOBBY)[-1].startswith("This chat is closed.")
        # a chat closed meanwhile waits too
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "!close")
        assert t.tombstones == [] and room in s.leave_due
        await b.leave_closed()  # the minute check asks the server: not joined yet
        assert t.tombstones == [] and t.left == []
        joined.add(new)
        await b.leave_closed()  # now joined: both marked, still not left
        assert sorted(t.tombstones) == sorted([(LOBBY, new, "This chat is closed."),
                                               (room, new, "This chat is closed.")])
        assert t.left == [] and State(s.path).replaced_by == {LOBBY: new, room: new}
        assert State(s.path).lobby_joined is True
        # once joined, a chat closed later is marked at once
        other = await b._new_chat("b", None)
        await b.on_message(other, OWNER, "!close")
        assert t.tombstones[-1] == (other, new, "This chat is closed.")

    run(go())


def test_your_join_marks_the_waiting_rooms_at_once(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        joinable(t, {LOBBY})
        await b.on_message(LOBBY, OWNER, "clear")
        assert t.tombstones == []
        await b.on_owner_joined("!elsewhere:test")
        assert t.tombstones == []
        await b.on_owner_joined(s.lobby)
        assert t.tombstones == [(LOBBY, s.lobby, "This chat is closed.")]

    run(go())


def test_never_joining_the_new_lobby_still_leaves_the_old_one_when_due(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        joinable(t, {LOBBY})
        await b.on_message(LOBBY, OWNER, "clear")
        await b.leave_closed(now=time.time() + 73 * 3600)
        assert t.archived == [LOBBY] and s.leave_due == {} and t.tombstones == []

    run(go())


def test_leaving_an_old_lobby_early_points_its_chats_at_the_current_lobby(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "!close")  # marked as replaced by the first lobby
        assert t.tombstones == [(room, LOBBY, "This chat is closed.")]
        await b.on_message(LOBBY, OWNER, "clear")
        new = s.lobby
        await b.on_owner_left(LOBBY)  # you left the old lobby early
        assert LOBBY in t.left and LOBBY not in s.leave_due
        # your app may forget the old lobby ("Clear cache"), so the chat now points at the current one
        assert t.tombstones[-1] == (room, new, "This chat is closed.")
        assert room in s.leave_due and room not in t.left and State(s.path).replaced_by[room] == new

    run(go())


def test_leaving_an_old_lobby_before_you_joined_the_new_one_makes_its_chats_wait(make_bridge):
    async def go():
        b, t, s = delayed(make_bridge)
        joinable(t, {LOBBY})
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "!close")
        await b.on_message(LOBBY, OWNER, "clear")
        new = s.lobby
        await b.on_owner_left(LOBBY)
        assert room not in s.replaced_by and room in s.leave_due
        await b.on_owner_joined(new)
        assert t.tombstones[-1] == (room, new, "This chat is closed.")

    run(go())


def test_old_files_count_waiting_rooms_as_marked(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"lobby": LOBBY, "leave_due": {"!a:test": time.time() + 3600}}))
    state = State(path)
    assert state.replaced_by == {"!a:test": ""} and state.lobby_joined is True
    state.save()
    assert State(path).replaced_by == {"!a:test": ""}
