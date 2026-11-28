"""Matrix polls, both ways, as plain data (no Matrix code here, so core.py stays free of it).

A poll you post in a chat is handed to Claude as a message asking it to answer with only the number of its
choice. When its reply is that, the bridge votes in your poll (``m.poll.response``, and the unstable
``org.matrix.msc3381.poll.response`` when your app sent the unstable kind of poll). A reason after the number
comes as a short reply to the poll; a reply that isn't a valid choice comes as a reply to the poll instead.

Claude's single-choice questions (AskUserQuestion) also come as a poll you can vote in (``question_polls``).
A vote there answers the question as a tapped number would.

Both the stable events (``m.poll.start``, Matrix 1.7 on) and the unstable ones from MSC3381
(``org.matrix.msc3381.poll.start``), which Element and Element X send, are read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

START = ("m.poll.start", "org.matrix.msc3381.poll.start")
RESPONSE = ("m.poll.response", "org.matrix.msc3381.poll.response")
END = ("m.poll.end", "org.matrix.msc3381.poll.end")
MAX_ANSWERS = 20  # as MSC3381 allows
# Events from your apps that come often and say nothing to Claude: read quietly (prefixes)
QUIET = ("m.beacon", "org.matrix.msc3672.beacon", "m.key.verification.")
# Call rings (MatrixRTC, which Element X uses): a read receipt and the "can't take calls" note
RINGS = ("m.call.notify", "m.rtc.notification", "org.matrix.msc4075.")
TEXT_MAX = 500


@dataclass
class Poll:
    event_id: str
    question: str
    answers: list[tuple[str, str]] = field(default_factory=list)  # (answer ID, text)
    max_selections: int = 1
    unstable: bool = False  # sent as org.matrix.msc3381.poll.start: votes go in that form too
    message: str = ""  # what Claude was sent for it
    taken: bool = False  # the CLI echoed that message: its next text is the vote


def _clean(text: Any) -> str:
    text = text if isinstance(text, str) else ""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text).strip()[:TEXT_MAX]


def _text(obj: Any) -> str:
    """The plain text of an extensible-events text block, in any of its forms."""
    if not isinstance(obj, dict):
        return ""
    for key in ("org.matrix.msc1767.text", "m.text", "body"):
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return _clean(value)
        if isinstance(value, list):
            blocks = [v for v in value if isinstance(v, dict) and isinstance(v.get("body"), str) and v["body"].strip()]
            plain = [v["body"] for v in blocks if v.get("mimetype", "text/plain") == "text/plain"]
            plain = plain or [v["body"] for v in blocks]
            if plain:
                return _clean(plain[0])
    return ""


def parse_start(kind: str, content: Any, event_id: str = "") -> Poll | None:
    """A poll start event's content, or None when it isn't a readable poll."""
    if kind not in START or not isinstance(content, dict):
        return None
    unstable = kind == START[1]
    body = content.get(START[1] if unstable else "m.poll")
    if not isinstance(body, dict):
        return None
    question = _text(body.get("question"))
    answers = []
    raw = body.get("answers")
    for a in raw if isinstance(raw, list) else []:
        if not isinstance(a, dict):
            continue
        aid = a.get("id") if unstable else a.get("m.id")
        if not isinstance(aid, str) or not aid:
            aid = a.get("id") or a.get("m.id")
        text = _text(a)
        if isinstance(aid, str) and aid and text and aid[:100] not in {x for x, _ in answers}:
            answers.append((aid[:100], text))
    answers = answers[:MAX_ANSWERS]
    if not question or len(answers) < 1:
        return None
    most = body.get("max_selections")
    most = most if isinstance(most, int) and not isinstance(most, bool) else 1
    return Poll(event_id=event_id, question=question, answers=answers,
                max_selections=max(1, min(most, len(answers))), unstable=unstable)


def parse_response(kind: str, content: Any) -> tuple[str, list[str]] | None:
    """(the poll's event ID, the answer IDs picked) from a poll response, or None."""
    if kind not in RESPONSE or not isinstance(content, dict):
        return None
    relates = content.get("m.relates_to")
    target = relates.get("event_id") if isinstance(relates, dict) else None
    if not isinstance(target, str) or not target:
        return None
    if kind == RESPONSE[1]:
        inner = content.get(RESPONSE[1])
        picked = inner.get("answers") if isinstance(inner, dict) else None
    else:
        picked = content.get("m.selections")
    if not isinstance(picked, list):
        return None
    picked = picked[:MAX_ANSWERS]
    return target, [p for p in picked if isinstance(p, str)]


def for_claude(poll: Poll) -> str:
    """The poll as a message to Claude, asking for a vote it can be read from."""
    many = f" (up to {poll.max_selections} numbers, separated by commas)" if poll.max_selections > 1 else ""
    lines = ["[The user posted a poll in this chat. Vote in it by putting your pick on a line of its own, like "
             f"`Poll: 2`{many}. A short reason may follow on that line after a dash. If you can't pick, say so in "
             "words instead.]",
             "", f"Poll: {poll.question}"]
    lines += [f"{n}. {text}" for n, (_, text) in enumerate(poll.answers, 1)]
    lines.append("(One answer)" if poll.max_selections == 1 else f"(Up to {poll.max_selections} answers)")
    return "\n".join(lines)


@dataclass
class Vote:
    picks: list[int]  # 1-based
    reason: str = ""  # goes as a short reply to the poll
    rest: str = ""  # the rest of Claude's text, when the vote was found inside it: posted as a normal message


# Words that may come before the number: "Poll: 2", "I vote 2", "I'll go with 2", "My pick is 2", "Option 2"
_LEAD = (r"(?:poll\s*[:#-]?|i\s*(?:'ll|’ll|\s+will|\s+would)?\s*(?:vote(?:\s+for)?|pick|choose|go\s+(?:with|for))"
         r"|my\s+(?:vote|pick|answer|choice)\s+(?:is|are)\s*:?|(?:vote|answer|option|choice|pick)s?\s*[:#]?)")
_NUMS = r"#?\d{1,2}(?:\s*(?:,|and|&|\+)\s*#?\d{1,2})*"
_PICK = re.compile(rf"\W{{0,4}}?(?:{_LEAD}\s*)?\**\s*({_NUMS})(?![\d.,]\d)\s*\**\s*(.*)", re.I | re.S)
_SEP = r"^[.):,;\-\u2013\u2014(]"


def _strip_name(text: str, names: list[str]) -> str:
    """Take the chosen answers' own names off the front ("Blue", "(Blue)", "**Blue**"), as whole words. A bare
    name only when punctuation or the end follows, so "Mars is a planet" stays a sentence."""
    for name in names:
        for shown in (f"({name})", f"**{name}**", name):
            if not text.casefold().startswith(shown.casefold()):
                continue
            after = text[len(shown):]
            if shown == name and after and not re.match(r"[,.:;)\-\u2013\u2014*]", after):
                continue
            return after.lstrip(" ,.:;-\u2013\u2014*)")
    return text


def parse_vote(text: str, poll: Poll) -> tuple[list[int], str] | None:
    """Claude's reply as a vote: (the 1-based choices, a reason or ""), or None when it isn't a valid one.

    The first line must be the pick: the number(s), perhaps after "Poll:", "I vote" and the like. After them
    only the answers' own names, or a reason set off by a dash, colon, comma, bracket or "because" counts, so a
    sentence ("3 files changed"), a numbered list ("1. I ran the tests") or "2.5 stars" is not a vote."""
    lines = text.strip().splitlines()
    if not lines:
        return None
    m = _PICK.fullmatch(lines[0].strip())
    if m is None:
        return None
    picks = [int(n) for n in re.findall(r"\d+", m[1])]
    if not picks or len(set(picks)) != len(picks) or not all(1 <= n <= len(poll.answers) for n in picks):
        return None
    if len(picks) > poll.max_selections:
        return None
    names = [poll.answers[n - 1][1] for n in picks]
    tail = m[2].strip()
    reason = ""
    if tail:
        cut = re.sub(r"^[.):,;\-\u2013\u2014\s]+", "", tail).strip()
        after = _strip_name(cut, names) if cut else ""
        named = after != cut  # the answer's name came after the number
        if not after.strip(" .*"):
            reason = ""  # only the name: "2. Blue", "**2** - No", "Option 2: No."
        elif named or re.match(_SEP, tail) and not tail.startswith("."):
            reason = after.strip("* ")
        elif re.match(r"(?i)because\b", tail):
            reason = tail
        else:
            return None  # "1. I ran the tests", "3 files changed"
    rest = "\n".join(lines[1:]).strip()
    return picks, "\n".join(part for part in (reason, rest) if part).strip()


_INSIDE = re.compile(rf"(?:(?:on|for|in)\s+(?:your|the|this)\s+poll\s*[:,]?\s*)?(?<![\w])(?={_LEAD}\s*\**\s*#?\d)", re.I)


def find_vote(text: str, poll: Poll) -> Vote | None:
    """Claude's vote in its reply: the reply itself (see parse_vote), or a line inside a longer reply that
    clearly gives it ("Poll: 2", or "... On your poll: I'll go with **2. Blue**"). The rest of the text then
    goes out as a normal message."""
    whole = parse_vote(text, poll)
    if whole is not None:
        return Vote(whole[0], whole[1])
    lines = text.strip().splitlines()
    for i, line in enumerate(lines):
        for m in _INSIDE.finditer(line):
            got = parse_vote(line[m.end():].strip() if m.end() > m.start() else line[m.start():], poll)
            if got is None:
                got = parse_vote(line[m.start():].lstrip(), poll)
            if got is None:
                continue
            before = line[: m.start()].rstrip()
            rest = "\n".join([*lines[:i], *([before] if before else []), *lines[i + 1:]]).strip()
            return Vote(got[0], got[1], rest)
    return None
