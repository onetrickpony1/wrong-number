"""Answering a permission prompt with "yes, and don't ask again for this" (issue #36), from the CLI's own
permission_suggestions."""
import asyncio
import json

from wrong_number import render

OWNER = "@me:test"
ROOM = "!room1:test"


def run(coro):
    return asyncio.run(coro)


async def ask(b, t, s, what="suggest"):
    await b.on_message(s.lobby, OWNER, "new c")
    await b.on_message(ROOM, OWNER, what)
    await t.wait_for(lambda: any("Allow Bash?" in x or "plan?" in x for x in t.texts(ROOM)))
    prompt_id, prompt = next((f"$ev{i}", x) for i, (r, x, _) in enumerate(t.sent, 1)
                             if r == ROOM and ("Allow Bash?" in x or "plan?" in x))
    await t.until(lambda: b.live[ROOM].waiting)
    return prompt_id, prompt


def perms(t):
    line = next(x for x in t.texts(ROOM) if ":perms=" in x)
    behavior, _, raw = line.partition(":perms=")
    return behavior, json.loads(raw)


SAFE = [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git status:*"}],
         "behavior": "allow", "destination": "session"},
        {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
        {"type": "addDirectories", "directories": ["/work/other"], "destination": "session"}]


def test_prompt_shows_exactly_what_this_allows_and_this_sends_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        prompt_id, prompt = await ask(b, t, s)
        assert "🔁 or **this**" in prompt
        assert "`Bash(git status:*)`" in prompt and "until the chat restarts or sleeps" in prompt
        assert "`acceptEdits`" in prompt and "`/work/other`" in prompt
        assert "bypassPermissions" not in prompt and "rm:*" not in prompt
        assert (ROOM, prompt_id, "🔁") in t.reactions
        await b.on_message(ROOM, OWNER, "this")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("allow", SAFE)  # Bash rule moved from localSettings to the session, unsafe ones gone
        await t.wait_for(lambda: s.chats[ROOM].mode == "acceptEdits")  # the CLI's switch is saved as usual
        assert any("not asked again for this" in x for _, _, x in t.edits)
        await b.shutdown()
    run(go())


def test_reaction_counts_only_from_the_owner(make_bridge):
    async def go():
        b, t, s = make_bridge()
        prompt_id, _ = await ask(b, t, s)
        await b.on_reaction(ROOM, "@someone:else", prompt_id, "🔁")
        await asyncio.sleep(0.1)
        assert b.live[ROOM].waiting
        await b.on_reaction(ROOM, OWNER, prompt_id, "🔁")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("allow", SAFE)
        await b.shutdown()
    run(go())


def test_plain_yes_sends_no_rules(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await ask(b, t, s)
        await b.on_message(ROOM, OWNER, "yes")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("allow", None)
        assert s.chats[ROOM].mode != "acceptEdits"
        await b.shutdown()
    run(go())


def test_only_unsafe_suggestions_offer_nothing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        prompt_id, prompt = await ask(b, t, s, "suggest unsafe")
        assert "🔁" not in prompt and "**this**" not in prompt
        assert (ROOM, prompt_id, "🔁") not in t.reactions
        await b.on_reaction(ROOM, OWNER, prompt_id, "🔁")  # not offered: doesn't count
        await asyncio.sleep(0.1)
        assert b.live[ROOM].waiting
        await b.on_message(ROOM, OWNER, "this")  # without an offer, just a reason for no
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("deny", None)
        await b.shutdown()
    run(go())


def test_never_offered_for_a_plan(make_bridge):
    async def go():
        b, t, s = make_bridge()
        _, prompt = await ask(b, t, s, "suggest plan")
        assert "🔁" not in prompt
        await b.on_message(ROOM, OWNER, "this")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t)[0] == "deny"
        await b.shutdown()
    run(go())


def test_voice_and_terminal_cant_say_this(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await ask(b, t, s)
        await b.from_terminal(ROOM, "this")
        await asyncio.sleep(0.1)
        assert b.live[ROOM].waiting
        assert render.parse_permission_reply("this", spoken=True, this=True)[0] == "no"
        await b.shutdown()
    run(go())


def test_closing_mid_choice_still_answers_no(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await ask(b, t, s)
        session = b.live[ROOM].session
        written = []
        real = session._write

        async def spy(obj):
            written.append(obj)
            await real(obj)
        session._write = spy
        await b.on_message(s.lobby, OWNER, "close c")
        await t.until(lambda: any(w.get("type") == "control_response" for w in written))
        body = next(w for w in written if w.get("type") == "control_response")["response"]["response"]
        assert body["behavior"] == "deny" and "updatedPermissions" not in body
        await b.shutdown()
    run(go())


def test_filter_rules():
    ok = render.safe_suggestions("Bash", [
        {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test"}], "behavior": "allow",
         "destination": "userSettings"},
        {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "*"}], "behavior": "allow",
         "destination": "session"},
        {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "ls"}, {"toolName": "ExitPlanMode"}],
         "behavior": "allow", "destination": "session"},
        {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "x" * 400}], "behavior": "allow",
         "destination": "session"},
        {"type": "setMode", "mode": "acceptEdits", "destination": "projectSettings", "extra": "dropped"},
        {"type": "setMode", "mode": "dontAsk", "destination": "session"},
        {"type": "addDirectories", "directories": ["/a", 3], "destination": "session"},
        "junk", None,
    ])
    assert ok == [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test"}],
                   "behavior": "allow", "destination": "session"},
                  {"type": "setMode", "mode": "acceptEdits", "destination": "session"}]
    assert render.safe_suggestions("AskUserQuestion", [{"type": "setMode", "mode": "acceptEdits"}]) == []
    assert render.safe_suggestions("Bash", None) == []
