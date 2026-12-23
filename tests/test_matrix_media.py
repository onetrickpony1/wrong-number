"""MatrixTransport media, invites and uploads: the owner-facing trust boundary, with a local web server and mocks."""
import asyncio
import json
import os
import sys
from pathlib import Path

import nio
import pytest
from aiohttp import web

from wrong_number import control
from wrong_number.config import Chat, State
from wrong_number.matrix import MatrixTransport
from wrong_number.saved import LIST

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


class Rec:
    """A bridge that records every call."""

    def __init__(self, invite_ok=True):
        self.calls = []
        self.invite_ok = invite_ok

    async def on_invite(self, *a, **k):
        self.calls.append(("on_invite", a))
        return self.invite_ok

    def files_folder_name(self, chat):
        return chat.name

    def __getattr__(self, name):
        async def f(*a, **k):
            self.calls.append((name, a))
        return f


@pytest.fixture
def tr(cfg, tmp_path):
    t = MatrixTransport(cfg, State(tmp_path / "state.json"))
    t.bridge = Rec()
    return t


async def serve(handler):
    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


def test_download_writes_the_file_private_with_the_token(tr, tmp_path):
    seen = {}

    async def handler(request):
        seen["auth"], seen["path"] = request.headers.get("Authorization"), request.path
        return web.Response(body=b"hello" * 1000)

    async def go():
        runner, url = await serve(handler)
        tr.cfg.homeserver = url + "/"
        tr.client.access_token = "tok"
        try:
            await tr._download_to("mxc://srv.test/abc123", tmp_path / "f.bin", 1 << 20)
        finally:
            await runner.cleanup()
    run(go())
    assert (tmp_path / "f.bin").read_bytes() == b"hello" * 1000
    assert seen["auth"] == "Bearer tok"
    assert seen["path"] == "/_matrix/client/v1/media/download/srv.test/abc123"
    if sys.platform != "win32":
        assert (tmp_path / "f.bin").stat().st_mode & 0o077 == 0


def test_download_over_the_limit_stops_and_leaves_nothing(tr, tmp_path):
    async def handler(request):
        return web.Response(body=b"x" * (3 << 20))

    async def go():
        runner, url = await serve(handler)
        tr.cfg.homeserver = url
        try:
            with pytest.raises(RuntimeError, match="limit"):
                await tr._download_to("mxc://srv.test/big", tmp_path / "big.bin", 1 << 20)
        finally:
            await runner.cleanup()
    run(go())
    assert not (tmp_path / "big.bin").exists()


def test_download_error_status_leaves_nothing(tr, tmp_path):
    async def handler(request):
        return web.Response(status=404)

    async def go():
        runner, url = await serve(handler)
        tr.cfg.homeserver = url
        try:
            with pytest.raises(RuntimeError, match="404"):
                await tr._download_to("mxc://srv.test/gone", tmp_path / "g.bin", 1 << 20)
        finally:
            await runner.cleanup()
    run(go())
    assert not (tmp_path / "g.bin").exists()


@pytest.mark.parametrize("bad", ["", "http://srv.test/abc", "mxc://", "mxc://srv.test", "mxc://srv.test/", "file:///etc/passwd"])
def test_download_bad_address_is_refused_before_any_file_or_request(tr, tmp_path, bad):
    with pytest.raises(RuntimeError, match="valid address"):
        run(tr._download_to(bad, tmp_path / "n.bin", 100))
    assert not (tmp_path / "n.bin").exists()


def test_download_never_overwrites_an_existing_file_or_follows_a_link(tr, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    with pytest.raises(FileExistsError):
        run(tr._download_to("mxc://srv.test/abc", victim, 100))
    assert victim.read_text() == "keep me"  # a failed O_EXCL open must not delete it either
    if sys.platform != "win32":
        link = tmp_path / "link.bin"
        os.symlink(victim, link)
        with pytest.raises(FileExistsError):
            run(tr._download_to("mxc://srv.test/abc", link, 100))
        assert victim.read_text() == "keep me"


def test_media_address_pieces_are_quoted_into_the_url(tr, tmp_path):
    seen = {}

    async def handler(request):
        seen["raw"] = request.raw_path
        return web.Response(body=b"x")

    async def go():
        runner, url = await serve(handler)
        tr.cfg.homeserver = url
        try:
            await tr._download_to("mxc://srv.test/a%2F..%2Fb", tmp_path / "q.bin", 100)
        finally:
            await runner.cleanup()
    run(go())
    assert seen["raw"].startswith("/_matrix/client/v1/media/download/srv.test/")
    assert "/../" not in seen["raw"]


def media_event(sender=OWNER, size=None, name="note.txt", url="mxc://srv.test/abc"):
    info = {"mimetype": "text/plain"}
    if size is not None:
        info["size"] = size
    return nio.Event.parse_event({"type": "m.room.message", "event_id": "$ev123456", "sender": sender,
                                  "origin_server_ts": 1,
                                  "content": {"msgtype": "m.file", "body": name, "filename": name, "url": url,
                                              "info": info}})


def test_media_from_someone_else_is_ignored(tr):
    sent = []

    async def send(room, text, **k):
        sent.append(text)

    tr.send = send
    room = nio.MatrixRoom("!r:test", tr.cfg.user_id)
    run(tr._on_media(room, media_event(sender="@evil:test")))
    assert tr.bridge.calls == [] and sent == []


def test_media_over_the_limit_is_refused_with_a_notice_and_not_passed_on(tr):
    sent = []

    async def send(room, text, **k):
        sent.append((text, k))

    tr.send = send
    tr.cfg.max_file_mb = 1
    room = nio.MatrixRoom("!r:test", tr.cfg.user_id)
    run(tr._on_media(room, media_event(size=5 << 20)))
    assert tr.bridge.calls == []
    assert "over the 1 MB limit" in sent[0][0] and sent[0][1].get("notice") is True


def test_media_is_downloaded_into_the_chats_folder_when_the_bridge_asks(tr, cfg):
    async def handler(request):
        return web.Response(body=b"payload")

    async def go():
        runner, url = await serve(handler)
        tr.cfg.homeserver = url
        tr.state.chats["!r:test"] = Chat(room_id="!r:test", name="work", cwd=str(cfg.default_cwd))
        got = {}

        async def on_media(room, sender, kind, fetch, name, mime, caption="", **_kw):
            got.update(room=room, sender=sender, kind=kind, name=name, mime=mime, path=await fetch("work"))

        tr.bridge.on_media = on_media
        room = nio.MatrixRoom("!r:test", cfg.user_id)
        try:
            await tr._on_media(room, media_event())
        finally:
            await runner.cleanup()
        return got
    got = run(go())
    assert got["kind"] == "file" and got["sender"] == OWNER and got["mime"] == "text/plain"
    p = Path(got["path"])
    assert p.read_bytes() == b"payload" and p.parent.parent == cfg.files and p.name.endswith("note.txt")


@pytest.mark.parametrize("name, mime, saved", [
    (".gitignore", "text/plain", ".gitignore"), (".env", "application/octet-stream", ".env"),
    (".prettierrc.json", "application/json", ".prettierrc.json"), (".zshrc", "image/png", ".zshrc"),
    ("Makefile", "text/plain", "Makefile"), ("photo", "image/png", "photo.png"), ("a.txt", "text/plain", "a.txt"),
    (" .env. ", "text/plain", ".env"), ("..", "text/plain", "file"), (". . .", "image/png", "file.png"),
    ("../../up.txt", "text/plain", ".._.._up.txt"), ("..\\up.txt", "text/plain", ".._up.txt"),
    ("half \ud83d.txt", "text/plain", "half _.txt"), ("." + "ħ" * 300, "text/plain", None), ("odd id.txt", "text/plain", "odd id.txt")])
def test_a_received_file_keeps_its_name_and_stays_in_the_chats_folder(tr, cfg, monkeypatch, name, mime, saved):
    odd = name == "odd id.txt"

    async def go():
        got = []

        async def download(url, path, limit):
            path.write_bytes(b"x")

        async def on_media(room, sender, kind, fetch, *_a, **_kw):
            got.append(Path(await fetch("")))

        monkeypatch.setattr(tr, "_download_to", download)
        tr.bridge.on_media = on_media
        tr.state.chats["!r:test"] = Chat(room_id="!r:test", name="work", cwd=str(cfg.default_cwd))
        event = media_event(name=name)
        event.source["content"]["info"]["mimetype"] = mime
        if odd:
            event.event_id = "$abc/../x"  # a server chooses these
        await tr._on_media(nio.MatrixRoom("!r:test", cfg.user_id), event)
        return got[0]
    path = run(go())
    assert path.parent == cfg.files / "work" and {p.name for p in path.parent.iterdir()} == {path.name, LIST}
    date, clock, tail, rest = path.name.split(" ", 3)
    assert tail == ("c____x" if odd else "123456") and len(path.name.encode()) <= 255
    assert rest == saved if saved else rest.startswith(".ħħ")


def test_an_edited_caption_neither_downloads_nor_sends_the_file_again(tr, cfg, make_bridge, monkeypatch):
    caption = "make the titel blue"

    def photo(body, **more):
        return nio.Event.parse_event({
            "type": "m.room.message", "event_id": "$ev123456", "sender": OWNER, "origin_server_ts": 1,
            "content": {"msgtype": "m.image", "body": body, "filename": "p.png", "url": "mxc://srv.test/abc",
                        "info": {"mimetype": "image/png"}, **more}})

    async def go():
        fetched = []

        async def download(url, path, limit):
            fetched.append(path)
            path.write_bytes(b"x")

        monkeypatch.setattr(tr, "_download_to", download)
        b, t, s = make_bridge()
        got = []

        async def to_claude(live, message, **_kw):
            got.append(message)

        monkeypatch.setattr(b, "_to_claude", to_claude)
        s.chats["!r:test"] = tr.state.chats["!r:test"] = Chat(room_id="!r:test", name="work", cwd=str(cfg.default_cwd))
        tr.bridge = b
        room = nio.MatrixRoom("!r:test", cfg.user_id)
        await tr._on_media(room, photo(caption))
        fixed = {"msgtype": "m.image", "body": "!close", "filename": "p.png", "url": "mxc://srv.test/abc"}
        edit = photo("* !close", **{"m.new_content": fixed,
                                    "m.relates_to": {"rel_type": "m.replace", "event_id": "$ev123456"}})
        await tr._on_media(room, edit)
        assert len(fetched) == len(got) == 1 and caption in got[0]
        assert t.texts("!r:test") == ["Edits don't reach Claude. Send the fixed text as a new message."]
        assert not s.chats["!r:test"].closed  # a caption is never a command
        await tr._on_media(nio.MatrixRoom(s.lobby, cfg.user_id), edit)
        await tr._on_media(room, photo("p.png", **{"m.relates_to": {"m.in_reply_to": {"event_id": "$before"}}}))
        assert len(fetched) == len(got) == 2 and "$before" in t.fetched[-1]  # a reply still counts
    run(go())


def test_media_in_a_room_that_is_not_a_chat_fails_in_the_bridges_fetch(tr, cfg):
    async def go():
        err = {}

        async def on_media(room, sender, kind, fetch, name, mime, caption="", **_kw):
            try:
                await fetch("x")
            except RuntimeError as exc:
                err["e"] = str(exc)

        tr.bridge.on_media = on_media
        await tr._on_media(nio.MatrixRoom("!lobby:test", cfg.user_id), media_event())
        return err
    assert "isn't an open chat" in run(go())["e"]


# invites


def invite(sender, who="@bot:test", membership="invite"):
    return nio.Event.parse_event({"type": "m.room.member", "event_id": "$i", "sender": sender, "state_key": who,
                                  "origin_server_ts": 1, "content": {"membership": membership}})


def test_invite_from_a_non_owner_is_refused_and_never_joined(tr):
    left, joined = [], []

    async def room_leave(room_id, reason=""):
        left.append(room_id)

    async def join(room_id):
        joined.append(room_id)

    tr.room_leave, tr.join = room_leave, join
    tr.bridge = Rec(invite_ok=False)
    tr.cfg.user_id = "@bot:test"
    room = nio.MatrixRoom("!x:test", "@bot:test")
    run(tr._on_invite(room, invite("@stranger:test")))
    assert left == ["!x:test"] and joined == []
    assert [c[0] for c in tr.bridge.calls] == ["on_invite"]


def test_invite_for_somebody_else_or_a_leave_is_ignored(tr):
    tr.cfg.user_id = "@bot:test"
    room = nio.MatrixRoom("!x:test", "@bot:test")
    run(tr._on_invite(room, invite(OWNER, who="@other:test")))
    run(tr._on_invite(room, invite(OWNER, membership="leave")))
    assert tr.bridge.calls == []


def test_invite_to_a_room_with_other_people_is_left_with_a_notice(tr, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr("wrong_number.matrix.asyncio.sleep", lambda s: real_sleep(0))
    sent, left = [], []

    async def join(room_id):
        return nio.JoinResponse(room_id)

    async def room_leave(room_id, reason=""):
        left.append(room_id)

    async def others(room_id):
        return {"@guest:test"}

    async def send(room, text, **k):
        sent.append(text)

    tr.cfg.user_id = "@bot:test"
    tr.join, tr.room_leave, tr._others_in, tr.send = join, room_leave, others, send
    room = nio.MatrixRoom("!x:test", "@bot:test")
    run(tr._on_invite(room, invite(OWNER)))
    assert left == ["!x:test"] and "@guest:test" in sent[0]
    names = [c[0] for c in tr.bridge.calls]
    assert "on_owner_left" in names and "on_joined" not in names


def test_your_join_is_passed_on_and_owner_joined_asks_the_server(tr):
    tr.cfg.user_id = "@bot:test"
    room = nio.MatrixRoom("!lobby2:test", "@bot:test")
    run(tr._on_member(room, invite(OWNER, who=OWNER, membership="join")))
    run(tr._on_member(room, invite(OWNER, who=OWNER, membership="invite")))
    assert tr.bridge.calls == [("on_owner_joined", ("!lobby2:test",))]

    members = {"!in:test": [OWNER, "@bot:test"], "!invited:test": ["@bot:test"]}

    class Client:
        async def joined_members(self, room_id):
            if room_id not in members:
                return nio.JoinedMembersError("nope")
            return nio.JoinedMembersResponse([nio.RoomMember(u, None, None) for u in members[room_id]], room_id)

    tr.client = Client()
    assert run(tr.owner_joined("!in:test")) is True
    assert run(tr.owner_joined("!invited:test")) is False
    assert run(tr.owner_joined("!gone:test")) is None


# send_file


class Upl:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    async def upload(self, fh, content_type, filename, filesize):
        self.calls.append((content_type, filename, filesize, fh.read()))
        return (nio.UploadResponse("mxc://srv.test/up") if self.ok else nio.UploadError("no")), None


def capture(tr):
    sent = []

    async def room_send(room_id, kind, content):
        sent.append((room_id, kind, content))
        return "$sent"

    tr._room_send = room_send
    return sent


def test_send_file_uploads_and_posts_a_file_message(tr, tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("data")
    up = Upl()
    tr.client.upload = up.upload
    sent = capture(tr)
    assert run(tr.send_file("!r:test", str(f), caption="see")) == "$sent"
    assert up.calls == [("text/plain", "report.txt", 4, b"data")]
    content = sent[0][2]
    assert content["msgtype"] == "m.file" and content["url"] == "mxc://srv.test/up"
    assert content["body"] == "see" and content["filename"] == "report.txt" and content["info"]["size"] == 4


def test_send_file_uses_the_already_opened_file_the_bridge_checked(tr, tmp_path):
    f = tmp_path / "pic.png"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    up = Upl()
    tr.client.upload = up.upload
    sent = capture(tr)
    with f.open("rb") as fh:
        fh.read(3)  # the bridge may have read some: the transport must rewind
        run(tr.send_file("!r:test", str(f), fileobj=fh, name="the chart.png"))
    assert up.calls[0][3] == f.read_bytes()
    assert up.calls[0][1] == sent[0][2]["filename"] == "the chart.png"  # a copy goes by the name of the original
    assert sent[0][2]["msgtype"] == "m.image"


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux keeps names that aren't valid UTF-8")
def test_a_name_that_is_not_utf8_is_sent_as_far_as_it_can_be_read(tr, make_bridge, tmp_path):
    f = Path(os.fsdecode(os.fsencode(tmp_path) + b"/caf\xe9.txt"))  # saved in Latin-1
    f.write_text("data")
    up = Upl()
    tr.client.upload = up.upload
    sent = capture(tr)

    async def go():
        b, t, s = make_bridge()
        t.send_file = tr.send_file
        s.chats["!r:test"] = Chat(room_id="!r:test", name="work", cwd="")
        feed = b.feed("!r:test")
        s.path = State().path
        server = await control.start_control(b, s)
        lock = control.acquire_run_lock()
        try:
            for more in ({}, {"details": True}):
                made = await asyncio.to_thread(control.send_file, s, str(f), "work", "the menu", **more)
                assert made["room"] == "!r:test"
        finally:
            server.close()
            lock.close()
        json.dumps(feed.items, ensure_ascii=False).encode()  # what is kept of it can be shown and quoted
        b.remembered.get("!r:test", "$sent")[1].split(", saved at")[0].encode()
    run(go())
    assert [c[:2] for c in up.calls] == [("text/plain", "caf\ufffd.txt")] * 2 and up.calls[0][3] == b"data"
    assert sent[0][2]["filename"] == "caf\ufffd.txt" and sent[0][2]["body"] == "the menu"


def test_send_voice_message_is_marked_as_voice(tr, tmp_path):
    f = tmp_path / "v.ogg"
    f.write_bytes(b"OggS")
    tr.client.upload = Upl().upload
    sent = capture(tr)
    run(tr.send_file("!r:test", str(f), voice_seconds=2.5))
    c = sent[0][2]
    assert c["msgtype"] == "m.audio" and "org.matrix.msc3245.voice" in c
    assert c["info"]["duration"] == 2500 and c["filename"] == "voice-message.ogg" and c["body"] == "Voice message"


def test_failed_upload_posts_nothing_and_returns_empty(tr, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    tr.client.upload = Upl(ok=False).upload
    sent = capture(tr)
    assert run(tr.send_file("!r:test", str(f))) == "" and sent == []


def test_set_look_says_when_the_picture_could_not_be_set(tr, tmp_path):
    pic = tmp_path / "mine.png"
    pic.write_bytes(b"\x89PNG")
    put = []

    async def room_put_state(room_id, kind, content, state_key=""):
        put.append(kind)
        return nio.RoomPutStateResponse("$e", room_id)

    tr.client.room_put_state = room_put_state
    tr.client.upload = Upl(ok=False).upload
    assert run(tr.set_look("!r:test", "box", pic)) is False  # upload failed: the caller tries again later
    assert put == ["m.room.member"]
    tr.client.upload = Upl().upload
    assert run(tr.set_look("!r:test", "box", pic)) is True
    assert put[1:] == ["m.room.member", "m.room.avatar"]
    assert run(tr.set_look("!r:test", "box", None)) is True
