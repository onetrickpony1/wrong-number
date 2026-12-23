"""A resident chat's own commands: `!word` runs a program with Claude stopped, only for you and only in that chat."""
import asyncio
import json
import os
import signal
import sys
import time

import pytest

from wrong_number import core, own_commands
from wrong_number.config import Config, load_config, save_config

OWNER = "@me:test"
PROGRAM = """
import json, os, sys
print("ran", json.dumps(sys.argv[1:]))
json.dump({k: v for k, v in os.environ.items() if k.startswith("WRONG_NUMBER_")}, open("env.json", "w"))
if "wipe" in sys.argv:
    os.unlink(os.environ["TRANSCRIPT"])
"""


async def opened(make_bridge, tmp_path, monkeypatch):
    """A resident chat "box" with `!tidy`, whose Claude has answered once."""
    (tmp_path / "tidy.py").write_text(PROGRAM)
    b, t, s = make_bridge()
    b.cfg.resident = [{"name": "box", "folder": str(tmp_path), "commands": {
        "tidy": f"{sys.executable} {tmp_path / 'tidy.py'} first", "stop": "false"}}]
    await b.keep_residents()
    room = s.find("box").room_id
    await b.on_message(room, OWNER, "hello")
    await t.wait_for(lambda: "echo:hello" in t.texts(room))
    await t.until(lambda: s.chats[room].session_id and not b.live[room].session.busy)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}")
    monkeypatch.setenv("TRANSCRIPT", str(transcript))
    monkeypatch.setattr(core, "_transcript", lambda chat: transcript)
    return b, t, s, room


def ran(t, room):
    return [x for x in t.texts(room) if x.startswith("ran ")]


def test_it_runs_with_claude_stopped_and_the_conversation_carries_on(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        session, old = b.live[room].session, s.chats[room].session_id
        await b.on_message(room, OWNER, "!Tidy 10 minutes; $(rm x)", sent=time.time() - 30)
        assert ran(t, room) == ['ran ["first", "10", "minutes;", "$(rm", "x)"]']  # arguments, never a shell
        assert not session.running and s.chats[room].session_id == old
        env = json.loads((tmp_path / "env.json").read_text())
        assert env["WRONG_NUMBER_CHAT"] == room and 25 < time.time() - float(env["WRONG_NUMBER_ASKED_AT"]) < 60
        assert env["WRONG_NUMBER_FILES"].startswith(str(b.cfg.files))
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "resumed echo:again" in t.texts(room))
        assert "echo:!Tidy" not in " ".join(t.texts(room))
        await b.shutdown()
    asyncio.run(go())


def test_a_conversation_the_program_deleted_starts_anew(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        await b.on_message(room, OWNER, "/btw what was the name of the clinic?")
        await t.wait_for(lambda: any("history:0" in x for x in t.texts(room)))
        s.chats[room].read_folders = ["Other 1a2b3c4d"]  # it came from another chat, whose files it could read
        await b.on_message(room, OWNER, "!tidy wipe")
        assert ran(t, room) and s.chats[room].session_id == ""
        assert not s.chats[room].read_folders and not s.chats[room].past  # gone: nothing to resume
        await b.on_message(room, OWNER, "!retry")
        assert not any(x == "echo:hello" for x in t.texts(room)[-1:])
        await b.on_message(room, OWNER, "/btw and now?")  # nor are the side questions passed on
        await t.wait_for(lambda: any("side:and now?" in x for x in t.texts(room)))
        assert "side:and now?|history:0" in t.texts(room)[-1]
        await b.shutdown()
    asyncio.run(go())


def test_while_claude_works_it_waits_for_the_reply(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_message(room, OWNER, "!tidy")
        assert t.texts(room)[-1] == "`!tidy` runs once this reply is done." and not ran(t, room)
        await b.on_message(room, OWNER, "release")
        await t.wait_for(lambda: ran(t, room))
        assert "held done" in t.texts(room) and len(ran(t, room)) == 1 and not b.live[room].own_pending
        await b.shutdown()
    asyncio.run(go())


def test_a_command_that_waits_survives_a_restart(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        await b.on_message(room, OWNER, "!tidy 10 minutes", sent=time.time() - 30)
        await b.shutdown()
        await b.apply_fresh()  # a check that comes as it stops starts nothing any more
        assert not ran(t, room)
        b, t, s = make_bridge()
        assert s.chats[room].own_pending
        await b.after_restart()
        await t.wait_for(lambda: ran(t, room))
        assert ran(t, room) == ['ran ["first", "10", "minutes"]'] and not s.chats[room].own_pending
        env = json.loads((tmp_path / "env.json").read_text())
        assert time.time() - float(env["WRONG_NUMBER_ASKED_AT"]) > 25  # still counts from when you sent it
        await b.shutdown()
        b, t, s = make_bridge()
        await b.after_restart()
        await t.until(lambda: not b._tasks)
        assert not ran(t, room)  # once is enough
        await b.shutdown()
    asyncio.run(go())


def test_a_command_cut_off_by_a_restart_is_said_and_not_run_again(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        running = asyncio.Event()

        async def slow(*a, **kw):
            running.set()
            await asyncio.Event().wait()
        with monkeypatch.context() as patch:
            patch.setattr(own_commands, "run", slow)
            command = asyncio.create_task(b.on_message(room, OWNER, "!tidy"))
            await running.wait()
        saved = s.path.read_text()  # what a power cut would leave

        async def away(*a, **kw):
            return ""  # the chat server is out of reach too, so it is only said after the restart
        monkeypatch.setattr(t, "send", away)
        command.cancel()
        await asyncio.gather(command, return_exceptions=True)
        await b.shutdown()
        assert '"started": true' in saved and '"started": true' in s.path.read_text()
        b, t, s = make_bridge()
        await b.after_restart()
        await t.until(lambda: not b._tasks)
        assert len(t.texts(room)) == 1 and t.texts(room)[0].startswith("`!tidy` was running when wrong-number stopped")
        assert not ran(t, room) and not s.chats[room].own_pending and not s.chats[room].cut_off
        await b.shutdown()
    asyncio.run(go())


def test_a_waiting_command_that_cant_run_any_more_says_so(make_bridge, tmp_path, monkeypatch):
    async def go():
        for how in ("gone", "close"):
            b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
            await b.on_message(room, OWNER, "hold")
            await t.until(lambda: b.live[room].session and b.live[room].session.busy)
            await b.on_message(room, OWNER, "!tidy")
            if how == "gone":  # taken out of config.toml since
                b.cfg.resident[0]["commands"] = {}
                await b.on_message(room, OWNER, "release")
                await t.wait_for(lambda: any("isn't one of this chat's commands any more" in x for x in t.texts(room)))
                await b.on_message(room, OWNER, "!close")
            else:
                await b.on_message(room, OWNER, "!close")
                assert t.texts(room)[-1].startswith("`!tidy` didn't run. Chat closed.")
            assert not s.chats[room].own_pending and not ran(t, room)
            await b.shutdown()
    asyncio.run(go())


@pytest.mark.parametrize("broken", [None, "x", [None, {"word": "tidy"}, {"word": 3, "args": [], "sent": 1},
                                                 {"word": "tidy", "args": [1], "sent": 1}]])
def test_a_state_file_edited_by_hand_or_from_before_is_read(make_bridge, tmp_path, monkeypatch, broken):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        await b.shutdown()
        data = json.loads(s.path.read_text())
        for chat in data["chats"]:
            for key in ("fresh_pending", "own_pending", "cut_off", "past", "working", "on_way"):
                chat.pop(key, None)
            if broken is not None:
                chat.update(own_pending=broken, fresh_pending="yes", cut_off=3, past=broken, working="x", on_way="x")
        s.path.write_text(json.dumps(data))
        b, t, s = make_bridge()
        await b.after_restart()
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: t.texts(room))
        assert t.texts(room)[0] == "resumed echo:again"
        await b.shutdown()
    asyncio.run(go())


def test_commands_a_fresh_start_and_messages_go_in_the_order_you_sent_them(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        await b.on_message(room, OWNER, "hold")
        await t.until(lambda: b.live[room].session and b.live[room].session.busy)
        for text in ("!tidy before", "!fresh", "a new subject", "!tidy after"):
            await b.on_message(room, OWNER, text)
        await b.live[room].session.send("release")
        await t.wait_for(lambda: len(ran(t, room)) == 2)
        said = [x for x in t.texts(room) if x.startswith(("held done", "ran ", "Fresh session.", "echo:a"))]
        assert [x.split(".")[0] for x in said] == ["held done", 'ran ["first", "before"]', "Fresh session",
                                                   "echo:a new subject", 'ran ["first", "after"]']
        await b.shutdown()
    asyncio.run(go())


@pytest.mark.parametrize("how", ["shutdown", "service manager"])
def test_one_cut_off_as_wrong_number_stops_says_so_and_isnt_run_again(make_bridge, tmp_path, monkeypatch, how):
    if sys.platform == "win32" and how == "service manager":
        pytest.skip("Windows has no such signals")

    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        (tmp_path / "tidy.py").write_text("import os, time; open('pid', 'w').write(str(os.getpid())); time.sleep(60)")
        run = asyncio.create_task(b.on_message(room, OWNER, "!tidy"))
        await t.until(lambda: (tmp_path / "pid").exists() and (tmp_path / "pid").read_text())
        if how == "service manager":
            os.kill(int((tmp_path / "pid").read_text()), signal.SIGTERM)
        begun = time.monotonic()
        await b.shutdown()
        await asyncio.gather(run, return_exceptions=True)
        assert time.monotonic() - begun < 10
        said = [x for x in t.texts(room) if "was cut off" in x]
        assert len(said) == 1 and "may be half done" in said[0] and "exit code" not in " ".join(t.texts(room))
        assert not s.chats[room].own_pending  # and isn't said again after the restart
    asyncio.run(go())


def test_edits_typos_the_computer_and_other_chats_dont_run_it(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, monkeypatch)
        await b.on_owner_edit(room, OWNER, "!tidy")
        assert "Edits don't run `!tidy`" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!tidi")
        assert "`!tidy`" in t.texts(room)[-1] and "Did you mean" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!tidy", origin="terminal")
        assert "came from the computer" in t.texts(room)[-1]
        await b.on_message(room, "@someone:test", "!tidy")
        await b.on_message(room, OWNER, "!help")
        assert "**This chat's own**: `!tidy`\n" in t.texts(room)[-1]
        await b.on_message(s.lobby, OWNER, "new other")
        other = s.find("other").room_id
        await b.on_message(other, OWNER, "!tidy up")
        await t.wait_for(lambda: "echo:!tidy up" in t.texts(other))
        assert not ran(t, room) and not ran(t, other)
        await b.on_message(room, OWNER, "!stop")  # a built-in command can't be replaced
        assert t.texts(room)[-1] == "Nothing is running."
        await b.shutdown()
    asyncio.run(go())


def python(tmp_path, code, **kw):
    return asyncio.run(own_commands.run([sys.executable, "-c", code], str(tmp_path), {}, **kw))


def test_a_program_that_fails_or_hangs_says_so(tmp_path):
    def said(*argv, **kw):
        return asyncio.run(own_commands.run(list(argv), str(tmp_path), {}, **kw))
    assert "couldn't be started" in said("/no/such/program")
    code = "import sys; print('bad day', file=sys.stderr); sys.exit(3)"
    assert "exit code 3" in said(sys.executable, "-c", code) and "bad day" in said(sys.executable, "-c", code)
    assert "stopped it" in said(sys.executable, "-c", "import time; time.sleep(30)", timeout=0.3)
    assert said(sys.executable, "-c", "print('x' * 9000)").endswith("(cut here)")
    code = "print('```\\n' + 'x = 1\\n' * 2000)"
    assert said(sys.executable, "-c", code).endswith("\n```\n… (cut here)")
    assert said(sys.executable, "-c", "") == "Done."
    assert "couldn't be started" in said(sys.executable, "-c", "", "a\0b")


@pytest.mark.parametrize("silent", [False, True])
def test_a_failure_is_said_below_what_the_program_printed(tmp_path, silent):
    fails = "import sys; print({}); print('a detail', file=sys.stderr); sys.exit('disk full')"
    said = python(tmp_path, fails.format("'Looking for messages'"), silent=silent)
    assert said.startswith("Looking for messages\n\n⚠️ `") and said.endswith("failed (exit code 1): disk full")
    said = python(tmp_path, fails.format("'x' * 200000"), silent=silent)  # however much it printed
    assert "… (cut here)\n\n⚠️" in said and said.endswith("disk full") and len(said) < own_commands.OUTPUT_MAX + 200
    assert python(tmp_path, "import sys; print('odd', file=sys.stderr); print('ok')", silent=silent) == "ok"


HELPER = """
import pathlib, sys, time
while not pathlib.Path("go").exists():
    time.sleep(0.05)
print("still going", flush=True)
print("on both", file=sys.stderr, flush=True)
pathlib.Path("helped").touch()
"""


def test_a_program_left_in_the_background_goes_on_and_holds_nothing_up(tmp_path):
    (tmp_path / "helper.py").write_text(HELPER)
    begun = time.monotonic()
    said = python(tmp_path, "import subprocess, sys; subprocess.Popen([sys.executable, 'helper.py']); print('done')",
                  timeout=20)
    assert said == "done" and time.monotonic() - begun < 15
    (tmp_path / "go").touch()  # and it can still print: nobody closed that on it
    while not (tmp_path / "helped").exists() and time.monotonic() - begun < 40:
        time.sleep(0.05)
    assert (tmp_path / "helped").exists()


def test_what_was_printed_before_the_time_limit_is_kept(tmp_path):
    said = python(tmp_path, "import time; print('half way', flush=True); time.sleep(60)", timeout=3)
    assert said.startswith("half way\n\n⚠️") and "stopped it" in said


def test_no_output_file_is_left_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(own_commands.tempfile, "tempdir", str(tmp_path))
    assert python(tmp_path, "print('x')") == "x" and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("table", [None, [], {"two words": "x"}, {"x": ""}, {"x": 3}, {"x": "'open"}])
def test_a_broken_table_is_left_out(table):
    assert own_commands.commands_of({"commands": table}) == {}


def test_the_table_survives_saving_the_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[[resident]]\nname = "box"\nfolder = "~/x"\n[resident.commands]\nforget = "~/bin/b forget"\n')
    save_config(load_config(path), path)
    cfg = load_config(path)
    assert isinstance(cfg, Config) and own_commands.commands_of(cfg.resident[0])["forget"][1:] == ["forget"]


def test_a_windows_path_keeps_its_backslashes(monkeypatch):
    monkeypatch.setattr(own_commands.os, "name", "nt")
    monkeypatch.setattr(own_commands.os.path, "expanduser", lambda p: p)
    assert own_commands.program_of(r"C:\Tools\box.exe tapped") == [r"C:\Tools\box.exe", "tapped"]
    assert own_commands.program_of(r'"C:\Program Files\Box\box.exe" tapped') == [r"C:\Program Files\Box\box.exe", "tapped"]
