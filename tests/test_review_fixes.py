"""Cases from the first code review: races, lost messages, stale approvals."""
import asyncio
import os
import stat
import sys

import pytest

from wrong_number import render
from wrong_number.config import Chat, State, _write_private

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


def test_message_and_wake_at_once_start_one_process(make_bridge):
    async def go():
        b, t, s = make_bridge()
        made = []
        real = b.session_factory

        def counting(*a, **kw):
            made.append(1)
            return real(*a, **kw)

        b.session_factory = counting
        await b.on_message(s.lobby, OWNER, "new race")
        room = "!room1:test"
        await asyncio.gather(b.on_message(room, OWNER, "one"), b.notify("race", "two", wake=True))
        await t.wait_for(lambda: "echo:one" in t.texts(room) and "echo:[notification] two" in t.texts(room))
        assert len(made) == 1
        await b.shutdown()
    run(go())


def test_message_during_stop_is_not_lost(make_bridge, cfg):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new stopping")
        room = "!room1:test"
        await b.on_message(room, OWNER, "first")
        await t.wait_for(lambda: "echo:first" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        b.live[room].session.last_active -= cfg.idle_minutes * 60 + 1
        await asyncio.gather(b.reap_idle(), b.on_message(room, OWNER, "second"))
        await t.wait_for(lambda: any("echo:second" in x for x in t.texts(room)))
        assert not any("exit code" in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_wake_cannot_revive_a_closed_chat(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new gone")
        room = "!room1:test"
        await b.on_message(room, OWNER, "!close")
        n = len(t.texts(room))
        # It goes to the lobby instead (see test_core_concurrency.py), and never starts the closed chat's Claude
        assert await b.notify(room, "late", wake=True) == s.lobby
        assert room not in b.live
        assert len(t.texts(room)) == n
    run(go())


def test_always_ends_at_restart(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new perms")
        room = "!room1:test"
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "always")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await b.on_message(room, OWNER, "!restart")
        n = sum("Allow Bash?" in x for x in t.texts(room))
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: sum("Allow Bash?" in x for x in t.texts(room)) == n + 1)
        await b.on_message(room, OWNER, "no")
        await b.shutdown()
    run(go())


def test_commands_work_while_a_question_waits(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new cmds")
        room = "!room1:test"
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "!status")
        assert any("waiting for your answer" in x for x in t.texts(room))
        await b.on_message(room, OWNER, "!stop")
        await t.wait_for(lambda: "deny:The user stopped this." in t.texts(room))
        await b.on_message(room, OWNER, "!close")
        assert s.chats[room].closed
    run(go())


def test_withdrawn_question_does_not_eat_the_next_message(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new cancel")
        room = "!room1:test"
        await b.on_message(room, OWNER, "cancelme")
        await t.wait_for(lambda: "cancelled" in t.texts(room))
        await asyncio.sleep(0.1)
        assert not b.live[room].waiting
        await b.on_message(room, OWNER, "after")
        await t.wait_for(lambda: "echo:after" in t.texts(room))
        await b.shutdown()
    run(go())


def test_create_room_failure_is_reported(make_bridge):
    async def go():
        b, t, s = make_bridge()

        async def boom(name, topic=""):
            raise RuntimeError("M_LIMIT_EXCEEDED")

        t.create_room = boom
        await b.on_message(s.lobby, OWNER, "new x")
        assert any("couldn't open the chat: M_LIMIT_EXCEEDED" in x for x in t.texts(s.lobby))
    run(go())


def test_failed_prompt_send_denies(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new nosend")
        room = "!room1:test"
        real = t.send

        async def picky(room_id, text, *, notice=False):
            if "Allow Bash?" in text:
                return False
            return await real(room_id, text, notice=notice)

        t.send = picky
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any(x.startswith("deny:") for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_prompt_fences_and_html_are_safe():
    prompt = render.permission_prompt("Bash", {"command": "echo ```\n<b>hidden</b>"})
    assert "````" in prompt
    html = render.to_html(prompt)
    assert "<b>hidden</b>" not in html and "&lt;b&gt;" in html
    long = render.permission_prompt("Bash", {"command": "x" * 4000})
    assert "characters not shown" in long and "full command is in the attached file" in long
    assert render.parse_permission_reply("a") == ("no", "a")


def test_reply_fallback_is_stripped():
    body = "> <@bot:x> Allow Bash?\n> more\n\nyes"
    assert render.strip_reply_fallback(body) == "yes"
    assert render.strip_reply_fallback("yes") == "yes"
    assert render.strip_reply_fallback("> * <@bot:x> waves\n\nhi") == "hi"
    # your own quote after it stays
    assert render.strip_reply_fallback("> <@bot:x> one\n> two\n\n> two\nwhy?") == "> two\nwhy?"


@pytest.mark.parametrize("body", [
    "> the second paragraph\ndrop this one", ">_< that broke it again", "> only a quote", "> a quote\n\nand my words",
    "> <b> is the tag I mean\n\nremove it", "> <@bot:x> no empty line after it\ndrop this one",
])
def test_your_own_lines_starting_with_a_quote_mark_stay(body):
    assert render.strip_reply_fallback(body) == body


def test_halving_long_messages():
    from wrong_number.matrix import _halve

    a, b = _halve("line\n" * 100)
    assert a and b and len(a) < 400
    assert _halve("ab") == ["a", "b"]
    # each part is a good deal smaller than the whole, whatever is in it, so sending always ends
    for text in ("`" * 5000 + "py\n" + "x\n" * 900, "\n" * 50, "```" + "a" * 900, "a" * 101, "~~~\n" * 3):
        parts = _halve(text)
        assert len(parts) > 1 and all(len(p) <= max(len(text) * 3 // 4, 1) for p in parts)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_private_files_are_never_world_readable(tmp_path):
    path = tmp_path / "s.json"
    old = os.umask(0)
    try:
        _write_private(path, "secret")
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    _write_private(path, "again")
    assert path.read_text() == "again"


def test_find_ignores_closed_chats_by_id(tmp_path):
    s = State(tmp_path / "x.json")
    s.chats["!a"] = Chat("!a", "A", "/", closed=True)
    assert s.find("!a") is None and s.find("A") is None


# second review


def test_withdrawn_question_with_slow_typing_does_not_stick(make_bridge):
    async def go():
        b, t, s = make_bridge()

        async def slow_typing(room, on):
            await asyncio.sleep(0.8)

        t.typing = slow_typing
        await b.on_message(s.lobby, OWNER, "new slow")
        room = "!room1:test"
        await b.on_message(room, OWNER, "cancelme")
        await t.wait_for(lambda: "cancelled" in t.texts(room))
        await asyncio.sleep(1)
        assert not b.live[room].waiting
        await b.on_message(room, OWNER, "after")
        await t.wait_for(lambda: "echo:after" in t.texts(room))
        await b.shutdown()
    run(go())


def test_stop_during_a_question_denies_instead_of_answering(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new q")
        room = "!room1:test"
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: any("Which colour?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "!stop")
        await asyncio.sleep(0.5)
        assert "answer:no" not in t.texts(room)
        assert not b.live[room].waiting
        await b.shutdown()
    run(go())


def test_close_while_a_start_waits_leaves_no_process(make_bridge, cfg):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new orphan")
        room = "!room1:test"
        await b.on_message(room, OWNER, "first")
        await t.wait_for(lambda: "echo:first" in t.texts(room))
        live = b.live[room]
        b.live[room].session.last_active -= cfg.idle_minutes * 60 + 1
        await asyncio.gather(
            b.reap_idle(),
            b.on_message(room, OWNER, "second"),
            b.on_message(s.lobby, OWNER, "close orphan"),
        )
        await asyncio.sleep(0.5)
        assert s.chats[room].closed
        assert live.session is None or not live.session.running
        await b.shutdown()
    run(go())


def test_resume_needs_a_real_session_id(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "resume x&calc in C:\\")
        assert any("isn't a session ID" in x for x in t.texts(s.lobby))
        assert t.rooms == 0
    run(go())
