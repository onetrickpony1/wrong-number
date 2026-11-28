"""/exit closes a chat and moves it to your archive."""

import asyncio

import pytest

from wrong_number.config import Mirror
from wrong_number.mirror import Mirrors

OWNER = "@me:test"


@pytest.mark.parametrize("word", ["/exit", "/quit", " /EXIT ", "!exit", "/close"])
def test_exit_closes_the_chat_and_archives_it(make_bridge, word):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, word)
        assert s.chats[room].closed
        assert t.archived == [room] and room in t.left
        assert any("Closed **a**" in x for x in t.texts("!lobby:test"))

    asyncio.run(go())


def test_exit_is_not_taken_as_an_answer(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("a", None)
        answered = []

        async def answer(*args, **kw):
            answered.append(args)
            return True

        b._answer = answer
        await b.on_message(room, OWNER, "/exit")
        assert s.chats[room].closed and answered == []

    asyncio.run(go())


def test_close_from_lobby_archives_but_other_closes_dont(make_bridge):
    async def go():
        b, t, s = make_bridge()
        a = await b._new_chat("a", None)
        c = await b._new_chat("c", None)
        await b.on_message("!lobby:test", OWNER, "close a")
        assert t.archived == [a]
        await b.on_owner_left(c)  # you left it yourself: nothing more to do
        assert t.archived == [a]

    asyncio.run(go())


def test_archiving_can_be_turned_off(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.cfg.archive_closed = False
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "/exit")
        assert s.chats[room].closed and t.archived == [] and room in t.left

    asyncio.run(go())


def test_exit_in_a_mirror_chat(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.mirrors = Mirrors(b, ["claude"], projects=tmp_path)
        s.mirrors["sid"] = Mirror(session_id="sid", room_id="!m:test", name="x", cwd="/")
        await b.on_message("!m:test", OWNER, "/exit")
        assert "sid" not in s.mirrors and t.archived == ["!m:test"] and "!m:test" in t.left

    asyncio.run(go())
