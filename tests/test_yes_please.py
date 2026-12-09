"""Approving a permission prompt with a yes and a few closed-list words around it, like "yes please" (issue #48)."""
import asyncio
import json

import pytest

from wrong_number import render

OWNER = "@me:test"
ROOM = "!room1:test"

YES = ["yes please", "Yes please.", "ok go ahead", "OK, go ahead!", "yes, do it", "Yep 👍", "yep👍", "👍🏽",
       "yes thanks", "yes, thank you", "sure, go for it", "yeah go ahead please", "yup", "✅", "👌 go ahead",
       "  YES   PLEASE  ", "okay do it", "go ahead", "go for it", "do it", "allow please", "yes yes", "y pls"]
NOT_YES = ["yes but don't delete X", "yes, and also run the linter", "yes but not the tests", "yes except rm",
           "please", "thanks", "thank you", "no thanks", "nope please", "yes no", "no, go ahead", "go ahead? no",
           "yes 👎", "ok stop", "yes please cancel", "do it later", "yes it", "yes do", "it", "always please",
           "yes please always", "this please", "yes this", "use git mv instead", "yes + rm -rf", "yes; rm x",
           "yes/no", "yes please (but check first)", "not yes", "yesplease", "yes 🔁"]
NO = ["no", "No.", "nope", "deny", "👎", "n", "stop", "cancel"]


@pytest.mark.parametrize("text", YES)
def test_closed_list_words_around_a_yes_are_a_yes(text):
    assert render.parse_permission_reply(text) == ("yes", "")


@pytest.mark.parametrize("text", NOT_YES)
def test_anything_else_with_a_yes_stays_a_no_with_the_words_as_reason(text):
    assert render.parse_permission_reply(text) == ("no", text.strip())


@pytest.mark.parametrize("text", NO)
def test_no_stays_a_plain_no(text):
    assert render.parse_permission_reply(text) == ("no", "")
    assert render.parse_permission_reply(text, this=True) == ("no", "")


@pytest.mark.parametrize("text", ["this please", "yes this please", "this 🔁", "don't ask again please",
                                  "ok this", "This, thanks."])
def test_this_with_filler_when_offered(text):
    assert render.parse_permission_reply(text, this=True) == ("this", "")
    assert render.parse_permission_reply(text)[0] == "no"  # not offered: a reason for no


@pytest.mark.parametrize("text", ["this but not git push", "this and always", "this no", "yes always please"])
def test_this_with_more_is_not_this(text):
    assert render.parse_permission_reply(text, this=True) == ("no", text)


def test_always_is_never_widened():
    assert render.parse_permission_reply("always") == ("always", "")
    for text in ["always please", "ok always", "always 👍", "yes always please", "always go ahead"]:
        assert render.parse_permission_reply(text) == ("no", text)


@pytest.mark.parametrize("text", ["Yes please.", "Yes.", "yes, go ahead", "Yes, thank you.", "Yes, do it."])
def test_spoken_yes_with_filler(text):
    assert render.parse_permission_reply(text, spoken=True) == ("yes", "")


@pytest.mark.parametrize("text", ["Okay.", "OK, go ahead.", "Sure.", "Yeah.", "Yep, please.", "Yes, okay.",
                                  "Yes but not that one.", "Always.", "Yes always.", "This, please.", "Please."])
def test_spoken_stays_strict(text):
    verdict, reason = render.parse_permission_reply(text, spoken=True, this=True)
    assert verdict == "no" and reason == f"(voice message) {text}"


def test_prompt_says_how_replies_are_read():
    for name in ("Bash", "ExitPlanMode"):
        prompt = render.permission_prompt(name, {"command": "npm test", "plan": "x"}, None, [])
        assert "**yes please**" in prompt and "**yes but ...**" in prompt and "reason for no" in prompt


def _perms(t):
    line = next(x for x in t.texts(ROOM) if ":perms=" in x)
    behavior, _, raw = line.partition(":perms=")
    return behavior, json.loads(raw)


async def _ask(b, t, s):
    await b.on_message(s.lobby, OWNER, "new c")
    await b.on_message(ROOM, OWNER, "suggest")
    await t.wait_for(lambda: any("Allow Bash?" in x for x in t.texts(ROOM)))
    await t.until(lambda: b.live[ROOM].waiting)


def test_yes_please_allows_in_a_chat(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await _ask(b, t, s)
        await b.on_message(ROOM, OWNER, "Yes please!")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert _perms(t) == ("allow", None)
        await t.wait_for(lambda: any("→ Allowed" in x for _, _, x in t.edits))
        await b.shutdown()
    asyncio.run(go())


def test_yes_but_denies_and_says_how_it_was_read(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await _ask(b, t, s)
        await b.on_message(ROOM, OWNER, "yes but don't touch the lockfile")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert _perms(t)[0] == "deny"
        await t.wait_for(lambda: any("→ Denied: your reply went to Claude as the reason" in x for _, _, x in t.edits))
        await b.shutdown()
    asyncio.run(go())


QUESTIONS = ["yes?", "ok?", "go ahead?", "Yes?!", "yes⁉", "yes⁈", "yes⁇", "yes？", "¿yes", "yes؟", "yes‽", "yes ❓",
             "yes ❔", "yes please?", "this?", "this please?", "always?", "yes always?", "👍?", "do it?", "yes ⸮"]


@pytest.mark.parametrize("text", QUESTIONS)
def test_a_question_mark_is_never_an_answer_yes(text):
    assert render.parse_permission_reply(text) == ("no", text)
    assert render.parse_permission_reply(text, this=True) == ("no", text)


@pytest.mark.parametrize("text", ["Yes?", "Yes, go ahead?", "Yes please?", "Yes？", "Yes‽", "Yes ⁉"])
def test_a_spoken_question_is_never_a_yes(text):
    assert render.parse_permission_reply(text, spoken=True) == ("no", f"(voice message) {text}")
