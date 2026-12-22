"""Resident chats: [[resident]] in config.toml keeps a chat open in a fixed folder, and can start it afresh each day."""

import asyncio
import os
import time

from wrong_number.config import Config, load_config, save_config
from wrong_number.core import _due_today

LOBBY = "!lobby:test"
OWNER = "@me:test"
DAY = 86400


def test_a_resident_chat_opens_in_its_folder_and_is_marked(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        (tmp_path / "box").mkdir()
        b.cfg.resident = [{"name": "black-box", "folder": str(tmp_path / "box")}]
        await b.keep_residents()
        chat = s.find("black-box")
        assert chat is not None and chat.resident and chat.cwd == str(tmp_path / "box")
        assert any("Opened **black-box**, which stays open" in x for x in t.texts(LOBBY))
        await b.keep_residents()  # the next minute: still one chat, nothing new said
        assert sum(1 for c in s.chats.values() if c.name == "black-box") == 1
        assert sum("Opened **black-box**" in x for x in t.texts(LOBBY)) == 1

    asyncio.run(go())


def test_a_resident_chat_is_never_closed_for_being_idle(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path)}]
        await b.keep_residents()
        other = await b._new_chat("other", None)
        for chat in s.chats.values():
            chat.last_used = time.time() - 30 * DAY
        await b.close_stale()
        assert not s.find("box").closed
        assert s.chats[other].closed
        await b.close_idle(3600, "Closed from the lobby with `close idle`. ")  # `close idle` leaves it too
        assert s.find("box") is not None

    asyncio.run(go())


def test_a_closed_resident_chat_opens_again_and_the_lobby_says_why(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path)}]
        await b.keep_residents()
        first = s.find("box")
        await b._close(first, leave=True, tell_lobby=True, archive=True)
        assert any("always-open chat, so a new one opens within a minute" in x for x in t.texts(LOBBY))
        await b.keep_residents()
        again = s.find("box")
        assert again is not None and again.room_id != first.room_id and again.resident

    asyncio.run(go())


def test_an_open_chat_with_the_name_becomes_resident_and_leaving_config_makes_it_ordinary(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        room = await b._new_chat("Box", None)
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path)}]
        await b.keep_residents()
        assert s.chats[room].resident and len(s.open_chats()) == 1
        b.cfg.resident = []
        await b.keep_residents()
        assert not s.chats[room].resident

    asyncio.run(go())


def test_a_missing_folder_is_said_once_and_broken_entries_are_skipped(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path / "nope")}, {"name": "no folder"}, "junk",
                          {"name": "", "folder": str(tmp_path)}]
        await b.keep_residents()
        await b.keep_residents()
        said = [x for x in t.texts(LOBBY) if "can't open" in x]
        assert len(said) == 1 and "doesn't exist" in said[0]
        assert s.open_chats() == []
        (tmp_path / "nope").mkdir()
        await b.keep_residents()
        assert s.find("box") is not None

    asyncio.run(go())


def test_fresh_daily_starts_a_new_session_once_a_day_after_its_time(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path), "fresh_daily": "04:00"}]
        noon = _due_today("12:00", time.time())
        await b.keep_residents(now=noon - DAY)  # opened yesterday at noon
        chat = s.find("box")
        chat.session_id = "11111111-1111-1111-1111-111111111111"
        await b.keep_residents(now=noon - DAY + 3600)  # yesterday afternoon: today's 04:00 has not come
        assert chat.session_id
        await b.keep_residents(now=noon)
        assert chat.session_id == "" and chat.fresh_at == noon
        assert any("fresh session" in x and "11111111" in x for x in t.texts(chat.room_id))
        chat.session_id = "22222222-2222-2222-2222-222222222222"
        await b.keep_residents(now=noon + 600)  # once a day only
        assert chat.session_id.startswith("2222")

    asyncio.run(go())


def test_fresh_daily_waits_while_the_chat_is_waiting_for_you(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path), "fresh_daily": "04:00"}]
        noon = _due_today("12:00", time.time())
        await b.keep_residents(now=noon - DAY)
        chat = s.find("box")
        chat.session_id = "11111111-1111-1111-1111-111111111111"
        live = b._live(chat)
        live.reply = asyncio.get_running_loop().create_future()  # a question is up
        await b.keep_residents(now=noon)
        assert chat.session_id.startswith("1111")
        live.reply.set_result(None)
        live.reply = None
        await b.keep_residents(now=noon + 60)
        assert chat.session_id == ""

    asyncio.run(go())


def test_a_bad_fresh_daily_is_ignored(make_bridge, tmp_path):
    b, _, _ = make_bridge()
    b.cfg.resident = [{"name": "box", "folder": str(tmp_path), "fresh_daily": "25:00"}]
    assert b.residents() == [("box", str(tmp_path), "")]


def test_resident_tables_survive_a_config_save(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('owner = "@me:test"\n\n[[resident]]\nname = "black-box"\nfolder = "~/BlackBox"\n'
                    'fresh_daily = "04:00"\n', encoding="utf-8")
    cfg = load_config(path)
    assert cfg.resident == [{"name": "black-box", "folder": "~/BlackBox", "fresh_daily": "04:00"}]
    save_config(cfg, path)
    assert load_config(path).resident == cfg.resident
    assert Config().resident == []


def test_a_message_waiting_on_a_fresh_start_gets_the_new_conversation(make_bridge, tmp_path):
    """A guard for later changes: a message that arrives during a fresh start must not resume yesterday's session."""

    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path), "fresh_daily": "04:00"}]
        noon = _due_today("12:00", time.time())
        await b.keep_residents(now=noon - DAY)
        chat = s.find("box")
        chat.session_id = "11111111-1111-1111-1111-111111111111"
        live = b._live(chat)
        seen = []

        async def waiting_message():
            async with live.life_lock:  # what a start for an arriving message does first
                seen.append(chat.session_id)

        await live.life_lock.acquire()
        fresh = asyncio.create_task(b.keep_residents(now=noon))
        await asyncio.sleep(0)
        message = asyncio.create_task(waiting_message())
        await asyncio.sleep(0)
        live.life_lock.release()
        await asyncio.gather(fresh, message)
        assert seen == [""]

    asyncio.run(go())


def test_the_lobby_list_says_which_chats_are_always_open(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path)}]
        await b.keep_residents()
        await b._new_chat("other", None)
        text = b._list_text()
        box = next(line for line in text.splitlines() if line.startswith("- **box**"))
        assert box.endswith(f"`{tmp_path}`, always open")
        assert "other" in text and text.count("always open") == 1

    asyncio.run(go())


def test_a_resident_chat_can_have_its_own_picture(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        (tmp_path / "box").mkdir()
        pic = tmp_path / "black-box.png"
        pic.write_bytes(b"\x89PNG")
        b.cfg.resident = [{"name": "black-box", "folder": str(tmp_path / "box"), "picture": str(pic)}]
        await b.keep_residents()
        chat = s.find("black-box")
        assert chat.picture_file == str(pic) and t.looks[-1] == (chat.room_id, "black-box", "black-box.png")
        seen = len(t.looks)
        await b.keep_residents()  # the next minute: not dressed again
        assert len(t.looks) == seen
        os.utime(pic, (time.time() + 60, time.time() + 60))  # the picture was edited: set again
        await b.keep_residents()
        assert len(t.looks) == seen + 1
        b.cfg.resident[0]["picture"] = str(tmp_path / "missing.png")  # a missing file: back to its usual picture
        await b.keep_residents()
        assert chat.picture_file == "" and t.looks[-1][2] != "black-box.png"

    asyncio.run(go())


def test_a_resident_picture_that_failed_to_set_is_tried_again(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        (tmp_path / "box").mkdir()
        pic = tmp_path / "black-box.png"
        pic.write_bytes(b"\x89PNG")
        works = [False]
        tries = []

        async def set_look(room_id, name, picture):
            tries.append(picture.name if picture else "")
            return works[0]  # False: the upload failed

        t.set_look = set_look
        b.cfg.resident = [{"name": "black-box", "folder": str(tmp_path / "box"), "picture": str(pic)}]
        await b.keep_residents()
        assert tries[-1] == "black-box.png"
        seen = len(tries)
        works[0] = True
        await b.keep_residents()  # the next minute: tried again, and set this time
        assert len(tries) == seen + 1 and tries[-1] == "black-box.png"
        await b.keep_residents()  # set: left alone from now on
        assert len(tries) == seen + 1

    asyncio.run(go())


def test_a_missing_resident_picture_is_logged_once(make_bridge, tmp_path, caplog):
    async def go():
        b, t, s = make_bridge()
        (tmp_path / "box").mkdir()
        b.cfg.resident = [{"name": "black-box", "folder": str(tmp_path / "box"),
                           "picture": str(tmp_path / "missing.png")}]
        for _ in range(3):
            await b.keep_residents()
        assert sum("no picture at" in r.getMessage() for r in caplog.records) == 1
        b.cfg.resident[0]["picture"] = str(tmp_path / "other.png")  # a different missing path: said again
        await b.keep_residents()
        await b.keep_residents()
        assert sum("no picture at" in r.getMessage() for r in caplog.records) == 2

    caplog.set_level("WARNING")
    asyncio.run(go())


def test_a_chat_taken_out_of_resident_gets_its_usual_picture_back(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        (tmp_path / "box").mkdir()
        pic = tmp_path / "black-box.png"
        pic.write_bytes(b"\x89PNG")
        b.cfg.resident = [{"name": "black-box", "folder": str(tmp_path / "box"), "picture": str(pic)}]
        await b.keep_residents()
        chat = s.find("black-box")
        assert t.looks[-1][2] == "black-box.png"
        b.cfg.resident = []
        await b.keep_residents()
        assert not chat.resident and chat.picture_file == "" and chat.picture_stamp == 0.0
        assert t.looks[-1][0] == chat.room_id and t.looks[-1][2] == f"{chat.picture:02}.png"

    asyncio.run(go())


def test_help_in_a_resident_chat_starts_with_its_own_file(make_bridge, tmp_path):
    from wrong_number.core import CHAT_HELP

    async def go():
        b, t, s = make_bridge()
        about = tmp_path / "help.md"
        about.write_text("**Just say it.** \"Add milk\"\n", encoding="utf-8")
        b.cfg.resident = [{"name": "box", "folder": str(tmp_path), "help": str(about)}]
        await b.keep_residents()
        room, other = s.find("box").room_id, await b._new_chat("other", None)
        await b.on_message(room, OWNER, "!help")
        first, second = t.texts(room)[-2:]
        assert first == "**Just say it.** \"Add milk\"" and second.startswith(CHAT_HELP[:40])
        await b.on_message(other, OWNER, "!help")
        assert not any("Add milk" in x for x in t.texts(other))
        about.unlink()  # a missing file: the usual help still comes
        await b.on_message(room, OWNER, "!help")
        assert t.texts(room)[-1].startswith(CHAT_HELP[:40])

    asyncio.run(go())
