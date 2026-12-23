"""!voice on|off per chat, and a chat called "Chat N" getting a title from its first message."""
import asyncio
import json
import sys

import pytest
from test_features import OWNER, FakeSpeaker, FakeTranscriber, chat, run

from wrong_number import session, titles
from wrong_number.core import terminal_may
from wrong_number.polls import Poll


def test_voice_on_speaks_typed_replies_and_off_stops(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!voice")
        assert "only after a voice message" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!voice on")
        assert "also spoken" in t.texts(room)[-1] and s.chats[room].voice
        await b.on_message(room, OWNER, "typed")
        await t.wait_for(lambda: bool(t.files))
        assert b.speaker.said and "typed" in b.speaker.said[0]
        assert any(c.get("voice") for c in json.loads(s.path.read_text())["chats"])
        await b.on_message(room, OWNER, "!voice")
        assert "also spoken" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!voice off")
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "echo:again" in t.texts(room))
        await asyncio.sleep(0.2)
        assert len(t.files) == 1 and not s.chats[room].voice
        await b.shutdown()
    run(go())


def test_voice_on_needs_the_voice_extra_and_the_config(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!voice on")
        assert "voice extra" in t.texts(room)[-1] and not s.chats[room].voice
        b.speaker = FakeSpeaker()
        b.cfg.voice_replies = False
        await b.on_message(room, OWNER, "!voice on")
        assert "voice_replies" in t.texts(room)[-1] and not s.chats[room].voice
        await b.on_message(room, OWNER, "!voice maybe")
        assert "!voice on" in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_voice_status_says_when_nothing_can_be_spoken(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        b.speaker = FakeSpeaker()
        await b.on_message(room, OWNER, "!voice on")
        b.speaker = None
        await b.on_message(room, OWNER, "!voice")
        assert "can't be spoken" in t.texts(room)[-1] and "voice extra" in t.texts(room)[-1]
        b.speaker = FakeSpeaker()
        b.cfg.voice_replies = False
        await b.on_message(room, OWNER, "!voice")
        assert "can't be spoken" in t.texts(room)[-1] and "voice_replies" in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_voice_from_the_terminal_only_shows():
    assert terminal_may("voice", []) and not terminal_may("voice", ["on"]) and not terminal_may("voice", ["off"])


def test_voice_on_follows_the_buzz_rules_of_the_text_reply(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!voice on")
        await b.on_message(room, OWNER, "!mute")
        await b.on_message(room, OWNER, "muted")
        await t.wait_for(lambda: "echo:muted" in t.texts(room))
        await asyncio.sleep(0.2)
        assert not t.files
        await b.on_message(room, OWNER, "!unmute")
        b.cfg.buzz_after_seconds = 3600  # does not hold a spoken reply back
        await b.on_message(room, OWNER, "loud")
        await t.wait_for(lambda: bool(t.files))
        await b.shutdown()
    run(go())


def test_voice_in_a_subagent_chat_changes_nothing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agent")
        await t.wait_for(lambda: "found it" in t.texts(room))
        await t.until(lambda: bool(s.subrooms))
        sub = next(iter(s.subrooms))
        await b.on_message(sub, OWNER, "!voice on")
        assert not s.chats[room].voice
        await b.shutdown()
    run(go())


def fake_title_command(tmp_path, monkeypatch, reply="Fix contact form", code=0, delay=0.0):
    """A stand-in for the title request: reads the prompt from stdin, answers with REPLY."""
    script = tmp_path / "fake_title.py"
    script.write_text("import sys, time\n"
                      "prompt = sys.stdin.read()\n"
                      f"time.sleep({delay})\n"
                      "open(sys.argv[1], 'w').write(prompt)\n"
                      f"print({reply!r})\n"
                      f"sys.exit({code})\n")
    seen = tmp_path / "title_seen.txt"
    monkeypatch.setattr(titles, "title_argv", lambda command: [sys.executable, str(script), str(seen)])
    return seen


def test_chat_n_gets_a_title_from_its_first_message_once(make_bridge, tmp_path, monkeypatch):
    async def go():
        seen = fake_title_command(tmp_path, monkeypatch, reply='"Fix contact form."')
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        assert s.chats[room].name == "Chat 1" and s.chats[room].name_auto
        await b.on_message(room, OWNER, "please fix the double submit on the contact form")
        await t.until(lambda: s.chats[room].name != "Chat 1")
        assert s.chats[room].name == "Fix contact form" and not s.chats[room].name_auto
        assert "double submit" in seen.read_text() and "2-5 word title" in seen.read_text()
        assert (room, "Fix contact form") in t.renamed
        assert any(look[1] == "Fix contact form" for look in t.looks)
        await t.until(lambda: any("Renamed this chat" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "another thing")
        await t.wait_for(lambda: "echo:another thing" in t.texts(room))
        await asyncio.sleep(0.2)
        assert s.chats[room].name == "Fix contact form"
        await b.shutdown()
    run(go())


def test_an_automatic_name_is_not_written_as_the_session_title(make_bridge):
    async def go():
        b, t, s = make_bridge()
        names = []
        real = b.session_factory

        def factory(handlers, **kw):
            names.append(kw.get("name"))
            return real(handlers, **kw)

        b.session_factory = factory
        b.cfg.auto_title = "off"
        await b.on_message(s.lobby, OWNER, "new")
        await b.on_message("!room1:test", OWNER, "hello")
        await t.until(lambda: bool(names))
        assert names[0] == ""
        await b.on_message(s.lobby, OWNER, "new mine")
        await b.on_message("!room2:test", OWNER, "hello")
        await t.until(lambda: len(names) == 2)
        assert names[1] == "mine"
        await b.shutdown()
    run(go())


def test_build_argv_leaves_out_an_empty_name():
    assert "--name" not in session.build_argv("claude", session_id="x", resume=False, name="")


def test_a_failing_title_request_falls_back_to_the_first_words(make_bridge, tmp_path, monkeypatch):
    async def go():
        fake_title_command(tmp_path, monkeypatch, reply="", code=1)
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        await b.on_message(room, OWNER, "Summarise the quarterly numbers for the board meeting on Thursday please")
        await t.until(lambda: s.chats[room].name != "Chat 1")
        name = s.chats[room].name
        assert name.startswith("Summarise the quarterly") and len(name) <= 40
        await b.shutdown()
    run(go())


def test_title_modes_off_and_first_words(make_bridge, tmp_path, monkeypatch):
    async def go():
        seen = fake_title_command(tmp_path, monkeypatch)
        b, t, s = make_bridge()
        b.cfg.auto_title = "off"
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        await b.on_message(room, OWNER, "hello there")
        await t.wait_for(lambda: "echo:hello there" in t.texts(room))
        await asyncio.sleep(0.3)
        assert s.chats[room].name == "Chat 1" and not seen.exists()
        b.cfg.auto_title = "first-words"
        await b.on_message(s.lobby, OWNER, "new")
        room2 = "!room2:test"
        await b.on_message(room2, OWNER, "check the backup script")
        await t.until(lambda: s.chats[room2].name != "Chat 2")
        assert s.chats[room2].name == "Check the backup script" and not seen.exists()
        await b.shutdown()
    run(go())


@pytest.mark.parametrize("kind, name, caption, reply_to, title", [
    ("voice", "v.ogg", "", "", "Plan the garden shed roof"),
    ("voice", "v.ogg", "", "$opened", "Plan the garden shed roof"),
    ("image", "IMG_2041.jpg", "Is this roof safe", "", "Is this roof safe"),
    ("file", "shed_roof_costs.csv", "", "", "Shed roof costs.csv"),
    ("file", "costs.csv", "costs.csv", "", "Costs.csv"),
])
def test_a_first_voice_message_or_file_names_the_chat_by_your_words(make_bridge, tmp_path, kind, name, caption,
                                                                    reply_to, title):
    async def go():
        b, t, s = make_bridge()
        b.cfg.auto_title = "first-words"
        b.transcriber = FakeTranscriber("Plan the garden shed roof")
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        file = tmp_path / name
        file.write_bytes(b"\xff\xd8\xff" if kind == "image" else b"x")
        await b.on_media(room, OWNER, kind, str(file), name, "", caption, reply_to=reply_to)
        await t.until(lambda: s.chats[room].name != "Chat 1")
        assert s.chats[room].name == title
        await b.shutdown()
    run(go())


def test_the_chat_is_named_by_what_you_wrote_not_by_notes_or_programs(make_bridge):
    async def go():
        b, t, s = make_bridge()
        b.cfg.auto_title = "first-words"
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        await b.notify(room, "The build is done", wake=True)  # from a program, so not your first message
        await t.wait_for(lambda: "echo:[notification] The build is done" in t.texts(room))
        await asyncio.sleep(0.2)
        assert s.chats[room].name == "Chat 1"
        await b.on_message(room, OWNER, "What else is running?", reply_to="$opened")  # sent with a quote in front
        await t.until(lambda: s.chats[room].name != "Chat 1")
        assert s.chats[room].name == "What else is running"
        await b.on_message(s.lobby, OWNER, "new")
        room2 = "!room2:test"
        await b.on_poll(room2, OWNER, Poll("$poll", "Which colour for the shed?", [("1", "Green"), ("2", "Blue")]))
        await t.until(lambda: s.chats[room2].name != "Chat 2")
        assert s.chats[room2].name == "Which colour for the shed"
        await b.shutdown()
    run(go())


def test_a_slow_title_request_times_out_and_falls_back(make_bridge, tmp_path, monkeypatch):
    async def go():
        fake_title_command(tmp_path, monkeypatch, delay=5)
        monkeypatch.setattr(titles, "TIMEOUT", 0.5)
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        await b.on_message(room, OWNER, "tidy the downloads folder")
        await t.until(lambda: s.chats[room].name != "Chat 1")
        assert s.chats[room].name == "Tidy the downloads folder"
        await b.shutdown()
    run(go())


def test_a_name_given_while_the_title_is_made_wins(make_bridge, tmp_path, monkeypatch):
    async def go():
        fake_title_command(tmp_path, monkeypatch, delay=1)
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await b.on_room_renamed(room, "Renamed by me", OWNER)
        await asyncio.sleep(1.8)
        assert s.chats[room].name == "Renamed by me"
        await b.shutdown()
    run(go())


def test_a_named_chat_keeps_its_name(make_bridge, tmp_path, monkeypatch):
    async def go():
        seen = fake_title_command(tmp_path, monkeypatch)
        b, t, s = make_bridge()
        room = await chat(b, s, "mine")
        assert not s.chats[room].name_auto
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await asyncio.sleep(0.3)
        assert s.chats[room].name == "mine" and not seen.exists()
        await b.shutdown()
    run(go())


def test_the_title_is_cleaned_and_kept_unique(make_bridge, tmp_path, monkeypatch):
    async def go():
        fake_title_command(tmp_path, monkeypatch, reply="same")
        b, t, s = make_bridge()
        await chat(b, s, "same")
        await b.on_message(s.lobby, OWNER, "new")
        auto = "!room2:test"
        await b.on_message(auto, OWNER, "hello")
        await t.until(lambda: s.chats[auto].name != "Chat 2")
        assert s.chats[auto].name == "same (2)"
        await b.shutdown()
    run(go())


def test_the_title_request_is_isolated():
    argv = titles.title_argv("claude")
    assert "-p" in argv and "--no-session-persistence" in argv
    assert "--resume" not in argv and "--session-id" not in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv and "--disable-slash-commands" in argv


def test_title_requests_share_one_private_empty_folder(tmp_path, monkeypatch):
    script = tmp_path / "pwd.py"
    script.write_text("import os, sys\nsys.stdin.read()\nprint(os.path.basename(os.getcwd()))\n")
    monkeypatch.setattr(titles, "title_argv", lambda command: [sys.executable, str(script)])

    class Cfg:
        claude_command = "claude"

    async def go():
        return await titles.model_title(Cfg(), "one"), await titles.model_title(Cfg(), "two")

    a, b = run(go())
    folder = titles.workdir()
    assert a == b == "title-workdir" == folder.name
    assert not list(folder.iterdir())
    if sys.platform != "win32":
        assert folder.stat().st_mode & 0o077 == 0


def capture_names(b):
    names = []
    real = b.session_factory

    def factory(handlers, **kw):
        names.append(kw.get("name"))
        return real(handlers, **kw)

    b.session_factory = factory
    return names


def test_every_path_that_makes_a_default_name_sets_name_auto_before_the_first_start(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.auto_title = "off"
        names = capture_names(b)
        # new: MESSAGE starts Claude at once
        await b.on_message(s.lobby, OWNER, "new: first words here")
        await t.until(lambda: len(names) == 1)
        assert names == [""] and s.chats["!room1:test"].name_auto
        # a bare !new in a chat
        await b.on_message("!room1:test", OWNER, "!new")
        room2 = "!room2:test"
        assert s.chats[room2].name_auto and s.chats[room2].name.startswith("Chat ")
        await b.on_message(room2, OWNER, "hello")
        await t.until(lambda: len(names) == 2)
        assert names[1] == ""
        # an invite with no room name
        await b.on_invite("!inv:test", OWNER, "")
        assert s.chats["!inv:test"].name_auto
        # a named one, !new NAME and an invite with a name are the owner's
        await b.on_message("!room1:test", OWNER, "!new called")
        assert not s.chats["!room3:test"].name_auto
        await b.on_invite("!inv2:test", OWNER, "Mine")
        assert not s.chats["!inv2:test"].name_auto
        await b.shutdown()
    run(go())


def test_the_new_name_is_passed_on_the_next_start(make_bridge, tmp_path, monkeypatch):
    async def go():
        fake_title_command(tmp_path, monkeypatch, reply="Fix contact form")
        b, t, s = make_bridge()
        names = capture_names(b)
        await b.on_message(s.lobby, OWNER, "new")
        room = "!room1:test"
        await b.on_message(room, OWNER, "fix the form")
        await t.until(lambda: s.chats[room].name == "Fix contact form")
        await b.on_message(room, OWNER, "!restart")
        await b.on_message(room, OWNER, "more")
        await t.until(lambda: len(names) == 2)
        assert names == ["", "Fix contact form"]
        await b.shutdown()
    run(go())


def test_the_mirror_watcher_skips_the_title_folder(make_bridge, tmp_path):
    from wrong_number.mirror import Mirrors

    async def go():
        b, t, s = make_bridge()
        m = Mirrors(b, ["claude"], projects=tmp_path / "projects")
        b.mirrors = m
        sessions = [{"sessionId": "title-1", "cwd": str(titles.workdir()), "kind": "sdk-cli", "pid": 1}]

        async def listing():
            return sessions

        m.list_sessions = listing
        await m.poll()
        await m.poll()
        assert "title-1" not in s.mirrors
        await b.shutdown()
    run(go())


def test_title_requests_run_one_at_a_time(tmp_path, monkeypatch):
    log = tmp_path / "log.txt"
    script = tmp_path / "slow.py"
    script.write_text("import sys, time\nsys.stdin.read()\n"
                      f"open({str(log)!r}, 'a').write('start\\n')\ntime.sleep(0.4)\n"
                      f"open({str(log)!r}, 'a').write('end\\n')\nprint('Title')\n")
    monkeypatch.setattr(titles, "title_argv", lambda command: [sys.executable, str(script)])

    class Cfg:
        claude_command = "claude"

    async def go():
        return await asyncio.gather(titles.model_title(Cfg(), "a"), titles.model_title(Cfg(), "b"))

    assert run(go()) == ["Title", "Title"]
    assert log.read_text().split() == ["start", "end", "start", "end"]


def test_a_timed_out_request_kills_its_whole_process_group(tmp_path, monkeypatch):
    if sys.platform == "win32":
        return
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "forker.py"
    script.write_text("import subprocess, sys, time\nsys.stdin.read()\n"
                      "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                      f"open({str(pidfile)!r}, 'w').write(str(c.pid))\ntime.sleep(60)\n")
    monkeypatch.setattr(titles, "title_argv", lambda command: [sys.executable, str(script)])
    monkeypatch.setattr(titles, "TIMEOUT", 1.5)

    class Cfg:
        claude_command = "claude"

    assert run(titles.model_title(Cfg(), "x")) == ""
    import os
    import time
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        raise AssertionError("the child of the title request was left running")


def test_first_words_and_clean_title():
    assert titles.first_words("```\ncode\n``` look at https://x.y/z the logs") == "Look at the logs"
    assert titles.clean_title('  "**Hello** world."\nsecond line') == "Hello world"
    assert len(titles.first_words("word " * 40)) <= 40
