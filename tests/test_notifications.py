"""What buzzes the phone: !mute, quiet hours, buzz_after_seconds, and the lobby's status overview."""
import asyncio
import json
import time
from datetime import datetime

from wrong_number import notifying
from wrong_number.config import Chat, Config, State
from wrong_number.notifying import in_quiet, parse_quiet

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def sent(t, room, needle):
    """(text, notice) of the first message in room containing needle."""
    return next((x, n) for r, x, n in t.sent if r == room and needle in x)


def no_quiet(monkeypatch, on=False):
    monkeypatch.setattr(notifying, "in_quiet", lambda window, now=None: on and bool(window))


# quiet hours


def test_parse_quiet():
    assert parse_quiet("23-08") == "23:00-08:00"
    assert parse_quiet("22:30-7") == "22:30-07:00"
    assert parse_quiet("9 to 17") == "09:00-17:00"
    assert parse_quiet("off") == ""
    for bad in ("25-08", "8-8", "soon", "23", "12:61-13"):
        assert parse_quiet(bad) is None


def test_quiet_windows_across_midnight():
    at = lambda h, m=0: datetime(2026, 11, 28, h, m)
    assert in_quiet("23:00-08:00", at(23)) and in_quiet("23:00-08:00", at(2)) and in_quiet("23:00-08:00", at(7, 59))
    assert not in_quiet("23:00-08:00", at(8)) and not in_quiet("23:00-08:00", at(22, 59)) and not in_quiet("23:00-08:00", at(12))
    assert in_quiet("09:00-17:00", at(9)) and not in_quiet("09:00-17:00", at(17)) and not in_quiet("09:00-17:00", at(3))
    assert not in_quiet("", at(3)) and not in_quiet("garbage", at(3))


def test_quiet_command_saves_and_silences_questions(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(s.lobby, OWNER, "quiet 23-08")
        assert s.quiet == "23:00-08:00"
        assert "Quiet hours set to 23:00-08:00" in t.texts(s.lobby)[-1]
        assert State(s.path).quiet == "23:00-08:00"  # kept in state.json
        await b.on_message(s.lobby, OWNER, "quiet whenever")
        assert "quiet 23-08" in t.texts(s.lobby)[-1] and s.quiet == "23:00-08:00"
        no_quiet(monkeypatch, on=True)  # it's night now
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        assert sent(t, room, "Allow Bash?")[1] is True  # a question, and still no buzz
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: any("allow:" in x for x in t.texts(room)))
        assert sent(t, room, "allow:")[1] is True
        await b.on_message(s.lobby, OWNER, "quiet")
        assert "It's quiet now" in t.texts(s.lobby)[-1]
        await b.on_message(s.lobby, OWNER, "!quiet off")
        assert s.quiet == "" and "off" in t.texts(s.lobby)[-2]
        assert "While it was quiet" in t.texts(s.lobby)[-1]  # #56: what happened meanwhile
        await b.shutdown()
    run(go())


def test_quiet_hours_silence_notify(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        s.quiet = "00:00-23:59"
        no_quiet(monkeypatch, on=True)
        await b.notify("", "build finished")
        assert sent(t, s.lobby, "build finished")[1] is True
        s.quiet = ""
        await b.notify("", "again")
        assert sent(t, s.lobby, "again")[1] is False
    run(go())


# !mute


def test_mute_replies_keeps_questions_buzzing(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        assert sent(t, room, "echo:hello")[1] is False  # buzzes, as before
        await b.on_message(room, OWNER, "!mute")
        assert s.chats[room].mute == "replies" and "Questions still buzz" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "echo:again" in t.texts(room))
        assert sent(t, room, "echo:again")[1] is True
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        assert sent(t, room, "Allow Bash?")[1] is False  # questions still buzz
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: any("allow:" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "!mute all")
        assert s.chats[room].mute == "all"
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: sum("Allow Bash?" in x for x in t.texts(room)) == 2)
        assert [n for r, x, n in t.sent if r == room and "Allow Bash?" in x][-1] is True
        await b.on_message(room, OWNER, "no")
        await t.wait_for(lambda: any("deny:" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "!status")
        assert "everything muted" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!help")
        assert "!mute" in t.texts(room)[-1] and "everything muted" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!unmute")
        assert s.chats[room].mute == ""
        await b.on_message(room, OWNER, "!mute loudly")
        assert "Use `!mute`" in t.texts(room)[-1] and s.chats[room].mute == ""
        await b.on_message(room, OWNER, "last")
        await t.wait_for(lambda: "echo:last" in t.texts(room))
        assert sent(t, room, "echo:last")[1] is False
        await b.shutdown()
    run(go())


def test_mute_is_saved_and_old_state_loads(tmp_path):
    state = State(tmp_path / "state.json")
    state.chats["!r"] = Chat(room_id="!r", name="c", cwd="/", mute="all")
    state.save()
    assert State(tmp_path / "state.json").chats["!r"].mute == "all"
    old = {"lobby": "!l", "chats": [{"room_id": "!o", "name": "old", "cwd": "/"}],
           "mirrors": [{"session_id": "s", "room_id": "!m", "name": "m", "cwd": "/"}]}
    (tmp_path / "old.json").write_text(json.dumps(old))
    loaded = State(tmp_path / "old.json")
    assert loaded.chats["!o"].mute == "" and loaded.quiet == ""
    assert loaded.mirrors["s"].mute == "" and loaded.mirrors["s"].remote_id == "" and not loaded.mirrors["s"].waiting_event


# only long turns buzz


def test_buzz_after_short_turn_is_quiet(make_bridge, cfg, monkeypatch):
    no_quiet(monkeypatch)
    cfg.buzz_after_seconds = 3600

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await asyncio.sleep(0.1)
        assert sent(t, room, "echo:hello")[1] is True
        assert not any("Done after" in x for x in t.texts(room))
        await b.on_message(room, OWNER, "tools")  # no text: a quiet "✓ Done after ..."
        await t.wait_for(lambda: any(x.startswith("✓ Done after") for x in t.texts(room)))
        assert sent(t, room, "✓ Done after")[1] is True
        await b.shutdown()
    run(go())


def test_buzz_after_long_turn_buzzes_once_at_the_end(make_bridge, cfg, monkeypatch):
    no_quiet(monkeypatch)
    cfg.buzz_after_seconds = 1

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "slowturn")
        await t.until(lambda: b.live[room].session is not None and b.live[room].session.busy)
        await asyncio.sleep(1.2)
        await b.on_message(room, OWNER, "x\nmore")
        await t.wait_for(lambda: any("Done after" in x for x in t.texts(room)))
        assert sent(t, room, "slow done")[1] is True  # the reply itself is quiet
        text, notice = sent(t, room, "✓ Done after")
        assert notice is False and "slow done" in text  # one buzz, with the start of the reply
        await b.shutdown()
    run(go())


def test_finish_note_respects_mute(make_bridge, cfg, monkeypatch):
    no_quiet(monkeypatch)
    cfg.buzz_after_seconds = 5

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        long_ago = time.monotonic() - 60
        await b.finish_note(live, {"turn_text": ["All done"], "tools": 1, "started": long_ago})
        assert sent(t, room, "✓ Done after 1 min")[1] is False
        live.chat.mute = "replies"
        await b.finish_note(live, {"turn_text": ["Second"], "tools": 1, "started": long_ago})
        assert not any("Second" in x for x in t.texts(room))
        await b.finish_note(live, {"turn_text": [], "tools": 2, "started": long_ago})
        assert t.sent[-1][2] is True
    run(go())


def test_buzz_after_is_a_config_key(tmp_path):
    from wrong_number.config import load_config, save_config

    path = tmp_path / "config.toml"
    save_config(Config(buzz_after_seconds=120), path)
    assert load_config(path).buzz_after_seconds == 120
    path.write_text('owner = "@me:test"\n')
    assert load_config(path).buzz_after_seconds == 0


# the status overview


def test_lobby_status_lists_every_chat(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "status")
        assert "No open chats" in t.texts(s.lobby)[-1]
        a = await chat(b, s, "alpha")
        await b.on_message(s.lobby, OWNER, "new beta")
        beta = "!room2:test"
        await b.on_message(s.lobby, OWNER, "new gamma")
        gamma = "!room3:test"
        await b.on_message(a, OWNER, "!model opus")
        await b.on_message(a, OWNER, "!mute")
        await b.on_message(a, OWNER, "slowturn")
        await t.wait_for(lambda: bool(b.live[a].activity.lines))
        await b.on_message(beta, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(beta)))
        await b.on_message(gamma, OWNER, "hi")
        await t.wait_for(lambda: "echo:hi" in t.texts(gamma))
        await t.until(lambda: not b.live[gamma].session.busy)
        s.quiet = "23:00-08:00"
        await b.on_message(s.lobby, OWNER, "!status")
        text = t.texts(s.lobby)[-1]
        lines = text.splitlines()
        assert lines[0] == "**Status**" and lines[1].startswith("🌙 Quiet hours 23:00-08:00")
        alpha = next(x for x in lines if "alpha" in x)
        assert "running a turn" in alpha and "sleep 300" in alpha and "model opus" in alpha and "🔕 muted" in alpha
        assert "waiting for your answer" in next(x for x in lines if "beta" in x)
        assert "idle" in next(x for x in lines if "gamma" in x)
        await b.on_message(a, OWNER, "x\ny")
        await b.on_message(beta, OWNER, "no")
        await b.shutdown()
    run(go())


def test_status_after_sleep(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, "dozy")
        await b.on_message(s.lobby, OWNER, "status")
        assert "**dozy**: asleep" in t.texts(s.lobby)[-1]
    run(go())
