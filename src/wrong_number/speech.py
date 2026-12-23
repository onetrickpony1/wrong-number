"""Spoken replies: text to a voice message, on this computer.

Part of the ``voice`` extra. Kokoro voices (like ``bf_alice``, the default) sound
the most natural; Piper voices (like ``en_GB-jenny_dioco-medium``) are lighter and
faster. The voice model (about 90 MB for Kokoro, 60 MB for Piper) is downloaded on
first use and unloaded again after a quiet spell.
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
import time
import unicodedata
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_VOICE = "bf_alice"
FALLBACK_VOICE = "en_GB-jenny_dioco-medium"  # when Kokoro can't be installed, such as on Python 3.14
PIPER_VOICES_REVISION = "5ec43b186ef915a195d3ddbcfd9916e76c503c3f"
KOKORO_REPO = "onnx-community/Kokoro-82M-v1.0-ONNX"
KOKORO_REVISION = "1939ad2a8e416c0acfeecc08a694d14ef25f2231"
KOKORO_MODEL = "onnx/model_quantized.onnx"  # 8-bit: 92 MB, sounds the same as the full 325 MB model
MAX_SPOKEN = 1500  # characters; longer replies are cut, and the text is in the chat anyway
MAX_READ = 20000  # characters of a reply looked at, and of one line, so odd text can't keep the cleaning busy
MAX_LINE = 2000
SENTENCE_PAUSE = 0.4  # seconds of silence after each sentence, list item and heading
PARAGRAPH_PAUSE = 0.8  # and after each paragraph
CLAUSE_PAUSE = 0.3  # and at a semicolon or a colon inside a sentence: the voices themselves run on over those
PIPER_LENGTH_SCALE = 1.1  # Piper reads at about 165 words a minute by itself, too fast to follow
KOKORO_SPEED = 1.1  # about 150 words a minute, sentence by sentence
_KOKORO_VOICE = re.compile(r"[a-z][fm]_[a-z]+")
_KOKORO_LANGUAGES = {"a": "en-us", "b": "en-gb"}  # replies are cleaned for English, so English voices only

# Words a voice reads badly, or not at all, and what to say instead
_SAYINGS = [  # pattern, words, and whether the case matters
    (r"\be\.\s?g\.(?=\W|$)", "for example", False),
    (r"\bi\.\s?e\.(?=\W|$)", "that is", False),
    (r"\b[Ee]tc\.(?=\s+[A-Z]|\s*$)", "and so on.", True),  # it often ends the sentence
    (r"\betc\.(?=\W|$)", "and so on", False),
    (r"\b(Mr|Mrs|Ms|Dr|St|Prof|Jr|Sr)\.(?=\s)", r"\1", True),  # not a sentence end
    (r"\b(?:[A-Z]\.){2,}(?=\s+[a-z])", lambda m: m.group(0).replace(".", ""), True),  # U.S. policy
    (r"\bvs\.?(?=\s)", "versus", True),  # not VS Code
    (r"\band/or\b", "and or", False),
    (r"\bw/o\b", "without", False),
    (r"\bw/(?=\s)", "with", False),
    (r"\bOK\b", "okay", True),
    (r"\bPR\b", "pull request", True),
    (r"\bPRs\b", "pull requests", True),
    (r"\bapprox\.(?=\W|$)", "about", False),
    (r"\bincl\.(?=\W|$)", "including", False),
    (r"\bexcl\.(?=\W|$)", "excluding", False),
]
_SYMBOLS = {  # in order: the longer ones first
    "→": " to ", "⇒": " to ", "->": " to ", "=>": " to ", "←": " from ", "<-": " from ",
    "↔": " and ", "≈": " about ", "~": " about ", "≥": " at least ", ">=": " at least ",
    "≤": " at most ", "<=": " at most ", "≠": " is not ", "!=": " is not ", "==": " equals ", "×": " times ",
    "&": " and ", "+": " plus ", "=": " equals ", "…": ".", " · ": "; ", " • ": "; ", "—": ", ", "–": ", ", "%": " percent",
    "°C": " degrees Celsius", "°F": " degrees Fahrenheit", "°": " degrees", "©": " copyright ", "™": "", "®": "",
    "✓": " done, ", "✔": " done, ", "✅": " done, ", "✗": " failed, ", "✘": " failed, ", "❌": " failed, ",
}
_UNITS = {
    "KB": "kilobytes", "MB": "megabytes", "GB": "gigabytes", "TB": "terabytes",
    "KiB": "kilobytes", "MiB": "megabytes", "GiB": "gigabytes", "TiB": "terabytes",
    "ms": "milliseconds", "s": "seconds", "sec": "seconds", "min": "minutes", "h": "hours", "hrs": "hours",
    "km": "kilometres", "m": "metres", "cm": "centimetres", "mm": "millimetres", "kg": "kilograms",
    "x": "times", "fps": "frames a second", "Hz": "hertz", "kHz": "kilohertz", "MHz": "megahertz",
    "GHz": "gigahertz", "W": "watts", "kW": "kilowatts", "V": "volts", "px": "pixels",
}
# /etc/hosts, ~/.config, ./run.sh, or a relative path ending in a file name: tests/test_load.py
_PATH = re.compile(
    r"(?<![\w/])(?:~|\.{1,2})?(?:/[\w.@-]+)+/?"  # /etc/hosts, ~/.config
    r"|\b[A-Za-z]:(?:\\[\w.@-]+)+"  # C:\Users\me
    r"|(?<![\w/~.])[\w.@-]+(?:/[\w.@-]+)*/[\w@-]*\.[A-Za-z]\w*"  # tests/test_load.py
)
_UNIT_NAMES = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_UNIT = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)*)(\s?)(" + _UNIT_NAMES + r")\b")
_DURATION = re.compile(r"\b(?:(\d+)\s?h\s?)?(\d+)\s?m(?:in)?\b(?:\s?(\d+(?:\.\d+)?)\s?s\b)?")


# 45m can be minutes, metres or millions. These say which it is; without them it stays as written, and only a spaced
# "10 m" is metres by itself, except after a word that goes with both ("in 10 m")
_ABOUT = (r"(?:\s+(?:about|around|roughly|only|just|over|under|nearly|almost|another|at least|at most|up to|less than|"
          r"more than))*\s+(?:\d+(?:\.\d+)?\s?m?(?:\s+to\s+|\s?-\s?))?$")
_TOOK = re.compile(r"\b(?:(?:took|takes?|taken|taking)(?:\s+(?:me|you|him|her|it|us|them))?|lasts|lasted|lasting|"
                   rf"(?:waits?|waited|waiting|sleeps?|slept)(?:\s+for)?){_ABOUT}", re.IGNORECASE)
_FOR = re.compile(rf"\b(?:in|for|after|within|every|last|next|first|spent|spend|lost|raised){_ABOUT}", re.IGNORECASE)
_OF_TIME = re.compile(r"\s+(?:ago|timeout|meeting|nap)\b", re.IGNORECASE)
_OF_LENGTH = re.compile(r"/(?:s|h|min)\b|\s+(?:high|tall|wide|deep|thick|cable|rope|hose|sprint)\b|"
                        r"\s*(?:x|times|by)\s*\d+(?:\.\d+)?\s?m\b", re.IGNORECASE)
_BY_LENGTH = re.compile(r"\d\s?m\s*(?:x|times|by)\s*$")


_JOINERS = "\ufe0f\u200d\u20e3"  # emoji variation marks, joiners, and the keycap around 1️⃣


def _say_path(path: str) -> str:
    """A path in words: ~/.config/wrong-number/config.toml is "home slash, wrong-number slash config.toml"."""
    parts = [p for p in re.split(r"[/\\]+", path) if p]
    if path.startswith("~"):
        parts = ["home"] + [p for p in parts if p != "~"]
    parts = [p.lstrip(".") for p in parts if p.lstrip(".")]
    if re.fullmatch(r"[A-Za-z]:", parts[0] if parts else ""):
        parts[0] = parts[0][0] + " drive"
    if len(parts) > 3:  # where it starts and the last two names; the rest is in the chat
        return f"{parts[0]} slash, {' slash '.join(parts[-2:])}"
    return " slash ".join(parts)


def _say_code(code: str) -> str:
    """How to read inline code: a name or a path in words, anything longer is left to the chat."""
    code = code.strip()
    if not code:
        return ""
    if code in ("/", "\\"):
        return "slash" if code == "/" else "backslash"
    if re.fullmatch(r"(?:~|\.{1,2}|[A-Za-z]:)?[\\/]?[\w.@~-]+(?:[\\/][\w.@~ -]*)+", code) and code.count(" ") < 2:
        return re.sub(r"_+", " ", _say_path(code))
    if len(code) > 40 or code.count(" ") > 3:
        return "the command in the chat"
    code = re.sub(r"%(\w+)%", r"\1", code)  # %LOCALAPPDATA%
    code = re.sub(r"\(\)$", "", code)  # parse_sections() is read as a name
    code = re.sub(r"(^|\s)-{1,2}(?=\w)", r"\1", code)  # --user: the flag's name
    code = re.sub(r"[\"'`\[\](){}]+", " ", code)  # pip install -e ".[test]"
    code = re.sub(r"(^|\s)\.(?=\s|$)", r"\1", code)
    if re.search(r"[/\\]", code):
        code = " ".join(_say_path(w) if re.search(r"[/\\]", w) else w for w in code.split())
    return re.sub(r"\s+", " ", re.sub(r"_+", " ", code)).strip()


_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
_PER = {"s": "second", "sec": "second", "ms": "millisecond", "min": "minute", "h": "hour", "hr": "hour",
        "day": "day", "d": "day", "week": "week", "month": "month", "year": "year", "yr": "year"}
_PER_UNIT = re.compile(r"/(" + "|".join(sorted(map(re.escape, _PER), key=len, reverse=True)) + r")\b")


_DAYS = {"mon": "Monday", "tue": "Tuesday", "tues": "Tuesday", "wed": "Wednesday", "weds": "Wednesday",
         "thu": "Thursday", "thur": "Thursday", "thurs": "Thursday", "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}
_DAY = r"(?:Mon|Tues?|Weds?|Thu(?:rs?)?|Fri|Sat|Sun)"
_SHORT_MONTHS = {m[:3].lower(): m for m in _MONTHS} | {"sept": "September"}
_MONTH = r"(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)"
# Jan and Mar are names and words as well: months beside a number, a day or a word that goes with a time
_SHORT_MONTH = re.compile(rf"(?<=\d )({_MONTH})\b\.?|\b({_MONTH})\b\.?(?=\s+\d)|"
                          rf"(?i:\b(in|since|until|till|early|late|mid|next|last|this|every)([\s-]))({_MONTH})\b\.?")
# Sat and Sun are words too ("the Sun is up", "Sat down", "Sun's out"): days only where what follows goes with a day
_ANY_DAY = rf"(?:{_DAY}|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day)"
_SHORT_DAY = re.compile(
    rf"\b(?:(Mon|Tues?|Weds?|Thu(?:rs?)?|Fri)|(?<!\b[Tt]he )(Sat|Sun)(?=\W*$|/{_ANY_DAY}\b|[^\w\s](?![^\W\d])|"
    rf"\s+(?:\W|\d|(?:{_MONTH}|{'|'.join(_MONTHS)}|AM|PM|morning|afternoon|evening|night)\b|only\W*$|"
    rf"(?:at|from|until|till)\s+(?:\d|noon|midnight)|(?:and|or|to)\s+(?:\d|{_ANY_DAY}\b))))\b\.?(?!\w)")
_DAY_OF_MONTH = re.compile(rf"\b([1-9]|[12]\d|3[01]) ({'|'.join(_MONTHS)})\b")
_MONEY = {"€": ("euro", "euros"), "EUR": ("euro", "euros"), "£": ("pound", "pounds"), "GBP": ("pound", "pounds"),
          "$": ("dollar", "dollars"), "USD": ("dollar", "dollars")}
_MONEY["US$"] = _MONEY["$"]
_SIZES = {"k": "thousand", "m": "million", "mn": "million", "mln": "million", "b": "billion", "bn": "billion",
          "t": "trillion", "tn": "trillion"}
_TIMES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
_CURRENCY = r"(?:(?:US)?\$|[€£]|EUR|GBP|USD)"
_NUMBER = r"\d+(?:[.,]\d+)*"
# €5m, $3 million. A lone letter after a space is a size only when it is an m: "$5 b" may be anything
_SIZE = r"(?:\s?(?i:thousand|million|billion|trillion|mln|mn|bn|tn)\b|\s[mM]\b(?![-&'’])|[kKmMbBT]\b)"
_NO_MORE = rf"(?![\d.,]*\d|\w|\s?[-–]\s?\d|{_SIZE}|\s?[kKmMbB]n?\b)"  # the number goes on, or is about something else
# The minus of -$20, not the dash of $10-$20
_AMOUNT = re.compile(rf"(?:(?<![\w€£$%)\]])(?<![\d€£$]\s)(-))?(?<!\w)(?!(?<=\d\s){_CURRENCY}\s)"
                     rf"({_CURRENCY})\s?({_NUMBER})({_SIZE})?{_NO_MORE}|"
                     rf"(?<![\d.,€£$])({_NUMBER})({_SIZE})?({_CURRENCY}(?!\w)|\s{_CURRENCY}(?!\w|\s\d))")
_PRICES = re.compile(rf"(?<![\w.,/€£$-])({_CURRENCY}\s?)?({_NUMBER})({_SIZE})?(\s?{_CURRENCY})?[-–]"
                     rf"({_CURRENCY}\s?)?({_NUMBER})({_SIZE})?(\s?{_CURRENCY}(?!\w))?"
                     rf"{_NO_MORE}(?!\s?[%€£$]|[-–]\s?[€£$]|/\d|\s*=)")


def _say_days(t: str) -> str:
    """Fri 25 Dec is Friday 25th of December, and Mon-Fri is Monday to Friday."""
    t = re.sub(rf"\b({_DAY})\s?[-–]\s?({_DAY})\b", lambda m: f"{_DAYS[m[1].lower()]} to {_DAYS[m[2].lower()]}", t)
    t = _SHORT_DAY.sub(lambda m: _DAYS[(m[1] or m[2]).lower()] + _stop(m), t)
    t = re.sub(rf"\b({_MONTH})\s?[-–]\s?({_MONTH})\b",
               lambda m: f"{_SHORT_MONTHS[m[1].lower()]} to {_SHORT_MONTHS[m[2].lower()]}", t)
    t = _SHORT_MONTH.sub(lambda m: (m[3] + m[4] if m[3] else "") + _SHORT_MONTHS[(m[1] or m[2] or m[5]).lower()]
                         + _stop(m), t)
    return _DAY_OF_MONTH.sub(lambda m: f"{_nth(int(m[1]))} of {m[2]}", t)


def _stop(m: re.Match) -> str:
    """The full stop after a short name: kept when it ends the sentence, not when it only marks the name as short."""
    return "." if m.group(0).endswith(".") and re.match(r"\s*$|\s+[A-Z]", m.string[m.end():]) else ""


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 < n < 14 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _size(text: str | None) -> str:
    """The m of €5m as "million"."""
    word = (text or "").strip().lower()
    return _SIZES.get(word, word)


def _plain_number(number: str, size: str) -> str:
    """An amount's number as 1234.05, or "" when it can be read in two ways (1.234 is a thousand or one and a bit)."""
    if size and re.fullmatch(r"\d+,\d\d?", number):
        number = number.replace(",", ".")  # €5,5m
    if re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)" + (r"(?:\.\d+)?" if size else r"(?:\.\d\d)?"), number):
        return number.replace(",", "")
    return ""


def _one_amount(number: str, size: str, currency: str) -> str:
    """EUR 43.20 as "43 euros 20", the way it is said at a till, and €5m as "5 million euros"."""
    plain = _plain_number(number, size)
    one, many = _MONEY[currency]
    if not plain:
        return ""
    if size:
        return f"{number if re.search(r',[0-9]{3}', number) else plain} {size} {many}"
    whole, _, cents = plain.partition(".")
    if cents in ("", "00"):
        return f"{whole} {one if whole == '1' else many}"
    small = "pence" if one == "pound" else "cent" if cents == "01" else "cents"
    if int(whole) == 0:
        return f"{int(cents)} {small}"
    return f"{whole} {one if whole == '1' else many} " + (cents if cents[0] != "0" else f"and {int(cents)} {small}")


def _say_money(m: re.Match) -> str:
    currency, number, size = (m[2], m[3], m[4]) if m[2] else (m[7].strip(), m[5], m[6])
    said = _one_amount(number, _size(size), currency)
    return ("minus " if m[1] else "") + said if said else m.group(0)


def _say_prices(m: re.Match) -> str:
    """$10-$20 as "10 to 20 dollars". Only from low to high in one currency: $20-$10 may be a sum."""
    before, first, first_size, after, before2, second, second_size, after2 = (x and x.strip() for x in m.groups())
    names = {_MONEY[x] for x in (before, after, before2, after2) if x}
    small, big = _size(first_size), _size(second_size)
    a, b = _plain_number(first, small or big), _plain_number(second, big)
    if not (before or after) or len(names) != 1 or not a or not b or (small and not big):
        return m.group(0)
    if float(a) * _TIMES.get(small, 1) >= float(b) * _TIMES.get(big, 1):
        return m.group(0)
    if big:
        return f"{a}{' ' + small if small and small != big else ''} to {b} {big} {names.pop()[1]}"
    if "." in a or "." in b:
        currency = before or after
        return f"{_one_amount(first, '', currency)} to {_one_amount(second, '', currency)}"
    return f"{a} to {b} {names.pop()[1]}"


def _say_date(m: re.Match) -> str:
    """28/11/2026 as 28 November 2026; month first only when the day can't be first."""
    a, b, year = int(m.group(1)), int(m.group(2)), m.group(3)
    day, month = (a, b) if b <= 12 else (b, a)
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return m.group(0).replace("/", " ")
    return f"{day} {_MONTHS[month - 1]} {year}"


_DAY_AND_DATE = re.compile(r"\b((?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,?\s+)(\d{1,2})/(\d{1,2})\b(?!/)")


def _say_day_and_date(m: re.Match) -> str:
    """Friday 25/12 as Friday 25th of December. Friday 5/6 can be June, May or a count: "5 slash 6"."""
    day, month = int(m[2]), int(m[3])
    if 12 < day <= (29 if month == 2 else 30 if month in (4, 6, 9, 11) else 31) and 1 <= month <= 12:
        return f"{m[1]}{_nth(day)} of {_MONTHS[month - 1]}"
    if 1 <= min(day, month) <= 12 and max(day, month) <= 31:
        return f"{m[1]}{m[2]} slash {m[3]}"
    return m.group(0)


def _say_slashes(t: str) -> str:
    """A slash is "or" between words, but a date, a count, a rate or N/A between other things."""
    t = re.sub(r"\bN/A\b", "not applicable", t, flags=re.IGNORECASE)
    t = re.sub(r"\b24/7\b", "24 7", t)
    t = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b", _say_date, t)
    t = _DAY_AND_DATE.sub(_say_day_and_date, t)
    t = re.sub(r"\b(1[3-9]|2\d|3[01])/([1-9]|1[0-2])\b", r"\1 slash \2", t)  # a date, or 16/9
    t = re.sub(r"\b(\d+)/(\d+)\b", r"\1 out of \2", t)
    t = _PER_UNIT.sub(lambda m: f" per {_PER[m.group(1)]}", t)
    return re.sub(r"(?<=[A-Za-z])/(?=[A-Za-z])", " or ", t)


def _count(number: str, word: str) -> str:
    """1 metre and 2 metres, or "" without a word."""
    return f"{number} {word[:-1] if number == '1' and word.endswith('s') else word}" if word else ""


def _say_unit(m: re.Match) -> str:
    number, space, unit = m.groups()
    before = m.string[max(0, m.start() - 4) : m.start()].lower()
    decade = not space and unit == "s" and (
        re.fullmatch(r"1\d\d0|20\d0", number) or (re.fullmatch(r"\d0", number) and before.endswith(("the ", "'")))
    )
    if decade or before.endswith(("€", "£", "$")):  # the 1990s, the 90s; $5mm isn't a length
        return m.group(0)
    return _count(number, _minutes_or_metres(m) if unit == "m" else _UNITS[unit]) or m.group(0)


def _minutes_or_metres(m: re.Match) -> str:
    """What the m of 45m stands for, or "" when the words around it don't say."""
    before, after = m.string[max(0, m.start() - 80) : m.start()], m.string[m.end() :]
    if _OF_LENGTH.match(after) or _BY_LENGTH.search(before):
        return "metres"
    if _OF_TIME.match(after):
        return "minutes"
    if _TOOK.search(before):  # but not "took 10m of rope", or "took 45m at the box office"
        return "" if re.match(r"\s+(?:of|at|from)\b", after) else "minutes"
    return "metres" if m.group(2) and not _FOR.search(before) else ""


def _say_duration(m: re.Match) -> str:
    """1h 30m and 2m 13s: an m beside hours or seconds is minutes, not metres."""
    hours, minutes, seconds = m.groups()
    if [hours, minutes, seconds].count(None) > 1:
        return m.group(0)
    parts = [_count(n, w) for n, w in ((hours, "hours"), (minutes, "minutes"), (seconds, "seconds")) if n]
    return " ".join(parts)


def _say_time(m: re.Match) -> str:
    hours, minutes = int(m.group(1)), m.group(2)
    if minutes == "00":
        if hours == 0:
            return "midnight"
        return f"{hours} o'clock" if hours <= 12 else f"{hours} hundred"
    return f"{hours} {minutes}" if not minutes.startswith("0") else f"{hours} oh {minutes[1]}"


def _say_line(t: str) -> str:
    """One line of plain text, cleaned of what reads badly aloud."""
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"(?:https?|s3|ftp)://[^\s`]+", "a link", t)
    t = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", lambda m: _say_code(m.group(2)), t)  # `x`, ``x`` or ```x```
    t = re.sub(r"``+", "", t)
    t = re.sub(r"(\*\*|__|\*|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", t)
    t = re.sub(r"(?<![\w/])_(?=\S)(.+?)(?<=\S)_(?!\w)", r"\1", t)
    t = re.sub(r"(?<!\w)([A-G])#(?![\w#])", r"\1 sharp", t)  # C# and F#
    # A bare path reads like inline code: tests/test_load.py, ~/.config, /etc/hosts
    t = _PATH.sub(lambda m: _say_code(m.group(0)), t)
    t = _say_days(t)
    t = _PRICES.sub(_say_prices, t)
    t = _AMOUNT.sub(_say_money, t)
    t = re.sub(r"(?<=\d:\d\d)\s?-\s?(?=\d?\d:\d\d)", " to ", t)  # 09:00-17:30
    t = re.sub(r"(?<=\d)–(?=\d)", " to ", t)  # 10–20; a spaced dash is a pause, below
    t = re.sub(r"\babout\s*~\s*", "about ", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\S)>(?=\s*\d)|(?<=\s)>(?=\s)", " more than ", t)
    t = re.sub(r"(?<!\S)<(?=\s*\d)|(?<=\s)<(?=\s)", " less than ", t)
    for symbol, words in _SYMBOLS.items():
        t = t.replace(symbol, words)
    # Emoji and other pictures say nothing useful, or their long names, but they often end a phrase
    t = "".join(", " if unicodedata.category(c) in ("So", "Cs", "Co") else c for c in t if c not in _JOINERS)
    for pattern, words, case in _SAYINGS:
        t = re.sub(pattern, words, t, flags=0 if case else re.IGNORECASE)
    t = re.sub(r"(?<![\d.:])\b([01]?\d|2[0-3]):([0-5]\d)\b(?![.:]?\d)", _say_time, t)  # not 10.0.0.1:22
    t = re.sub(r"#(\d+)", r"number \1", t)
    t = _DURATION.sub(_say_duration, t)
    t = _UNIT.sub(_say_unit, t)
    t = _say_slashes(t)
    t = re.sub(r"[*_|<>#\\^{}\[\]]", " ", t)
    t = re.sub(r"\b(done|failed)\W+\1\b", r"\1", t, flags=re.IGNORECASE)  # all done ✅
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", t)
    t = re.sub(r",(?=\s*[.!?])", "", t)
    return re.sub(r"\s+", " ", t).strip(" ,;")


def _sentence(line: str) -> str:
    """A line read as a sentence of its own, so a list or a heading isn't read in one breath."""
    line = line.rstrip(" ,;-")
    if not line:
        return ""
    if line.endswith(":"):
        return line[:-1] + "."
    if line[-1] not in ".!?":
        return line + "."
    return line


_TABLE_RULE = re.compile(r"\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?")
_LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")


def _fence_start(line: str) -> str:
    """The run of backticks or tildes that opens a code fence on this line, or "" (any length of 3 or more). With
    another backtick further on, a run of backticks is inline code, as in Markdown."""
    m = re.match(r"(`{3,})[^`]*$|(~{3,})", line.strip())
    return (m[1] or m[2]) if m else ""


def _fence_ends(line: str, fence: str) -> bool:
    """A line made only of at least as many of the same fence character."""
    return bool(re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), line.strip()))


def _indent(line: str) -> int:
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _code_indents(lines: list[str]) -> list[int]:
    """For each line, how far it must be indented to be code: four spaces, or under a list item four more than the
    item's own text. With less it is a paragraph of that item."""
    needs, out = 4, []
    for n, line in enumerate(lines):
        out.append(needs)
        item = re.match(rf"{_LIST_ITEM.pattern}(?: {{0,3}}(?=\S))?", line.expandtabs(4))
        if item:
            needs = len(item.group()) + 4
        elif line.strip() and not line[0].isspace() and (n == 0 or not lines[n - 1].strip()):
            needs = 4  # a paragraph that isn't indented ends the list
    return out


def _indented_code(lines: list[str], i: int, needs: int) -> bool:
    """A block indented by ``needs`` spaces after a blank line is code, unless it is a list."""
    if _indent(lines[i]) < needs or not lines[i].strip() or _LIST_ITEM.match(lines[i]):
        return False
    return i == 0 or not lines[i - 1].strip()


def _table(rows: list[str]) -> list[str]:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    cells = [r for r in cells if not all(re.fullmatch(r":?-+:?", c) or not c for c in r)]
    if len(cells) < 2 or len(cells) > 7:
        return ["There's a table in the chat."]
    head, body = cells[0], cells[1:]
    out = []
    for row in body:
        parts = [row[0]] + [f"{h} {c}" if h else c for h, c in zip(head[1:], row[1:])]
        out.append(_sentence(", ".join(_say_line(p) for p in parts if p)))
    return out


def speakable(markdown_text: str) -> str:
    """Turn a markdown reply into text that reads well aloud.

    Each line, list item and heading becomes a sentence, code blocks and big tables are
    left to the chat, and symbols, units and names are put in words. Paragraphs come
    back separated by a blank line, so the voice can pause longer between them.
    """
    paragraphs: list[list[str]] = [[]]

    def new_paragraph():
        if paragraphs[-1]:
            paragraphs.append([])

    cut = len(markdown_text) > MAX_READ or any(len(line) > MAX_LINE for line in markdown_text[:MAX_READ].split("\n"))
    lines = [line[:MAX_LINE] for line in markdown_text[:MAX_READ].replace("\r\n", "\n").split("\n")]
    code_indents = _code_indents(lines)
    said = 0
    i = 0
    while i < len(lines) and said <= MAX_SPOKEN:
        line = lines[i].strip()
        next_line = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if _fence_start(line):
            fence = _fence_start(line)
            i += 1
            while i < len(lines) and not _fence_ends(lines[i], fence):
                i += 1
            new_paragraph()
            paragraphs[-1].append("There's some code in the chat.")
            new_paragraph()
        elif _indented_code(lines, i, code_indents[i]):
            needs = code_indents[i]
            while i < len(lines) and (_indent(lines[i]) >= needs or not lines[i].strip()):
                i += 1
            new_paragraph()
            paragraphs[-1].append("There's some code in the chat.")
            new_paragraph()
            continue
        elif line.startswith("|") or ("|" in line and _TABLE_RULE.fullmatch(next_line)):
            rows = []
            while i < len(lines) and "|" in lines[i]:
                rows.append(lines[i])
                i += 1
            new_paragraph()
            paragraphs[-1].extend(_table(rows))
            new_paragraph()
            continue
        elif not line or re.fullmatch(r"[-*_=]{3,}", line):
            new_paragraph()
        else:
            heading = re.match(r"#{1,6}\s+", line)
            line = re.sub(r"^#{1,6}\s+", "", line)
            line = re.sub(r"^>\s?", "", line)
            line = re.sub(r"^[-*+]\s+(\[[ xX]\]\s+)?", "", line)
            numbered = re.match(r"^(\d+)[.)]\s+", line)
            if numbered:
                line = f"{numbered.group(1)}, {line[numbered.end():]}"
            if heading:
                new_paragraph()
            spoken = _sentence(_say_line(line))
            if spoken:
                paragraphs[-1].append(spoken)
                said += len(spoken) + 1
            if heading:
                new_paragraph()
        i += 1
    text = "\n\n".join(" ".join(p) for p in paragraphs if p)
    if not re.search(r"\w", text):
        return ""  # nothing but signs
    if len(text) > MAX_SPOKEN:
        end = max(text.rfind(". ", 0, MAX_SPOKEN), text.rfind("\n\n", 0, MAX_SPOKEN))
        text = text[: end + 1 if end > MAX_SPOKEN // 2 else MAX_SPOKEN].rstrip()
        cut = True
    if cut or i < len(lines):
        text += " The rest is in the chat."
    return text


def sentences(paragraph: str) -> list[str]:
    """Split a paragraph from ``speakable`` at its sentence ends."""
    return [x for x in re.split(r"(?:(?<=[.!?])|(?<=[.!?][\"')]))\s+(?=\S)", paragraph) if x.strip()]


def clauses(sentence: str) -> list[str]:
    """Split a sentence at its semicolons and colons. Each part but the last ends in a comma, so the voice doesn't drop
    as if the sentence were over."""
    parts = [x.strip() for x in re.split(r"[;:]+[\"')]*\s+", sentence) if re.search(r"\w", x)]
    return [p.rstrip(",") + "," for p in parts[:-1]] + parts[-1:]


class Speaker:
    def __init__(self, voice: str = DEFAULT_VOICE, idle_minutes: int = 10):
        self.voice_name = voice or DEFAULT_VOICE
        self.idle_seconds = idle_minutes * 60
        self._voice = None
        self._lock = asyncio.Lock()
        self._last_used = 0.0

    @staticmethod
    def available() -> bool:
        try:
            import av  # noqa: F401
        except ImportError:
            return False
        return _kokoro_installed() or _piper_installed()

    @property
    def engine(self) -> str:
        if _KOKORO_VOICE.fullmatch(self.voice_name):
            if self.voice_name[0] not in _KOKORO_LANGUAGES:
                log.warning("voice %s isn't an English Kokoro voice, using %s instead", self.voice_name, DEFAULT_VOICE)
                self.voice_name = DEFAULT_VOICE
            if _kokoro_installed():
                return "kokoro"
            log.warning("voice %s needs kokoro-onnx, using %s instead", self.voice_name, FALLBACK_VOICE)
            self.voice_name = FALLBACK_VOICE
        return "piper"

    def _load(self):
        """Load the voice, or the default one if that voice doesn't exist (a typo in the settings)."""
        while True:
            try:
                return self._load_voice()
            except Exception as e:
                if not _missing(e) or self.voice_name == FALLBACK_VOICE:
                    raise
                kokoro = self.engine == "kokoro" and self.voice_name != DEFAULT_VOICE
                instead = DEFAULT_VOICE if kokoro else FALLBACK_VOICE
                log.warning("there is no voice %s, using %s instead", self.voice_name, instead)
                self.voice_name = instead

    def _load_voice(self):
        from huggingface_hub import hf_hub_download

        log.info("loading voice %s (downloaded on first use)", self.voice_name)
        if self.engine == "kokoro":
            import numpy as np
            from kokoro_onnx import Kokoro

            for name in ("phonemizer", "kokoro_onnx"):  # they warn about every word they find odd
                logging.getLogger(name).setLevel(logging.ERROR)
            # Pinned to the model repository as it was checked for this release. The voice comes first, so a
            # voice that doesn't exist fails before the big download.
            path = hf_hub_download(KOKORO_REPO, f"voices/{self.voice_name}.bin", revision=KOKORO_REVISION)
            model = hf_hub_download(KOKORO_REPO, KOKORO_MODEL, revision=KOKORO_REVISION)
            style = np.fromfile(path, dtype=np.float32).reshape(-1, 1, 256)
            # kokoro-onnx wants a file with all its voices; one voice in memory is enough
            with tempfile.TemporaryDirectory() as tmp:
                voices = Path(tmp) / "voices.npz"
                np.savez(voices, **{self.voice_name: style})
                kokoro = Kokoro(model, str(voices))
                kokoro.voices.close()
            kokoro.voices = {self.voice_name: style}
            return kokoro
        from piper import PiperVoice

        try:
            lang_region, speaker, quality = self.voice_name.split("-", 2)
        except ValueError:
            raise LookupError(f"not a Piper voice name: {self.voice_name}") from None
        lang = lang_region.split("_")[0]
        base = f"{lang}/{lang_region}/{speaker}/{quality}/{self.voice_name}.onnx"
        model = hf_hub_download("rhasspy/piper-voices", base, revision=PIPER_VOICES_REVISION)
        hf_hub_download("rhasspy/piper-voices", base + ".json", revision=PIPER_VOICES_REVISION)
        return PiperVoice.load(model)

    def _sentence_audio(self, sentence: str):
        """The sentence as float samples, with a pause at each semicolon and colon, and their rate."""
        import numpy as np

        parts, rate = [], 24000
        for clause in clauses(sentence):
            audio, rate = self._clause_audio(clause)
            if len(audio):
                parts += [np.zeros(int(CLAUSE_PAUSE * rate), dtype=np.float32)] * bool(parts) + [audio]
        return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32), rate

    def _clause_audio(self, sentence: str):
        import numpy as np

        if self.engine == "kokoro":
            lang = _KOKORO_LANGUAGES[self.voice_name[0]]
            try:
                audio, rate = self._voice.create(sentence, voice=self.voice_name, speed=KOKORO_SPEED, lang=lang)
            except ValueError:  # nothing in it to say, such as a lone symbol
                return np.zeros(0, dtype=np.float32), 24000
            return np.asarray(audio, dtype=np.float32), rate
        from piper import SynthesisConfig

        chunks = list(self._voice.synthesize(sentence, SynthesisConfig(length_scale=PIPER_LENGTH_SCALE)))
        rate = self._voice.config.sample_rate
        if not chunks:
            return np.zeros(0, dtype=np.float32), rate
        gap = np.zeros(int(SENTENCE_PAUSE * rate), dtype=np.float32)
        parts = [chunks[0].audio_float_array]
        for c in chunks[1:]:
            parts += [gap, c.audio_float_array]
        return np.concatenate(parts), rate

    def _render(self, text: str):
        """All of ``text`` as float samples, with pauses between sentences and paragraphs."""
        import numpy as np

        parts, rate = [], 24000
        paragraphs = [p for p in text.split("\n\n") if p.strip()]
        for pi, paragraph in enumerate(paragraphs):
            said = sentences(paragraph)
            for si, sentence in enumerate(said):
                audio, rate = self._sentence_audio(sentence)
                if not len(audio):
                    continue
                parts.append(audio)
                last = si == len(said) - 1
                pause = 0.0 if last and pi == len(paragraphs) - 1 else PARAGRAPH_PAUSE if last else SENTENCE_PAUSE
                parts.append(np.zeros(int(pause * rate), dtype=np.float32))
        audio = np.concatenate(parts) if parts else np.zeros(int(0.1 * rate), dtype=np.float32)
        return np.clip(audio, -1.0, 1.0), rate

    def _run(self, text: str, out: Path) -> float:
        import av
        import numpy as np

        if self._voice is None:
            self._voice = self._load()
        audio, rate = self._render(text)
        samples = (audio * 32767).astype(np.int16)
        # Opus in Ogg is what chat apps send as voice messages.
        dst = av.open(str(out), "w", format="ogg")
        stream = dst.add_stream("libopus", rate=48000)
        stream.bit_rate = 32000
        stream.layout = "mono"
        resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
        step = rate // 10
        for start in range(0, len(samples), step):
            frame = av.AudioFrame.from_ndarray(samples[None, start : start + step], format="s16", layout="mono")
            frame.sample_rate = rate
            for f in resampler.resample(frame):
                for packet in stream.encode(f):
                    dst.mux(packet)
        for f in resampler.resample(None) or []:
            for packet in stream.encode(f):
                dst.mux(packet)
        for packet in stream.encode(None):
            dst.mux(packet)
        dst.close()
        return len(samples) / float(rate)

    async def speak(self, text: str, out: Path) -> float:
        """Write ``text`` as an Ogg Opus voice message to ``out``. Returns its length in seconds."""
        async with self._lock:
            try:
                return await asyncio.to_thread(self._run, text, out)
            finally:
                self._last_used = time.monotonic()

    def unload_if_idle(self) -> None:
        idle = time.monotonic() - self._last_used > self.idle_seconds
        if self._voice is not None and not self._lock.locked() and idle:
            log.info("unloading voice after %d idle minutes", self.idle_seconds // 60)
            self._voice = None


def _missing(e: Exception) -> bool:
    """Whether loading failed because the voice doesn't exist, not because the network is down."""
    # The download says so with a 404: EntryNotFoundError in older huggingface_hub, RemoteEntryNotFoundError now
    return isinstance(e, LookupError) or type(e).__name__ in ("EntryNotFoundError", "RemoteEntryNotFoundError")


def _kokoro_installed() -> bool:
    try:
        import kokoro_onnx  # noqa: F401
    except ImportError:
        return False
    return True


def _piper_installed() -> bool:
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return True
