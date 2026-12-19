import asyncio
import base64

from wrong_number.matrix import _image_size, _safe

OWNER = "@me:test"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAADCAYAAAC56t6BAAAAEklEQVR4nGP4z8DwHwyBDCwAAOoKD/G+2rRfAAAAAElFTkSuQmCC"
)


def run(coro):
    return asyncio.run(coro)


class FakeTranscriber:
    def __init__(self, text):
        self.text = text

    async def transcribe(self, path):
        return self.text


def test_photo_reaches_claude_as_an_image(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new pics")
        room = "!room1:test"
        img = tmp_path / "shot.png"
        img.write_bytes(PNG)
        await b.on_media(room, OWNER, "image", str(img), "shot.png", "image/png", "what is this?")
        await t.wait_for(lambda: any(x.startswith("blocks:image,text|") for x in t.texts(room)))
        reply = [x for x in t.texts(room) if x.startswith("blocks:")][0]
        assert str(img) in reply and "what is this?" in reply
        assert "The user sent an image." in reply and "a image" not in reply
        await b.shutdown()
    run(go())


def test_other_files_arrive_as_a_saved_path(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new docs")
        room = "!room1:test"
        doc = tmp_path / "report.pdf"
        doc.write_bytes(b"%PDF-1.4 test")
        await b.on_media(room, OWNER, "file", str(doc), "report.pdf", "application/pdf")
        await t.wait_for(lambda: any("report.pdf" in x and "echo:" in x for x in t.texts(room)))
        assert any("The user sent a file." in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_strangers_cannot_send_files(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new x")
        f = tmp_path / "a.txt"
        f.write_text("x")
        await b.on_media("!room1:test", "@evil:x", "file", str(f), "a.txt", "text/plain")
        await asyncio.sleep(0.2)
        assert not any("echo:" in x for x in t.texts("!room1:test"))
    run(go())


def test_voice_is_transcribed_shown_and_sent(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.transcriber = FakeTranscriber("check the build please")
        await b.on_message(s.lobby, OWNER, "new voice")
        room = "!room1:test"
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        await b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg")
        assert "🎤 check the build please" in t.texts(room)
        await t.wait_for(lambda: any("echo:[Voice message" in x and "check the build please" in x for x in t.texts(room)))
        await b.shutdown()
    run(go())


def test_voice_can_answer_a_question(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.transcriber = FakeTranscriber("Yes.")
        await b.on_message(s.lobby, OWNER, "new vq")
        room = "!room1:test"
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        await b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await b.shutdown()
    run(go())


def test_voice_without_the_extra_says_how_to_turn_it_on(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new novoice")
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        await b.on_media("!room1:test", OWNER, "voice", str(clip), "v.ogg", "audio/ogg")
        assert any("voice extra" in x for x in t.texts("!room1:test"))
    run(go())


def test_send_file_goes_to_the_named_chat(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        await b.on_message(s.lobby, OWNER, "new out")
        f = tmp_path / "chart.png"
        f.write_bytes(PNG)
        await b.send_file("out", str(f), "the chart")
        assert t.files == [("!room1:test", str(f), "the chart")]
        try:
            await b.send_file("out", str(tmp_path / "missing.png"))
        except FileNotFoundError:
            pass
        else:
            raise AssertionError
    run(go())


def test_helpers(tmp_path):
    assert _safe('a/b:c?.png') == "a_b_c_.png"
    assert _safe("..") == "file"
    p = tmp_path / "x.png"
    p.write_bytes(PNG)
    assert _image_size(p) == (2, 3)
