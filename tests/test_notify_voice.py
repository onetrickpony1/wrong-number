"""`wrong-number notify --voice`: the text, and the same text as a voice message."""

import asyncio
import logging
from pathlib import Path

from wrong_number import cli, control, notifying

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


def no_quiet(monkeypatch, on=False):
    monkeypatch.setattr(notifying, "in_quiet", lambda window, now=None: on and bool(window))


class FakeSpeaker:
    def __init__(self, fail=False):
        self.said = []
        self.fail = fail

    async def speak(self, text, out):
        if self.fail:
            raise OSError("voice model missing")
        self.said.append(text)
        Path(out).write_bytes(b"OggS")
        return 2.0


def test_notify_voice_posts_text_and_a_voice_message(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        await b.on_message(s.lobby, OWNER, "new brief")
        room = "!room1:test"
        await b.notify("brief", "Good morning. **Rain** at 14:00, see ~/notes/today.md", voice=True)
        assert any(x.endswith("see ~/notes/today.md") for x in t.texts(room))
        await t.wait_for(lambda: bool(t.files))
        assert t.files[0][0] == room and t.files[0][1].endswith("message.ogg")
        # read like a spoken reply: markdown, times and paths put in words
        said = b.speaker.said[0]
        assert "Rain at 14 hundred" in said
        assert "**" not in said and "home slash notes slash today.md" in said
        await b.shutdown()
    run(go())


def test_notify_without_voice_sends_no_voice_message(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        await b.notify("", "build finished")
        await asyncio.sleep(0.1)
        assert any(x.endswith("build finished") for x in t.texts(s.lobby))
        assert not t.files and not b.speaker.said
        await b.shutdown()
    run(go())


def test_notify_voice_without_a_voice_sends_the_text_and_logs_once(make_bridge, monkeypatch, caplog):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        b.speaker = None
        with caplog.at_level(logging.WARNING, logger="wrong_number.core"):
            await b.notify("", "first", voice=True)
            await b.notify("", "second", voice=True)
        texts = t.texts(s.lobby)
        assert any(x.endswith("first") for x in texts) and any(x.endswith("second") for x in texts)
        assert not t.files
        assert len([r for r in caplog.records if "voice" in r.getMessage()]) == 1
        await b.shutdown()
    run(go())


def test_notify_voice_that_fails_keeps_the_text_and_logs_once(make_bridge, monkeypatch, caplog):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker(fail=True)
        with caplog.at_level(logging.WARNING, logger="wrong_number.core"):
            await b.notify("", "first", voice=True)
            await b.notify("", "second", voice=True)
            await asyncio.sleep(0.2)
        assert any(x.endswith("second") for x in t.texts(s.lobby))
        assert not t.files
        assert len([r for r in caplog.records if "voice" in r.getMessage()]) == 1
        await b.shutdown()
    run(go())


def test_notify_voice_is_left_out_in_quiet_hours(make_bridge, monkeypatch):
    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        s.quiet = "00:00-23:59"
        no_quiet(monkeypatch, on=True)
        await b.notify("", "late news", voice=True)
        await asyncio.sleep(0.1)
        assert any(x.endswith("late news") for x in t.texts(s.lobby))
        assert not t.files and not b.speaker.said
        await b.shutdown()
    run(go())


def test_notify_voice_is_left_out_under_mute(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        await b.on_message(s.lobby, OWNER, "new box")
        room = "!room1:test"
        for mute in ("!mute", "!mute all"):
            await b.on_message(room, OWNER, mute)
            await b.notify("box", "late news", voice=True)
            await asyncio.sleep(0.1)
            assert t.texts(room)[-1].endswith("late news")
            assert not t.files and not b.speaker.said
        await b.on_message(room, OWNER, "!unmute")
        await b.notify("box", "morning news", voice=True)
        await t.wait_for(lambda: bool(t.files))
        assert b.speaker.said == ["morning news."]
        await b.shutdown()
    run(go())


def test_notify_voice_says_the_fallback_when_the_reactions_are_refused(make_bridge, monkeypatch):
    no_quiet(monkeypatch)

    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        await b.on_message(s.lobby, OWNER, "new box")
        room = "!room1:test"
        monkeypatch.setattr(b, "on_reaction_of", lambda chat: ["tapped"])
        words = {"react": ["✅"], "fallback": "Water the plants. Done or later?", "voice": True}
        await b.post("box", "Water the plants", **words)
        await t.wait_for(lambda: len(b.speaker.said) == 1)
        t.refused = {"✅"}
        await b.post("box", "Water the plants", wake=True, **words)
        await t.wait_for(lambda: len(b.speaker.said) == 2)
        assert b.speaker.said == ["Water the plants.", "Water the plants. Done or later?"]
        # Claude is told what the chat shows too
        await t.wait_for(lambda: "echo:[notification] Water the plants. Done or later?" in t.texts(room))
        await b.shutdown()
    run(go())


def test_notify_voice_flag_reaches_the_control_request(home, monkeypatch):
    sent = []
    monkeypatch.setattr(control, "_request", lambda state, path, body=None, **kw: sent.append((path, body)) or {})
    monkeypatch.delenv("WRONG_NUMBER_CHAT", raising=False)
    assert cli.main(["notify", "--voice", "--chat", "brief", "good", "morning"]) == 0
    assert cli.main(["notify", "plain"]) == 0
    assert sent[0] == ("/notify", {"text": "good morning", "chat": "brief", "wake": False, "voice": True})
    assert "voice" not in sent[1][1]  # unchanged without --voice


def test_control_port_passes_voice_to_the_bridge(home, make_bridge):
    import json
    import socket

    from wrong_number.config import State

    async def go():
        b, t, s = make_bridge()
        b.speaker = FakeSpeaker()
        state = State()
        state.lobby = s.lobby
        b.state = s
        server = await control.start_control(b, state)
        body = json.dumps({"text": "spoken news", "voice": True}).encode()

        def post():
            with socket.create_connection(("127.0.0.1", state.control_port), timeout=5) as c:
                c.sendall(b"POST /notify HTTP/1.1\r\nAuthorization: Bearer " + state.control_token.encode()
                          + b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                return c.recv(4096)

        reply = await asyncio.to_thread(post)
        assert b" 200 " in reply.split(b"\r\n")[0]
        await t.wait_for(lambda: bool(t.files))
        assert b.speaker.said == ["spoken news."]
        server.close()
        await server.wait_closed()
        await b.shutdown()
    run(go())
