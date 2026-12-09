"""Mirror chats: "waiting for you" alerts, the Remote Control link, and reading Claude Code's session files."""
import asyncio
import json
import re

from wrong_number import notifying, registry
from wrong_number.mirror import Mirrors, project_folder

OWNER = "@me:test"
RID = "session_01GJRQ6hfFSK5sPpijrQpSv8"


def run(coro):
    return asyncio.run(coro)


def setup(make_bridge, tmp_path, monkeypatch, remote=""):
    monkeypatch.setattr(notifying, "in_quiet", lambda window, now=None: False)
    b, t, s = make_bridge()
    site = tmp_path / "site"
    site.mkdir()
    folder = tmp_path / "projects" / project_folder(str(site))
    folder.mkdir(parents=True)
    (folder / "sid-1.jsonl").write_text("")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    m = Mirrors(b, ["claude"], projects=tmp_path / "projects", sessions=sessions)
    b.mirrors = m
    listing = [{"sessionId": "sid-1", "cwd": str(site), "name": "site", "kind": "interactive", "pid": 4242,
                "status": "busy"}]
    entry = {"pid": 4242, "sessionId": "sid-1", "cwd": str(site), "status": "busy", "statusUpdatedAt": 1}
    if remote:
        entry["bridgeSessionId"] = remote

    async def lister():
        return listing

    m.list_sessions = lister

    def write(**fields):
        entry.update(fields)
        for k in [k for k, v in entry.items() if v is None]:
            entry.pop(k)
        (sessions / "4242.json").write_text(json.dumps(entry))
        listing[0].update({k: v for k, v in fields.items() if k in ("status", "waitingFor")})
        if fields.get("waitingFor") is None:
            listing[0].pop("waitingFor", None)

    write()
    return b, t, s, m, write, listing


def alerts(t, room):
    return [(x, n) for r, x, n in t.sent if r == room and "Waiting for you on the computer" in x]


def test_waiting_alert_posts_once_and_buzzes(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, _ = setup(make_bridge, tmp_path, monkeypatch)
        await m.poll()
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        opening = t.texts(room)[0]
        assert "Remote Control is off" in opening and "!take" in opening
        write(status="waiting", waitingFor="permission prompt", statusUpdatedAt=2)
        await m.poll()
        await m.poll()
        await m.poll()
        found = alerts(t, room)
        assert len(found) == 1
        text, notice = found[0]
        assert notice is False  # it buzzes
        assert "a permission question" in text and "Remote Control is off" in text
        assert m.status["sid-1"] == {"status": "waiting", "waitingFor": "permission prompt"}
        # answered on the computer: the alert is edited, nothing new buzzes
        alert_event = s.mirrors["sid-1"].waiting_event
        assert alert_event
        write(status="busy", waitingFor=None, statusUpdatedAt=3)
        before = len(t.sent)
        await m.poll()
        assert len(t.sent) == before
        assert "No longer waiting" in t.edits[-1][2] and t.edits[-1][1] == alert_event
        assert not s.mirrors["sid-1"].waiting_event and not s.mirrors["sid-1"].waiting_key
        # a second wait (a question) is a new alert
        write(status="waiting", waitingFor="input needed", statusUpdatedAt=4)
        await m.poll()
        assert len(alerts(t, room)) == 2 and "your answer to a question" in alerts(t, room)[-1][0]
        # a new wait straight after another (seen in one poll) is told too
        write(status="waiting", waitingFor="permission prompt", statusUpdatedAt=5)
        await m.poll()
        assert len(alerts(t, room)) == 3
    run(go())


def test_waiting_alert_survives_a_restart_without_repeating(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, listing = setup(make_bridge, tmp_path, monkeypatch)
        await m.poll()
        await m.poll()
        write(status="waiting", waitingFor="permission prompt", statusUpdatedAt=2)
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        assert len(alerts(t, room)) == 1
        from wrong_number.config import State

        assert State(s.path).mirrors["sid-1"].waiting_key  # saved
        m2 = Mirrors(b, ["claude"], projects=m.projects, sessions=m.sessions)
        m2.list_sessions = m.list_sessions
        b.mirrors = m2
        await m2.poll()
        assert len(alerts(t, room)) == 1
    run(go())


def test_remote_control_link(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, _ = setup(make_bridge, tmp_path, monkeypatch, remote=RID)
        await m.poll()
        await m.poll()
        mirror = s.mirrors["sid-1"]
        room = mirror.room_id
        link = f"https://claude.ai/code/{RID}"
        assert mirror.remote_id == RID and link in t.texts(room)[0] and "answer its questions" in t.texts(room)[0]
        await b.on_message(room, OWNER, "!link")
        assert link in t.texts(room)[-1]
        write(status="waiting", waitingFor="permission prompt", statusUpdatedAt=2)
        await m.poll()
        assert f"Answer it in the Claude app: {link}" in alerts(t, room)[0][0]
        # Remote Control turned off on the computer
        write(bridgeSessionId=None)
        await m.poll()
        assert mirror.remote_id == ""
        await b.on_message(room, OWNER, "!link")
        assert "Remote Control is off" in t.texts(room)[-1]
        # and on again: said once
        write(bridgeSessionId=RID)
        await m.poll()
        await m.poll()
        assert sum(link in x and "Remote Control is on" in x for x in t.texts(room)) == 3  # opening, !link, now
    run(go())


def test_mirror_mute_and_quiet_hours(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, _ = setup(make_bridge, tmp_path, monkeypatch)
        await m.poll()
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        await b.on_message(room, OWNER, "!mute")
        assert s.mirrors["sid-1"].mute == "all"
        write(status="waiting", waitingFor="permission prompt", statusUpdatedAt=2)
        await m.poll()
        assert alerts(t, room)[-1][1] is True  # posted, quietly
        await b.on_message(room, OWNER, "!unmute")
        assert s.mirrors["sid-1"].mute == ""
        monkeypatch.setattr(notifying, "in_quiet", lambda window, now=None: True)
        s.quiet = "23:00-08:00"
        write(status="waiting", waitingFor="input needed", statusUpdatedAt=3)
        await m.poll()
        assert alerts(t, room)[-1][1] is True
        await b.on_message(s.lobby, OWNER, "status")
        line = next(x for x in t.texts(s.lobby)[-1].splitlines() if "🖥" in x)
        assert "site" in line and "waiting for you (input needed)" in line
    run(go())


def test_mirror_status_busy_and_stopped(make_bridge, tmp_path, monkeypatch):
    async def go():
        b, t, s, m, write, listing = setup(make_bridge, tmp_path, monkeypatch, remote=RID)
        await m.poll()
        await m.poll()
        await b.on_message(s.lobby, OWNER, "status")
        line = next(x for x in t.texts(s.lobby)[-1].splitlines() if "🖥" in x)
        assert "busy" in line and "Remote Control on" in line
        write(status="waiting", waitingFor="permission prompt", statusUpdatedAt=2)
        await m.poll()
        room = s.mirrors["sid-1"].room_id
        listing.clear()  # the session stops while waiting
        await m.poll()
        assert "No longer waiting" in t.edits[-1][2]
        await b.on_message(s.lobby, OWNER, "status")
        assert "stopped on the computer" in t.texts(s.lobby)[-1]
        assert room
    run(go())


def test_registry_reads_carefully(tmp_path):
    d = tmp_path
    assert registry.read(d, 7, "s") == {}  # missing
    (d / "7.json").write_text('{"pid": 7, "sessionId": "s", "status": "wai')  # half written
    assert registry.read(d, 7, "s") == {}
    (d / "7.json").write_text(json.dumps({"pid": 7, "sessionId": "other"}))  # a reused pid
    assert registry.read(d, 7, "s") == {}
    (d / "7.json").write_text(json.dumps([1, 2]))
    assert registry.read(d, 7, "s") == {}
    (d / "7.json").write_text(json.dumps({"pid": 7, "sessionId": "s", "status": "idle"}))
    assert registry.read(d, 7, "s")["status"] == "idle"
    for bad in (None, "7", True, -1, 0, "../7"):
        assert registry.read(d, bad, "s") == {}
    (d / "8.json").write_text(json.dumps({"pid": 8, "sessionId": "s", "x": "y" * 300_000}))
    assert registry.read(d, 8, "s") == {}  # too big to be a real one


def test_remote_ids_and_waits():
    assert registry.remote_id({"bridgeSessionId": RID}) == RID
    for bad in ("session_", "https://evil/x", "session_01../../x", 5, None):
        assert registry.remote_id({"bridgeSessionId": bad}) == ""
    assert registry.remote_link(RID) == f"https://claude.ai/code/{RID}" and registry.remote_link("x") == ""
    assert registry.waiting_for({"status": "waiting", "waitingFor": "permission prompt"}) == "permission prompt"
    assert registry.waiting_for({"status": "waiting"}) == ""
    assert registry.waiting_for({"status": "busy", "waitingFor": "permission prompt"}) is None
    assert registry.waiting_for({"status": "waiting", "waitingFor": "a\nb\x1b"}) == "a b"
