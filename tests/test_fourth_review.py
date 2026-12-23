"""Fixes from the fourth review: terminal lines can't act as you, trust asks about lasting changes,
closed mirror chats stay closed, and smaller things."""
import asyncio
import json
import os
import time

from wrong_number import core, mirror, notifying, render, search
from wrong_number.config import State
from wrong_number.trust import needs_asking

from test_mirror_waiting import alerts, setup

OWNER = "@me:test"
REFUSED = "only count from your phone"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


async def waiting_prompt(b, t, room):
    live = b._live(b.state.chats[room])
    task = asyncio.create_task(b._ask_permission(live, "Bash", {"command": "echo pretend-dangerous"}))
    await t.until(lambda: live.waiting)
    await asyncio.sleep(0.01)
    return live, task


async def phone_answer(b, room, text, task):
    """Answer from the phone. Claude's replies to the terminal's lines may have buried the question,
    and then it is asked again lower down first."""
    for _ in range(3):
        await b.on_message(room, OWNER, text)
        await asyncio.sleep(0.05)
        if task.done():
            return await task
    return await asyncio.wait_for(task, 5)


# 1. lines typed in `wrong-number open` (the control port's /say) can't act as you


def test_terminal_line_never_answers_a_permission_prompt(make_bridge):
    """The reviewer's proof of concept: `echo always | wrong-number open --chat X` approved its own prompt."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        for answer in ("always", "yes", "y", "1", "no, because"):
            await b.from_terminal(room, answer)
        await asyncio.sleep(0.05)
        assert live.waiting and not task.done() and not live.always
        assert any("not as the answer" in x for x in t.texts(room))
        assert not any("didn't run it" in x for x in t.texts(room))
        # the text still reaches the terminal's feed, so the person at the computer sees why
        assert any("not as the answer" in x for _, k, x, _ in b.feed(room).items if k == "notice")
        assert (await phone_answer(b, room, "yes", task)).allow  # the phone still answers it
        await b.shutdown()
    run(go())


def test_terminal_line_never_answers_a_question_or_plan(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        q = {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}
        task = asyncio.create_task(b._ask_permission(live, "AskUserQuestion", {"questions": [q]}))
        await t.until(lambda: live.waiting)
        await b.from_terminal(room, "1")
        await b.from_terminal(room, "Blue, obviously")
        await asyncio.sleep(0.05)
        assert live.waiting and not task.done()
        assert (await phone_answer(b, room, "2", task)).updated_input["answers"]["Which colour?"] == "Blue"
        plan = asyncio.create_task(b._ask_permission(live, "ExitPlanMode", {"plan": "do it"}))
        await t.until(lambda: live.waiting)
        await b.from_terminal(room, "yes")
        await asyncio.sleep(0.05)
        assert not plan.done()
        assert not (await phone_answer(b, room, "no", plan)).allow
        await b.shutdown()
    run(go())


def test_terminal_commands_that_change_things_are_refused(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        for line in ("!trust 2h", "!trust", "!mode bypassPermissions", "!model opus", "!restart", "!screen",
                     "!mute all", "!unmute", "!close", "/exit", "/quit", "!exit"):
            before = len(t.texts(room))
            await b.from_terminal(room, line)
            assert REFUSED in t.texts(room)[-1], line
            assert len(t.texts(room)) == before + 2  # the echo of the line, then the refusal
        assert not b.trust.active(room)
        assert s.chats[room].mode == "" and s.chats[room].model == "" and s.chats[room].mute == ""
        assert not s.chats[room].closed and room not in t.archived and room not in t.left
        await b.shutdown()
    run(go())


def test_harmless_terminal_commands_and_messages_still_work(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.from_terminal(room, "!status")
        assert "session" in t.texts(room)[-1]
        await b.from_terminal(room, "!help")
        assert "Chat commands" in t.texts(room)[-1]
        await b.from_terminal(room, "!agents")
        await b.from_terminal(room, "!usage")
        await b.from_terminal(room, "!model")
        assert "Model:" in t.texts(room)[-1]
        await b.from_terminal(room, "!mode")
        assert "Permission mode:" in t.texts(room)[-1]
        assert not any(REFUSED in x for x in t.texts(room))
        await b.on_message(room, OWNER, "!trust 10m")
        await b.from_terminal(room, "!trust off")  # taking trust away is always fine
        assert not b.trust.active(room)
        await b.from_terminal(room, "hello from the terminal")
        await t.wait_for(lambda: "echo:hello from the terminal" in t.texts(room))
        await b.shutdown()
    run(go())


def test_terminal_stop_answers_no(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        await b.from_terminal(room, "!stop")
        assert not (await task).allow
        await b.shutdown()
    run(go())


def test_terminal_cant_reach_the_lobby_or_a_mirror(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new c", origin="terminal")
        assert "!room1:test" not in s.chats
    run(go())


def test_terminal_answers_setting_restores_the_old_behaviour(make_bridge, cfg):
    cfg.terminal_answers = True

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        await b.from_terminal(room, "always")
        assert (await task).allow and live.always
        await b.from_terminal(room, "!trust 2h")
        assert b.trust.active(room)
        await b.from_terminal(room, "!mode bypassPermissions")
        assert s.chats[room].mode == "bypassPermissions"
        await b.from_terminal(room, "/exit")
        assert s.chats[room].closed
        assert not any(REFUSED in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_terminal_answers_is_a_config_key(tmp_path):
    from wrong_number.config import load_config, save_config

    path = tmp_path / "config.toml"
    cfg = load_config(path)
    assert cfg.terminal_answers is False
    cfg.terminal_answers = True
    save_config(cfg, path)
    assert load_config(path).terminal_answers is True


def test_terminal_may():
    assert core.terminal_may("stop", []) and core.terminal_may("agent", ["2"])
    assert core.terminal_may("model", []) and not core.terminal_may("model", ["opus"])
    assert core.terminal_may("trust", ["off"]) and not core.terminal_may("trust", [])
    assert not core.terminal_may("trust", ["1h"]) and not core.terminal_may("close", [])
    assert not core.terminal_may("mute", []) and not core.terminal_may("screen", [])


# 2. trust never lets through changes that outlive it


def test_trust_asks_about_writes_outside_the_folder_and_to_settings(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = home / "site"
    (project / "src").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))  # Python reads the home folder from USERPROFILE on Windows
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("WRONG_NUMBER_HOME", str(home / "wn-settings"))
    cwd = str(project)
    edit = lambda path: {"file_path": path, "old_string": "a", "new_string": "b"}  # noqa: E731
    assert not needs_asking("Edit", edit(str(project / "src" / "a.py")), cwd)
    assert not needs_asking("Write", {"file_path": str(project / "src" / "new.py"), "content": "x"}, cwd)
    assert needs_asking("Write", {"file_path": "src/new.py", "content": "x"}, cwd)  # relative to Claude's shell
    assert needs_asking("Write", {"file_path": "/etc/cron.d/x", "content": "x"}, cwd)
    assert needs_asking("Write", {"file_path": "../other/x.py", "content": "x"}, cwd)
    assert needs_asking("Edit", edit("~/.bashrc"), cwd)
    assert needs_asking("NotebookEdit", {"notebook_path": "/tmp/n.ipynb", "new_source": "x"}, cwd)
    assert needs_asking("NotebookEdit", {"new_source": "x"}, cwd)  # no path at all
    # inside the folder, but settings or hooks
    for rel in (".claude/settings.json", ".claude/settings.local.json", ".git/hooks/pre-commit", ".git/config"):
        assert needs_asking("Write", {"file_path": str(project / rel), "content": "x"}, cwd), rel
    # a link inside the folder that points outside it
    os.symlink(home / ".profile", project / "innocent.txt")
    assert needs_asking("Write", {"file_path": str(project / "innocent.txt"), "content": "x"}, cwd)
    # a chat whose folder is your home: start-up files and settings are still asked
    home_cwd = str(home)
    assert needs_asking("Write", {"file_path": str(home / "notes.txt"), "content": "x"}, home_cwd)  # every change
    for rel in (".bashrc", ".profile", ".zshrc", ".config/fish/config.fish", ".ssh/authorized_keys",
                ".local/bin/ls", ".claude/settings.json", ".config/systemd/user/x.service",
                ".local/share/systemd/user/x.service", "wn-settings/config.toml", ".config/anything"):
        assert needs_asking("Write", {"file_path": str(home / rel), "content": "x"}, home_cwd), rel


def test_trust_asks_about_risky_commands():
    for command in ("wrong-number notify hi", "uvx wrongnumber", "cat ~/.claude/settings.json",
                    "echo x >> ~/.claude/settings.local.json", "sudo ls", "s\\udo ls", "'su'do ls",
                    "echo 'alias ls=rm' >> ~/.bashrc", "crontab -l", "systemctl --user stop wrong-number",
                    "cp x ~/.local/bin/git", "echo key >> ~/.ssh/authorized_keys"):
        assert needs_asking("Bash", {"command": command}), command
    assert not needs_asking("Bash", {"command": "git status && pytest -q"})


def test_trust_lets_web_fetch_and_mcp_through():
    assert not needs_asking("WebFetch", {"url": "https://example.com", "prompt": "x"})
    assert not needs_asking("mcp__server__tool", {"anything": 1})


def test_trusted_chat_still_asks_for_a_write_outside_its_folder(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 10m")
        inside = tmp_path / "ok.txt"
        await b.on_message(room, OWNER, f"write {inside}")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        assert any("trusted until" in x for x in t.texts(room))
        await b.on_message(room, OWNER, "write /etc/profile.d/x.sh")
        await t.until(lambda: b.live[room].waiting)
        await asyncio.sleep(0.01)
        await b.on_message(room, OWNER, "no")
        await t.wait_for(lambda: "deny:" in t.texts(room))
        await b.shutdown()
    run(go())


# 3. a closed mirror chat whose session still runs stays closed


def test_closing_a_running_mirror_doesnt_reopen_it(make_bridge, tmp_path, monkeypatch):
    """The reviewer's proof of concept: the next poll opened a new chat and invited you again."""
    async def go():
        b, t, s, m, write, _ = setup(make_bridge, tmp_path, monkeypatch)
        await m.poll()
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        await b.on_message(room, OWNER, "/exit")
        assert "sid-1" not in s.mirrors and room in t.archived
        assert "won't get a chat here again" in t.texts(room)[-1]
        rooms = t.rooms
        for _ in range(3):
            await m.poll()
        assert "sid-1" not in s.mirrors and t.rooms == rooms
        assert "sid-1" in State(s.path).dismissed  # kept across a restart
    run(go())


def test_leaving_a_mirror_dismisses_it(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, _ = setup(make_bridge, tmp_path, monkeypatch)
        await m.poll()
        await m.poll()
        await b.on_owner_left(s.mirrors["sid-1"].room_id)
        rooms = t.rooms
        await m.poll()
        await m.poll()
        assert "sid-1" not in s.mirrors and t.rooms == rooms
    run(go())


def test_dismissed_sessions_are_forgotten_after_a_day_and_bounded(tmp_path):
    s = State(tmp_path / "state.json")
    now = time.time()
    s.dismiss("old", now - 2 * 86400)
    s.dismiss("new", now)
    s.prune_dismissed(now)
    assert set(s.dismissed) == {"new"}
    for i in range(600):
        s.dismissed[f"s{i}"] = now - i
    s.prune_dismissed(now)
    assert len(s.dismissed) == 500 and "new" in s.dismissed and "s599" not in s.dismissed


# 4. chats you invite the bot to get their picture at once


def test_invited_chat_gets_its_look_when_joined(make_bridge):
    async def go():
        b, t, s = make_bridge()
        assert await b.on_invite("!dm:test", OWNER, "Notes")
        await b.on_joined("!dm:test")
        assert t.looks and t.looks[-1][0] == "!dm:test" and t.looks[-1][1] == "Notes"
        assert s.chats["!dm:test"].picture and s.chats["!dm:test"].invited
    run(go())


# 5. two waits without a time from Claude Code don't share a key


def test_waits_without_a_status_time_are_told_apart(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, listing = setup(make_bridge, tmp_path, monkeypatch)
        await m.poll()
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        write(statusUpdatedAt=None, status="waiting", waitingFor="permission prompt")
        await m.poll()
        await m.poll()  # the same wait: said once
        assert len(alerts(t, room)) == 1
        first = s.mirrors["sid-1"].waiting_key
        write(status="busy", waitingFor=None)
        await m.poll()
        write(status="waiting", waitingFor="permission prompt")
        await m.poll()
        assert len(alerts(t, room)) == 2 and s.mirrors["sid-1"].waiting_key != first
    run(go())


# smaller ones


def test_search_deadline_is_checked_on_every_line(tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    line = json.dumps({"type": "user", "message": {"content": "needle here"}, "timestamp": "2026-01-01T00:00:00Z"})
    path.write_text((line + "\n") * 200)
    real = json.loads

    def slow(data):
        time.sleep(0.02)
        return real(data)

    monkeypatch.setattr(search.json, "loads", slow)
    started = time.monotonic()
    result = search.search([("c", path)], "needle", time_limit=0.2)
    assert time.monotonic() - started < 1.0  # 200 lines at 20 ms would be 4 seconds
    assert result.unfinished == 1 and result.total < 200


def test_exit_word_while_a_question_waits_closes_and_answers_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        q = {"question": "Name?", "options": []}
        task = asyncio.create_task(b._ask_permission(live, "AskUserQuestion", {"questions": [q]}))
        await t.until(lambda: live.waiting)
        await b.on_message(room, OWNER, "/close")
        assert not (await task).allow  # answered no, never left hanging
        assert s.chats[room].closed
    run(go())


def test_state_loads_despite_hand_edits(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"picture_next": "abc", "lobby_look": "two", "control_port": None,
                                "picture_order": "x", "quiet": 5, "dismissed_mirrors": {"a": "soon", "b": 1.0},
                                "chats": [{"room_id": "!a:t", "name": "a", "cwd": "/"}, "junk", {"name": "no id"}],
                                "mirrors": "nope", "kept": 1}))
    s = State(path)
    assert (s.picture_next, s.lobby_look, s.control_port, s.picture_order, s.quiet) == (0, 0, 0, [], "")
    assert list(s.chats) == ["!a:t"] and s.dismissed == {"b": 1.0}
    s.save()
    assert json.loads(path.read_text())["kept"] == 1


def test_exit_words_are_one_definition():
    assert core.EXIT_WORDS is render.EXIT_WORDS is mirror.EXIT_WORDS
    assert render.is_exit(" /EXIT ")


def test_waiting_for_your_answer_doesnt_make_a_turn_long(make_bridge, cfg, monkeypatch):
    monkeypatch.setattr(notifying, "in_quiet", lambda window, now=None: False)
    cfg.buzz_after_seconds = 5

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live = b._live(s.chats[room])
        started = time.monotonic() - 60
        await b.finish_note(live, {"turn_text": ["Quick once you answered"], "tools": 1, "started": started,
                                   "waited": 58})
        assert not any("Done after" in x for x in t.texts(room))
        await b.finish_note(live, {"turn_text": ["Long"], "tools": 1, "started": started, "waited": 10})
        assert any("Done after" in x and "Long" in x for x in t.texts(room))
        # and the wait is measured
        live, task = await waiting_prompt(b, t, room)
        await asyncio.sleep(0.2)
        await b.on_message(room, OWNER, "yes")
        await task
        assert live.waited >= 0.2
        await b.shutdown()
    run(go())


def test_closing_only_removes_you_from_rooms_the_bot_made(make_bridge):
    async def go():
        b, t, s = make_bridge()
        made = await chat(b, s, "made")
        await b.on_message(made, OWNER, "!close")
        assert made in t.archived and made in t.left
        assert await b.on_invite("!yours:test", OWNER, "Yours")
        await b.on_joined("!yours:test")
        await b.on_message("!yours:test", OWNER, "/exit")
        # the bot leaves marked as closed either way; the helper only takes you out of rooms the bot made
        assert "!yours:test" in t.archived and "!yours:test" in t.left
        assert s.chats["!yours:test"].closed
    run(go())
