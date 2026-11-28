"""Each chat's own name and picture for Claude."""

import asyncio

from wrong_number.config import Chat, Mirror, State
from wrong_number.core import PICTURES

OWNER = "@me:test"


def test_there_are_30_pictures():
    assert sorted(p.name for p in PICTURES.glob("[0-9][0-9].png")) == [f"{n:02}.png" for n in range(1, 31)]


def test_new_chats_get_their_name_and_different_pictures(make_bridge):
    async def go():
        b, t, s = make_bridge()
        rooms = [await b._new_chat(f"chat {n}", None) for n in range(30)]
        assert [name for _, name, _ in t.looks] == [f"chat {n}" for n in range(30)]
        assert len({s.chats[r].picture for r in rooms}) == 30  # all 30 before any repeats
        assert len({pic for _, _, pic in t.looks}) == 30
        # one more shares a picture rather than failing
        extra = await b._new_chat("chat 30", None)
        assert 1 <= s.chats[extra].picture <= 30

    asyncio.run(go())


def test_pictures_go_round_in_turn_and_skip_ones_in_use(make_bridge):
    async def go():
        b, t, s = make_bridge()
        first = await b._new_chat("a", None)
        pic = s.chats[first].picture
        s.picture_next = s.picture_order.index(pic)  # the turn comes back to a's picture
        second = await b._new_chat("b", None)
        assert s.chats[second].picture != pic  # a still has it open
        await b._close(s.chats[first], leave=True, tell_lobby=False)
        s.picture_next = s.picture_order.index(pic)
        third = await b._new_chat("c", None)
        assert s.chats[third].picture == pic  # free again

    asyncio.run(go())


def test_renaming_a_chat_renames_claude_in_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("old", None)
        pic = s.chats[room].picture
        await b.on_room_renamed(room, "jasp sweep", OWNER)
        assert t.looks[-1][:2] == (room, "jasp sweep")
        assert s.chats[room].picture == pic  # keeps its picture

    asyncio.run(go())


def test_older_chats_and_mirrors_get_pictures_on_start(make_bridge):
    async def go():
        b, t, s = make_bridge()
        s.chats["!old:test"] = Chat(room_id="!old:test", name="old", cwd="/")
        s.mirrors["sid"] = Mirror(session_id="sid", room_id="!mirror:test", name="site", cwd="/")
        b.mirrors = object()
        await b.dress_all()
        assert {(r, n) for r, n, _ in t.looks} == {("!old:test", "old"), ("!mirror:test", "site"), ("!lobby:test", "Lobby")}
        assert s.chats["!old:test"].picture and s.mirrors["sid"].picture
        t.looks.clear()
        await b.dress_all()
        assert t.looks == []  # once only

    asyncio.run(go())


def test_pictures_can_be_turned_off(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.cfg.chat_pictures = False
        room = await b._new_chat("plain", None)
        assert t.looks == [] and s.chats[room].picture == 0

    asyncio.run(go())


def test_picture_state_survives_a_restart(tmp_path):
    s = State(tmp_path / "state.json")
    s.picture_order = [3, 1, 2]
    s.picture_next = 2
    s.picture_urls = {"01.png": "mxc://test/abc"}
    s.chats["!r:test"] = Chat(room_id="!r:test", name="x", cwd="/", picture=7)
    s.save()
    again = State(tmp_path / "state.json")
    assert again.picture_order == [3, 1, 2] and again.picture_next == 2
    assert again.picture_urls == {"01.png": "mxc://test/abc"} and again.chats["!r:test"].picture == 7


def test_the_lobby_is_called_lobby_with_its_own_picture(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.dress_all()
        assert t.renamed == [("!lobby:test", "Lobby")]
        assert t.looks == [("!lobby:test", "Lobby", "lobby.png")]
        await b.dress_all()
        assert len(t.renamed) == 1  # once only
        room = await b._new_chat("a", None)
        assert s.chats[room].picture  # chats never get the lobby's picture
        assert t.looks[-1][2] != "lobby.png"

    asyncio.run(go())
