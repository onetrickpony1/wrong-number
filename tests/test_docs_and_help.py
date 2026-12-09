"""Help texts and docs say what the code does: when a closed chat leaves your list (#67), which commands work
from the terminal, the CLI commands, and a chat help short enough for a phone (#68)."""
import asyncio
from pathlib import Path

import pytest

from wrong_number import core

OWNER = "@me:test"
ROOT = Path(__file__).resolve().parent.parent
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]


def closing_text(make_bridge, monkeypatch, hours):
    monkeypatch.setattr("wrong_number.core.autojoin_active", lambda: True)
    b, t, s = make_bridge()
    b.cfg.close_leave_delay_hours = hours

    async def go():
        room = await b._new_chat("a", None)
        await b.on_message(room, OWNER, "!close")
        return next(x for x in t.texts(room) if "Chat closed" in x)

    return asyncio.run(go())


def test_closing_note_names_the_default_three_day_leave(make_bridge, monkeypatch):
    text = closing_text(make_bridge, monkeypatch, 72)
    assert "Element X hides it now, and it leaves your chat list in every app after 3 days." in text
    assert "in a moment" not in text


def test_closing_note_with_no_delay_says_a_moment(make_bridge, monkeypatch):
    assert "It leaves your chat list in a moment." in closing_text(make_bridge, monkeypatch, 0)


@pytest.mark.parametrize("hours, words", [(6, "after 6 hours."), (24, "after 1 day."), (1.5, "after 1.5 hours.")])
def test_closing_note_with_other_delays(make_bridge, monkeypatch, hours, words):
    assert words in closing_text(make_bridge, monkeypatch, hours)


def test_no_doc_promises_a_closed_chat_goes_a_moment_later():
    for path in DOCS:
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert "moment later" not in text, path.name
        assert "a moment after closing" not in text, path.name
    assert "moment later" not in core.CHAT_HELP


def test_chat_help_fits_a_phone_and_names_every_command():
    assert len(core.CHAT_HELP) < 1600
    for word in sorted(core.CHAT_COMMANDS - {"help"}):
        assert f"`!{word}" in core.CHAT_HELP, word
    assert "/btw" in core.CHAT_HELP and "/exit" in core.CHAT_HELP
    assert "docs/USAGE.md" in core.CHAT_HELP


def test_terminal_docs_match_the_code():
    """HOW-IT-WORKS names every command terminal_may allows and every one it refuses; CONFIGURATION points
    there instead of keeping a list of its own."""
    how = " ".join((ROOT / "docs" / "HOW-IT-WORKS.md").read_text(encoding="utf-8").split())
    start = how.index("Only harmless commands run:")
    allowed_part = how[start:how.index("is refused with a note", start)]
    allowed = {w for w in core.CHAT_COMMANDS if core.terminal_may(w, [])}
    refused_from = allowed_part.index("Everything else")
    for word in sorted(allowed):
        assert f"`!{word}" in allowed_part[:refused_from], word
    for word in sorted(core.CHAT_COMMANDS - allowed):
        assert f"`!{word}" in allowed_part[refused_from:], word
    assert core.terminal_may("trust", ["off"]) and "`!trust off`" in allowed_part[:refused_from]
    conf = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    row = next(line for line in conf.splitlines() if line.startswith("| `terminal_answers`"))
    assert "Terminal and phone" in row and "`!context`" not in row


def test_cli_commands_are_documented():
    docs = " ".join(p.read_text(encoding="utf-8") for p in DOCS)
    for needle in ("wrong-number chats", "open ~/Apps/site --name", "wrong-number run -v", "--password-stdin",
                   "auto-join setup --config"):
        assert needle in docs, needle


def test_prose_lines_fit_120_columns():
    for path in DOCS:  # not CHANGELOG.md: its released and Unreleased lines are kept as written
        fence = False
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("```"):
                fence = not fence
                continue
            if fence or line.startswith("|") or "https://" in line:
                continue  # code, table rows (one line each) and long links
            assert len(line) <= 120, f"{path.name}:{n}"
