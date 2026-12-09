"""Context use and cost on the Done line, the warning near auto-compact, the compaction note and !context (#35)."""
import asyncio

from wrong_number import context
from wrong_number.session import ClaudeSession, Decision, Handlers

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def done_lines(t, room):
    shown = [e[2] for e in t.edits if e[0] == room] + t.texts(room)
    return [line for x in shown for line in x.splitlines() if line.startswith("✓ Done")]


async def tools_turn(b, t, room, want="% context"):
    """A turn with steps; returns its Done line once it shows `want` (the context figure comes by an edit)."""
    edits, sent = len(t.edits), len(t.sent)

    def shown():
        new = [e[2] for e in t.edits[edits:] if e[0] == room] + [x for r, x, _ in t.sent[sent:] if r == room]
        return [line for x in new for line in x.splitlines() if line.startswith("✓ Done in") and want in line]
    await b.on_message(room, OWNER, "tools")
    await t.wait_for(shown)
    return shown()[-1]


async def settled(b, room):
    """The turn ended and its background context request is over."""
    for _ in range(100):
        if not b.live[room].session.busy and not [x for x in b._tasks if "_context_after_turn" in repr(x.get_coro())]:
            return
        await asyncio.sleep(0.05)


def test_done_line_shows_context_but_no_cost_on_a_subscription(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room)
        assert line.endswith(", 3 steps · 12% context")
        assert "$" not in line and "" not in "".join(t.texts(room) + [e[2] for e in t.edits])
        await b.shutdown()
    run(go())


def test_cost_is_per_turn_although_the_cli_counts_up(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_API_KEY_SOURCE", "ANTHROPIC_API_KEY")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        assert (await tools_turn(b, t, room)).endswith(" · 12% context · $0.01")
        await settled(b, room)
        # The CLI now reports 0.0246 for the process: the turn still cost 0.0123
        assert (await tools_turn(b, t, room)).endswith(" · 12% context · $0.01")
        await b.shutdown()
    run(go())


def test_first_turn_after_a_resume_shows_no_cost(make_bridge, monkeypatch, cfg):
    monkeypatch.setenv("FAKE_CLAUDE_API_KEY_SOURCE", "ANTHROPIC_API_KEY")
    cfg.show_context = False

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        assert (await tools_turn(b, t, room, want="$0.01")).endswith(", 3 steps · $0.01")
        await settled(b, room)
        await b.on_message(room, OWNER, "!restart")
        # The resumed process reports the session's earlier total (0.5) plus this turn: not this turn's cost
        assert (await tools_turn(b, t, room, want="steps")).endswith(", 3 steps")
        assert b.live[room].session.resume
        await settled(b, room)
        assert (await tools_turn(b, t, room, want="$0.01")).endswith(", 3 steps · $0.01")
        await b.shutdown()
    run(go())


def test_each_part_can_be_switched(make_bridge, cfg):
    cfg.show_context = False
    cfg.show_cost = "always"

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room, want="$0.01")
        assert line.endswith(", 3 steps · $0.01") and "context" not in line
        await b.shutdown()
    run(go())


def test_everything_off_asks_the_cli_nothing(make_bridge, cfg):
    cfg.show_context = False
    cfg.context_warn_percent = 0

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room, want="steps")
        await settled(b, room)
        assert line.endswith(", 3 steps")
        assert b.live[room].session.context == {}
        await b.shutdown()
    run(go())


def test_tools_only_turn_without_progress_shows_it_on_the_done_note(make_bridge, cfg):
    cfg.show_tools = False

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "tools")
        await t.wait_for(lambda: any(e[2] == "✓ Done · 12% context." for e in t.edits))
        assert "✓ Done." in t.texts(room)  # posted at once, the figure added by an edit
        await b.shutdown()
    run(go())


def warnings(t, room):
    return [(x, n) for r, x, n in t.sent if r == room and x.startswith("Context ")]


def test_warning_near_auto_compact_comes_once_per_crossing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "fill 50")
        await t.wait_for(lambda: "echo:fill 50" in t.texts(room))
        await b.on_message(room, OWNER, "fill 82")
        await t.wait_for(lambda: warnings(t, room))
        assert warnings(t, room) == [("Context 82% full, auto-compact at 97%. Send `/compact` now to choose when.",
                                      True)]  # a notice: it doesn't buzz
        assert s.chats[room].context_warned
        await b.on_message(room, OWNER, "fill 90")
        await t.wait_for(lambda: "echo:fill 90" in t.texts(room))
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await settled(b, room)
        assert len(warnings(t, room)) == 1  # still past the line: no second note
        # A compaction drops it below the line; crossing it again warns again
        await b.on_message(room, OWNER, "compactauto")
        await t.wait_for(lambda: "compacted" in t.texts(room))
        note = [(x, n) for r, x, n in t.sent if r == room and "Conversation compacted" in x]
        assert note == [("🗜 Conversation compacted (auto). 870k → 31k tokens. Claude now works from a summary of "
                         "what came before.", True)]
        assert not s.chats[room].context_warned
        await settled(b, room)
        await b.on_message(room, OWNER, "fill 85")
        await t.wait_for(lambda: len(warnings(t, room)) == 2)
        assert warnings(t, room)[1][0].startswith("Context 85% full")
        await b.shutdown()
    run(go())


def test_warning_is_not_repeated_after_a_bridge_restart(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_CONTEXT_PCT", "85")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: warnings(t, room))
        await settled(b, room)
        await b.shutdown()
        b, t, s = make_bridge()  # state.json read again
        assert s.chats[room].context_warned
        await b.on_message(room, OWNER, "again")
        await t.wait_for(lambda: "resumed echo:again" in t.texts(room))
        await settled(b, room)
        assert not warnings(t, room)
        await b.shutdown()
    run(go())


def test_compaction_note_can_be_turned_off(make_bridge, cfg):
    cfg.compact_note = False

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "compactauto")
        await t.wait_for(lambda: "compacted" in t.texts(room))
        assert not any("Conversation compacted" in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_context_command_shows_the_breakdown(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "!context")
        await t.wait_for(lambda: any("Send a message first" in x for x in t.texts(room)))
        await b.on_message(room, OWNER, "fill 30")
        await t.wait_for(lambda: "echo:fill 30" in t.texts(room))
        await b.on_message(room, OWNER, "!context")
        await t.wait_for(lambda: any(x.startswith("**Context:") for x in t.texts(room)))
        text = next(x for x in t.texts(room) if x.startswith("**Context:"))
        assert text.startswith("**Context: 30% used** (300k of 1M tokens, claude-fake-1). Auto-compact at 97%.")
        lines = text.splitlines()
        assert lines[1] == "- Messages: 290.1k" and "- System tools: 6.4k" in lines
        assert "deferred" not in text and "Free space" not in text and "buffer" not in text
        assert "cost" not in text  # a subscription
        assert not any("echo:!context" in x for x in t.texts(room))  # not sent to Claude
        await b.shutdown()
    run(go())


def test_context_command_shows_the_last_turns_cost_on_api_billing(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_API_KEY_SOURCE", "ANTHROPIC_API_KEY")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        for word in ("one", "two"):
            await b.on_message(room, OWNER, word)
            await t.wait_for(lambda: f"echo:{word}" in t.texts(room))
            await settled(b, room)
        await b.on_message(room, OWNER, "!context")
        await t.wait_for(lambda: any(x.startswith("**Context:") for x in t.texts(room)))
        assert "The last turn cost $0.01." in next(x for x in t.texts(room) if x.startswith("**Context:"))
        await b.shutdown()
    run(go())


def test_context_command_with_an_empty_answer(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_CONTEXT_EMPTY", "1")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await b.on_message(room, OWNER, "!context")
        await t.wait_for(lambda: any("without the figures" in x for x in t.texts(room)))
        assert not any("isn't running" in x for x in t.texts(room))
        await b.shutdown()
    run(go())


def test_a_cli_without_context_usage_still_ends_turns(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_NO_CONTEXT", "1")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room, want="steps")
        await settled(b, room)
        assert line.endswith(", 3 steps")
        assert b.live[room].session.context_refused  # not asked again every turn
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await b.shutdown()
    run(go())


def test_a_missed_answer_leaves_no_stale_figure_and_asking_goes_on(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "fill 40")
        await t.wait_for(lambda: "echo:fill 40" in t.texts(room))
        await settled(b, room)
        session = b.live[room].session
        assert context.percent(session.context) == 40
        await b.on_message(room, OWNER, "ctxsilent")  # its turn's context request gets no answer
        await t.wait_for(lambda: "echo:ctxsilent" in t.texts(room))
        await t.until(lambda: not session.busy)
        await asyncio.sleep(0.2)
        assert session.context == {}  # the old 40% is not kept as if current
        line = await tools_turn(b, t, room)  # a timeout doesn't stop the asking
        assert line.endswith("· 40% context")
        await b.shutdown()
    run(go())


def test_the_end_of_a_turn_does_not_wait_for_the_context_answer(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        await b.on_message(room, OWNER, "ctxsilent")
        await t.wait_for(lambda: "echo:ctxsilent" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy, timeout=1)  # well before the 5-second limit
        await b.shutdown()
    run(go())


def test_context_usage_clears_the_old_answer_when_it_fails():
    async def go():
        async def noop(*a):
            pass

        async def perm(*a):
            return Decision(False, "no")
        s = ClaudeSession(Handlers(text=noop, tool=noop, permission=perm, busy=noop, session_id=noop, ended=noop),
                          cwd="/")
        s.context = {"percentage": 42}

        class P:
            returncode = None
            stdin = None
        s.proc = P()

        async def silent(request, timeout=15):
            raise asyncio.TimeoutError()
        s._control = silent
        try:
            await s.context_usage()
        except asyncio.TimeoutError:
            pass
        assert s.context == {} and not s.context_refused

        async def refused(request, timeout=15):
            raise ValueError("unsupported")
        s._control = refused
        try:
            await s.context_usage()
        except ValueError:
            pass
        assert s.context_refused
    run(go())


def test_warning_and_cost_rules():
    class Cfg:
        context_warn_percent = 80

    # Past the auto-compact line Claude Code compacts by itself: no advice to compact
    usage = {"percentage": 98, "maxTokens": 1000, "autoCompactThreshold": 967, "isAutoCompactEnabled": True}
    assert context.warning(Cfg, usage, False) == ("", True)
    usage = {"percentage": 85, "isAutoCompactEnabled": False}
    assert context.warning(Cfg, usage, False)[0] == "Context 85% full. Send `/compact` to make room before it runs out."
    Cfg.context_warn_percent = 0
    assert context.warning(Cfg, usage, False) == ("", False)
    assert context.cost_shown("auto", "none") is False
    assert context.cost_shown("auto", "ANTHROPIC_API_KEY") is True
    assert context.cost_shown("auto", "") is False
    assert context.cost_shown(True, "none") is True and context.cost_shown("never", "apiKeyHelper") is False
    assert context.money(0.0123) == "$0.01" and context.money(0.001) == "<$0.01" and context.money(2.5) == "$2.50"


def _bare_session():
    async def noop(*a):
        pass

    async def perm(*a):
        return Decision(False, "no")
    return ClaudeSession(Handlers(text=noop, tool=noop, permission=perm, busy=noop, session_id=noop, ended=noop),
                         cwd="/")


def test_cost_per_turn_and_folded_results():
    """Differences of the process total; a turn without a total folds into the next; a resumed process's first
    turn shows none (from the round 2 review)."""
    s = _bare_session()
    s._cost_seen = 0.0
    s._turn_cost(0.0025)
    assert abs(s.turn_cost - 0.0025) < 1e-9
    s._turn_cost(0.0047)
    assert abs(s.turn_cost - 0.0022) < 1e-9
    s._turn_cost(None)
    assert s.turn_cost is None
    s._turn_cost(0.0054)
    assert abs(s.turn_cost - 0.0007) < 1e-9
    s2 = _bare_session()
    s2._cost_seen = None
    s2._turn_cost(1.0)
    assert s2.turn_cost is None
    s2._turn_cost(1.5)
    assert abs(s2.turn_cost - 0.5) < 1e-9


def test_placeholder_character_in_a_step_line_does_not_take_the_figure():
    """A Nerd Font glyph (U+E000, the same private use character as context.MARK) in a step above the Done line:
    the figure still lands at the end of the Done line, and nothing sent carries the character."""
    from wrong_number.activity import Activity

    a = Activity()
    a.feed({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": f"echo {context.MARK} glyph"}}]}})
    template = a.render(done=True, extra=context.MARK + " · $0.01")
    assert template.count(context.MARK) == 1
    sent = context.fill(template, "")
    assert context.MARK not in sent and sent.splitlines()[-1].endswith(", 1 step · $0.01")
    edited = context.fill(template, " · 42% context")
    assert edited.splitlines()[-1].endswith(", 1 step · 42% context · $0.01")
    assert "42%" not in edited.splitlines()[0] and context.MARK not in edited
    # Without the clean-up the step's own character would come last only by luck: fill takes the last one
    assert context.fill(f"a{context.MARK}b{context.MARK}", "X") == f"a{context.MARK}bX"
