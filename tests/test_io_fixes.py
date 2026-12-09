"""Fixes found in the render, speech, voice and config audit."""

import json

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
