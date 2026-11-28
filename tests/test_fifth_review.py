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


# 2. someone with the bot's token changes or deletes the waiting question


def test_edited_question_is_answered_no(make_bridge):
    """The reviewer's attack: edit (m.replace) the bot's live prompt to look harmless, so your yes answers the
    real request. The bridge sees an edit it didn't send and says no."""
    from wrong_number.core import TAMPERED_MARK, TAMPERED_NOTE

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        prompt = live.prompt_event
        await b.on_tampered(room, prompt, "edit")
        decision = await asyncio.wait_for(task, 5)
        assert not decision.allow and "changed by someone else" in decision.message
        assert TAMPERED_NOTE in t.texts(room)
        await t.until(lambda: any(e[1] == prompt and TAMPERED_MARK in e[2] for e in t.edits))
        # a yes sent afterwards answers nothing
        await b.on_message(room, OWNER, "yes")
        assert not live.waiting
        await b.shutdown()
    run(go())


def test_deleted_question_or_its_file_is_answered_no(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        await b.on_tampered(room, live.prompt_event, "redaction")
        assert not (await asyncio.wait_for(task, 5)).allow
        live, task = await waiting_prompt(b, t, room)
        live.prompt_files.add("$diff")
        await b.on_tampered(room, "$diff", "edit")
        assert not (await asyncio.wait_for(task, 5)).allow
        await b.shutdown()
    run(go())


def test_edits_of_other_messages_change_nothing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        await b.on_tampered(room, "$something-else", "edit")
        await b.on_tampered("!other:test", live.prompt_event, "edit")
        assert live.waiting and not task.done()
        await b.on_message(room, OWNER, "yes")
        assert (await asyncio.wait_for(task, 5)).allow
        await b.shutdown()
    run(go())


def test_a_lookalike_post_from_the_bot_buries_the_question(make_bridge):
    """A message posted with the bot's token below the real question: a typed yes asks again first."""
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        live, task = await waiting_prompt(b, t, room)
        first = live.prompt_event
        await b.on_impostor_post(room)
        await b.on_message(room, OWNER, "yes")
        assert live.waiting and live.prompt_event != first  # asked again at the bottom
        await b.on_message(room, OWNER, "yes")
        assert (await asyncio.wait_for(task, 5)).allow
        await b.shutdown()
    run(go())


class _Recorder:
    def __init__(self):
        self.calls = []

    async def on_tampered(self, room, event_id, how):
        self.calls.append(("tampered", room, event_id, how))

    async def on_impostor_post(self, room):
        self.calls.append(("post", room))


def _event(kind, **source):
    import nio

    base = {"event_id": source.pop("event_id", "$e"), "sender": "@bot:test", "origin_server_ts": 1}
    return nio.Event.parse_event(dict(base, type=kind, **source))


def test_matrix_transport_tells_its_own_edits_from_others(cfg, tmp_path):
    from types import SimpleNamespace

    from wrong_number.config import State
    from wrong_number.matrix import MatrixTransport

    async def go():
        tr = MatrixTransport(cfg, State(tmp_path / "state.json"))
        tr.bridge = rec = _Recorder()
        sent = []

        async def room_send(room_id, kind, content, tx_id=None, ignore_unverified_devices=False):
            sent.append(tx_id)
            return SimpleNamespace(event_id=f"$mine{len(sent)}")

        tr.client.room_send = room_send
        room = SimpleNamespace(room_id="!r:test")
        assert await tr.edit("!r:test", "$prompt", "marked")
        edit = {"body": "* x", "msgtype": "m.notice", "m.new_content": {"body": "x", "msgtype": "m.notice"},
                "m.relates_to": {"rel_type": "m.replace", "event_id": "$prompt"}}
        # our own edit, known by its event ID or by our transaction ID (when the sync is quicker than the send)
        await tr._on_bot_message(room, _event("m.room.message", event_id="$mine1", content=edit))
        await tr._on_bot_message(room, _event("m.room.message", event_id="$early", content=edit,
                                              unsigned={"transaction_id": sent[0]}))
        assert rec.calls == []
        # someone else's edit with the bot's token
        await tr._on_bot_message(room, _event("m.room.message", event_id="$evil", content=edit,
                                              unsigned={"transaction_id": "theirs"}))
        assert rec.calls == [("tampered", "!r:test", "$prompt", "edit")]
        # a plain post from the bot's account that we didn't send
        await tr._on_bot_message(room, _event("m.room.message", event_id="$evil2",
                                              content={"body": "Claude wants to run ls", "msgtype": "m.text"}))
        assert rec.calls[-1] == ("post", "!r:test")
        # your own messages aren't the bot's
        n = len(rec.calls)
        ev = _event("m.room.message", event_id="$you", content=edit)
        ev.sender = "@me:test"
        await tr._on_bot_message(room, ev)
        assert len(rec.calls) == n
        # deleting the question, in old and new room versions
        await tr._on_redaction(room, _event("m.room.redaction", event_id="$r1", redacts="$prompt", content={}))
        bad = _event("m.room.redaction", event_id="$r2", content={"redacts": "$prompt"})
        await tr._on_bad_event(room, bad)
        assert rec.calls[-2:] == [("tampered", "!r:test", "$prompt", "redaction")] * 2
        await tr.client.close()
    run(go())
