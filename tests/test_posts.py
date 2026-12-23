"""Reactions under a program's post: the owner's tap runs the chat's program, and the program can change them later."""
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import nio
import pytest

from wrong_number import control, own_commands, quotes
from wrong_number.config import State
from wrong_number.matrix import MatrixTransport
from wrong_number.posts import MOST

OWNER = "@me:test"
PROGRAM = """
import json, os, sys, time
with open("taps", "a") as fh:
    fh.write(json.dumps([*sys.argv[1:], os.environ["WRONG_NUMBER_CHAT"], os.environ["WRONG_NUMBER_ASKED_AT"]]) + "\\n")
if os.path.exists("pid"):
    open("pid", "w").write(str(os.getpid()))
while os.path.exists("wait"):
    time.sleep(0.05)
if os.path.exists("slow"):
    time.sleep(30)
if os.path.exists("say"):
    print(open("say").read())
if os.path.exists("fail"):
    sys.exit("it broke")
"""


async def opened(make_bridge, tmp_path, **entry):
    (tmp_path / "tapped.py").write_text(PROGRAM)
    b, t, s = make_bridge()
    b.cfg.resident = [{"name": "box", "folder": str(tmp_path),
                       "on_reaction": f"{sys.executable} {tmp_path / 'tapped.py'} tapped", **entry}]
    await b.keep_residents()
    return b, t, s, s.find("box").room_id


def taps(tmp_path):
    file = tmp_path / "taps"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


async def idle(b, t):
    await t.until(lambda: not b.state.taps_waiting and not b._tasks)


def test_the_owners_tap_runs_the_program_and_taking_it_back_does_too(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        made = await b.post("box", "Water the plants", react=["✅", "💤"], fallback="Water the plants. Done?")
        post = made["post"]
        assert made == {"room": room, "post": post, "reactions": ["✅", "💤"]}
        assert t.reactions == [(room, post, "✅"), (room, post, "💤")]
        assert t.texts(room)[-1].endswith("\n\nWater the plants") and not t.edits
        said = len(t.sent)
        await b.on_reaction(room, "@other:test", post, "✅", reaction="$x")  # somebody else
        await b.on_reaction(room, OWNER, post, "❤️", reaction="$y")  # not one that was offered
        await b.on_reaction(room, OWNER, "$elsewhere", "✅", reaction="$z")
        await b.on_reaction("!other:test", OWNER, post, "✅", reaction="$z2")
        await b.on_reaction(room, OWNER, post, "✅", reaction="$r1", sent=1000.5)
        await b.on_reaction(room, OWNER, post, "✅", reaction="$r1", sent=1000.5)  # brought twice by the sync
        await b.on_unreact(room, "@other:test", "$r1")
        await b.on_unreact(room, OWNER, "$r1")
        await b.on_unreact(room, OWNER, "$r1")
        await idle(b, t)
        assert [x[:5] for x in taps(tmp_path)] == [["tapped", "added", "✅", post, room], ["tapped", "removed", "✅", post, room]]
        assert taps(tmp_path)[0][5] == "1000.500"
        assert len(t.sent) == said  # the program printed nothing, so nothing is posted
    asyncio.run(go())


def test_what_the_program_prints_is_a_reply_and_a_failure_is_said(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        post = (await b.post("box", "Book it?", react=["👍"]))["post"]
        (tmp_path / "say").write_text("Too late for that.")
        await b.on_reaction(room, OWNER, post, "👍🏽", reaction="$r1")  # with a skin tone
        await idle(b, t)
        assert taps(tmp_path)[0][2] == "👍" and t.texts(room)[-1] == "Too late for that."
        assert t.replies[-1][2] == post
        (tmp_path / "say").unlink()
        (tmp_path / "fail").touch()
        await b.on_unreact(room, OWNER, "$r1")
        await idle(b, t)
        assert "failed (exit code 1): it broke" in t.texts(room)[-1] and t.replies[-1][2] == post
    asyncio.run(go())


@pytest.mark.parametrize("why", ["no program", "refused", "lobby"])
def test_without_reactions_the_message_has_its_other_words(make_bridge, tmp_path, why):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, **({"on_reaction": ""} if why == "no program" else {}))
        t.refused = {"👎"} if why == "refused" else set()
        made = await b.post("" if why == "lobby" else "box", "Add it?", react=["👍", "👎"], fallback="Add it? (yes / no)")
        assert made["reactions"] == [] and made["post"] not in s.posts
        if why == "refused":  # one of them was up already: it goes again, and the text is changed where it stands
            assert t.unreacted == ["$react1"] and t.edits[-1][1] == made["post"]
            assert t.edits[-1][2].endswith("\n\nAdd it? (yes / no)") and len(t.texts(room)) == 2
        else:
            assert not t.reactions and t.texts()[-1].endswith("\n\nAdd it? (yes / no)")
    asyncio.run(go())


def test_a_file_can_have_them_too(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        (tmp_path / "p.png").write_bytes(b"x")
        made = await b.post_file("box", str(tmp_path / "p.png"), "Book it?", react=["👍"], fallback="Book it? (yes)")
        assert made["reactions"] == ["👍"] and t.files[-1][2] == "Book it?" and t.reactions[-1][1] == made["post"]
        t.refused = {"👍"}
        await b.post_file("box", str(tmp_path / "p.png"), "Book it?", react=["👍"], fallback="Book it? (yes)")
        assert t.texts(room)[-1] == "Book it? (yes)"
        b.cfg.resident[0]["on_reaction"] = ""
        await b.post_file("box", str(tmp_path / "p.png"), "Book it?", react=["👍"], fallback="Book it? (yes)")
        assert t.files[-1][2] == "Book it? (yes)"
    asyncio.run(go())


def test_reactions_are_changed_later_and_the_old_ones_still_count(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        post = (await b.post("box", "Add it?", react=["👍", "👎"]))["post"]
        await b.on_reaction(room, OWNER, post, "👍", reaction="$mine")
        await b.set_reactions(post, ["✅"])
        assert t.unreacted == ["$react1", "$react2"] and t.reactions[-1] == (room, post, "✅")
        before = list(t.reactions)
        await b.set_reactions(post, ["✅"])  # as it is already: nothing is sent
        assert t.reactions == before
        again = State(s.path)  # after a restart
        assert again.posts[post]["ours"] == {"✅": "$react3"} and again.posts[post]["taps"] == {"$mine": "👍"}
        await b.on_reaction(room, OWNER, post, "✅", reaction="$m2")  # a mark, never offered
        await b.on_unreact(room, OWNER, "$mine")
        await idle(b, t)
        assert [x[1:3] for x in taps(tmp_path)] == [["added", "👍"], ["removed", "👍"]]
        with pytest.raises(LookupError):
            await b.set_reactions("$never", ["✅"])
        t.refused = {"⌛"}
        with pytest.raises(RuntimeError):
            await b.set_reactions(post, ["⌛"])
    asyncio.run(go())


def test_a_tap_cut_off_by_a_restart_is_handed_over_again(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        post = (await b.post("box", "Add it?", react=["👍"]))["post"]
        (tmp_path / "slow").touch()
        await b.on_reaction(room, OWNER, post, "👍", reaction="$r")
        await t.until(lambda: len(taps(tmp_path)) == 1)
        for task in list(b._tasks):
            task.cancel()
        await asyncio.gather(*b._tasks, return_exceptions=True)
        assert len(State(s.path).taps_waiting) == 1
        (tmp_path / "slow").unlink()
        b.resume_taps()
        await idle(b, t)
        assert len(taps(tmp_path)) == 2 and State(s.path).taps_waiting == []
    asyncio.run(go())


@pytest.mark.parametrize("how", ["by its signal", "with an exit code of its own"])
def test_a_tap_whose_program_the_service_manager_stopped_is_handed_over_again(make_bridge, tmp_path, how):
    if sys.platform == "win32" and how == "by its signal":
        pytest.skip("Windows has no such signals")

    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        post = (await b.post("box", "Add it?", react=["👍"]))["post"]
        said = len(t.sent)
        (tmp_path / "pid").touch()
        (tmp_path / "slow" if how == "by its signal" else tmp_path / "wait").touch()
        await b.on_reaction(room, OWNER, post, "👍", reaction="$r")
        await t.until(lambda: len(taps(tmp_path)) == 1 and (tmp_path / "pid").read_text())
        if how == "by its signal":
            os.kill(int((tmp_path / "pid").read_text()), signal.SIGTERM)  # first the program, and wrong-number after
            await asyncio.sleep(0.5)
            await b.shutdown()
        else:
            await b.shutdown()
            (tmp_path / "fail").touch()
            (tmp_path / "wait").unlink()
        await t.until(lambda: not b._tasks)
        assert len(State(s.path).taps_waiting) == 1 and len(t.sent) == said
        for file in ("slow", "fail"):
            (tmp_path / file).unlink(missing_ok=True)
        b, t, s = make_bridge()  # the next start
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path),
                           "on_reaction": f"{sys.executable} {tmp_path / 'tapped.py'} tapped"}]
        b.resume_taps()
        await idle(b, t)
        assert len(taps(tmp_path)) == 2 and State(s.path).taps_waiting == [] and not t.sent
    asyncio.run(go())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such signals")
def test_a_tap_whose_program_somebody_stopped_is_a_failure(make_bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(own_commands, "STOP_WAIT", 0.2)

    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        post = (await b.post("box", "Add it?", react=["👍"]))["post"]
        (tmp_path / "pid").touch()
        (tmp_path / "slow").touch()
        await b.on_reaction(room, OWNER, post, "👍", reaction="$r")
        await t.until(lambda: len(taps(tmp_path)) == 1 and (tmp_path / "pid").read_text())
        os.kill(int((tmp_path / "pid").read_text()), signal.SIGTERM)  # wrong-number itself goes on
        await idle(b, t)
        assert "failed (exit code -15)" in t.texts(room)[-1] and len(taps(tmp_path)) == 1
    asyncio.run(go())


def test_old_posts_are_forgotten_and_a_broken_state_is_read(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        for n in range(MOST + 5):
            s.posts[f"$old{n}"] = {"room": room, "at": time.time(), "keys": ["✅"], "ours": {}, "taps": {}}
        s.posts["$ancient"] = {"room": room, "at": 1.0, "keys": ["✅"], "ours": {}, "taps": {}}
        await b.post("box", "New", react=["✅"])
        assert len(s.posts) == MOST and "$ancient" not in s.posts
        data = json.loads(s.path.read_text())
        data.update(posts={"$a": "x", "$b": {"room": 1}}, taps_waiting=["x", {"room": "r"}])
        s.path.write_text(json.dumps(data))
        assert State(s.path).posts == {} and State(s.path).taps_waiting == []
        data.pop("posts"), data.pop("taps_waiting")  # from before this
        s.path.write_text(json.dumps(data))
        assert State(s.path).posts == {} and State(s.path).chats
    asyncio.run(go())


def test_the_command_line_from_end_to_end(make_bridge, tmp_path):
    def wn(*args):
        ran = subprocess.run([sys.executable, "-m", "wrong_number", *args], capture_output=True, encoding="utf-8", timeout=60,
                             env={**os.environ, "PYTHONIOENCODING": "cp1252"})  # as on Windows
        return ran.returncode, ran.stdout, ran.stderr

    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        s.path = State().path
        server = await control.start_control(b, s)
        lock = control.acquire_run_lock()
        try:
            code, out, _ = await asyncio.to_thread(
                wn, "notify", "--chat", "box", "--react", "👍", "--react", "👎", "--fallback", "Add it? (yes / no)",
                "--json", "Add it?")
            made = json.loads(out)
            assert code == 0 and made["reactions"] == ["👍", "👎"] and made["room"] == room
            assert (await asyncio.to_thread(wn, "react", made["post"], "✅"))[:2] == (0, "")
            assert t.reactions[-1] == (room, made["post"], "✅")
            assert (await asyncio.to_thread(wn, "react", made["post"]))[0] == 0 and t.unreacted[-1] == "$react3"
            code, _, err = await asyncio.to_thread(wn, "react", "$never", "✅")
            assert code == 2 and "no such post" in err
            assert await asyncio.to_thread(wn, "notify", "--chat", "box", "Plain") == (0, "", "")
            code, _, err = await asyncio.to_thread(wn, "notify", "--chat", "box", "--react", " ", "x")
            assert code == 1 and "reactions" in err
        finally:
            server.close()
            lock.close()
    asyncio.run(go())


def test_a_bridge_from_before_this_refuses_rather_than_post_without_them(monkeypatch, capsys):
    from wrong_number import cli

    class Old:
        status = 404

        def __init__(self, *a, **k): pass
        def request(self, method, path, **k): assert path in ("/post", "/react")
        def getresponse(self): return self
        def read(self): return b'{"error": "unknown request"}'
        def close(self): pass

    monkeypatch.setattr(control, "bridge_running", lambda: True)
    monkeypatch.setattr(control.http.client, "HTTPConnection", Old)
    monkeypatch.setattr(cli, "State", lambda: SimpleNamespace(control_port=1, control_token="x"))
    assert cli.main(["notify", "--chat", "box", "--react", "👍", "Add it?"]) == 2
    assert "--react" in capsys.readouterr().err
    assert cli.main(["react", "$x", "✅"]) == 2


def test_matrix_takes_its_reactions_away_and_reports_the_owners(cfg, tmp_path):
    def event(kind, sender, **source):
        return nio.Event.parse_event({"event_id": source.pop("event_id", "$e"), "sender": sender, "type": kind,
                                      "origin_server_ts": 5000, **source})

    async def go():
        tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
        calls = []

        async def on_reaction(*args, **more):
            calls.append((*args, more))

        async def on_unreact(*args):
            calls.append(("unreact", *args))

        async def on_tampered(*args):
            calls.append(("tampered", *args))

        tr.bridge = SimpleNamespace(on_reaction=on_reaction, on_unreact=on_unreact, on_tampered=on_tampered)
        room = SimpleNamespace(room_id="!r:test")
        tap = {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$post", "key": "✅"}}
        await tr._on_reaction(room, event("m.reaction", OWNER, event_id="$tap", content=tap))
        assert calls.pop() == ("!r:test", OWNER, "$post", "✅", {"reaction": "$tap", "sent": 5.0})
        await tr._on_redaction(room, event("m.room.redaction", OWNER, redacts="$tap", content={}))
        assert calls[0] == ("unreact", "!r:test", OWNER, "$tap")
        calls.clear()
        bad = SimpleNamespace(source={"type": "m.room.redaction", "sender": OWNER, "content": {"redacts": "$tap"}})
        await tr._on_bad_event(room, bad)  # newer rooms
        assert calls[0] == ("unreact", "!r:test", OWNER, "$tap")
        calls.clear()

        async def room_redact(room_id, event_id):
            return nio.RoomRedactResponse("$gone", room_id) if event_id == "$r" else nio.RoomRedactError("no")

        tr.client.room_redact = room_redact
        assert await tr.unreact("!r:test", "$r") and not await tr.unreact("!r:test", "$other")
        await tr._on_redaction(room, event("m.room.redaction", "@bot:test", event_id="$gone", redacts="$r", content={}))
        assert calls == []  # its own
        await tr.client.close()
    asyncio.run(go())


def test_a_chat_with_own_posts_speaks_without_a_heading(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, own_posts=True)
        await b.post("box", "Water the plants", react=["✅"])
        assert t.texts(room)[-1] == "Water the plants"
        await b.on_message(room, OWNER, "ask")  # a real question waits: nothing may pass for it
        await t.until(lambda: b.live[room].waiting)
        await b.post("box", "**Allow Bash?** git status")
        assert t.texts(room)[-1].startswith("📣 **Message from a program") and "still waiting" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "no")
        await b.post("", "for the lobby")
        assert t.texts("!lobby:test")[-1].startswith("📣")
        b.cfg.resident[0]["own_posts"] = "yes"  # only true turns it on
        await b.post("box", "again")
        assert t.texts(room)[-1].startswith("📣")
        await b.shutdown()
    asyncio.run(go())


def test_a_message_that_waited_says_when_it_came_in_a_resident_chat(make_bridge, tmp_path):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        got = []

        async def gets(text, at, count):
            await b.on_message(at, OWNER, text)
            await t.until(lambda: len(got) == count)

        def listen(at):
            session, real = b.live[at].session, b.live[at].session.send

            async def send(text):
                got.append(text)
                await real(text)

            session.send = send

        await b.on_message(room, OWNER, "hello")
        await t.until(lambda: any("hello" in x for x in t.texts(room)) and not b.live[room].session.busy)
        listen(room)
        await gets("hold", room, 1)
        assert got == ["hold"]  # Claude got it at once
        before = datetime.now().astimezone()
        await gets("yes", room, 2)
        line, _, text = got[1].partition("\n")
        found = re.fullmatch(r"\[The user sent a message at (\S+) and it waited until now\. It follows\.\]", line)
        assert text == "yes" and abs(datetime.fromisoformat(found[1]) - before) < timedelta(seconds=5)
        assert b.live[room].last_message[0] == "yes"  # !retry sends it without the old time
        await gets("/compact", room, 3)
        assert got[2] == "/compact"
        await b._to_claude(b.live[room], "[notification] a program", arrived=None)
        assert got[3] == "[notification] a program"
        await gets("release", room, 5)
        await t.until(lambda: not b.live[room].session.busy)
        await b._to_claude(b.live[room], "spoken", arrived=time.monotonic() - 60)  # a minute to write it out
        when = datetime.fromisoformat(got[5].split()[6])
        assert timedelta(seconds=55) < datetime.now().astimezone() - when < timedelta(seconds=90)
        b.cfg.resident = []  # an ordinary chat gets what you wrote, and nothing else
        await b._to_claude(b.live[room], "spoken", arrived=time.monotonic() - 60)
        assert got[6] == "spoken"
        await b.shutdown()
    asyncio.run(go())


def test_the_time_goes_with_the_note_of_a_picture():
    picture = {"type": "image", "source": {}}
    got = quotes.with_time([picture, {"type": "text", "text": "note"}], 1_700_000_000)
    assert got[0] is picture and got[1]["text"].startswith("[The user sent a message at 2023-11-1") and got[1]["text"].endswith("]\nnote")
    assert quotes.with_time([picture], 1) == [picture]


@pytest.mark.parametrize("steps", [True, False])
def test_quiet_adds_nothing_to_what_a_program_just_posted(make_bridge, tmp_path, steps):
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path, own_posts=True)
        b.cfg.show_tools = steps
        await b.on_message(room, OWNER, "hush")
        await t.until(lambda: room in b.live and b.live[room].session and b.live[room].session.busy)
        await b.post("box", "Send it?")
        await t.until(lambda: not b.live[room].session.busy and not b._tasks)
        said = t.texts(room)
        assert "Send it?" in said and not any("[quiet]" in x or x == "OK." for x in said)
        assert steps or said[-1] == "Send it?"  # no "Done" line for it either
        await b.on_message(room, OWNER, "hush")  # nothing was posted in this one: an answer all the same
        await t.wait_for(lambda: t.texts(room).count("OK.") == 1)
        await b.shutdown()
    asyncio.run(go())


@pytest.mark.parametrize("program", [True, False])
def test_quiet_adds_nothing_to_a_file_a_program_just_sent(make_bridge, tmp_path, program):
    """`wrong-number send` counts like `notify`. A file you asked for yourself with `!get` doesn't."""
    async def go():
        b, t, s, room = await opened(make_bridge, tmp_path)
        (tmp_path / "chart.png").write_bytes(b"x")
        await b.on_message(room, OWNER, "hush")
        await t.until(lambda: room in b.live and b.live[room].session and b.live[room].session.busy)
        if program:
            await b.post_file("box", str(tmp_path / "chart.png"), "This month")
        else:
            await b.on_message(room, OWNER, "!get chart.png")
        assert len(t.files) == 1
        await t.until(lambda: not b.live[room].session.busy and not b._tasks)
        assert t.texts(room).count("OK.") == (0 if program else 1)
        await b.on_message(room, OWNER, "hush")  # the file was in the turn before this one
        await t.wait_for(lambda: t.texts(room).count("OK.") == (1 if program else 2))
        await b.shutdown()
    asyncio.run(go())
