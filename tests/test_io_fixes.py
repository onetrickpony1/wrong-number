"""Fixes found in the render, speech, voice and config audit."""

import json

import pytest

from wrong_number import config, render, speech
from wrong_number.config import State, load_config, save_config


def test_unknown_keys_in_entries_survive_a_save(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({
        "chats": [{"room_id": "!c", "name": "n", "cwd": "/", "future_chat_key": 1}],
        "mirrors": [{"session_id": "s", "room_id": "!m", "name": "n", "cwd": "/", "future_mirror_key": [2]}],
        "subagent_rooms": [{"room_id": "!s", "chat_room": "!c", "name": "n", "future_sub_key": {"a": 3}}],
    }))
    state = State(path)
    state.chats["!c"].name = "renamed"
    state.save()
    data = json.loads(path.read_text())
    assert data["chats"][0]["future_chat_key"] == 1 and data["chats"][0]["name"] == "renamed"
    assert data["mirrors"][0]["future_mirror_key"] == [2]
    assert data["subagent_rooms"][0]["future_sub_key"] == {"a": 3}
    state.save()
    assert json.loads(path.read_text()) == data


def test_save_config_escapes_del(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('note = "a\\u007fb"\n[tbl]\n"k\\u007f" = "v\\u007f"\n')
    cfg = load_config(path)
    save_config(cfg, path)
    assert "\x7f" not in path.read_text()
    again = load_config(path)
    assert again.extra["note"] == "a\x7fb" and again.extra["tbl"] == {"k\x7f": "v\x7f"}


def test_migration_race_returns_the_new_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("WRONG_NUMBER_HOME", raising=False)
    monkeypatch.delenv("WRONGNUMBER_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("sys.platform", "linux")
    (tmp_path / "wrongnumber").mkdir()
    real_rename = config.Path.rename

    def lose_race(self, target):
        real_rename(self, target)  # the other command got there first
        raise FileNotFoundError("gone")

    monkeypatch.setattr(config.Path, "rename", lose_race)
    assert config.config_dir() == tmp_path / "wrong-number"


def test_split_keeps_tilde_fences_and_language():
    body = "\n".join(f"line {n}" for n in range(60))
    parts = render.split_message(f"intro\n\n~~~python\n{body}\n~~~\n\nafter", limit=200)
    assert len(parts) > 1
    for part in parts:
        assert render.open_fence_at_end(part) is None
    assert parts[1].startswith("~~~python\n")


def test_split_keeps_four_backtick_fences():
    body = "\n".join(f"line {n}" for n in range(60))
    parts = render.split_message(f"````markdown\n```bash\n{body}\n```\n````", limit=200)
    assert parts[0].endswith("\n````")
    assert parts[1].startswith("````markdown\n")
    for part in parts:
        assert render.open_fence_at_end(part) is None


def test_split_ignores_a_bare_fence_in_prose():
    first = "Use ``` to open a fence."
    text = first + "\n\n" + "\n\n".join(f"paragraph {n} " + "x" * 40 for n in range(8))
    parts = render.split_message(text, limit=200)
    assert len(parts) > 1
    assert all("```" not in p[len(first):] for p in parts)
    assert not any(p.startswith("```") for p in parts)


def html(text):
    return render.to_html(text)


def test_list_right_after_a_text_line():
    out = html("Steps:\n- a\n- b")
    assert "<ul>" in out and "<li>a</li>" in out and "- a" not in out


def test_two_space_nested_items():
    out = html("- a\n  - sub1\n  - sub2\n- b")
    assert out.count("<ul>") == 2 and "<li>sub1</li>" in out and "- sub" not in out


def test_numbered_list_after_bullet_list():
    out = html("- a\n- b\n1. x\n2. y")
    assert "<ol>" in out and "<li>x</li>" in out and "b<br" not in out


def test_lists_and_rules_in_fences_are_left_alone():
    out = html("text\n```\n- not a list\n  - nor this\n```\n---\n* * *")
    assert "<li>" not in out and "- not a list\n  - nor this" in out


def test_unsafe_links_and_remote_images_are_dropped():
    out = html("[x](javascript:alert(1)) [y](jav\tascript:alert(2)) <javascript:alert(3)> [ok](https://e.com) "
               "[m](mailto:a@b.c) ![i](http://e/x.png) ![k](mxc://s/id)")
    assert 'href="javascript' not in out and "href=\"jav" not in out
    assert 'href="https://e.com"' in out and 'href="mailto:a@b.c"' in out
    assert out.count("<img") == 1 and 'src="mxc://s/id"' in out
    assert 'src="http://e/x.png"' not in out


def test_speech_skips_long_and_tilde_fences():
    text = ("Before.\n\n````markdown\n```bash\necho secret-token-abc\n```\nmore secret\n````\n\nAfter.\n\n"
            "~~~\nsecret2\n~~~\n")
    spoken = speech.speakable(text)
    assert "secret" not in spoken and "Before" in spoken and "After" in spoken


def test_voice_install_hint_is_the_release_wheel():
    cmd = render.voice_install_command()
    assert cmd.startswith("uv tool install --force --python 3.12 ")
    assert "releases/download/v" in cmd and "wrong-number[voice] @ https://github.com/" in cmd


def _fence_free(text):
    return "\n".join(line for line in text.split("\n") if render.fence_open(line) is None
                     and not render.fence_closes(line, ("`", 3)) and not render.fence_closes(line, ("~", 3)))


def test_split_terminates_on_pathological_fences():
    cases = [
        "```" + "a" * 9000 + "\nbody\n" + "z\n" * 5000 + "```",
        "Intro\n\n~~~" + "a" * 7999 + "\nbody\n" + "z\n" * 5000,
        "```" + "word " * 3000 + "\n" + "q" * 30000,
        "\n".join("```py\n" + "x = 1\n" * 40 for _ in range(100)),
        "```" + "a" * 60000,
    ]
    for text in cases:
        parts = render.split_message(text, limit=8000)
        assert len(parts) < 100
        assert all(len(p) <= 8000 + 8 for p in parts)
        body = lambda t: t.replace("\n", "").replace("`", "").replace("~", "")  # noqa: E731
        assert body("".join(parts)).count("z") >= body(text).count("z")
        assert len("".join(body(p) for p in parts)) >= len(body(text)) - 100


@pytest.mark.parametrize("opener,language,title", [
    ("```python:src/app.py", "python", "src/app.py"),
    ("```js src/app.js", "js", "src/app.js"),
    ('~~~python title="The <b>app</b>"', "python", 'title="The &lt;b&gt;app&lt;/b&gt;"'),
    ("```src/app.py", "", "src/app.py"),
    ("``` {.python}", "python", ""),
    ("```c++", "c++", ""),
    ("```", "", ""),
])
@pytest.mark.parametrize("indent", ["", " ", "   "])
@pytest.mark.parametrize("before", ["", "Look:\n", "- an item\n\nLook:\n"])
def test_a_fence_with_a_title_or_an_indent_is_code(opener, language, title, indent, before):
    code = ["# load the settings", "app = Site(__name__)", "", "    return app"]
    closer = opener[:3] + "`" if opener[0] == "`" else opener[:3]  # a longer closing fence closes it too
    lines = [indent + line if line else line for line in [opener, *code, closer]]
    out = html(before + "\n".join(lines) + "\nafter")
    tag = f'<code class="language-{language}">' if language else "<code>"
    assert f"<pre>{tag}" + "\n".join(code) + "\n</code></pre>" in out
    assert "<h1>" not in out and "<strong>" not in out and "```" not in out and "<b>" not in out
    assert (f"<code>{title}</code>" in out) if title else out.count("<code") == 1
    assert "<p>after</p>" in out


@pytest.mark.parametrize("text", [
    "Before.\n```python\n# load\nself.__init__()", "Before.\n\n  ~~~~\n  # load\n  self.__init__()\n  ~~~",
    "1. Item\n   ```python\n   # load\n   self.__init__()", "- a\n  - b\n    ```\n    # load\n    self.__init__()\n",
])
def test_a_code_block_never_closed_is_code_to_the_end(text):
    for shown in (text, render.close_fence(text)):
        out = html(shown)
        assert "# load\nself.__init__()\n" in out and "<h1>" not in out and "<strong>" not in out
    after = html(render.close_fence(text) + "\n\n[The rest is **left out**]")
    assert "<strong>left out</strong>" in after and after.count("<pre>") == 1
    assert render.close_fence(render.close_fence(text)) == render.close_fence(text)


def test_text_without_an_open_code_block_is_not_given_a_fence():
    for text in ("", "plain", "```\nx\n```", "```\nx\n```\n", "- a\n  ```\n  x\n  ```\n- b", "Use ``` here"):
        assert render.close_fence(text) == text


def test_a_plan_with_open_code_leaves_the_rest_of_the_question_alone():
    for plan in ("Steps\n\n```python\n" + "# load the settings\nself.__init__()\n" * 300, "Run\n```sh\n# make\nmake"):
        prompt = render.permission_prompt("ExitPlanMode", {"plan": plan})
        out = html(prompt)
        assert "<h1>" not in out and out.count("<pre>") == 1
        assert "Tap" in out.split("</pre>")[1] and "<strong>yes</strong>" in out
        assert ("more characters not shown" in out.split("</pre>")[1]) == (len(plan) > 6000)
    short = render.permission_prompt("ExitPlanMode", {"plan": "1. Look\n2. **Fix**"})
    assert short.startswith("**Ready to start on this plan?**\n\n1. Look\n2. **Fix**\n\nTap")


def test_a_question_with_code_in_it_keeps_its_options():
    q = {"question": "Which one?\n```py\n__a__ = 1\n```", "options": [{"label": "Red"}, {"label": "Blue"}]}
    out = html(render.question_prompt(q, 0, 1))
    assert "__a__ = 1\n</code>" in out and "<li>Red</li>" in out and "Tap a number" in out.split("</pre>")[1]
    assert render.question_prompt(dict(q, question="Which?"), 0, 1).startswith("**Which?**\n1. Red\n")


def test_a_title_on_a_fence_in_an_item_is_kept_as_well():
    out = html("- a\n  ```python:src/app.py\n  x = 1\n  ```\n- b")
    assert "<p><code>src/app.py</code></p>" in out and "<pre><code>x = 1\n</code></pre>" in out
    assert out.count("<li>") == 2


def test_code_that_is_less_indented_than_its_fence_keeps_its_text():
    out = html("  ```\n  a\n b\nc\n\td\n    ```\n  ```")
    assert out == "<pre><code>a\nb\nc\n    d\n  ```\n</code></pre>"


def test_loose_numbered_item_with_nested_bullets():
    out = html("1. Install\n\n   Details here.\n\n   - sub a\n   - sub b\n\n2. Run")
    assert "<pre>" not in out and "<li>sub a</li>" in out and "Run" in out


def test_wrapped_items_stay_tight_and_years_are_not_lists():
    out = html("- a\n  continued\n- b\n- c\nlazy\n- d")
    assert "<li>a" in out and "<li>\n<p>" not in out
    assert "<ol" not in html("Some text\n2024. was a good year")


def test_a_table_right_after_a_list_stays_a_table():
    out = html("- a\n- b\n| x | y |\n|---|---|\n| 1 | 2 |")
    assert "<li>b</li>" in out and "<table>" in out and "<td>1</td>" in out and "| x |" not in out
    # a line in an item that merely starts with a bar is still lazy text in the item
    assert "<table>" not in html("- a\n- b\n| not a row")


@pytest.mark.parametrize("table", [
    "| Page | Status |\n|------|--------|\n| Home | fixed |",
    "Page | Status\n--- | :---:\nHome | fixed",
    "  | Page | Status |\n  |---|---|\n  | Home | fixed |",
    "| Page | `a|b` \\| Status |\n|---|---|\n| Home | fixed |",
])
@pytest.mark.parametrize("before", ["**Results**", "## Results", "Two lines\nof text", "- a\n- b"])
def test_a_table_right_after_text_is_a_table(before, table):
    out = html(f"{before}\n{table}\n\nafter")
    assert out.count("<table>") == 1 and "Home</td>" in out and "fixed</td>" in out and "--" not in out
    assert "<p>after</p>" in out and "Results</t" not in out and "text</t" not in out


def test_a_table_right_after_text_in_a_list_item_is_a_table_in_that_item():
    out = html("- Results:\n  | Page | Status |\n  |---|---|\n  | Home | fixed |\n- Next\n\nDone.")
    assert out.count("<ul>") == 1 and out.count("<li>") == 2 and "<p>Done.</p>" in out
    assert "<table>" in out.split("<li>")[1] and "<td>fixed</td>" in out and "Next" in out.split("<li>")[2]


def test_text_with_bars_stays_text():
    for text in ("one\na | b\nc | d", "one\ntwo\n---", "one\na | b | c\n---|---", "one\n```\na | b\n---|---\n```"):
        assert "<table>" not in html(text)
    table = "| x | y |\n|---|---|\n| 1 | 2 |"
    assert html(table) == html(f"{table}\n") and html(table).count("<tr>") == 2


def test_a_fence_in_a_nested_item_is_code_in_that_item():
    out = html("- a\n  - b\n    ```py\n    x = 1\n    - not an item\n    ```\n  - c")
    assert "<pre><code>x = 1\n- not an item\n</code></pre>" in out
    assert out.count("<ul>") == 2 and "c</p>\n</li>\n</ul>\n</li>\n</ul>" in out and "```" not in out
    out = html("1. a\n   ~~~\n   if x:\n       y()\n   ~~~\n2. c\nafter")
    assert "<pre><code>if x:\n    y()\n</code></pre>" in out and "<ol>" in out and "<p>c" in out
    # a top-level fence after a list is untouched
    out = html("- a\n\n```\n- code\n```")
    assert "<li>a</li>" in out and "<code>- code\n</code>" in out


def test_text_after_code_in_an_item_does_not_swallow_the_next_item():
    for marker, tag in [("1.", "ol"), ("-", "ul")]:
        nxt = "2." if marker == "1." else "-"
        out = html(f"{marker} Run:\n   ```bash\n   make\n   ```\n   Then check the output.\n{nxt} Next step\n\nDone.")
        assert f"<{tag}>" in out and "<pre><code>make\n</code></pre>" in out
        assert "<p>Then check the output.</p>" in out and "<li>\n<p>Next step</p>\n</li>" in out
        assert "<br />" not in out and f"{nxt} Next" not in out and "<p>Done.</p>" in out


def test_removed_entry_extras_do_not_move_to_a_new_entry(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"mirrors": [{"session_id": "s", "room_id": "!a", "name": "n", "cwd": "/", "x": 1}]}))
    state = State(path)
    mirror = state.mirrors.pop("s")
    state.save()
    mirror.room_id = "!b"
    state.mirrors["s"] = mirror
    state.save()
    assert "x" not in json.loads(path.read_text())["mirrors"][0]
