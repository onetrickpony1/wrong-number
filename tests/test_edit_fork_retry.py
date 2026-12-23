"""Edits don't open chats (lobby `new: MESSAGE`, curly quotes, chat !fork/!new/!screen), !retry resends only the
owner's own text, and a !fork or resume carries on the conversation: its settings, its earlier files, and an
unstarted fork never blocks a resume."""
import asyncio
import uuid
from pathlib import Path

import pytest

from wrong_number import session
from wrong_number.polls import Poll

OWNER = "@me:test"


def _open(s):
    return sorted(c.name for c in s.open_chats())


def failing_start(monkeypatch):
    """ClaudeSession.start fails while fail["on"] is set."""
    fail = {"on": True}
    real_start = session.ClaudeSession.start

    async def start(self):
        if fail["on"]:
            raise FileNotFoundError("no claude here")
        return await real_start(self)

    monkeypatch.setattr(session.ClaudeSession, "start", start)
    return fail


def recording(make_bridge):
    b, t, s = make_bridge()
    args: dict[str, list[str]] = {}
    real = b.session_factory

    def factory(handlers, **kw):
        args[kw["name"]] = list(kw.get("extra_args") or [])
        return real(handlers, **kw)

    b.session_factory = factory
    return b, t, s, args


def add_dirs(args):
    return [args[i + 1] for i, x in enumerate(args) if x == "--add-dir"]


# 1. lobby edits are read as the lobby reads them

@pytest.mark.parametrize("edit", ["new: find the logout bug", "“new” x", "‘new’ x", "new:"])
def test_a_lobby_edit_never_opens_a_chat(make_bridge, edit):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new: find teh login bug")
        before = _open(s)
        assert len(before) == 1
        await b.on_owner_edit(s.lobby, OWNER, edit)
        after = _open(s)
        await b.shutdown()
        assert after == before, f"edit {edit!r} opened a chat"
    asyncio.run(go())


def test_a_curly_quoted_close_edit_closes_nothing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new a")
        await b.on_owner_edit(s.lobby, OWNER, "‘close’ a")
        names = _open(s)
        last = t.texts(s.lobby)[-1]
        await b.shutdown()
        assert names == ["a"] and "Edits don't run lobby commands" in last
    asyncio.run(go())


def test_a_lobby_edit_of_a_showing_command_still_runs(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new a")
        await b.on_owner_edit(s.lobby, OWNER, "“list”")
        last = t.texts(s.lobby)[-1]
        await b.shutdown()
        assert "Open chats" in last
    asyncio.run(go())


# 2. chat edits of !fork, !new and !screen are not run again

def test_chat_edits_of_fork_new_and_screen_are_not_rerun(make_bridge, tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    shots = []

    async def fake_shot(bridge, room, args):
        shots.append(room)

    from wrong_number import screenshot
    monkeypatch.setattr(screenshot, "post", fake_shot)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, f"new site in {tmp_path / 'proj'}")
        chat = s.find("site")
        chat.session_id = str(uuid.uuid4())
        await b.on_message(chat.room_id, OWNER, "!fork try other")
        await b.on_owner_edit(chat.room_id, OWNER, "!fork try another")
        await b.on_message(chat.room_id, OWNER, "!new tests")
        await b.on_owner_edit(chat.room_id, OWNER, "!new testing")
        await b.on_message(chat.room_id, OWNER, "!screen")
        await b.on_owner_edit(chat.room_id, OWNER, "!screen 2")
        names = _open(s)
        note = t.texts(chat.room_id)[-1]
        await b.on_owner_edit(chat.room_id, OWNER, "!effort high")  # other commands still run
        effort = chat.effort
        await b.shutdown()
        assert names == ["site", "tests", "try other"], names
        assert len(shots) == 1
        assert "Edits don't run chat commands" in note
        assert effort == "high"
    asyncio.run(go())


# 3. !retry resends only the owner's own text

async def _wait_failed(t, room):
    for _ in range(100):
        await asyncio.sleep(0.02)
        if any("Couldn't reach Claude" in x for x in t.texts(room)):
            return [x for x in t.texts(room) if "Couldn't reach Claude" in x][-1]
    raise AssertionError(t.texts(room))


def test_retry_after_a_failed_lobby_first_message(make_bridge, monkeypatch):
    fail = failing_start(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new: say hello")
        chat = s.open_chats()[0]
        note = await _wait_failed(t, chat.room_id)
        assert "Send `!retry`" in note
        fail["on"] = False
        await b.on_message(chat.room_id, OWNER, "!retry")
        await t.wait_for(lambda: any("echo:say hello" in x for x in t.texts(chat.room_id)))
        await b.shutdown()
    asyncio.run(go())


def test_a_failed_poll_or_notification_offers_no_retry_and_retry_skips_it(make_bridge, monkeypatch):
    fail = failing_start(monkeypatch)
    fail["on"] = False

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new a")
        room = s.find("a").room_id
        await b.on_message(room, OWNER, "older words")
        await t.wait_for(lambda: any("echo:older words" in x for x in t.texts(room)))
        await b._stop_session(b.live[room])
        fail["on"] = True
        await b.on_poll(room, OWNER, Poll("$poll", "Soup?", [("x", "Yes"), ("y", "No")]))
        poll_note = await _wait_failed(t, room)
        n = len(t.texts(room))
        await b.notify("a", "build done", wake=True)
        for _ in range(100):
            await asyncio.sleep(0.02)
            if any("Couldn't reach Claude" in x for x in t.texts(room)[n:]):
                break
        wake_note = [x for x in t.texts(room)[n:] if "Couldn't reach Claude" in x][-1]
        assert b.live[room].last_message == ("older words", False)
        await b.shutdown()
        assert "!retry" not in poll_note and "!retry" not in wake_note
    asyncio.run(go())


# 4. an unstarted fork doesn't block a resume

def test_resume_while_an_unstarted_fork_of_the_session_is_open(make_bridge, tmp_path):
    (tmp_path / "proj").mkdir()

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, f"new site in {tmp_path / 'proj'}")
        chat = s.find("site")
        chat.session_id = sid = str(uuid.uuid4())
        await b.on_message(chat.room_id, OWNER, "!fork experiment")
        await b.on_message(chat.room_id, OWNER, "!close")
        assert chat.closed
        await b.on_message(s.lobby, OWNER, f"resume {sid} back in {tmp_path / 'proj'}")
        last = t.texts(s.lobby)[-1]
        names = _open(s)
        await b.shutdown()
        assert "already open" not in last, last
        assert names == ["back", "experiment"]
    asyncio.run(go())


# 5. a fork keeps the chat's settings

def test_fork_copies_the_chat_settings(make_bridge, tmp_path):
    (tmp_path / "proj").mkdir()

    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, f"new site in {tmp_path / 'proj'}")
        chat = s.find("site")
        chat.session_id = str(uuid.uuid4())
        chat.model, chat.effort, chat.mode = "opus", "max", "acceptEdits"
        chat.buzz, chat.mute, chat.voice = "done", "replies", True
        await b.on_message(chat.room_id, OWNER, "!fork copy")
        await b.on_message(chat.room_id, OWNER, "!new fresh")
        copy, fresh = s.find("copy"), s.find("fresh")
        await b.shutdown()
        assert (copy.model, copy.effort, copy.mode, copy.buzz, copy.mute, copy.voice) == (
            "opus", "max", "acceptEdits", "done", "replies", True)
        assert (fresh.model, fresh.effort, fresh.mode) == ("", "", "")  # !new is a fresh chat
    asyncio.run(go())


# 6. a fork or resume may read the files sent earlier in its conversation, and nothing else

def test_fork_and_resume_may_read_the_conversations_earlier_files(make_bridge, cfg, tmp_path):
    async def go():
        b, t, s, args = recording(make_bridge)
        await b.on_message(s.lobby, OWNER, "new site")
        await b.on_message(s.lobby, OWNER, "new other")
        site, other = s.find("site"), s.find("other")
        for c in (site, other):
            await b.on_message(c.room_id, OWNER, "hi")
            await t.wait_for(lambda c=c: any("echo:hi" in x for x in t.texts(c.room_id)))
        sid = site.session_id
        assert sid
        await b.on_message(site.room_id, OWNER, "!fork copy")
        copy = s.find("copy")
        await b.on_message(site.room_id, OWNER, "!close")
        # the fake CLI keeps the session ID on --fork-session, so the resume comes before the copy starts
        await b.on_message(s.lobby, OWNER, f"resume {sid} back in {site.cwd}")
        back = s.find("back")
        assert back, t.texts(s.lobby)[-2:]
        await b.on_message(back.room_id, OWNER, "again")
        await b.on_message(copy.room_id, OWNER, "hello")
        await t.wait_for(lambda: "back" in args and "copy" in args)
        await b.shutdown()
        return s, args, site, other, copy, back

    s, args, site, other, copy, back = asyncio.run(go())
    files = Path(cfg.files)
    copy_dirs, back_dirs = add_dirs(args["copy"]), add_dirs(args["back"])
    assert copy_dirs == [str(files / copy.files_folder), str(files / site.files_folder)]
    assert back_dirs == [str(files / back.files_folder), str(files / site.files_folder)]
    assert str(files / other.files_folder) not in copy_dirs + back_dirs
    assert add_dirs(args["other"]) == [str(files / other.files_folder)]
    assert copy.read_folders == [site.files_folder]  # kept in the state, so later starts still get it


def test_a_fresh_start_ends_what_a_fork_may_read_and_resume_brings_it_back(make_bridge, cfg, tmp_path):
    async def go():
        b, t, s, args = recording(make_bridge)
        await b.on_message(s.lobby, OWNER, "new money")
        money = s.find("money")
        await b.on_message(money.room_id, OWNER, "hi")
        await t.wait_for(lambda: any("echo:hi" in x for x in t.texts(money.room_id)))
        origin = money.session_id
        await b.on_message(money.room_id, OWNER, "!fork budget")
        budget = s.find("budget")
        await b.on_message(budget.room_id, OWNER, "!fresh")  # before it started: the ID is still money's
        assert not budget.past and budget.read_folders == []
        await b.on_message(money.room_id, OWNER, "!fork plans")
        plans = s.find("plans")
        await b.on_message(plans.room_id, OWNER, "hello")
        await t.wait_for(lambda: any("echo:hello" in x for x in t.texts(plans.room_id)))
        await t.until(lambda: not b.live[plans.room_id].session.busy)
        plans.session_id = old = str(uuid.uuid4())  # the fake CLI keeps the ID on --fork-session, the real one doesn't
        await b.on_message(plans.room_id, OWNER, "!fresh")
        assert plans.read_folders == []
        await b.on_message(plans.room_id, OWNER, "something else")
        await t.wait_for(lambda: any("echo:something else" in x for x in t.texts(plans.room_id)))
        assert add_dirs(args["plans"]) == [str(Path(cfg.files) / plans.files_folder)]
        b.state = type(s)(s.path)  # what was saved is what counts
        await b.on_message(s.lobby, OWNER, f"resume {old} back in {plans.cwd}")
        assert b.state.find("back").read_folders == [plans.files_folder, money.files_folder]
        b.state.find("plans").past = [None, {"session": old}, {"session": old, "folders": [3]}]  # a hand edit
        await b.on_message(s.lobby, OWNER, f"resume {origin} again in {plans.cwd}")
        await b.shutdown()
    asyncio.run(go())
