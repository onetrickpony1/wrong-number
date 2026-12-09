"""Mistyped commands get a "did you mean" instead of going to Claude, and edits of your own messages are not
silently dropped: an edited command runs, any other edit gets a short note."""
import asyncio

from wrong_number import core

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def test_near_commands_come_from_the_real_tables(monkeypatch):
    assert core.near_commands("stpo", core.chat_words()) == ["stop"]
    assert core.near_commands("exti", core.chat_words()) == ["exit"]
    assert core.near_commands("bwt", core.chat_words()) == ["btw"]
    assert core.near_commands("refactor", core.chat_words()) == []
    # a command registered later in CHAT_COMMANDS is suggested without further changes
    monkeypatch.setattr(core, "CHAT_COMMANDS", core.CHAT_COMMANDS | {"effort"})
    assert "effort" in core.near_commands("efort", core.chat_words())
    assert core.near_commands("nwe", core.LOBBY_COMMANDS) == ["new"]
    assert "quiet" in core.near_commands("quite", core.LOBBY_COMMANDS)  # from notifying's lobby words


def test_mistyped_command_is_not_sent_to_claude(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!stpo")
        assert "Did you mean `!stop`?" in t.texts(room)[-1]
        assert "!!" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!mod opus")
        assert "`!mode`" in t.texts(room)[-1] and "`!model`" in t.texts(room)[-1]
        # `!!` sends it to Claude as `!word`; a word not close to any command goes to Claude as before
        await b.on_message(room, OWNER, "!!stpo")
        await t.wait_for(lambda: "echo:!stpo" in t.texts(room))
        await b.on_message(room, OWNER, "!refactor the parser")
        await t.wait_for(lambda: "echo:!refactor the parser" in t.texts(room))
        assert not any(x in ("echo:!mod opus", "echo:!!stpo") for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_mistyped_stop_mid_turn_only_suggests_and_is_no_answer(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_message(room, OWNER, "!stpo")
        assert "Did you mean `!stop`?" in t.texts(room)[-1]
        assert b.live[room].session.busy  # never acted on a guess
        await b.on_message(room, OWNER, "release")
        await t.wait_for(lambda: "held done" in t.texts(room))
        assert "echo:!stpo" not in t.texts(room)
        # a waiting question isn't answered by a mistyped command
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "!stpo")
        assert b.live[room].waiting
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await b.shutdown()
    run(go())


def test_terminal_limits_unchanged(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 10m", origin="terminal")
        assert core.TERMINAL_REFUSED in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!trst 10m", origin="terminal")
        assert "Did you mean `!trust`?" in t.texts(room)[-1]  # a suggestion only, nothing runs
        assert not b.trust.active(room)
        await b.shutdown()
    run(go())


def test_lobby_typo_gets_a_short_line_not_the_help(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "nwe site fixes")
        assert t.texts(s.lobby)[-1] == "Did you mean `new site fixes`? `help` lists everything."
        await b.on_message(s.lobby, OWNER, "hello there")
        assert t.texts(s.lobby)[-1] == "`hello` isn't a command here. `help` lists everything."
        await b.on_message(s.lobby, OWNER, "help")
        assert t.texts(s.lobby)[-1] == core.LOBBY_HELP
        await b.on_message(s.lobby, OWNER, "resume")  # a real command used wrongly still shows the help
        assert t.texts(s.lobby)[-1] == core.LOBBY_HELP
        assert not b.state.open_chats()
        await b.shutdown()
    run(go())


def test_edited_command_runs_and_other_edits_get_one_note(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_owner_edit(room, OWNER, "!status")
        assert "Session" in t.texts(room)[-1] or "session" in t.texts(room)[-1]
        n = len(t.sent)
        await b.on_owner_edit(room, "@eve:x", "!close")  # only the owner
        assert len(t.sent) == n and not b.state.chats[room].closed
        await b.on_owner_edit(room, OWNER, "!stauts")
        assert "Did you mean `!status`?" in t.texts(room)[-1]
        await b.on_owner_edit(room, OWNER, "fixed prompt")
        assert t.texts(room)[-1] == core.EDIT_NOTE
        n = len(t.sent)
        await b.on_owner_edit(room, OWNER, "another fix")  # once per 10 minutes is enough
        assert len(t.sent) == n
        assert not any(x.startswith("echo:") for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_edit_never_answers_a_waiting_question(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        await b.on_owner_edit(room, OWNER, "yes")
        assert b.live[room].waiting
        assert t.texts(room)[-1] == core.EDIT_NOTE
        await b.on_message(room, OWNER, "no")
        await t.wait_for(lambda: any(x.startswith("deny:") for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_lobby_edits_only_rerun_commands_that_show_things(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new sitr fixes")
        await b.on_owner_edit(s.lobby, OWNER, "new site fixes")  # the reflex typo fix
        assert [c.name for c in b.state.open_chats()] == ["sitr fixes"]
        assert t.texts(s.lobby)[-1] == core.LOBBY_EDIT_NOTE
        for edit in ("resume 123e4567-e89b-12d3-a456-426614174000", "close sitr fixes", "clear"):
            await b.on_owner_edit(s.lobby, OWNER, edit)
            assert t.texts(s.lobby)[-1] == core.LOBBY_EDIT_NOTE
        assert [c.name for c in b.state.open_chats()] == ["sitr fixes"]
        await b.on_owner_edit(s.lobby, OWNER, "list")
        assert "sitr fixes" in t.texts(s.lobby)[-1]
        await b.on_owner_edit(s.lobby, OWNER, "nwe x")
        assert t.texts(s.lobby)[-1].startswith("Did you mean `new x`?")
        n = len(t.sent)
        await b.on_owner_edit("!unknown:x", OWNER, "anything")
        assert len(t.sent) == n
        await b.shutdown()
    run(go())


def test_matrix_passes_owner_edits_on(cfg, tmp_path):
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
    event = nio.Event.parse_event({
        "type": "m.room.message", "event_id": "$e2", "sender": OWNER, "origin_server_ts": 1,
        "content": {"msgtype": "m.text", "body": "* !model opus",
                    "m.new_content": {"msgtype": "m.text", "body": "!model opus"},
                    "m.relates_to": {"rel_type": "m.replace", "event_id": "$e1"}}})

    async def go():
        await tr._on_message(room, event)
        assert calls == [("on_owner_edit", ("!r:test", OWNER, "!model opus"))]
    run(go())


def test_btw_edit_asks_no_second_side_question(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_owner_edit(room, OWNER, "/btw what is 2+2")
        await b.on_owner_edit(room, OWNER, "!btw what is 2+2")
        await asyncio.sleep(0.3)
        assert not any("Side answer" in x for x in t.texts(room))
        assert t.texts(room)[-1] == core.EDIT_NOTE
        await b.shutdown()
    run(go())


def test_exit_with_words_gets_its_usage_not_itself_as_a_guess(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!exit now please")
        last = t.texts(room)[-1]
        assert "Did you mean" not in last and "takes nothing after it" in last
        assert not b.state.chats[room].closed
        assert core.near_commands("exit", core.chat_words()) == []
        await b.shutdown()
    run(go())


def test_double_bang_escape_needs_a_letter(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!!! urgent")
        await t.wait_for(lambda: "echo:!!! urgent" in t.texts(room))
        await b.on_message(room, OWNER, "!!stop")
        await t.wait_for(lambda: "echo:!stop" in t.texts(room))
        await b.shutdown()
    run(go())
