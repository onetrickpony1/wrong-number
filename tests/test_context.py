"""Context use and cost on the Done line, the warning near auto-compact, the compaction note and !context (#35)."""
import asyncio

from wrong_number import context

OWNER = "@me:test"


def run(coro):
    return asyncio.run(coro)


async def chat(b, s, name="c"):
    await b.on_message(s.lobby, OWNER, f"new {name}")
    return "!room1:test"


def done_lines(t, room):
    shown = [e[2] for e in t.edits if e[0] == room] + t.texts(room)
    return [line for x in shown for line in x.splitlines() if line.startswith("✓ Done")]


async def tools_turn(b, t, room):
    await b.on_message(room, OWNER, "tools")
    await t.wait_for(lambda: any("✓ Done in" in line for line in done_lines(t, room)))
    return next(line for line in done_lines(t, room) if "✓ Done in" in line)


def test_done_line_shows_context_but_no_cost_on_a_subscription(make_bridge):
    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room)
        assert line.endswith(", 3 steps · 12% context")
        assert "$" not in line
        await b.shutdown()
    run(go())


def test_done_line_shows_cost_on_api_billing(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_API_KEY_SOURCE", "ANTHROPIC_API_KEY")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room)
        assert line.endswith(" · 12% context · $0.01")
        await b.shutdown()
    run(go())


def test_each_part_can_be_switched(make_bridge, cfg):
    cfg.show_context = False
    cfg.show_cost = "always"

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room)
        assert line.endswith(", 3 steps · $0.01") and "context" not in line
        await b.shutdown()
    run(go())


def test_everything_off_asks_the_cli_nothing(make_bridge, cfg):
    cfg.show_context = False
    cfg.context_warn_percent = 0

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room)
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
        await t.wait_for(lambda: any(x.startswith("✓ Done") for x in t.texts(room)))
        assert "✓ Done · 12% context." in t.texts(room)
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
        await b.on_message(room, OWNER, "fill 90")
        await t.wait_for(lambda: "echo:fill 90" in t.texts(room))
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await asyncio.sleep(0.3)
        assert len(warnings(t, room)) == 1  # still past the line: no second note
        # A compaction drops it below the line; crossing it again warns again
        await b.on_message(room, OWNER, "compactauto")
        await t.wait_for(lambda: "compacted" in t.texts(room))
        note = [(x, n) for r, x, n in t.sent if r == room and "Conversation compacted" in x]
        assert note == [("🗜 Conversation compacted (auto). 870k → 31k tokens. Claude now works from a summary of "
                         "what came before.", True)]
        assert not b.live[room].context_warned
        await b.on_message(room, OWNER, "fill 85")
        await t.wait_for(lambda: len(warnings(t, room)) == 2)
        assert warnings(t, room)[1][0].startswith("Context 85% full")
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


def test_a_cli_without_context_usage_still_ends_turns(make_bridge, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_NO_CONTEXT", "1")

    async def go():
        b, t, s = make_bridge()
        room = await chat(b, s)
        line = await tools_turn(b, t, room)
        assert line.endswith(", 3 steps")
        assert b.live[room].session.fetch_context is False  # not asked again every turn
        await b.on_message(room, OWNER, "hello")
        await t.wait_for(lambda: "echo:hello" in t.texts(room))
        await t.until(lambda: not b.live[room].session.busy)
        await b.shutdown()
    run(go())


def test_warning_and_cost_rules():
    class Cfg:
        context_warn_percent = 80

    class S:
        context = {"percentage": 98, "maxTokens": 1000, "autoCompactThreshold": 967, "isAutoCompactEnabled": True}

    # Past the auto-compact line Claude Code compacts by itself: no advice to compact
    assert context.warning(Cfg, S, False) == ("", True)
    S.context = {"percentage": 85, "isAutoCompactEnabled": False}
    assert context.warning(Cfg, S, False)[0] == "Context 85% full. Send `/compact` to make room before it runs out."
    Cfg.context_warn_percent = 0
    assert context.warning(Cfg, S, False) == ("", False)
    assert context.cost_shown("auto", "none") is False
    assert context.cost_shown("auto", "ANTHROPIC_API_KEY") is True
    assert context.cost_shown("auto", "") is False
    assert context.cost_shown(True, "none") is True and context.cost_shown("never", "apiKeyHelper") is False
    assert context.money(0.0123) == "$0.01" and context.money(0.001) == "<$0.01" and context.money(2.5) == "$2.50"
