"""Context use and cost: the end of the Done line, the warning near auto-compact, the note on compaction and
`!context`. The numbers come from the CLI: `get_context_usage` (asked at the end of each turn, no model call), the
`result` event (`total_cost_usd`) and the `compact_boundary` system event."""

from __future__ import annotations

from typing import Any

# Where the context figure goes in a Done line: it comes a moment after the line is posted, by an edit. A private
# use character, which Nerd Font glyphs also use: it is taken out of the text around it (clean), and only the
# last one, the one put there, is replaced (fill).
MARK = "\ue000"


def clean(text: str) -> str:
    """Text from Claude or a tool, without the placeholder character."""
    return text.replace(MARK, "")


def fill(line: str, part: str) -> str:
    """line with its placeholder (the last MARK) replaced by part."""
    head, mark, tail = line.rpartition(MARK)
    return head + part + tail if mark else line


def percent(usage: dict[str, Any]) -> int | None:
    """How full the context is, in whole percent, or None when unknown."""
    pct = usage.get("percentage")
    if isinstance(pct, (int, float)) and not isinstance(pct, bool):
        return round(pct)
    total, most = usage.get("totalTokens"), usage.get("maxTokens")
    if isinstance(total, (int, float)) and isinstance(most, (int, float)) and most > 0:
        return round(100 * total / most)
    return None


def compact_at(usage: dict[str, Any]) -> int | None:
    """The percentage at which Claude Code compacts by itself, or None when auto-compact is off or unknown."""
    if usage.get("isAutoCompactEnabled") is False:
        return None
    at, most = usage.get("autoCompactThreshold"), usage.get("maxTokens")
    if isinstance(at, (int, float)) and isinstance(most, (int, float)) and most > 0:
        return round(100 * at / most)
    return None


def cost_shown(setting: Any, api_key_source: str) -> bool:
    """show_cost: "auto" shows the cost only on API billing. On a subscription the CLI still reports what the
    turn would cost at list prices, which isn't what you pay."""
    if isinstance(setting, bool):
        return setting
    word = str(setting).strip().casefold()
    if word in ("always", "true", "yes", "on"):
        return True
    if word in ("never", "false", "no", "off"):
        return False
    return bool(api_key_source) and api_key_source != "none"


def money(cost: float) -> str:
    return f"${cost:.2f}" if cost >= 0.005 else "<$0.01"


def tokens(n: Any) -> str:
    if not isinstance(n, (int, float)):
        return "?"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return str(int(n))


def context_part(cfg: Any, usage: dict[str, Any]) -> str:
    """" · 42% context" for the Done line, or "" when it is off or unknown."""
    pct = percent(usage) if cfg.show_context and usage else None
    return f" · {pct}% context" if pct is not None else ""


def cost_part(cfg: Any, session: Any) -> str:
    """" · $0.03" for the Done line: what the turn cost, when it is known and shown."""
    if session is None or not session.turn_cost or not cost_shown(cfg.show_cost, session.api_key_source):
        return ""
    return f" · {money(session.turn_cost)}"


def warning(cfg: Any, usage: dict[str, Any], warned: bool) -> tuple[str, bool]:
    """(the note to post, or "", and whether the chat is now past the line). Posted once per crossing: the
    flag stays set until the context drops back below the line (a compaction)."""
    line = cfg.context_warn_percent
    pct = percent(usage) if usage else None
    if not line or line <= 0 or pct is None:
        return "", warned
    if pct < line:
        return "", False
    if warned:
        return "", True
    at = compact_at(usage)
    if at is None:
        return f"Context {pct}% full. Send `/compact` to make room before it runs out.", True
    if pct >= at:
        return "", True  # Claude Code compacts on its own now; the compaction note follows
    return f"Context {pct}% full, auto-compact at {at}%. Send `/compact` now to choose when.", True


def compact_note(event: dict[str, Any]) -> str:
    """The note for a compact_boundary event (checked with CLI 2.1.341: compact_metadata has trigger
    "manual" or "auto", pre_tokens, post_tokens)."""
    meta = event.get("compact_metadata") or {}
    trigger = meta.get("trigger") or "auto"
    note = f"🗜 Conversation compacted ({trigger})."
    if isinstance(meta.get("pre_tokens"), (int, float)) and isinstance(meta.get("post_tokens"), (int, float)):
        note += f" {tokens(meta['pre_tokens'])} → {tokens(meta['post_tokens'])} tokens."
    return note + " Claude now works from a summary of what came before."


def breakdown(usage: dict[str, Any], cost_line: str = "") -> str:
    """The `!context` reply: how full, when it compacts, and what takes the room."""
    pct = percent(usage)
    head = f"**Context: {pct if pct is not None else '?'}% used**"
    head += f" ({tokens(usage.get('totalTokens'))} of {tokens(usage.get('maxTokens'))} tokens"
    head += f", {usage['model']})" if usage.get("model") else ")"
    at = compact_at(usage)
    head += f". Auto-compact at {at}%." if at is not None else ". Auto-compact is off."
    lines = [head]
    cats = [c for c in usage.get("categories") or [] if isinstance(c, dict) and c.get("kind") == "used"
            and isinstance(c.get("tokens"), (int, float)) and c["tokens"] > 0]
    for c in sorted(cats, key=lambda c: -c["tokens"]):
        lines.append(f"- {c.get('name') or c.get('id') or '?'}: {tokens(c['tokens'])}")
    if cost_line:
        lines.append(cost_line)
    lines.append("`/compact` compacts now. Add a hint to say what to keep, like `/compact keep the test plan`.")
    return "\n".join(lines)
