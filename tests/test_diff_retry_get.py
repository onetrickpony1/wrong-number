"""!diff (what changed in the chat's folder), !retry (send your last message again) and !get (a file to the phone)."""
import asyncio
import os
import re
import subprocess
from html import unescape
from pathlib import Path

import pytest

from wrong_number import render

OWNER = "@me:test"
ROOM = "!room1:test"


def run(coro):
    return asyncio.run(coro)


def sent(t, room=ROOM):
    return [x for r, x, _ in t.sent if r == room]


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


async def chat(b, s, folder=None):
    await b.on_message(s.lobby, OWNER, "new c" + (f" in {folder}" if folder else ""))


# !diff


def test_diff_summarises_and_attaches_the_full_diff(make_bridge, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.txt").write_text("one\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-qm", "x")
    (repo / "a.txt").write_text("one\ntwo\n")
    (repo / "new.txt").write_text("hi")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, repo)
        await b.on_message(ROOM, OWNER, "!diff")
        text = "\n".join(sent(t))
        assert "M a.txt" in text and "?? new.txt" in text and "1 file changed" in text
        assert len(t.files) == 1 and t.files[0][1].endswith("changes.diff")
        assert "+two" in Path(t.files[0][1]).read_text()
        await b.shutdown()
    run(go())


@pytest.mark.skipif(os.name == "nt", reason="a Windows file name can't have a backtick fence and quotes")
def test_diff_shows_file_names_as_they_are(make_bridge, tmp_path):
    repo = tmp_path / "my_repo*"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "my_module.py").write_text("one\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "x")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, repo)
        await b.on_message(ROOM, OWNER, "!diff")
        assert sent(t)[-1] == f"No changes in `{repo}`."
        (repo / "my_module.py").write_text("two\n")
        (repo / "a```b <i>.txt").write_text("x")
        await b.on_message(ROOM, OWNER, "!diff")
        html = render.to_html(sent(t)[-1])
        assert "M my_module.py\n" in html and "my_module.py | 2" in html and "\\" not in html
        assert "a```b &lt;i&gt;.txt" in html and html.count("<pre>") == 2
        (repo / ".git").rename(repo / "git_gone")
        await b.on_message(ROOM, OWNER, "!diff")
        assert sent(t)[-1].startswith(f"`{repo}` isn't a git folder")
        await b.shutdown()
    run(go())


def test_diff_says_when_nothing_changed_or_not_a_repo(make_bridge, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    plain = tmp_path / "plain"
    plain.mkdir()
    git(repo, "init", "-q")
    (repo / "a").write_text("x")
    git(repo, "add", "a")
    git(repo, "commit", "-qm", "x")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, repo)
        await b.on_message(ROOM, OWNER, "!diff")
        assert "No changes" in sent(t)[-1]
        await b.on_message(s.lobby, OWNER, f"new p in {plain}")
        await b.on_message("!room2:test", OWNER, "!diff")
        assert "isn't a git folder" in sent(t, "!room2:test")[-1]
        assert not t.files
        await b.shutdown()
    run(go())


def test_diff_does_not_run_an_external_diff_program(make_bridge, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a").write_text("x\n")
    git(repo, "add", "a")
    git(repo, "commit", "-qm", "x")
    marker = tmp_path / "ran"
    git(repo, "config", "diff.external", f"touch {marker} #")
    (repo / "a").write_text("y\n")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, repo)
        await b.on_message(ROOM, OWNER, "!diff")
        assert not marker.exists() and t.files
        await b.shutdown()
    run(go())


def test_diff_is_allowed_from_the_terminal_but_not_retry_or_get(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await chat(b, s)
        await b.on_message(ROOM, OWNER, "!diff", origin="terminal")
        assert "came from the computer" not in "\n".join(sent(t))
        for cmd in ("!retry", "!get x"):
            await b.on_message(ROOM, OWNER, cmd, origin="terminal")
            assert "came from the computer" in sent(t)[-1]
        await b.shutdown()
    run(go())


# !retry


def test_retry_sends_the_last_message_again(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await chat(b, s)
        calls = []
        real = b._to_claude

        async def spy(live, text, **kw):
            calls.append(text)
            return await real(live, text, **kw)
        b._to_claude = spy
        await b.on_message(ROOM, OWNER, "!retry")
        assert "no earlier message" in sent(t)[-1].lower() and not calls
        await b.on_message(ROOM, OWNER, "hello there")
        await t.until(lambda: not b.live[ROOM].session.busy)
        await b.on_message(ROOM, OWNER, "!retry")
        assert calls == ["hello there", "hello there"]
        assert any("Sending again: hello there" in x for x in sent(t))
        await b.shutdown()
    run(go())


def test_retry_refused_while_a_turn_runs_and_ignores_terminal_text(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await chat(b, s)
        live = b._live(b.state.chats[ROOM])
        await b.on_message(ROOM, OWNER, "typed on the computer", origin="terminal")
        assert live.last_message is None  # a local process's words can't be replayed
        live.last_message = ("hi", False)

        class Busy:
            running = True
            busy = True
        live.session = Busy()
        await b.on_message(ROOM, OWNER, "!retry")
        assert "!stop" in sent(t)[-1]
        live.session = None
        await b.shutdown()
    run(go())


# !get


def test_get_sends_a_file_relative_or_absolute(make_bridge, tmp_path):
    work = tmp_path / "work"
    (work / "out").mkdir(parents=True)
    (work / "out" / "r.txt").write_text("data")
    link = work / "link.txt"
    link.symlink_to(work / "out" / "r.txt")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, work)
        await b.on_message(ROOM, OWNER, "!get out/r.txt")
        await b.on_message(ROOM, OWNER, f"!get {work / 'out' / 'r.txt'}")
        await b.on_message(ROOM, OWNER, "!get link.txt")
        assert [Path(p).name for _, p, _ in t.files] == ["r.txt"] * 3
        await b.shutdown()
    run(go())


def test_get_refuses_folders_missing_empty_big_and_special(make_bridge, tmp_path, cfg):
    work = tmp_path / "work"
    work.mkdir()
    (work / "empty").write_text("")
    (work / "big").write_bytes(b"x" * (2 * 1024 * 1024))
    cfg.max_file_mb = 1

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, work)
        for arg in (".", "nope", "empty", "big", "/dev/null"):
            await b.on_message(ROOM, OWNER, f"!get {arg}")
        assert not t.files
        out = sent(t)[1:]
        assert len([x for x in out if "didn't send" in x or "No file" in x or "folder" in x or "regular" in x]) == 5
        await b.shutdown()
    run(go())


@pytest.mark.parametrize("name", ["my_secret_key.pem", "a_b/" * 30 + "x_y.pem"])
def test_the_force_hint_can_be_copied(make_bridge, tmp_path, name):
    work = tmp_path / "work"
    (work / name).parent.mkdir(parents=True)
    (work / name).write_text("x")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, work)
        await b.on_message(ROOM, OWNER, f"!get {name}")
        assert not t.files
        hint = re.findall(r"<code>(.*?)</code>", render.to_html(sent(t)[-1]))[-1]
        await b.on_message(ROOM, OWNER, unescape(hint))
        assert [Path(p).name for _, p, _ in t.files] == [Path(name).name]
        await b.on_message(ROOM, OWNER, "!get no_such_*file*.txt")
        assert sent(t)[-1] == "No file at `no_such_*file*.txt`."
        # a name that can't be shown exactly isn't offered for copying
        await b.on_message(ROOM, OWNER, "!get \u202ekey.pem")
        assert "send `!get --force` and then the same path" in sent(t)[-1] and "\u202e" not in sent(t)[-1]
        await b.shutdown()
    run(go())


def test_get_refuses_secrets_unless_forced(make_bridge, tmp_path, monkeypatch):
    home = Path.home()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "config").write_text("x")
    (home / ".config" / "wrongnumber-secrets").mkdir(parents=True)
    (home / ".config" / "wrongnumber-secrets" / "t").write_text("x")
    (home / ".claude").mkdir()
    (home / ".claude" / ".credentials.json").write_text("x")
    work = tmp_path / "work"
    work.mkdir()
    for n in ("a.pem", "b.key", "id_rsa", ".env", ".env.local", "ok.txt"):
        (work / n).write_text("x")
    (work / "innocent").symlink_to(work / "id_rsa")

    async def go():
        b, t, s = make_bridge()
        await chat(b, s, work)
        (home / ".netrc").write_text("x")
        blocked = [str(home / ".netrc"), str(home / ".ssh" / "config"), str(home / ".config" / "wrongnumber-secrets" / "t"),
                   str(home / ".claude" / ".credentials.json"), "a.pem", "b.key", "id_rsa", ".env", ".env.local",
                   "innocent"]
        for arg in blocked:
            await b.on_message(ROOM, OWNER, f"!get {arg}")
        assert not t.files
        assert sum("--force" in x for x in sent(t)) == len(blocked)
        await b.on_message(ROOM, OWNER, "!get ok.txt")
        await b.on_message(ROOM, OWNER, "!get --force a.pem")
        assert [Path(p).name for _, p, _ in t.files] == ["ok.txt", "a.pem"]
        await b.shutdown()
    run(go())
