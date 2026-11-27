"""Turning session events into chat text, and chat replies into answers."""

from __future__ import annotations

import json
import re
from typing import Any

MAX_MESSAGE = 8000  # characters; the transport splits again by encoded size


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Split long text on paragraph or line breaks, never inside a code fence if avoidable."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunk, rest = rest[:cut], rest[cut:].lstrip("\n")
        if chunk.count("```") % 2:  # close an open fence and reopen it in the next part
            chunk += "\n```"
            rest = "```\n" + rest
        parts.append(chunk)
    if rest:
        parts.append(rest)
    return parts


def _short(value: Any, limit: int, note: bool = False) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = text.strip()
    if len(text) <= limit:
        return text
    if note:
        return text[:limit] + f"\n[{len(text) - limit} more characters not shown]"
    return text[: limit - 1] + "…"


def code_block(text: str) -> str:
    """A fenced block that the text inside can't break out of."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"


def tool_summary(name: str, tool_input: dict[str, Any], limit: int = 200) -> str:
    """One line describing a tool call, such as ``Bash: git status``."""
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        if key in tool_input and tool_input[key]:
            return f"{name}: {_short(tool_input[key], limit)}"
    if tool_input:
        return f"{name}: {_short(tool_input, limit)}"
    return name


def permission_prompt(name: str, tool_input: dict[str, Any], diff: str | None = None) -> str:
    if name == "Bash":
        detail = code_block(_short(tool_input.get("command", ""), 3000, note=True))
        why = tool_input.get("description")
        head = f"**Allow Bash?** {why}" if why else "**Allow Bash?**"
    elif name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        head = f"**Allow {name}?** `{tool_input.get('file_path') or tool_input.get('notebook_path', '')}`"
        body = diff if diff is not None else edit_diff(name, tool_input)
        detail = code_block(_short(body, 1500, note=True)) if body else ""
        if name == "Write":
            note = overwrite_note(tool_input.get("file_path", ""))
            if not body:
                note = note.replace(" The new content:", " It will be emptied.") if "Replaces" in note else "Creates an empty file."
            detail = (note + "\n\n" + detail).strip()
    elif name == "ExitPlanMode":
        head = "**Ready to start on this plan?**"
        detail = _short(tool_input.get("plan", ""), 6000, note=True)
    else:
        head = f"**Allow {name}?**"
        detail = code_block(_short(tool_input, 1500, note=True)) if tool_input else ""
    tail = ("Tap 👍 or 👎, or reply **yes**, **no** or **always** (yes to everything in this chat until it restarts). "
            "Anything else is sent to Claude as the reason for no.")
    return "\n\n".join(p for p in (head, detail, tail) if p)


YES = {"y", "yes", "ok", "okay", "allow", "sure", "go", "yep", "yeah", "approve", "👍"}
NO = {"n", "no", "deny", "nope", "stop", "cancel", "👎"}
ALWAYS = {"always", "yes always", "allow all", "yes all"}


MAX_DIFF_INPUT = 200_000  # characters; bigger edits are shown by size, not diffed


def overwrite_note(path: str) -> str:
    """Says whether a Write replaces a file. Never reads the file: its contents
    would otherwise reach the chat before the owner approved anything."""
    import os
    import stat

    try:
        st = os.stat(path)
    except OSError:
        return "Creates a new file."
    if stat.S_ISREG(st.st_mode):
        return f"Replaces an existing file of {st.st_size:,} bytes. The new content:"
    return "The path exists and is not a regular file."


def edit_diff(name: str, tool_input: dict[str, Any]) -> str:
    """The change an edit tool wants to make, as a unified diff (or the new content).

    Built only from the tool input. No file is read. Can be slow for big edits,
    so the bridge runs it in a thread.
    """
    import difflib
    from pathlib import Path

    path = tool_input.get("file_path") or tool_input.get("notebook_path") or "file"
    pairs: list[tuple[str, str]] = []
    if name == "Edit":
        pairs = [(tool_input.get("old_string", ""), tool_input.get("new_string", ""))]
    elif name == "MultiEdit":
        pairs = [(e.get("old_string", ""), e.get("new_string", "")) for e in tool_input.get("edits") or []]
    elif name == "Write":
        return tool_input.get("content", "")
    else:
        return tool_input.get("new_source") or json.dumps(tool_input, ensure_ascii=False)
    if sum(len(a) + len(b) for a, b in pairs) > MAX_DIFF_INPUT:
        return "\n".join(f"Replaces {len(a):,} characters with {len(b):,} characters." for a, b in pairs)
    out: list[str] = []
    for old, new in pairs:
        out += difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                    fromfile=f"a/{Path(path).name}", tofile=f"b/{Path(path).name}", n=2)
    return "".join(out).rstrip("\n")


REACTION_ANSWERS = {"👍": "yes", "✅": "yes", "👌": "yes", "👎": "no", "❌": "no", "🛑": "no"}
NUMBER_EMOJI = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]


def same_emoji(a: str, b: str) -> bool:
    return a.replace("\ufe0f", "") == b.replace("\ufe0f", "")


def reaction_answer(key: str) -> str | None:
    """A reply for a reaction on a question: yes, no, or an option number."""
    key = key.replace("\ufe0f", "")
    for emoji, answer in REACTION_ANSWERS.items():
        if key == emoji.replace("\ufe0f", ""):
            return answer
    for n, emoji in enumerate(NUMBER_EMOJI, 1):
        if key == emoji.replace("\ufe0f", "") or key == emoji:
            return str(n)
    return None


def parse_permission_reply(text: str) -> tuple[str, str]:
    """Return ("yes"|"no"|"always", message). Free text counts as no with a reason."""
    clean = text.strip()
    word = clean.casefold().rstrip(".!")
    if word in ALWAYS:
        return "always", ""
    if word in YES:
        return "yes", ""
    if word in NO:
        return "no", ""
    return "no", clean


def question_prompt(question: dict[str, Any], index: int, total: int) -> str:
    head = question.get("question", "")
    if total > 1:
        head = f"({index + 1}/{total}) {head}"
    lines = [f"**{head}**"]
    for n, opt in enumerate(question.get("options", []), 1):
        desc = opt.get("description")
        lines.append(f"{n}. {opt.get('label', '')}" + (f": {desc}" if desc else ""))
    if question.get("multiSelect"):
        lines.append("\nReply with one or more numbers (like `1 3`), or your own answer.")
    else:
        lines.append("\nTap a number, reply with one, or write your own answer.")
    return "\n".join(lines)


def parse_question_reply(question: dict[str, Any], text: str) -> str:
    options = [o.get("label", "") for o in question.get("options", [])]
    numbers = re.findall(r"\d+", text)
    leftover = re.sub(r"[\d,\s]+", "", text)
    if numbers and not leftover:
        picked = [options[int(n) - 1] for n in numbers if 0 < int(n) <= len(options)]
        if picked:
            return ", ".join(picked) if question.get("multiSelect") else picked[0]
    for label in options:
        if text.strip().casefold() == label.casefold():
            return label
    return text.strip()


def to_html(markdown_text: str) -> str:
    try:
        import markdown
    except ImportError:  # pragma: no cover - markdown is a declared dependency
        from html import escape

        return "<p>" + escape(markdown_text).replace("\n", "<br>") + "</p>"
    md = markdown.Markdown(extensions=["fenced_code", "tables", "sane_lists", "nl2br"])
    # Show raw HTML as text, so tool input can't restyle or hide parts of a prompt.
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    return md.convert(markdown_text)


def strip_reply_fallback(body: str) -> str:
    """Drop the quoted ``> <@user> ...`` lines some apps put before a reply."""
    lines = body.split("\n")
    i = 0
    while i < len(lines) and lines[i].startswith(">"):
        i += 1
    if i and i < len(lines) and not lines[i].strip():
        i += 1
    return "\n".join(lines[i:]) if i else body


def usage_text(info: dict[str, Any]) -> str:
    """How much of the Claude limits is used, from the CLI's rate_limit_event."""
    from datetime import datetime

    windows = (info or {}).get("unifiedWindows") or {}
    if not windows:
        return "No usage figures yet. They arrive with Claude's first reply in any chat."
    names = {"five_hour": "5-hour limit", "seven_day": "Weekly limit", "seven_day_opus": "Weekly Opus limit"}
    lines = ["**Claude usage**"]
    for key, w in windows.items():
        used = w.get("utilization")
        when = w.get("resetsAt")
        part = f"- {names.get(key, key.replace('_', ' '))}: "
        part += f"{used * 100:.0f}% used" if isinstance(used, (int, float)) else "unknown"
        if when:
            reset = datetime.fromtimestamp(when)
            fmt = "%H:%M" if (reset - datetime.now()).total_seconds() < 86400 else "%a %d %b %H:%M"
            part += f", resets {reset.strftime(fmt)}"
        if w.get("status") and w["status"] != "allowed":
            part += f" ({w['status']})"
        lines.append(part)
    return "\n".join(lines)
