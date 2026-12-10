"""Lobby `new NAME in FOLDER` with bare folder names and a first message, `recent` and `resume N`,
and `!fork` / `!new` inside a chat."""
import asyncio
import json
import os
import re
import uuid
from pathlib import Path

import pytest

from wrong_number import places

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


def lobby_text(t, s):
    return "\n".join(t.texts(s.lobby))


def chat_named(s, name):
    return next((c for c in s.chats.values() if c.name == name and not c.closed), None)


# helpers


def test_split_first_message():
    assert places.split_first_message("new bug in site: find out why") == ("new bug in site", "find out why")
    assert places.split_first_message("new bug in site") == ("new bug in site", "")
    assert places.split_first_message('new "a: b" in site: go') == ('new "a: b" in site', "go")
    assert places.split_first_message("new x in C:\\Users\\me") == ("new x in C:\\Users\\me", "")


def test_curly_quotes_become_straight():
    assert places.straight_quotes("new \u201csite fixes\u201d in ~/x") == 'new "site fixes" in ~/x'
    assert places.straight_quotes("new \u2018site fixes\u2019 in ~/x") == 'new "site fixes" in ~/x'
    assert places.straight_quotes("new don\u2019t stop") == "new don\u2019t stop"


# item 2: folder names


def test_bare_folder_name_is_found_and_named(make_bridge):
    folder = Path.home() / "Apps" / "wrongnumber"
    folder.mkdir(parents=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new fix in wrongnumber")
        chat = chat_named(s, "fix")
        assert chat is not None and chat.cwd == str(folder)
        assert "Opened **fix** in `~/Apps/wrongnumber`" in lobby_text(t, s)
    run(go())


def test_ambiguous_folder_name_is_refused_with_the_candidates(make_bridge):
    (Path.home() / "Apps" / "site").mkdir(parents=True)
    (Path.home() / "src" / "site").mkdir(parents=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new fix in site")
        assert not s.chats
        text = lobby_text(t, s)
        assert "More than one folder is called `site`" in text
        assert "~/Apps/site" in text and "~/src/site" in text
    run(go())


def test_close_folder_name_is_refused_with_suggestions(make_bridge):
    (Path.home() / "Apps" / "wrongnumber").mkdir(parents=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new fix in wrongnum")
        assert not s.chats
        assert "No folder called `wrongnum`. Did you mean `~/Apps/wrongnumber`?" in lobby_text(t, s)
    run(go())


def test_unknown_word_stays_part_of_the_name_and_says_so(make_bridge, cfg):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new log in page")
        chat = chat_named(s, "log in page")
        assert chat is not None and chat.cwd == cfg.cwd
        assert "no folder called `page`" in lobby_text(t, s)
    run(go())


def test_quoted_name_keeps_in_as_part_of_it(make_bridge):
    (Path.home() / "Apps" / "page").mkdir(parents=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new \u201clog in page\u201d")
        assert chat_named(s, "log in page") is not None
    run(go())


def test_folder_shortcut_from_config(make_bridge, cfg, tmp_path):
    target = tmp_path / "deep" / "web"
    target.mkdir(parents=True)
    cfg.folders = {"Site": str(target)}

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new fix in site")
        assert chat_named(s, "fix").cwd == str(target)
    run(go())


def test_curly_quoted_name_and_wrong_case_path(make_bridge):
    folder = Path.home() / "Apps" / "Site"
    folder.mkdir(parents=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new \u201csite fixes\u201d in ~/apps/site")
        chat = chat_named(s, "site fixes")
        assert chat is not None and chat.cwd == str(folder)
    run(go())


def test_typed_path_still_works(make_bridge, tmp_path):
    (tmp_path / "proj").mkdir()

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, f"new fix in {tmp_path / 'proj'}")
        assert chat_named(s, "fix").cwd == str(tmp_path / "proj")
        await b.on_message(s.lobby, OWNER, f"new other in {tmp_path / 'nope'}")
        assert chat_named(s, "other") is None
        assert "doesn't exist" in lobby_text(t, s)
    run(go())


def test_folder_shortcuts_survive_a_save(home):
    from wrong_number.config import Config, load_config, save_config

    cfg = Config(owner="@me:test", folders={"site": "~/Apps/site"}, folder_roots=["~/x"])
    cfg.extra = {"later_key": 1}
    path = save_config(cfg)
    back = load_config(path)
    assert back.folders == {"site": "~/Apps/site"} and back.folder_roots == ["~/x"]
    assert back.extra == {"later_key": 1}


# item 10: first message


def test_new_with_a_first_message_starts_claude(make_bridge):
    (Path.home() / "Apps" / "site").mkdir(parents=True)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new form bug in site: the form sends twice")
        chat = chat_named(s, "form bug")
        assert chat is not None and chat.cwd.endswith(os.path.join("Apps", "site"))
        assert "working on your message" in lobby_text(t, s)
        await t.wait_for(lambda: "echo:the form sends twice" in t.texts(chat.room_id))
        await b.shutdown()
    run(go())


# item 5: recent and resume N


def _session(projects: Path, cwd: str, sid: str, title: str = "", side: bool = False, mtime: float = 0) -> Path:
    folder = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sid}.jsonl"
    lines = [{"type": "user", "cwd": cwd, "isSidechain": side, "message": {"role": "user", "content": "hello there"}}]
    if title:
        lines.append({"type": "ai-title", "aiTitle": title})
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def test_recent_lists_sessions_and_resume_n_opens_one(make_bridge, tmp_path):
    projects = Path.home() / ".claude" / "projects"
    work = tmp_path / "work"
    work.mkdir()
    old, new, side, running = (str(uuid.uuid4()) for _ in range(4))
    _session(projects, str(work), old, "Old work", mtime=1_000_000)
    _session(projects, str(work), new, "Fix contact form")
    _session(projects, str(work), side, "Side", side=True)
    _session(projects, str(work), running, "Still going")
    sub = projects / "x" / new / "subagents"
    sub.mkdir(parents=True)
    (sub / f"{uuid.uuid4()}.jsonl").write_text(json.dumps({"cwd": str(work)}) + "\n")
    sessions = Path.home() / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": running}))

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "resume 1")
        assert "Send `recent` first" in lobby_text(t, s)
        await b.on_message(s.lobby, OWNER, "recent")
        text = t.texts(s.lobby)[-1]
        assert "Fix contact form" in text and "Old work" in text and "Side" not in text
        assert re.search(r"Still going .*running on the computer", text)
        assert text.index("Fix contact form") < text.index("Old work")
        n = next(i for i, (sid, _, _) in enumerate(b._recent, 1) if sid == new)
        await b.on_message(s.lobby, OWNER, f"resume {n}")
        chat = chat_named(s, "Fix contact form")
        assert chat is not None and chat.session_id == new and chat.cwd == str(work) and not chat.fork
        await b.on_message(s.lobby, OWNER, "recent")
        assert "open in **Fix contact form**" in t.texts(s.lobby)[-1]
        await b.on_message(s.lobby, OWNER, f"resume {n}")
        assert "already open in **Fix contact form**" in lobby_text(t, s)
        await b.on_message(s.lobby, OWNER, "resume 99")
        assert "Pick a number from 1 to" in lobby_text(t, s)
    run(go())


def test_resume_n_of_a_running_session_forks(make_bridge, tmp_path):
    projects = Path.home() / ".claude" / "projects"
    work = tmp_path / "work"
    work.mkdir()
    sid = str(uuid.uuid4())
    _session(projects, str(work), sid, "Busy one")

    class Running:
        sessions = Path.home() / ".claude" / "sessions"

        async def is_running(self, x, cwd=""):
            return x == sid

        async def on_message(self, room, text):
            return False

        def by_room(self, room):
            return None

    async def go():
        b, t, s = make_bridge()
        b.mirrors = Running()
        await b.on_message(s.lobby, OWNER, "recent")
        await b.on_message(s.lobby, OWNER, "resume 1")
        chat = chat_named(s, "Busy one")
        assert chat is not None and chat.fork and chat.session_id == sid
    run(go())


# item 4: !fork and !new


def test_fork_and_new_inside_a_chat(make_bridge, tmp_path):
    (tmp_path / "proj").mkdir()

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, f"new site in {tmp_path / 'proj'}")
        chat = chat_named(s, "site")
        await b.on_message(chat.room_id, OWNER, "!fork try other")
        assert "no conversation here to copy" in "\n".join(t.texts(chat.room_id))
        chat.session_id = sid = str(uuid.uuid4())
        await b.on_message(chat.room_id, OWNER, "!fork try other")
        fork = chat_named(s, "try other")
        assert fork is not None and fork.fork and fork.session_id == sid and fork.cwd == chat.cwd
        assert "copy of this conversation" in t.texts(chat.room_id)[-1]
        await b.on_message(chat.room_id, OWNER, "!fork")
        assert chat_named(s, "site fork") is not None
        await b.on_message(chat.room_id, OWNER, "!new tests")
        fresh = chat_named(s, "tests")
        assert fresh is not None and not fresh.session_id and not fresh.fork and fresh.cwd == chat.cwd
        rooms = t.rooms
        await b.from_terminal(chat.room_id, "!fork from terminal")
        await b.from_terminal(chat.room_id, "!new from terminal")
        assert t.rooms == rooms
    run(go())


# critic follow-ups


def test_first_message_split_only_after_folder_quoted_name_or_new():
    split = places.split_first_message
    assert split("new Bug: login page") == ("new Bug: login page", "")
    assert split("new Bug: login in site") == ("new Bug: login in site", "")
    assert split('new "Bug": go') == ('new "Bug"', "go")
    assert split('new "Bug" : go') == ('new "Bug" ', "go")
    assert split("new: go now") == ("new", "go now")
    assert split("new fix in site: go") == ("new fix in site", "go")
    assert split("new fix in C:") == ("new fix in C:", "")
    assert split("new fix in C: go") == ("new fix in C: go", "")
    assert split("new fix in C:\\x: go") == ("new fix in C:\\x", "go")
    head, msg = split("new \u201cbug\u201d in site: write \u201chi\u201d")
    assert head == 'new "bug" in site' and msg == "write \u201chi\u201d"


def test_colon_in_a_plain_name_opens_without_a_message(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new Bug: login page")
        chat = chat_named(s, "Bug: login page")
        assert chat is not None
        live = b.live.get(chat.room_id)
        assert live is None or live.session is None
        assert "working on your message" not in lobby_text(t, s)
    run(go())


def test_linked_root_keeps_its_home_form(make_bridge, tmp_path):
    real = tmp_path / "data" / "Apps" / "proj"
    real.mkdir(parents=True)
    (Path.home() / "Apps").symlink_to(tmp_path / "data" / "Apps")

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new fix in proj")
        assert "in `~/Apps/proj`" in lobby_text(t, s)
        chat = chat_named(s, "fix")
        await b.on_message(chat.room_id, OWNER, "!new more")
        assert "in `~/Apps/proj`" in t.texts(chat.room_id)[-1]
    run(go())


def test_home_form_uses_forward_slashes_on_windows():
    import ntpath
    import posixpath

    home = r"C:\Users\alice"
    assert places.short(r"C:\Users\alice\Apps\site", home=home, pathmod=ntpath) == "~/Apps/site"
    assert places.short(r"c:\users\ALICE\Apps", home=home, pathmod=ntpath) == "~/Apps"
    assert places.short("C:/Users/alice/Apps", home=home, pathmod=ntpath) == "~/Apps"
    assert places.short(r"C:\Users\alice", home=home, pathmod=ntpath) == "~"
    assert places.short(r"C:\Users\alicex\Apps", home=home, pathmod=ntpath) == r"C:\Users\alicex\Apps"
    assert places.short(r"D:\src", home=home, pathmod=ntpath) == r"D:\src"
    assert places.short("/home/al/x", home="/home/al", pathmod=posixpath) == "~/x"
    assert places.short("/home/AL/x", home="/home/al", pathmod=posixpath) == "/home/AL/x"


def test_wrong_case_path_takes_the_real_spelling_where_the_disk_ignores_case(tmp_path, monkeypatch):
    # macOS and Windows open ~/apps/site as typed: the chat must still keep the folder's real spelling
    (tmp_path / "Apps" / "Site").mkdir(parents=True)
    real_isdir = os.path.isdir

    def isdir_ignoring_case(p):
        p = str(p)
        if not p.startswith(str(tmp_path) + os.sep):
            return real_isdir(p)
        current = str(tmp_path)
        for part in p[len(str(tmp_path)) + 1:].split(os.sep):
            fits = [n for n in os.listdir(current) if n.casefold() == part.casefold()]
            if not fits:
                return False
            current = os.path.join(current, fits[0])
        return real_isdir(current)

    monkeypatch.setattr(os.path, "isdir", isdir_ignoring_case)
    assert places.fix_case(str(tmp_path / "apps" / "site")) == str(tmp_path / "Apps" / "Site")
    assert places.fix_case(str(tmp_path / "Apps" / "Site")) == str(tmp_path / "Apps" / "Site")
    assert places.fix_case(str(tmp_path / "apps" / "nope")) is None


def test_exact_name_past_the_read_limit_is_not_swapped_for_a_case_twin(tmp_path, monkeypatch):
    # A big folder holds both proj and Proj, and only Proj is among the entries read: proj stays proj
    big = tmp_path / "big"
    (big / "Proj").mkdir(parents=True)
    if (big / "proj").exists():
        pytest.skip("this disk ignores letter case, so proj and Proj can't both exist")
    for name in ("a", "b", "proj"):
        (big / name).mkdir()
    real_scandir = os.scandir

    class Listing:
        def __init__(self, path):
            self.it = real_scandir(path)
            self.entries = sorted(self.it, key=lambda e: e.name)  # Proj, a, b, proj

        def __enter__(self):
            return iter(self.entries)

        def __exit__(self, *exc):
            self.it.close()

    monkeypatch.setattr(places, "ROOT_ENTRIES", 3)
    monkeypatch.setattr(places.os, "scandir", Listing)
    assert places.fix_case(str(big / "proj")) == str(big / "proj")
    assert places.fix_case(str(big / "Proj")) == str(big / "Proj")
