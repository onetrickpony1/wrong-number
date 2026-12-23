"""!buzz done|all|default per chat (#59) and the summary when quiet hours end (#56)."""
import asyncio
import json
import os
import time

from wrong_number import notifying
from wrong_number.config import Chat, State

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


def sent(t, room, needle):
    return next((x, n) for r, x, n in t.sent if r == room and needle in x)


def clock(monkeypatch, on=False):
    """Quiet hours on or off at will: flip now["on"]."""
    now = {"on": on}
    monkeypatch.setattr(notifying, "in_quiet", lambda window, when=None: now["on"] and bool(window))
    return now


# !buzz (#59)


def test_buzz_done_only_the_end_of_a_turn_buzzes(make_bridge, cfg, monkeypatch):
    clock(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        await b.on_message(room, OWNER, "!buzz")
        assert "every reply from Claude buzzes" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!buzz done")
        assert s.chats[room].buzz == "done" and "Questions waiting for you still buzz" in t.texts(room)[-1]
        assert State(s.path).chats[room].buzz == "done"  # saved per chat
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: any(x.startswith("✓ Done after") for x in t.texts(room)))
        assert sent(t, room, "echo:hello")[1] is True  # the reply is quiet
        text, notice = sent(t, room, "✓ Done after")
        assert notice is False and "echo:hello" in text  # a quick turn still ends with one buzz
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        assert sent(t, room, "Allow Bash?")[1] is False  # a question blocks work: it buzzes
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: sum(x.startswith("✓ Done after") for x in t.texts(room)) == 2)
        await t.until(lambda: not b.live[room].session.busy)
        await b.on_message(room, OWNER, "!status")
        assert "only the end of each turn buzzes" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!buzz loudly")
        assert "Use `!buzz done`" in t.texts(room)[-1] and s.chats[room].buzz == "done"
        await b.on_message(room, OWNER, "!mute all")  # mute still wins
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "echo:again" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await asyncio.sleep(0.1)
        assert sent(t, room, "echo:again")[1] is True
        assert sum(x.startswith("✓ Done after") for x in t.texts(room)) == 2  # muted: no buzzing end either
        await b.on_message(room, OWNER, "!unmute")
        await b.on_message(room, OWNER, "!buzz default")
        assert s.chats[room].buzz == "" and "Back to the default" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "last")
        await t.wait_for(lambda: "echo:last" in t.texts(room))
        assert sent(t, room, "echo:last")[1] is False
        await b.shutdown()
    run(go())


def test_buzz_all_overrides_buzz_after_seconds(make_bridge, cfg, monkeypatch):
    clock(monkeypatch)
    cfg.buzz_after_seconds = 3600

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        await b.on_message(room, OWNER, "!buzz all")
        assert s.chats[room].buzz == "all"
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        assert sent(t, room, "echo:hello")[1] is False
        await t.until(lambda: not b.live[room].session.busy)  # else "tools" joins the same turn
        await b.on_message(room, OWNER, "tools")  # no text: a buzzing plain "✓ Done."
        await t.wait_for(lambda: any(x.startswith("✓ Done") for x in t.texts(room)))
        text, notice = next((x, n) for r, x, n in t.sent if r == room and x.startswith("✓ Done"))
        assert not text.startswith("✓ Done after") and notice is False
        await b.shutdown()
    run(go())


def test_buzz_is_refused_from_the_terminal(make_bridge, monkeypatch):
    clock(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        await b.from_terminal(room, "!buzz done")
        assert s.chats[room].buzz == ""
        await b.shutdown()
    run(go())


def test_old_state_has_no_buzz_or_summary(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"lobby": "!l", "chats": [{"room_id": "!o", "name": "old", "cwd": "/"}]}')
    state = State(path)
    assert state.chats["!o"].buzz == "" and state.away == {}


# the summary when quiet hours end (#56)


def test_summary_when_quiet_hours_end(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        await b.check_quiet()  # quiet starts
        for name in ("done one", "waits", "crashes", "goes"):
            await b.on_message(s.lobby, OWNER, f"new {name}")
        one, waits, crashes, goes = (f"!room{n}:test" for n in range(1, 5))
        await b.on_message(one, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(one))
        await t.until(lambda: not b.live[one].session.busy)
        await b.on_message(waits, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(waits)))
        await b.on_message(crashes, OWNER, "crash")
        await t.wait_for(lambda: any("Claude stopped" in x for x in t.texts(crashes)))
        await b.on_message(s.lobby, OWNER, "close goes")
        await asyncio.sleep(0.2)
        await b.check_quiet()  # still quiet: nothing yet
        assert not any("While it was quiet" in x for x in t.texts(s.lobby))
        now["on"] = False
        await b.check_quiet()
        summary = [(x, n) for r, x, n in t.sent if r == s.lobby and "While it was quiet" in x]
        assert len(summary) == 1
        text, notice = summary[0]
        assert notice is False  # it buzzes
        lines = text.split("\n")
        assert "[waits](https://matrix.to/#/!room2:test)" in lines[1] and "waiting for your answer since" in lines[1]
        assert any("[done one](https://matrix.to/#/!room1:test)" in x and "1 turn finished" in x for x in lines)
        assert any("crashes" in x and "1 error" in x for x in lines)
        assert any("**goes**" in x and "closed" in x for x in lines)  # a closed chat gets no link
        await b.check_quiet()  # once only
        assert sum("While it was quiet" in x for x in t.texts(s.lobby)) == 1
        assert State(s.path).away == {}
        await b.on_message(waits, OWNER, "no")
        await b.shutdown()
    run(go())


def test_nothing_happened_posts_nothing(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        await b.check_quiet()
        now["on"] = False
        before = len(t.sent)
        await b.check_quiet()
        assert len(t.sent) == before and s.away == {}
    run(go())


def test_summary_survives_a_restart_and_is_capped(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        for n in range(12):
            chat = Chat(room_id=f"!c{n}:test", name=f"chat {n}", cwd="/")
            s.chats[chat.room_id] = chat
            b.note_away(chat, "done")
        # a restart: a new bridge reads state.json after quiet hours ended
        now["on"] = False
        b2, t2, s2 = make_bridge()
        assert len(s2.away["chats"]) == 12
        await b2.check_quiet()
        text = next(x for r, x, n in t2.sent if "While it was quiet" in x)
        lines = text.split("\n")
        assert len(lines) == 1 + notifying.AWAY_LINES + 1 and "and 4 more" in lines[-1]
        assert "chat 11" in lines[1]  # the most recent first
    run(go())


def test_outside_quiet_hours_nothing_is_collected(make_bridge, monkeypatch):
    clock(monkeypatch, on=False)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        b.note_away(Chat(room_id="!x", name="x", cwd="/"), "done")
        assert s.away == {}
    run(go())


def test_room_link_is_escaped():
    assert notifying.room_link("!abc:example.org") == "https://matrix.to/#/!abc:example.org"
    assert notifying.room_link("!a b#c:x") == "https://matrix.to/#/!a%20b%23c:x"


def test_a_question_no_longer_waiting_says_so(make_bridge, monkeypatch):
    clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        chat = Chat(room_id="!w:test", name="w", cwd="/")
        s.chats[chat.room_id] = chat
        b.note_away(chat, "asked")
        s.away["chats"]["!w:test"]["asked_at"] = time.mktime((2026, 12, 9, 3, 12, 0, 0, 0, -1))
        assert "1 question (no longer waiting)" in b.away_text()
    run(go())


def test_a_question_from_before_quiet_hours_is_in_the_summary(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=False)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new w")
        w = "!room1:test"
        s.quiet = "23:00-08:00"
        await b.on_message(w, OWNER, "ask")  # asked at 22:55, before quiet hours
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(w)))
        now["on"] = True
        await b.check_quiet()
        now["on"] = False
        await b.check_quiet()  # nothing else happened: still a summary, since it waits for you
        text = next(x for r, x, n in t.sent if r == s.lobby and "While it was quiet" in x)
        assert "[w](https://matrix.to/#/!room1:test): ❓ waiting for your answer" in text
        await b.on_message(w, OWNER, "no")
        await b.shutdown()
    run(go())


def test_a_chat_on_mute_all_stays_out_of_the_summary(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=False)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        await b.on_message(room, OWNER, "!mute all")
        s.quiet = "23:00-08:00"
        now["on"] = True
        await b.check_quiet()
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await asyncio.sleep(0.2)
        s.chats[room].mute = ""
        b.note_away(s.chats[room], "done")  # recorded, then muted again before the end: still left out
        s.chats[room].mute = "all"
        now["on"] = False
        await b.check_quiet()
        assert not any("While it was quiet" in x for x in t.texts(s.lobby))
        await b.shutdown()
    run(go())


def test_more_counts_chats_not_events(make_bridge, monkeypatch):
    clock(monkeypatch, on=True)
    b, t, s = make_bridge()
    s.quiet = "23:00-08:00"
    for n in range(notifying.AWAY_CHATS + 1):
        c = Chat(room_id=f"!c{n}:t", name=f"c{n}", cwd="/")
        s.chats[c.room_id] = c
        b.note_away(c, "done")
    for _ in range(5):
        b.note_away(s.chats[f"!c{notifying.AWAY_CHATS}:t"], "done")
    more = notifying.AWAY_CHATS + 1 - notifying.AWAY_LINES
    assert b.away_text().splitlines()[-1].startswith(f"- and {more} more")


def test_messages_from_programs_in_quiet_hours_are_in_the_summary(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        await b.check_quiet()
        await b.on_message(s.lobby, OWNER, "new butler")
        room = "!room1:test"
        await b.notify(room, "📧 Important, to me: Bank: card blocked.")
        await b.notify(room, "⏰ Pills")
        await b.notify("", "backup failed")
        now["on"] = False
        await b.check_quiet()
        text = next(x for r, x, n in t.sent if r == s.lobby and "While it was quiet" in x)
        assert any("[butler](https://matrix.to/#/!room1:test)" in x and "2 messages from programs" in x
                   for x in text.split("\n"))
        assert "- **In the lobby**: 📣 1 message from a program" in text.split("\n")
        await b.shutdown()
    run(go())


# files, which always buzz


def held(b, room):
    return next(e for e in b.state.files_waiting if e["room"] == room)


def test_a_file_from_a_program_waits_until_quiet_hours_end(make_bridge, monkeypatch, tmp_path):
    now = clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        s.quiet = "23:00-08:00"
        report = tmp_path / "report.txt"
        report.write_text("all good")
        made = await b.post_file("c", str(report), "The nightly report")
        assert await b.send_file("", str(report)) == s.lobby
        report.unlink()  # a program may delete its own
        assert not t.files and made["post"] == held(b, room)["post"]
        text, notice = sent(t, room, "report.txt")
        assert notice and "comes when they end" in text and "The nightly report" in text and "from a program" in text
        await b.check_quiet()
        assert not t.files
        b2, t2, s2 = make_bridge()  # restarted in between
        b2.state = b.state = s2
        assert len(s2.files_waiting) == 2
        now["on"] = False
        await b2.check_quiet()
        assert [(r, c) for r, _, c in t2.files] == [(room, "The nightly report"), (s.lobby, "")]
        assert t2.names == ["report.txt"] * 2 and open(t2.files[0][1]).read() == "all good"
        lines = sent(t2, s.lobby, "While it was quiet")[0].split("\n")
        assert len([x for x in lines if "1 message from a program" in x]) == 2  # both are counted
        assert not State(s.path).files_waiting and len(t2.unreacted) == 2  # and there is nothing left to tap
        await b2.check_quiet()
        report.write_text("in the daytime")
        await b2.post_file("c", str(report))
        assert len(t2.files) == 3 and t2.files[-1][1] == str(report)  # as ever
        await b.shutdown()
    run(go())


def test_a_tap_or_get_brings_the_file_at_once(make_bridge, monkeypatch, tmp_path):
    clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        s.quiet = "23:00-08:00"
        f = tmp_path / "a.txt"
        f.write_text("x")
        post = (await b.post_file("c", str(f), "one"))["post"]
        assert t.reactions[-1] == (room, post, "📥")
        await b.on_reaction(room, "@eve:test", post, "📥")
        await b.on_reaction(room, OWNER, post, "👍")
        await b.on_reaction(s.lobby, OWNER, post, "📥")
        assert not t.files
        await asyncio.gather(*(b.on_reaction(room, OWNER, post, "📥") for _ in range(3)))
        assert [c for _, _, c in t.files] == ["one"] and not s.files_waiting
        await b.on_message(room, OWNER, f"!get {f}")  # asked for by you: no reason to wait
        assert len(t.files) == 2 and not s.files_waiting
        await b.shutdown()
    run(go())


def test_a_chat_on_mute_all_gets_its_files_after_unmute(make_bridge, monkeypatch, tmp_path):
    clock(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        f = tmp_path / "a.txt"
        f.write_text("x")
        await b.on_message(room, OWNER, "!mute")
        await b.post_file("c", str(f))
        assert len(t.files) == 1  # only replies are muted
        await b.on_message(room, OWNER, "!mute all")
        await b.post_file("c", str(f), "two")
        await b.check_quiet()
        assert len(t.files) == 1 and "after `!unmute`" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!unmute")
        assert len(t.files) == 2 and t.files[-1][2] == "two"
        await b.on_message(room, OWNER, "!mute all")
        await b.post_file("c", str(f), "three")
        s.chats[room].closed = True
        await b.check_quiet()
        assert t.files[-1][0] == s.lobby and t.files[-1][2] == "(For c, which has closed.) three"
        await b.shutdown()
    run(go())


def test_a_waiting_file_the_server_doesnt_take_is_never_lost_silently(make_bridge, monkeypatch, tmp_path):
    clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        f = tmp_path / "a.txt"
        f.write_text("x")
        await b.post_file("", str(f))
        t.refuse_files = True
        await b.on_reaction(s.lobby, OWNER, held(b, s.lobby)["post"], "📥")
        assert "It still waits" in t.texts(s.lobby)[-1] and len(s.files_waiting) == 1
        s.quiet = ""
        real = t.send

        async def away(*a, **k):
            return ""

        t.send = away
        for _ in range(8):
            await b.check_quiet()
        assert len(s.files_waiting) == 1  # the server is away altogether: it waits on
        t.send = real
        await b.check_quiet()
        assert "I couldn't post `a.txt`" in t.texts(s.lobby)[-1] and str(b.cfg.files) in t.texts(s.lobby)[-1]
        assert not s.files_waiting
        t.refuse_files, s.quiet = False, "23:00-08:00"
        await b.post_file("", str(f))
        os.unlink(held(b, s.lobby)["path"])
        s.quiet = ""
        await b.check_quiet()
        assert "is gone" in t.texts(s.lobby)[-1] and not s.files_waiting and not t.files
        await b.shutdown()
    run(go())


def test_the_file_of_a_long_question_doesnt_buzz_at_night(make_bridge, monkeypatch, tmp_path):
    now = clock(monkeypatch, on=True)
    big = {"file_path": str(tmp_path / "x.txt"), "old_string": "", "new_string": "line\n" * 900}

    async def ask(b, live):
        task = asyncio.create_task(b._ask_permission(live, "Edit", big))
        await b.t.until(lambda: live.waiting)
        return task

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c")
        room = "!room1:test"
        s.quiet = "23:00-08:00"
        live = b._live(s.chats[room])
        task = await ask(b, live)
        text, notice = sent(t, room, "Full change to x.txt")
        offer = next(r for r in t.reactions if r[2] == "📥")
        assert notice and "tap 📥" in text and not t.files and offer[1] in live.prompt_files
        await b.on_reaction(room, OWNER, offer[1], "📥")
        assert len(t.files) == 1 and "+line" in open(t.files[0][1]).read() and "$file" in live.prompt_files
        await b.on_reaction(room, OWNER, live.prompt_event, "👍")
        assert (await asyncio.wait_for(task, 5)).allow
        # The offer is as much part of the question as the file: changing it answers no
        task = await ask(b, live)
        await b.on_tampered(room, [r for r in t.reactions if r[2] == "📥"][-1][1])
        assert not (await asyncio.wait_for(task, 5)).allow
        # In the morning only the file of a question that still waits comes by itself
        task = await ask(b, live)
        now["on"] = False
        await b.check_quiet()
        assert len(t.files) == 2 and not b._offered
        await b.on_reaction(room, OWNER, live.prompt_event, "👎")
        assert not (await asyncio.wait_for(task, 5)).allow
        task = await ask(b, live)
        assert len(t.files) == 3 and not b._offered  # in the daytime it is just there
        await b.on_reaction(room, OWNER, live.prompt_event, "👎")
        await task
        await b.shutdown()
    run(go())


def test_a_broken_list_of_waiting_files_is_read(tmp_path):
    path = tmp_path / "state.json"
    good = dict.fromkeys(("room", "post", "path", "name", "caption", "tap"), "x")
    for value, want in ([[good, {"room": 1}, "x", {**good, "tries": "?"}], 2], [None, 0], [{"a": 1}, 0]):
        path.write_text(json.dumps({"lobby": "!l:test", "files_waiting": value}))
        assert [f["tries"] for f in State(path).files_waiting] == [0] * want


def test_messages_in_the_lobby_alone_make_a_summary_that_buzzes(make_bridge, monkeypatch):
    now = clock(monkeypatch, on=True)

    async def go():
        b, t, s = make_bridge()
        s.quiet = "23:00-08:00"
        s.chats["!gone:test"] = Chat(room_id="!gone:test", name="gone", cwd="", closed=True)
        for n in range(notifying.AWAY_CHATS + 3):  # a busy night hides neither
            s.chats[f"!x{n}:test"] = Chat(room_id=f"!x{n}:test", name=f"x{n}", cwd="")
            b.note_away(s.chats[f"!x{n}:test"], "done")
        await b.notify("", "backup failed")
        await b.notify("gone", "checks passed")  # for a chat that has closed: it is in the lobby too
        assert all(n for r, x, n in t.sent)
        s.lobby = "!lobby2:test"  # `clear`
        now["on"] = False
        await b.check_quiet()
        room, text, notice = t.sent[-1]
        assert room == s.lobby and notice is False
        assert text.split("\n")[1] == "- **In the lobby**: 📣 2 messages from programs"
        await b.notify("", "in the daytime")
        assert s.away == {}
        await b.shutdown()
    run(go())
