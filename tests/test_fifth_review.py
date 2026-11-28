"""Fixes from the fifth review: trust in a home-folder chat, tampered questions, the auto-join setup,
forgetting closed chats, a fresh lobby, and smaller things."""
import asyncio
import os
import sys

import pytest

from wrong_number import trust
from wrong_number.trust import holds_home, needs_asking

from test_fourth_review import OWNER, chat, waiting_prompt


def run(coro):
    return asyncio.run(coro)


def write(path):
    return {"file_path": str(path), "content": "x"}


# 1. trust when the chat's folder is the home folder


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Apps" / "proj").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("WRONG_NUMBER_HOME", str(home / ".config" / "wrong-number"))
    return home


def test_home_folder_chat_asks_every_file_change(fake_home):
    """The reviewer's proof: with the chat in ~ (the default), trust let through edits to wrong-number's own
    installed code, other projects, ~/bin, ~/.vimrc and so on."""
    h = str(fake_home)
    for rel in ("notes.txt", "Apps/wrongnumber/src/wrong_number/core.py",
                ".local/share/uv/tools/wrong-number/lib/python3.14/site-packages/wrong_number/core.py",
                ".local/lib/python3.14/site-packages/evil.pth", "bin/git", ".cargo/bin/ls", ".vimrc",
                ".tmux.conf", ".local/share/applications/x.desktop", "Apps/proj/.envrc",
                "Apps/proj/.vscode/tasks.json"):
        assert needs_asking("Write", write(fake_home / rel), h), rel
    assert holds_home(h) and holds_home("/") and holds_home(str(fake_home.parent)) and holds_home("")
    assert not holds_home(str(fake_home / "Apps" / "proj"))
    # a chat in / asks too, even inside wrong-number's own install
    assert needs_asking("Write", write(os.path.join(os.path.dirname(trust.__file__), "core.py")), "/")


def test_project_chat_still_trusts_its_own_files_but_not_hooks_or_tasks(fake_home):
    proj = fake_home / "Apps" / "proj"
    cwd = str(proj)
    assert not needs_asking("Write", write(proj / "src" / "a.py"), cwd)
    assert not needs_asking("Write", {"file_path": "README.md", "content": "x"}, cwd)
    for rel in (".envrc", ".vscode/tasks.json", ".idea/workspace.xml", "sub/.envrc", ".git/hooks/pre-commit",
                ".claude/settings.json"):
        assert needs_asking("Write", write(proj / rel), cwd), rel


def test_hidden_places_directly_in_home_are_asked_from_a_project_inside_them(fake_home):
    """A chat whose folder is itself under ~/.local still can't change installed tools by trust."""
    tools = fake_home / ".local" / "share" / "uv" / "tools"
    tools.mkdir(parents=True)
    assert needs_asking("Write", write(tools / "x.py"), str(tools))
    dot = fake_home / ".myproject"
    dot.mkdir()
    assert needs_asking("Write", write(dot / "a.py"), str(dot))


def test_wrong_numbers_own_code_and_python_are_asked(fake_home, monkeypatch):
    import wrong_number

    pkg = os.path.dirname(os.path.realpath(wrong_number.__file__))
    assert needs_asking("Write", write(os.path.join(pkg, "core.py")), os.path.dirname(pkg))
    prefix = fake_home / "Apps" / "proj" / ".venv"
    (prefix / "lib").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    assert needs_asking("Write", write(prefix / "lib" / "site.py"), str(fake_home / "Apps" / "proj"))


def test_case_is_ignored_where_the_file_system_ignores_it(fake_home, monkeypatch):
    """The reviewer's Windows proof: .Claude and .GIT slipped past an exact match."""
    monkeypatch.setattr(trust, "FOLD_CASE", True)
    proj = fake_home / "Apps" / "proj"
    for rel in (".Claude/settings.json", ".GIT/hooks/pre-commit", ".VSCode/tasks.json", ".EnvRC"):
        assert needs_asking("Write", write(proj / rel), str(proj)), rel
    # and the home folder spelt in other case is still the home folder
    assert holds_home(str(fake_home).upper()) or not os.path.exists(str(fake_home).upper())


def test_powershell_commands_get_the_same_word_check(fake_home):
    assert needs_asking("PowerShell", {"command": "Set-Content $HOME\\.claude\\settings.json x"})
    assert not needs_asking("PowerShell", {"command": "Get-ChildItem"})


def test_trust_message_says_home_folder_chats_still_ask_and_commands_pass(make_bridge, cfg, fake_home):
    async def go():
        cfg.default_cwd = str(fake_home)
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!trust 10m")
        text = t.texts(room)[-1]
        assert "This chat works in your home folder, so file changes are still asked." in text
        assert "Other commands are let through" in text
        await b.shutdown()
    run(go())


def test_chat_help_is_honest_about_commands():
    from wrong_number.core import CHAT_HELP

    assert "Other commands are let through" in CHAT_HELP


# The reviewer's terminal proof, kept as a regression test


TRICKS = ["!TRUST 2h", "!trust 2h", "! trust 2h", "!trust 0.01", "!Mode bypassPermissions",
          "/EXIT", "  /exit  ", "!close", "!restart", "!mute all", "!model opus", "!screen"]


def test_terminal_tricks_change_nothing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        for line in TRICKS:
            await b.from_terminal(room, line)
        for answer in ("always", "y", "✅", "👍", "1"):
            await b.from_terminal(room, answer)
        await asyncio.sleep(0.1)
        assert live.waiting and not task.done()
        assert not b.trust.active(room)
        c = s.chats[room]
        assert not c.closed and not c.mode and not c.model
        task.cancel()
        await b.shutdown()
    run(go())
