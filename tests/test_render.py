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
