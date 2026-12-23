"""Cases from the third code review."""
import asyncio
import os
import time
from pathlib import Path

import pytest

from wrong_number import saved
from wrong_number.activity import Activity
from wrong_number.config import Chat
from wrong_number.matrix import _safe

from test_file_safety import real_download

OWNER = "@me:test"
PNG = bytes.fromhex("89504e470d0a1a0a") + b"\0" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 40


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def test_write_prompt_never_shows_the_old_file(make_bridge, tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("AWS_SECRET=abc123\n")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, f"write {secret}")
        await t.wait_for(lambda: any("Allow Write?" in x for x in t.texts(room)))
        prompt = [x for x in t.texts(room) if "Allow Write?" in x][0]
        assert "abc123" not in prompt and "NEW CONTENT" in prompt and "Replaces an existing file" in prompt
        assert all("abc123" not in Path(f).read_text() for _, f, _ in t.files)
        await b.on_message(room, OWNER, "no")
        await b.shutdown()
    run(go())


def test_photo_then_text_reach_claude_in_order(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)

        async def slow_fetch(name):
            await asyncio.sleep(0.5)
            p = tmp_path / "a.png"
            p.write_bytes(PNG)
            return str(p)

        await asyncio.gather(
            b.on_media(room, OWNER, "image", slow_fetch, "a.png", "image/png"),
            b.on_message(room, OWNER, "what is in it?"),
        )
        await t.wait_for(lambda: "echo:what is in it?" in t.texts(room))
        replies = [x for x in t.texts(room) if x.startswith(("blocks:", "echo:"))]
        assert replies[0].startswith("blocks:image") and replies[1] == "echo:what is in it?"
        await b.shutdown()
    run(go())


def test_nothing_is_downloaded_for_the_lobby(make_bridge):
    async def go():
        b, t, s = make_bridge()
        called = []

        async def fetch(name):
            called.append(name)
            return "/nope"

        await b.on_media(s.lobby, OWNER, "file", fetch, "x", "text/plain")
        assert not called and "Send files in a chat" in t.texts(s.lobby)[-1]
    run(go())


def test_mislabelled_image_uses_its_real_type(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        f = tmp_path / "photo.png"
        f.write_bytes(JPEG)
        sent = []
        real = b._to_claude

        async def spy(live, content, voice=False, arrived=None, **kw):
            sent.append(content)
            await real(live, content, voice)

        b._to_claude = spy
        await b.on_media(room, OWNER, "image", str(f), "photo.png", "image/png")
        assert sent[0][0]["source"]["media_type"] == "image/jpeg"
        await b.shutdown()
    run(go())


def test_send_refuses_the_settings_files(make_bridge, home):
    from wrong_number.config import config_dir

    async def go():
        b, t, s = make_bridge()
        config_dir().mkdir(parents=True, exist_ok=True)
        cfg_file = config_dir() / "config.toml"
        cfg_file.write_text("access_token = 'x'")
        with pytest.raises(PermissionError):
            await b.send_file("", str(cfg_file))
    run(go())


def test_only_offered_reactions_answer(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        pid = b.live[room].prompt_event
        await b.on_reaction(room, OWNER, pid, "1️⃣")
        assert b.live[room].waiting
        await b.on_reaction(room, OWNER, pid, "👎")
        await t.wait_for(lambda: any(x.startswith("deny:") for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_model_switch_failure_is_reported_and_not_saved(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await b.on_message(room, OWNER, "!model bogus")
        assert "didn't switch model: unknown model bogus" in t.texts(room)[-1]
        assert s.chats[room].model == ""
        await b.on_message(room, OWNER, "!model opus")
        assert "`claude-opus`" in t.texts(room)[-1]
        await b.shutdown()
    run(go())


def test_approved_plan_leaves_plan_mode_for_restarts(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!mode plan")
        await b.on_message(room, OWNER, "planexit")
        await t.wait_for(lambda: any("Ready to start" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        assert s.chats[room].mode in ("", "default")
        await b.shutdown()
    run(go())


def test_crash_is_not_reported_as_done(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "crash")
        await t.wait_for(lambda: any("exit code 3" in x for x in t.texts(room)))
        assert not any("✓ Done" in x for x in t.texts(room)) and not any("✓ Done" in e[2] for e in t.edits)
    run(go())


def test_tools_only_turn_still_buzzes(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "tools")
        await t.wait_for(lambda: any(r == room and x == "✓ Done." and not n for r, x, n in t.sent))
        await b.shutdown()
    run(go())


def test_progress_sent_while_text_arrives_is_not_reused(tmp_path):
    async def go():
        from conftest import FakeTransport
        from wrong_number.config import Chat, Config, State
        from wrong_number.core import Bridge, Live

        t = FakeTransport()
        gate = asyncio.Event()
        real = t.send

        async def slow(room, text, *, notice=False):
            if notice and "cmd a" in text:
                await gate.wait()
            return await real(room, text, notice=notice)

        t.send = slow
        b = Bridge(Config(owner=OWNER, show_tools=True), State(tmp_path / "state.json"), t)
        live = Live(Chat("!r", "r", "/"))

        class S:
            busy = True
        live.session = S()
        live.activity.feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "cmd a"}}]}})
        b._schedule_progress(live)
        await asyncio.sleep(0.05)
        # Claude's text arrives while the first progress message is still being sent
        async def text():
            async with live.progress_lock:
                live.activity.new_segment()
                live.segment += 1
                live.progress_event = ""
        textjob = asyncio.create_task(text())
        await asyncio.sleep(0.05)
        gate.set()
        await textjob
        await asyncio.sleep(0.05)
        assert live.progress_event == ""  # the old message is not taken over by the next segment
    run(go())


def test_many_subagents_do_not_break_text():
    a = Activity()
    for i in range(55):
        a.feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"a{i}", "name": "Agent", "input": {"description": str(i)}}]}})
        a.feed({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"a{i}", "content": "ok"}]}})
    a.new_segment()  # used to raise KeyError
    assert len(a.order) == 50


def test_safe_names_fit_in_bytes():
    name = "ħ" * 200 + ".png"
    out = _safe(name, 120)
    assert len(out.encode()) <= 120 and out.endswith(".png")


def old(path, days=40):
    """A file last changed so long ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    os.utime(path, (time.time() - days * 86400,) * 2)
    return path


def in_chat(b, s, name="c"):
    """An open chat, and its folder in the files folder."""
    s.chats[f"!{name}:test"] = chat = Chat(room_id=f"!{name}:test", name=name, cwd="")
    return b.cfg.files / b.files_folder_name(chat)


def test_old_files_are_pruned(make_bridge, cfg):
    b, t, s = make_bridge()
    folder = in_chat(b, s)
    gone = [old(folder / "2026-01-01 101010 aB3-_x old.txt"), old(cfg.files / "outgoing" / "2026-01-01 101010 3fa9c1 reply.ogg")]
    kept = [old(folder / "2026-11-01 101010 aB3-_y new.txt", days=2),
            old(folder / "notes-i-made.txt"), old(folder / "2026-01-01 101010 letter from the bank.pdf"),  # not names
            old(folder / "2026-01-01 101010 000123 scan.pdf")]  # wrong-number gives, or not surely
    assert b.prune_files() == 2 and b.prune_files() == 0
    assert not any(f.exists() for f in gone) and all(f.exists() for f in kept)
    # From now on what it makes is written down, and a name alone doesn't do
    late = old(folder / "2026-01-01 101010 aB3-_z late.txt")
    assert b.prune_files() == 0 and late.exists()


def test_files_of_yours_in_the_files_folder_are_never_pruned(make_bridge, cfg):
    """files_dir set to a folder you use yourself, with files named the way wrong-number names them."""
    b, t, s = make_bridge()
    s.chats["!s:test"] = Chat(room_id="!s:test", name="Scans", cwd="", files_folder="Scans")  # as older versions named it
    name = "2025-01-02 101500 aB3-_x bill.pdf"
    yours = [old(cfg.files / where / name) for where in ("", "Scans", "outgoing", "Letters 3f9a01c2", "Scans/outgoing")]
    yours.append(old(cfg.files / "outgoing" / "2025-01-02 101500 000123 scan.pdf"))
    folders = [cfg.files, cfg.files / "Scans", cfg.files / "outgoing"]
    for folder in folders:
        folder.chmod(0o755)
    new = in_chat(b, s, "new")
    assert real_download(b, cfg, "!new:test") == new
    made = [b._outgoing(None, "reply.ogg"), *(p for p in real_download(b, cfg, "!s:test").iterdir() if p.name.endswith("a.txt"))]
    if os.name == "posix":
        assert all(f.stat().st_mode & 0o777 == 0o755 for f in folders)  # others may read them
        assert new.stat().st_mode & 0o777 == 0o700
    assert b.prune_files() == 0 and all(f.exists() for f in yours)
    # What wrong-number makes there from now on goes, and only that
    for f in made:
        old(f, days=20)
    assert len(made) == 2 and b.prune_files() == 0
    for f in made:
        old(f)
    assert b.prune_files() == 2 and not any(f.exists() for f in made)
    assert all(f.exists() for f in yours)


def test_in_its_own_config_folder_every_chats_files_are_pruned(make_bridge, cfg):
    b, t, s = make_bridge()
    cfg.files_dir = ""  # the default
    s.chats["!s:test"] = Chat(room_id="!s:test", name="Site fix", cwd="", files_folder="Site fix", closed=True)
    old(cfg.files / "Site fix" / "2025-01-02 101500 abcdef a.txt")
    old(cfg.files / "outgoing" / "2025-01-02 101500 123456 reply.ogg")
    mine = old(cfg.files / "Mine" / "2025-01-02 101500 abc123 a.txt")
    if os.name == "posix":
        cfg.files.chmod(0o755)
        b._files_folder()
        assert cfg.files.stat().st_mode & 0o777 == 0o700
    cfg.files_keep_days = 0
    assert b.prune_files() == 0
    cfg.files_keep_days = 30
    assert b.prune_files() == 2 and mine.exists()


def test_the_list_of_made_files_cant_name_anything_else(make_bridge, cfg, tmp_path):
    b, t, s = make_bridge()
    folder = in_chat(b, s)
    outside = old(tmp_path / "2025-01-02 101500 abc123 a.txt")
    notes, target = old(folder / "notes.txt"), old(tmp_path / "target.txt")
    (folder / "2025-01-02 101500 abc123 sub").mkdir()
    names = ["../../" + outside.name, str(outside), "notes.txt", "..", "", "2025-01-02 101500 abc123 sub",
             "2025-01-02 101500 abc123 ../../../target.txt"]
    if os.name == "posix":
        link = folder / "2025-01-02 101500 abc123 link"
        link.symlink_to(target)
        os.utime(link, (0, 0), follow_symlinks=False)
        names.append(link.name)
    (folder / saved.LIST).write_text("\n".join(names))
    assert b.prune_files() == 0
    assert outside.exists() and notes.exists() and target.exists()


def test_prune_refuses_a_folder_holding_the_settings(make_bridge, cfg, home):
    from wrong_number.config import config_dir

    b, t, s = make_bridge()
    cfg.files_dir = str(config_dir().parent)
    assert b.prune_files() == 0


def test_background_subagent_stays_running_until_it_reports():
    a = Activity()
    a.feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "x", "name": "Agent", "input": {"description": "count"}}]}})
    a.feed({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": [{"type": "text", "text": "Async agent launched successfully. (internal)"}]}]}})
    assert a.agents["x"].running and a.agents["x"].result == ""
    a.feed({"type": "system", "subtype": "task_notification", "tool_use_id": "x", "status": "completed", "summary": "27 entries", "output_file": "/tmp/o"})
    assert a.agents["x"].status == "completed" and a.agents["x"].result == "27 entries"


def test_crash_while_a_message_arrives_keeps_the_new_session_tracked(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        real = t.edit

        async def slow_edit(*a, **k):
            await asyncio.sleep(0.5)
            return await real(*a, **k)

        t.edit = slow_edit
        await b.on_message(room, OWNER, "tools")
        await t.wait_for(lambda: any(r == room and x == "✓ Done." for r, x, n in t.sent))
        await b.on_message(room, OWNER, "crash")
        await asyncio.sleep(0.2)
        await b.on_message(room, OWNER, "are you there?")
        await t.wait_for(lambda: any("echo:are you there?" in x for x in t.texts(room)))
        await asyncio.sleep(0.8)
        assert b.live[room].session is not None and b.live[room].session.running
        await b.shutdown()
    run(go())


def test_stop_and_answers_do_not_wait_behind_a_download(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        stall = asyncio.Event()

        async def stalled(name):
            await stall.wait()
            return str(tmp_path / "x")

        media = asyncio.create_task(b.on_media(room, OWNER, "file", stalled, "big.mp4", "video/mp4"))
        await asyncio.sleep(0.1)
        await asyncio.wait_for(b.on_message(room, OWNER, "yes"), 2)
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await asyncio.wait_for(b.on_message(room, OWNER, "!stop"), 2)
        media.cancel()
        await b.shutdown()
    run(go())


def test_background_subagent_finish_is_announced(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        live = b.live[room]
        raw = live.session.h.raw
        await raw({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "bg", "name": "Agent", "input": {"description": "count", "subagent_type": "Explore"}}]}})
        await raw({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "bg", "content": "Async agent launched successfully."}]}})
        await raw({"type": "system", "subtype": "task_started", "task_id": "t9", "tool_use_id": "bg", "is_backgrounded": True})
        # real order (checked with the CLI): task_updated completed, then task_notification
        await raw({"type": "system", "subtype": "task_updated", "task_id": "t9", "patch": {"status": "completed"}})
        await raw({"type": "system", "subtype": "task_notification", "tool_use_id": "bg", "task_id": "t9", "status": "completed", "output_file": "/tmp/x"})
        notes = [x for x in t.texts(room) if "Finished in the background. `!agent 1`" in x]
        assert len(notes) == 1
        await b.shutdown()
    run(go())
