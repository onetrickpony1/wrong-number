"""!screen (screenshots into the chat) and the lobby's find (searching every chat's transcript)."""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

import pytest

from wrong_number import screenshot, search
from wrong_number.mirror import project_folder
from wrong_number.config import Mirror

OWNER = "@me:test"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def fake_tool(tmp_path, body):
    """A screenshot command: a Python script that gets the output path as its last argument."""
    script = tmp_path / "shot.py"
    script.write_text(body)
    return lambda kind, path: [[sys.executable, str(script), kind, path]]


GOOD = f"import sys; open(sys.argv[-1], 'wb').write({PNG!r})"


# screenshots


def test_screen_posts_a_png_from_the_files_folder(make_bridge, cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(screenshot, "candidates", fake_tool(tmp_path, GOOD))

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!screen")
        await b.on_message(s.lobby, OWNER, "screen window")
        assert [r for r, _, _ in t.files] == [room, s.lobby]
        for r, path, caption in t.files:
            p = Path(path)
            assert p.parent == Path(cfg.files_dir) / "outgoing"
            assert re.match(r"^\d{4}-\d{2}-\d{2} \d{6} [0-9a-f]{6} (screen|window)\.png$", p.name)
            assert p.read_bytes() == PNG
            if os.name == "posix":  # Windows has no mode bits for others: the files folder's own rights apply
                assert (p.stat().st_mode & 0o077) == 0
        assert t.files[0][2].startswith("Screen at ") and t.files[1][2].startswith("Active window at ")
        await b.shutdown()
    run(go())


def test_screenshots_are_pruned_like_other_files(make_bridge, cfg, tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(screenshot, "candidates", fake_tool(tmp_path, GOOD))

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "screen")
        path = Path(t.files[0][1])
        os.utime(path, (0, 0))
        assert b.prune_files() == 1 and not path.exists()
        await b.shutdown()
    run(go())


def test_screen_failures_are_explained(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        monkeypatch.setattr(screenshot, "candidates", fake_tool(tmp_path, "import sys; print('no display', file=sys.stderr); sys.exit(1)"))
        await b.on_message(s.lobby, OWNER, "screen")
        assert "couldn't take a screenshot" in t.texts(s.lobby)[-1] and "no display" in t.texts(s.lobby)[-1]
        monkeypatch.setattr(screenshot, "candidates", fake_tool(tmp_path, "print('not a picture')"))
        await b.on_message(s.lobby, OWNER, "screen")
        assert "couldn't take a screenshot" in t.texts(s.lobby)[-1]
        monkeypatch.setattr(screenshot, "candidates", lambda kind, path: [["no-such-screenshot-tool", path]])
        await b.on_message(s.lobby, OWNER, "screen")
        assert "couldn't find a screenshot tool" in t.texts(s.lobby)[-1]
        await b.on_message(s.lobby, OWNER, "screen window")
        assert "just the active window" in t.texts(s.lobby)[-1]
        await b.on_message(s.lobby, OWNER, "screen sideways")
        assert "`!screen window`" in t.texts(s.lobby)[-1]
        assert not t.files
        await b.shutdown()
    run(go())


def test_slow_screenshot_tool_times_out_and_the_next_one_is_tried(tmp_path, monkeypatch):
    slow = tmp_path / "slow.py"
    slow.write_text("import time; time.sleep(30)")
    good = tmp_path / "good.py"
    good.write_text(GOOD)
    monkeypatch.setattr(screenshot, "candidates", lambda kind, path: [[sys.executable, str(slow), path],
                                                                      [sys.executable, str(good), path]])
    out = tmp_path / "shot.png"
    assert run(screenshot.capture("screen", out, timeout=0.5)) == out and out.read_bytes() == PNG


def test_screenshots_can_be_turned_off(make_bridge, cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(screenshot, "candidates", fake_tool(tmp_path, GOOD))
    cfg.screenshots = False

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "screen")
        await b.on_message(s.lobby, "@stranger:x", "screen")
        assert not t.files and "turned off" in t.texts(s.lobby)[-1]
        await b.shutdown()
    run(go())


def test_strangers_get_no_screenshot(make_bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(screenshot, "candidates", fake_tool(tmp_path, GOOD))

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(s.lobby, "@stranger:x", "screen")
        await b.on_message(room, "@stranger:x", "!screen")
        assert not t.files
        await b.shutdown()
    run(go())


def test_linux_tool_order(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    full = [c[0] for c in screenshot.candidates("screen", "/x.png")]
    assert full == ["spectacle", "grim", "gnome-screenshot", "scrot", "import"]
    assert screenshot.candidates("screen", "/x.png")[0] == ["spectacle", "-b", "-n", "-f", "-o", "/x.png"]
    assert screenshot.candidates("window", "/x.png")[0] == ["spectacle", "-b", "-n", "-a", "-o", "/x.png"]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert screenshot.candidates("screen", "/x.png") == [["screencapture", "-x", "/x.png"]]


# find


def line(kind, text, stamp, **extra):
    if kind == "user":
        message = {"role": "user", "content": text}
    else:
        message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return json.dumps({"type": kind, "message": message, "timestamp": stamp, **extra}, ensure_ascii=False) + "\n"


def transcript(projects, cwd, sid, lines):
    folder = projects / project_folder(cwd)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sid}.jsonl"
    path.write_text("".join(lines), encoding="utf-8")
    return path


@pytest.fixture
def projects(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # Python reads the home folder from USERPROFILE on Windows
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    p = tmp_path / "home" / ".claude" / "projects"
    p.mkdir(parents=True)
    return p


def test_find_searches_chats_and_mirrors(make_bridge, projects, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s, "site fixes")
        s.chats[room].session_id = "sid-chat"
        cwd = s.chats[room].cwd
        transcript(projects, cwd, "sid-chat", [
            line("user", "Why does the Contact Form send twice?", "2026-11-20T10:00:00Z"),
            line("assistant", "The contact form handler is attached twice in form.js.", "2026-11-20T10:01:00Z"),
            line("user", "<command-name>contact form</command-name>", "2026-11-20T10:02:00Z"),
            line("assistant", "contact form in a subagent", "2026-11-20T10:03:00Z", isSidechain=True),
            line("user", "contact form note", "2026-11-20T10:04:00Z", isMeta=True),
            line("user", "contact form summary", "2026-11-20T10:05:00Z", isCompactSummary=True),
            json.dumps({"type": "assistant", "timestamp": "2026-11-20T10:06:00Z", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "grep contact form"}}]}}) + "\n",
            "not json contact form\n",
        ])
        mpath = transcript(projects, "/elsewhere", "sid-mirror", [
            line("assistant", "Fixed the CONTACT FORM *styles* at last.", "2026-11-21T09:00:00Z"),
        ])
        s.mirrors["sid-mirror"] = Mirror(session_id="sid-mirror", room_id="!m:test", name="styles", cwd="/elsewhere",
                                         transcript=str(mpath))
        await b.on_message(s.lobby, OWNER, "find contact form")
        reply = t.texts(s.lobby)[-1]
        assert reply.startswith("**3 matches for “contact form”**")
        lines = [x for x in reply.splitlines() if x.startswith("- ")]
        assert len(lines) == 3
        assert lines[0].startswith("- **🖥 styles**") and "Claude" in lines[0] and "**CONTACT FORM**" in lines[0]
        assert "\\*styles\\*" in lines[0]  # what was said is shown as plain text
        assert "site fixes" in lines[1] and "Claude" in lines[1] and "attached twice" in lines[1]
        assert "you" in lines[2] and "**Contact Form**" in lines[2]
        assert "subagent" not in reply and "note" not in reply and "summary" not in reply and "grep" not in reply
        await b.shutdown()
    run(go())


def test_find_shows_the_newest_ten_and_closed_chats(make_bridge, projects):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s, "old one")
        s.chats[room].session_id = "sid-old"
        transcript(projects, s.chats[room].cwd, "sid-old",
                   [line("user", f"needle number {n:02}", f"2026-11-{n:02}T08:00:00Z") for n in range(1, 16)])
        await b.on_message(room, OWNER, "!close")
        await b.on_message(s.lobby, OWNER, "find NEEDLE")
        reply = t.texts(s.lobby)[-1]
        assert reply.startswith("**15 matches for “NEEDLE”**, the newest 10:")
        items = [x for x in reply.splitlines() if x.startswith("- ")]
        assert len(items) == 10 and "old one (closed)" in items[0]
        assert "number 15" in items[0] and "number 06" in items[-1]
        await b.shutdown()
    run(go())


def test_find_needs_three_characters_and_says_when_nothing_matches(make_bridge, projects):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "find ab")
        assert "at least 3 characters" in t.texts(s.lobby)[-1]
        await b.on_message(s.lobby, OWNER, "find")
        assert "at least 3 characters" in t.texts(s.lobby)[-1]
        await b.on_message(s.lobby, OWNER, "find something")
        assert "None of your chats" in t.texts(s.lobby)[-1]
        room = await chat(b, s)
        s.chats[room].session_id = "sid-x"
        transcript(projects, s.chats[room].cwd, "sid-x", [line("user", "hello there", "2026-11-20T10:00:00Z")])
        await b.on_message(s.lobby, OWNER, 'find "say \\"hi"')
        assert t.texts(s.lobby)[-1].startswith("Nothing found for")
        await b.on_message(s.lobby, "@stranger:x", "find hello")
        assert t.texts(s.lobby)[-1].startswith("Nothing found for")  # the stranger got no answer
        await b.shutdown()
    run(go())


def test_search_handles_quotes_non_ascii_and_huge_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "MAX_LINE", 1000)
    path = tmp_path / "t.jsonl"
    path.write_text(
        line("user", "x" * 5000 + " ĦELLO huge", "2026-11-20T10:00:00Z")
        + line("user", 'she said "quoted words" here', "2026-11-20T10:01:00Z")
        + line("assistant", "Il-ħelu ta' Malta", "2026-11-20T10:02:00Z"),
        encoding="utf-8")
    sources = [("c", path)]
    assert search.search(sources, '"quoted words"').total == 1
    found = search.search(sources, "ĦELU")
    assert found.total == 1 and "**ħelu**" in found.matches[0].snippet
    assert search.search(sources, "huge").total == 0  # its line was too long to search


def test_search_stops_at_the_time_limit(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(line("user", "findme", "2026-11-20T10:00:00Z") * 10, encoding="utf-8")
    result = search.search([("c", path), ("d", path)], "findme", time_limit=-1)
    assert result.unfinished == 2 and result.total == 0
    assert "stopped after" in search.reply(result, "findme")
