import random
import re
from html import unescape

from wrong_number import render
from wrong_number.core import _split_in


def test_split_keeps_short_text():
    assert render.split_message("hello") == ["hello"]


def test_split_long_text_on_paragraphs_and_closes_fences():
    text = "a" * 60 + "\n\n```\n" + "b\n" * 50 + "```\n\nend"
    parts = render.split_message(text, limit=80)
    assert len(parts) > 1
    assert "".join(parts).count("b") == 50
    for p in parts:
        assert p.count("```") % 2 == 0


def test_permission_replies():
    assert render.parse_permission_reply("Yes") == ("yes", "")
    assert render.parse_permission_reply("no.") == ("no", "")
    assert render.parse_permission_reply("always") == ("always", "")
    assert render.parse_permission_reply("use git mv instead") == ("no", "use git mv instead")


def test_question_replies():
    q = {"question": "Pick", "options": [{"label": "Red"}, {"label": "Blue"}]}
    assert render.parse_question_reply(q, "2") == "Blue"
    assert render.parse_question_reply(q, "red") == "Red"
    assert render.parse_question_reply(q, "green please") == "green please"
    multi = dict(q, multiSelect=True)
    assert render.parse_question_reply(multi, "1 2") == "Red, Blue"


def test_tool_summary():
    assert render.tool_summary("Bash", {"command": "git status"}) == "Bash: `git status`"
    assert render.tool_summary("Read", {"file_path": "/x"}) == "Read: `/x`"
    assert render.tool_summary("Thing", {}) == "Thing"


def test_new_chat_arguments():
    assert _split_in(["site", "fixes", "in", "~/Apps/site"]) == ("site fixes", "~/Apps/site")
    assert _split_in(["log", "in", "page"]) == ("log in page", None)
    assert _split_in(["notes"]) == ("notes", None)


def _text(html):
    return unescape(re.sub(r"<[^>]*>", "", html))


def test_escaped_text_shows_without_its_backslashes():
    said = r"Clean ~/old | keep logs, __init__.py & C:\new\_x <b> [a](b) `c` 1*2*3 {x} #4 a-b!"
    html = render.to_html(render.plain(said))
    assert _text(html) == said and html.startswith("<p>Clean") and "<" not in html[3:-4]
    assert render.plain_body(render.plain(said)) == said
    for start in ("# x", "- x", "+ x", "1. x", "> x", "~~~ x", "``` x", "| x |", "* x", "<@bot:x> x"):
        html = render.to_html(render.plain(start))
        assert _text(html) == start and html.count("<") == 2 and render.plain_body(render.plain(start)) == start


def test_escaped_text_can_never_become_a_link_or_html_of_its_own():
    pick = random.Random(87)
    pieces = [*render.ESCAPABLE, "&", "\"", "'", " ", "a", "1", "://e.com", "https", "@me:test", "&lt;", "\n", "\\\\", "~~~",
              "```", "<b>", "</p>", "[x](https://e.com)", "<https://e.com>", "![i](mxc://a/b)", "\x0260\x03", ": "]
    for _ in range(3000):
        said = "".join(pick.choice(pieces) for _ in range(pick.randint(1, 12)))
        shown = render.one_line(said)
        html = render.to_html("x " + render.plain(said) + " y")
        assert html.count("<") == 2 and _text(html) == f"x {shown} y", said
        html = render.to_html(f"**{render.plain(said)}.**\n{render.code_line(said)}")
        assert set(re.findall(r"</?(\w+)", html)) <= {"p", "strong", "br", "code"}, said


def test_the_plain_body_keeps_code_as_it_is():
    for text in (r"`my\_x`", "```\n\\_\n```", "- a\n    ```\n    \\_\n    ```", r"``a`\_``", "~~~\n\\*\n\n\\*", "    \\_ x",
                 "`two\n\\_ lines`", r"C:\Users\me", "", "a\n\n\nb\n"):
        assert render.plain_body(text) == text
    assert render.plain_body("1\\. a\\_b `c\\_d` \\`e\\_f\\`\n\n```\n\\_\n```\n\\_ ` \\_") == (
        "1. a_b `c\\_d` `e_f`\n\n```\n\\_\n```\n_ ` _")


def test_html_has_code_blocks():
    assert "<code>" in render.to_html("```\nx\n```")


def test_lobby_keeps_windows_paths(make_bridge, monkeypatch, tmp_path):
    import asyncio

    from wrong_number import core

    seen = {}

    async def go():
        b, t, s = make_bridge()

        async def fake_new(name, cwd, session_id="", **kw):
            seen["name"], seen["cwd"] = name, cwd

        b._new_chat = fake_new
        monkeypatch.setattr(core.os, "name", "nt")
        await b._lobby('new site fixes in C:\\Users\\me\\site')
        await b._lobby('new quoted in "C:\\My Projects\\x"')
        return seen

    asyncio.run(go())
    assert seen == {"name": "quoted", "cwd": "C:\\My Projects\\x"}
