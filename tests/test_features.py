import asyncio
import json
from pathlib import Path

from wrong_number import render

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def test_progress_is_one_message_edited_in_place(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "tools")
        await t.wait_for(lambda: any("✓ Done" in e[2] for e in t.edits) or any("✓ Done" in x for x in t.texts(room)))
        progress = [x for r, x, notice in t.sent if r == room and notice and "Bash: `step" in x]
        assert len(progress) == 1  # sent once, then edited
        final = (t.edits[-1][2] if t.edits else progress[0])
        assert "step 2" in final and "✓ Done" in final
        await b.shutdown()
    run(go())


def test_subagents_are_listed_and_their_report_shown(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agent")
        await t.wait_for(lambda: "found it" in t.texts(room))
        await b.on_message(room, OWNER, "!agents")
        listing = t.texts(room)[-1]
        assert "Explore: Find the bug ✓" in listing and "1 tool" in listing
        await b.on_message(room, OWNER, "!agent 1")
        detail = t.texts(room)[-1]
        assert "attached twice in form.js:12" in detail and "/tmp/agent.log" in detail
        await b.shutdown()
    run(go())


def test_a_long_report_cut_short_in_a_code_block_stays_code(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "agent")
        await t.wait_for(lambda: "found it" in t.texts(room))
        report = "```python\n" + "# load the settings\nself.__init__()\n" * 300 + "```"
        b.live[room].activity.find(1).result = report
        await b.on_message(room, OWNER, "!agent 1")
        out = render.to_html(t.texts(room)[-1])
        assert "<h1>" not in out and "self.__init__()" in out and "```" not in out
        assert "The full text is in the attached file" in out.split("</pre>")[1]
        assert Path(t.files[-1][1]).read_text() == report
        await b.shutdown()
    run(go())


def test_reactions_answer_prompts(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        prompt_id = b.live[room].prompt_event
        assert (room, prompt_id, "👍") in t.reactions and (room, prompt_id, "👎") in t.reactions
        await b.on_reaction(room, "@stranger:x", prompt_id, "👍")
        assert b.live[room].waiting
        await b.on_reaction(room, OWNER, "$other", "👍")
        assert b.live[room].waiting
        await b.on_reaction(room, OWNER, prompt_id, "👍")
        await t.wait_for(lambda: "allow:" in t.texts(room))
        await b.shutdown()
    run(go())


def test_a_question_too_long_to_edit_gets_its_outcome_as_a_quiet_reply(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)

        async def too_long(room_id, event_id, text, *, notice=True):
            return False
        t.edit = too_long
        await b.on_message(room, OWNER, "ask")
        await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(room)))
        first = b.live[room].prompt_event
        await b._repost_prompt(b.live[room])
        await t.wait_for(lambda: (room, "**■ Asked again.**", True) in t.sent)
        assert t.replies[-1][2] == first and not b.live[room].prompt_buried
        second = b.live[room].prompt_event
        await b.on_message(room, OWNER, "yes")
        await t.wait_for(lambda: (room, "**→ Allowed**", True) in t.sent)
        assert t.replies[-1][2] == second != first
        await b.shutdown()
    run(go())


def test_number_reaction_answers_a_question(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "question")
        await t.wait_for(lambda: any("Which colour?" in x for x in t.texts(room)))
        pid = b.live[room].prompt_event
        assert [k for r, e, k in t.reactions if e == pid] == ["1️⃣", "2️⃣"]
        await b.on_reaction(room, OWNER, pid, "2️⃣")
        await t.wait_for(lambda: "answer:Blue" in t.texts(room))
        await b.shutdown()
    run(go())


def test_model_and_mode_per_chat(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await b.on_message(room, OWNER, "!model sonnet")
        await b.on_message(room, OWNER, "!mode PLAN")
        await b.on_message(room, OWNER, "!mode nonsense")
        assert s.chats[room].model == "sonnet" and s.chats[room].mode == "plan"
        assert any("Modes:" in x for x in t.texts(room))
        sess = b.live[room].session
        assert sess.model == "sonnet" and sess.permission_mode == "plan"
        await b.on_message(room, OWNER, "!restart")
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "resumed echo:again" in t.texts(room))
        assert b.live[room].session.model == "sonnet"
        await b.shutdown()
    run(go())


def test_usage(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!usage")
        assert "No usage figures yet" in t.texts(room)[-1]
        await b.on_message(room, OWNER, "tools")
        await t.wait_for(lambda: bool(b.usage))
        await b.on_message(s.lobby, OWNER, "usage")
        assert "5-hour limit: 43% used" in t.texts(s.lobby)[-1]
        await b.shutdown()
    run(go())


def test_long_edits_come_with_a_diff_file(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "bigedit")
        await t.wait_for(lambda: any("Allow Edit?" in x for x in t.texts(room)))
        assert t.files and t.files[0][1].endswith("app.py.diff")
        diff = Path(t.files[0][1]).read_text()
        assert diff.startswith("--- a/app.py") and diff.count("+line") == 600
        await b.on_message(room, OWNER, "no")
        await b.shutdown()
    run(go())


class FakeSpeaker:
    def __init__(self):
        self.said = []

    async def speak(self, text, out):
        self.said.append(text)
        Path(out).write_bytes(b"OggS")
        return 1.5


class FakeTranscriber:
    def __init__(self, *texts):
        self.texts = list(texts) or ["how is it going"]

    async def transcribe(self, path):
        return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]


def test_voice_message_gets_a_spoken_reply(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.transcriber, b.speaker = FakeTranscriber(), FakeSpeaker()
        room = await chat(b, s)
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        await b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg")
        await t.wait_for(lambda: bool(t.files))
        assert b.speaker.said and "how is it going" in b.speaker.said[0]
        assert t.files[0][1].endswith("reply.ogg")
        # a typed message gets no spoken reply
        await b.on_message(room, OWNER, "typed")
        await t.wait_for(lambda: "echo:typed" in t.texts(room))
        await asyncio.sleep(0.2)
        assert len(t.files) == 1
        await b.shutdown()
    run(go())


def test_speakable_strips_code_and_links():
    from wrong_number.speech import speakable

    out = speakable("**Done.** See `app.py` and https://x.y/z\n```\ncode\n```\n- item")
    assert "```" not in out and "https" not in out and "app.py" in out and "item" in out


def test_usage_text_formats_windows():
    from wrong_number.render import usage_text

    text = usage_text({"unifiedWindows": {"seven_day": {"utilization": 0.34, "resetsAt": 1796241600}}})
    assert "Weekly limit: 34% used, resets" in text


def slow_start(b):
    """Claude takes until the returned event is set to start; the other event says that it has begun to."""
    begun, go_on, start = asyncio.Event(), asyncio.Event(), b._start_session

    async def slow(live):
        begun.set()
        await go_on.wait()
        await start(live)

    b._start_session = slow
    return begun, go_on


def test_a_notification_leaves_the_spoken_reply_to_a_voice_message_alone(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.transcriber, b.speaker = FakeTranscriber("please do a slowturn"), FakeSpeaker()
        room = await chat(b, s)
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        # one while Claude is still starting for the voice message, one while it works on it
        begun, go_on = slow_start(b)
        voice = asyncio.create_task(b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg"))
        await begun.wait()
        first = asyncio.create_task(b.notify(room, "The build is done\nAll green", wake=True))
        await asyncio.sleep(0.1)
        go_on.set()
        await asyncio.gather(voice, first)
        await b.notify(room, "The tests are done", wake=True)
        await t.wait_for(lambda: len(t.files) == 1)
        assert "slow done" in b.speaker.said[0]
        # one that starts a turn of its own isn't read out
        await t.until(lambda: not b._live(s.chats[room]).session.busy)
        await b.notify(room, "The backup is done", wake=True)
        await t.wait_for(lambda: "echo:[notification] The backup is done" in t.texts(room))
        await t.until(lambda: not b._live(s.chats[room]).session.busy)
        await asyncio.sleep(0.2)
        assert len(t.files) == 1
        await b.shutdown()
    run(go())


def test_a_voice_message_sent_while_a_notification_starts_claude_is_answered_by_voice(make_bridge, tmp_path):
    async def go():
        b, t, s = make_bridge()
        b.transcriber, b.speaker = FakeTranscriber("how is it going"), FakeSpeaker()
        room = await chat(b, s)
        clip = tmp_path / "v.ogg"
        clip.write_bytes(b"OggS")
        begun, go_on = slow_start(b)
        woken = asyncio.create_task(b.notify(room, "please do a slowturn", wake=True))
        await begun.wait()
        voice = asyncio.create_task(b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg"))
        await asyncio.sleep(0.1)
        go_on.set()
        await asyncio.gather(woken, voice)
        await t.wait_for(lambda: bool(t.files))
        await b.shutdown()
    run(go())


def test_voice_sent_mid_turn_still_gets_a_spoken_reply(make_bridge, tmp_path):
    # The CLI folds a message sent during a tool call into the running turn: two
    # messages, one result. The turn must still end, with its spoken reply.
    async def go():
        b, t, s = make_bridge()
        b.transcriber, b.speaker = FakeTranscriber("please do a slowturn", "what's happening"), FakeSpeaker()
        room = await chat(b, s)
        try:
            clip = tmp_path / "v.ogg"
            clip.write_bytes(b"OggS")
            await b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg")
            await t.until(lambda: b.live[room].session and b.live[room].session.busy)
            await b.on_media(room, OWNER, "voice", str(clip), "v.ogg", "audio/ogg")
            await t.wait_for(lambda: bool(t.files))
            assert "also answered: what's happening" in b.speaker.said[0]
            assert not b.live[room].session.busy
            # the next typed message is a turn of its own, without voice
            await b.on_message(room, OWNER, "typed")
            await t.wait_for(lambda: "echo:typed" in t.texts(room))
            await t.until(lambda: not b.live[room].session.busy)
            assert len(t.files) == 1
        finally:
            await b.shutdown()
    run(go())
