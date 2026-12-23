"""!trust: permission prompts allowed by themselves for a while, with exceptions and a record."""
import asyncio
import ntpath
import os
import time
import types

import pytest

from wrong_number import render, trust
from wrong_number.trust import needs_asking, parse_minutes

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


@pytest.mark.parametrize("args, minutes", [
    ([], 10), (["10m"], 10), (["30"], 30), (["1h"], 60), (["2", "hours"], 120), (["90min"], 90),
    (["0.5h"], 30), (["off"], 0), (["0"], 0), (["soon"], None), (["-5"], None),
])
def test_durations(args, minutes):
    assert parse_minutes(args) == minutes


def test_what_is_never_trusted(tmp_path):
    assert not needs_asking("Bash", {"command": "ls -la"})
    inside = str(tmp_path / "a.py")  # with a drive on Windows: "/x" there is asked
    assert not needs_asking("Edit", {"file_path": inside, "old_string": "a", "new_string": "b"}, cwd=str(tmp_path))
    assert needs_asking("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b"})  # no folder known
    assert not needs_asking("mcp__thing__do", {"x": 1})
    assert needs_asking("ExitPlanMode", {"plan": "p"})
    assert needs_asking("AskUserQuestion", {"questions": []})
    assert needs_asking("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})
    assert needs_asking("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b", "replace_all": True})
    assert needs_asking("MultiEdit", {"file_path": "/x/a.py", "edits": [{"old_string": "a", "new_string": "b", "replace_all": True}]})
    assert needs_asking("Write", {"file_path": "/x/../etc/passwd", "content": "x"})
    assert needs_asking("Bash", {"command": "echo hi‮"})  # hidden characters
    assert needs_asking("Bash", {"command": "ls" + " " * 60 + "; rm -rf x"})  # padded
    assert needs_asking("Bash", {"command": "ls\n\n\n\n\nrm x"})
    # run_in_background is shown without a warning, so it can be trusted
    assert not needs_asking("Bash", {"command": "sleep 1", "run_in_background": True})


@pytest.fixture
def me(tmp_path, monkeypatch):
    """A home folder with a dotfiles folder in it."""
    home = tmp_path / "me"
    (home / "dotfiles").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("WRONG_NUMBER_HOME", str(home / ".config" / "wrong-number"))
    return home


def asks(path, cwd):
    return needs_asking("Write", {"file_path": str(path), "content": "x"}, str(cwd))


def test_settings_linked_into_the_chat_folder_are_asked(me):
    dot = me / "dotfiles"
    (dot / "claude").mkdir()
    (dot / "bashrc").write_text("x")
    (dot / "vimrc").write_text("x")
    os.symlink(dot / "bashrc", me / ".bashrc")
    os.symlink(dot / "vimrc", me / ".vimrc")  # not in the list: hidden directly in the home folder
    os.symlink(dot / "claude", me / ".claude")
    for path in ("~/.bashrc", me / ".bashrc", dot / "bashrc", me / ".claude" / "settings.json",
                 dot / "claude" / "settings.json", me / ".vimrc", dot / "vimrc", dot / "sub" / ".." / "bashrc"):
        assert asks(path, dot), path
    assert not asks(dot / "README.md", dot)  # the rest of the folder is trusted as before
    assert not asks(dot / "scripts" / "new.sh", dot)
    # a link to a link: the name in the middle is a start-up file
    os.symlink(me / ".vimrc", dot / "innocent.txt")
    assert asks(dot / "innocent.txt", dot)


def test_links_inside_the_settings_folders_are_asked(me):
    """Dotfile managers often link single files or folders inside ~/.config and ~/.claude."""
    dot = me / "dotfiles"
    for sub in ("fish", "units", "tool", "app"):
        (dot / sub).mkdir()
    (me / ".config" / "systemd" / "user").mkdir(parents=True)
    (me / ".claude").mkdir()
    (me / ".local" / "bin").mkdir(parents=True)
    os.symlink(dot / "fish", me / ".config" / "fish")
    os.symlink(dot / "claude.json", me / ".claude" / "settings.json")  # its target isn't there yet
    os.symlink(dot / "units" / "a.service", me / ".config" / "systemd" / "user" / "a.service")
    for path in ("fish/config.fish", "claude.json", "units/a.service"):
        assert asks(dot / path, dot), path
    # links that hold everything say nothing about one file, and neither does a project's program linked to a command
    os.symlink(me, me / ".config" / "everything")
    os.symlink("/", me / ".root")
    os.symlink(dot / "tool" / "run.py", me / ".local" / "bin" / "tool")
    for path in ("app/main.py", "units/readme.txt", "tool/run.py"):
        assert not asks(dot / path, dot), path
    assert asks(me / ".local" / "bin" / "tool", dot)  # named as the command, it is


def test_a_project_settings_folder_that_is_a_link_is_asked(me):
    proj = me / "site"
    for sub in ("src", "claude-files", "hooks", "skills/tidy", ".claude", ".git/hooks", "sub/shared"):
        (proj / sub).mkdir(parents=True)
    os.symlink(proj / "claude-files" / "settings.json", proj / ".claude" / "settings.json")
    os.symlink(proj / "hooks" / "check.sh", proj / ".git" / "hooks" / "pre-commit")
    os.symlink(proj / "sub" / "shared", proj / "sub" / ".vscode")
    for path in (".claude/settings.json", "claude-files/settings.json", "hooks/check.sh", "sub/.vscode/tasks.json",
                 "sub/shared/tasks.json"):
        assert asks(proj / path, proj), path
    assert not asks(proj / "src" / "a.py", proj)
    assert not asks(proj / "hooks" / "readme.txt", proj)
    # a chat opened through a link to its folder still trusts its own files, under either name
    os.symlink(proj, me / "link")
    for cwd in (proj, me / "link"):
        assert not asks(proj / "src" / "a.py", cwd) and not asks(me / "link" / "src" / "a.py", cwd)
        assert asks(me / "link" / ".claude" / "x.md", cwd)
    # and so does a worktree that Claude Code made inside a .claude folder
    tree = proj / ".claude" / "worktrees" / "one"
    tree.mkdir(parents=True)
    assert not asks(tree / "src" / "a.py", tree) and asks(tree / ".claude" / "x.md", tree)


def test_a_path_that_cannot_be_read_for_sure_is_asked(me):
    proj = me / "site"
    proj.mkdir()
    # relative to where Claude's shell is now (perhaps in .claude after a cd), which wrong-number doesn't know
    assert asks("settings.json", proj) and asks("./src/a.py", proj)
    # Windows drops dots and spaces at the end of a name, and reads name:stream as the file itself
    for path in (r"C:\work\.git.\config", r"C:\work\.git \config", r"C:\work\.git::$INDEX_ALLOCATION\config",
                 "C:/work/.envrc:x"):
        assert trust._odd_windows_name(path), path
    for path in (r"C:\work\src\a.py", "C:/work/my notes/.env.example", r"C:\work\.\a.py"):
        assert not trust._odd_windows_name(path), path


@pytest.fixture
def windows(monkeypatch):
    """trust.py with Windows' path rules, as far as they go elsewhere: no disk behind it, and links from a table."""
    links = {"C:\\link": "C:\\work\\site", "D:\\link": "C:\\work\\site", "D:\\.vscode\\link": "C:\\work\\site"}
    path = types.ModuleType("windows_path")
    path.__dict__.update(ntpath.__dict__)

    def realpath(p, **kw):
        p = ntpath.abspath(p)
        for link, target in links.items():
            if p == link or p.startswith(link + "\\"):
                return target + p[len(link):]
        return p

    def nothing(*_):
        raise FileNotFoundError
    path.realpath = realpath
    monkeypatch.setattr(trust, "os", types.SimpleNamespace(path=path, sep="\\", scandir=nothing, listdir=nothing))
    monkeypatch.setattr(trust, "sys", types.SimpleNamespace(platform="win32", prefix="C:\\Python"))
    monkeypatch.setattr(trust, "FOLD_CASE", True)
    monkeypatch.setattr("os.getcwd", lambda: "D:\\run")  # wrong-number was started on another drive
    monkeypatch.setattr("wrong_number.config.config_dir", lambda: "C:\\Users\\alice\\wn")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, "C:\\Users\\alice")


def test_paths_on_other_drives_get_an_answer_on_windows(windows):
    site = "C:\\work\\site"
    for path in ("C:\\work\\site\\src\\a.py", "c:/work/site/src/a.py", "C:\\link\\src\\a.py", "D:\\link\\src\\a.py"):
        assert trust.risky_path(path, site) is False, path  # the chat's own files, also through a link elsewhere
    for path in ("D:\\work\\site\\a.py", "C:\\work\\site\\.git\\config", "D:\\link\\.Claude\\x.md",
                 "D:\\.vscode\\link\\a.py", "C:\\Users\\alice\\.bashrc", "\\\\server\\share\\a.py"):
        assert trust.risky_path(path, site) is True, path
    # a chat on another drive than your home, and one opened through a link on another drive
    assert trust.risky_path("D:\\proj\\a.py", "D:\\proj") is False
    assert trust.risky_path("C:\\work\\site\\a.py", "D:\\link") is False
    assert trust.risky_path("D:\\a.py", "D:\\") is True


def test_a_windows_path_without_its_drive_is_asked(windows):
    """It means the drive the program is on, and Claude's may be another. Python up to 3.12 called it absolute."""
    for path in ("/proj/a.py", "\\proj\\a.py", "D:a.py", "D:proj\\a.py", "a.py"):
        assert trust.risky_path(path, "D:\\proj") is True, path


def test_an_error_in_the_checks_is_asked(monkeypatch, tmp_path):
    def broken(*_):
        raise ValueError("path is on mount 'C:', start on mount 'D:'")
    write = {"file_path": str(tmp_path / "a.py"), "content": "x"}
    assert not needs_asking("Write", write, str(tmp_path))
    monkeypatch.setattr(trust, "risky_path", broken)
    assert needs_asking("Write", write, str(tmp_path))
    assert needs_asking("MultiEdit", {"file_path": str(tmp_path / "a.py"), "edits": ["not an edit"]}, str(tmp_path))
    monkeypatch.setattr(trust, "risky_command", broken)
    assert needs_asking("Bash", {"command": "ls"})


def test_every_tool_that_runs_commands_gets_the_same_checks():
    for tool in ("Bash", "PowerShell", "Monitor"):
        for command in ("sudo tail -f /var/log/x", "wrong-number notify hi", "cat .claude/settings.json", "crontab -l",
                        "ls" + " " * 60 + "; rm -rf x", "ls\n\n\n\n\nrm x", "echo " + "x" * 4000):
            assert needs_asking(tool, {"command": command}), (tool, command)
        assert needs_asking(tool, {"command": "ls", "dangerouslyDisableSandbox": True})
        assert not needs_asking(tool, {"command": "tail -n 5 build.log | grep error", "description": "Look"}), tool
    assert not needs_asking("Monitor", {"ws": {"url": "wss://example.com/feed"}, "description": "Feed"})


def test_a_listed_word_in_disguise_is_asked():
    for command in ("su\\\ndo ls", r"$'\x73udo' ls", r"$'\163\165do' ls", r"cat ~/$'\u002eclaude'/x",
                    "echo bHM= | base64 -d | sh", "base64 --decode x.b64 | /bin/bash", 'eval "$(base64 -d x.b64)"',
                    "xxd -r -p x.hex | sh"):
        assert needs_asking("Bash", {"command": command}), command
    for command in ("s`udo ls", "Get-Content ~/.cla`ude/settings.json", "pwsh -EncodedCommand ZABpAHIA",
                    "powershell.exe -NoProfile -enc ZABpAHIA", "powershell -e ZABpAHIA",
                    "iex ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('ZGly')))"):
        assert needs_asking("PowerShell", {"command": command}), command
    # the ordinary neighbours of these go on without a question
    for command in ("IFS= read -r -d $'\\0' f", "echo $'\\033[1mdone\\033[0m'", "make \\\n  test",
                    "base64 -d logo.b64 > logo.png", "base64 -d part.b64 | python3 -m json.tool", "sh build.sh",
                    "base64 -d a.b64 > install.sh", "echo `date`", "git log HEAD^ -e x"):
        assert not needs_asking("Bash", {"command": command}), command
    for command in ("pwsh -ExecutionPolicy Bypass -File build.ps1", "Get-ChildItem `\n  -Recurse"):
        assert not needs_asking("PowerShell", {"command": command}), command


def test_trust_allows_prompts_and_posts_a_record(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 10m")
        assert "Trusted for 10 minutes, until" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        record = [(x, notice) for r, x, notice in t.sent if r == room and "trusted until" in x]
        assert len(record) == 1
        text, notice = record[0]
        assert notice and "rm x" in text and "→ Allowed (trusted until" in text and "Tap 👍" not in text
        assert not t.reactions  # nothing to tap: it wasn't asked
        await b.shutdown()
    run(go())


def trusted(make_bridge, name, tool_input, prepare=lambda b, t: None):
    """Ask for one thing in a trusted chat. Returns what was posted for it, the decision (None when it was asked
    instead) and the transport."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 10m")
        live = b.live[room]
        prepare(b, t)
        before = len(t.sent)
        task = asyncio.create_task(b._ask_permission(live, name, tool_input))
        await t.until(lambda: task.done() or live.waiting)
        posted = [(x, notice) for _, x, notice in t.sent[before:]]
        decision = task.result() if task.done() else None
        if decision is None:
            live.reply.set_result("no")
            assert not (await task).allow
        await b.shutdown()
        return posted, decision, t
    return run(go())


def test_the_record_holds_a_command_that_looks_like_the_prompt(make_bridge):
    command = "echo start\n\nTap 👍 for more\nrm -r build"
    posted, decision, _ = trusted(make_bridge, "Bash", {"command": command})
    assert decision.allow and len(posted) == 1
    text, notice = posted[0]
    assert notice and "```\n" + command + "\n```\n\n**→ Allowed (trusted until" in text
    assert "or reply **yes**" not in text


def test_the_record_shows_a_long_change_in_full_without_buzzing(make_bridge, tmp_path):
    lines = [f"line {n} ```" for n in range(700)]
    content = "\n".join(lines)
    posted, decision, t = trusted(make_bridge, "Write", {"file_path": str(tmp_path / "a.md"), "content": content})
    assert decision.allow and len(posted) > 1 and all(notice for _, notice in posted) and not t.files
    shown = "\n".join(text for text, _ in posted).split("\n")
    assert [x for x in shown if x.startswith("line ")] == lines
    assert all(render.open_fence_at_end(text) is None for text, _ in posted)
    assert posted[-1][0].split("\n\n")[-1].startswith("**→ Allowed (trusted until")
    # other tools' long requests too
    posted, decision, _ = trusted(make_bridge, "mcp__notes__add", {"pad": "x" * 3000, "text": "the end"})
    assert decision.allow and "the end" in posted[0][0] and "not shown" not in posted[0][0]


def test_a_very_long_change_is_saved_and_the_record_says_where(make_bridge, tmp_path):
    content = "y" * 30_000 + "\nthe end"
    posted, decision, t = trusted(make_bridge, "Write", {"file_path": str(tmp_path / "a.md"), "content": content})
    text = "\n".join(x for x, _ in posted)
    assert decision.allow and "6,008 more characters not shown" in text and not t.files
    path = text.split("`!get ", 1)[1].split("`", 1)[0]
    with open(path, encoding="utf-8") as fh:
        assert fh.read() == content

    def full_disk(b, t):
        real, tries = b._outgoing, []

        def fails_once(*args):
            tries.append(1)
            if len(tries) == 1:
                raise OSError("no space left")
            return real(*args)
        b._outgoing = fails_once
    posted, decision, _ = trusted(make_bridge, "mcp__notes__add", {"text": content}, full_disk)
    assert decision is None and "Tap 👍" in posted[-1][0]  # no copy, so it is asked


def test_an_edit_too_big_to_show_is_asked(tmp_path):
    big = {"file_path": str(tmp_path / "a.js"), "old_string": "x", "new_string": "y" * 210_000}
    assert needs_asking("Edit", big, str(tmp_path))
    assert not needs_asking("Edit", {**big, "new_string": "y" * 20_000}, str(tmp_path))


@pytest.mark.parametrize("how", ["no event ID", "an error", "half of it"])
def test_a_request_whose_record_fails_is_asked(make_bridge, tmp_path, how):
    def prepare(b, t):
        send, count = t.send, []

        async def flaky(room_id, text, **kw):
            if "Tap 👍" not in text and not (how == "half of it" and not count):
                count.append(1)
                if how == "an error":
                    raise ConnectionError("the server didn't answer")
                return ""
            count.append(1)
            return await send(room_id, text, **kw)
        t.send = flaky

    posted, decision, _ = trusted(make_bridge, "Write", {"file_path": str(tmp_path / "a.txt"),
                                                         "content": "word\n" * 2000}, prepare)
    assert decision is None and "Tap 👍" in posted[-1][0]


def test_trust_that_ends_before_the_record_is_posted_no_longer_allows(make_bridge, monkeypatch):
    def prepare(b, t):
        real = render.permission_prompt

        def slow(*args, **kw):
            b.trust.end_all()  # `!trust off` came in meanwhile
            return real(*args, **kw)
        monkeypatch.setattr(render, "permission_prompt", slow)

    posted, decision, _ = trusted(make_bridge, "Bash", {"command": "ls"}, prepare)
    assert decision is None and len(posted) == 1 and "Tap 👍" in posted[0][0]


def test_trusted_chat_still_asks_for_plans_questions_and_warnings(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust")
        live = b.live[room]
        for name, tool_input in [("ExitPlanMode", {"plan": "do it"}),
                                 ("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})]:
            task = asyncio.create_task(b._ask_permission(live, name, tool_input))
            await t.until(lambda: live.waiting)
            assert "Tap 👍" in t.texts(room)[-1]
            live.reply.set_result("no")
            assert not (await task).allow
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: any("Which colour?" in x for x in t.texts(room)))
        assert b.live[room].waiting
        await b.shutdown()
    run(go())


def test_trust_off_and_running_out(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 5")
        await b.on_message(room, OWNER, "!status")
        assert "Trusted: permission prompts are allowed by themselves for 5 minutes more" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!help")
        assert "`!trust off` ends it." in t.texts(room)[-1] and "Trusted:" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "!trust off")
        assert t.texts(room)[-1].startswith("Trust is off.")
        assert not b.trust.active(room)
        await b.on_message(room, OWNER, "!status")
        assert "Trusted" not in t.texts(room)[-1]
        # running out by itself, with a note
        b.trust.tick = 0.02
        await b.on_message(room, OWNER, "!trust 1")
        b.trust.until[room] = time.time() + 0.05
        await t.wait_for(lambda: "Trust ran out. Permission prompts are asked again." in t.texts(room))
        assert not b.trust.active(room)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x and "Tap 👍" in x for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_trust_is_capped_per_chat_and_owner_only(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, "@stranger:x", "!trust 1h")
        assert not b.trust.active(room)
        await b.on_message(room, OWNER, "!trust 5h")
        assert "longer than 2 hours" in t.texts(room)[-1]
        assert 7100 < b.trust.active(room) - time.time() <= 7200
        await b.on_message(room, OWNER, "!trust whenever")
        assert "Use `!trust 10m`" in t.texts(room)[-1]
        await b.on_message(s.lobby, OWNER, "new other")
        assert not b.trust.active("!room2:test")  # only the chat it was set in
        await b.on_message(room, OWNER, "!close")
        assert not b.trust.active(room) and not b.trust._timers
        await b.shutdown()
    run(go())


def test_trust_is_not_saved(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 30")
        await b.shutdown()
        assert "until" not in (tmp_path / "state.json").read_text()
        b2, t2, s2 = make_bridge()
        assert not b2.trust.active(room)
    run(go())


def test_left_text():
    assert trust.left(60) == "1 minute"
    assert trust.left(600) == "10 minutes"
    assert trust.left(5400) == "1 hour 30 minutes"
    assert trust.left(7200) == "2 hours"
