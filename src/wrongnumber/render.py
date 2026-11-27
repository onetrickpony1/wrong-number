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


def permission_prompt(name: str, tool_input: dict[str, Any]) -> str:
    if name == "Bash":
        detail = code_block(_short(tool_input.get("command", ""), 3000, note=True))
        why = tool_input.get("description")
        head = f"**Allow Bash?** {why}" if why else "**Allow Bash?**"
    elif name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        head = f"**Allow {name}?** `{tool_input.get('file_path') or tool_input.get('notebook_path', '')}`"
        body = tool_input.get("new_string") or tool_input.get("content") or ""
        detail = code_block(_short(body, 1500, note=True)) if body else ""
    elif name == "ExitPlanMode":
        head = "**Ready to start on this plan?**"
        detail = _short(tool_input.get("plan", ""), 6000, note=True)
    else:
        head = f"**Allow {name}?**"
        detail = code_block(_short(tool_input, 1500, note=True)) if tool_input else ""
    tail = "Reply **yes**, **no**, or **always** (yes to everything in this chat from now on). Anything else is sent to Claude as the reason for no."
    return "\n\n".join(p for p in (head, detail, tail) if p)


YES = {"y", "yes", "ok", "okay", "allow", "sure", "go", "yep", "yeah", "approve", "👍"}
NO = {"n", "no", "deny", "nope", "stop", "cancel", "👎"}
ALWAYS = {"always", "yes always", "allow all", "yes all"}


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
        lines.append("\nReply with a number, or your own answer.")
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
