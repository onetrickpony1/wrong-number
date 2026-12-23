"""Turning session events into chat text, and chat replies into answers."""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

MAX_MESSAGE = 8000  # characters; the transport splits again by encoded size

# Words that close a chat or a mirror chat, as Claude Code's own /exit does. Shared by core.py and mirror.py.
EXIT_WORDS = frozenset({"/exit", "/quit", "/close", "!exit", "!quit"})


def voice_install_command() -> str:
    """The command that adds the voice extra to this release. Releases are GitHub wheels, not on PyPI."""
    from . import __version__

    wheel = (f"https://github.com/onetrickpony1/wrong-number/releases/download/v{__version__}/"
             f"wrong_number-{__version__}-py3-none-any.whl")
    return f'uv tool install --force --python 3.12 "wrong-number[voice] @ {wheel}"'


def is_exit(text: str) -> bool:
    return text.strip().casefold() in EXIT_WORDS


def btw_question(text: str) -> str | None:
    """The question in `/btw QUESTION` (or `!btw`), "" for a bare `/btw`, None for any other message."""
    m = re.match(r"[/!]btw(?:\s+|$)(.*)", text.strip(), re.S | re.I)
    return m.group(1).strip() if m else None


_FENCE_LINE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def fence_open(line: str) -> tuple[str, int] | None:
    """The fence character and length when this line opens a code fence (CommonMark rules), else None."""
    m = _FENCE_LINE.match(line.rstrip("\r"))
    if not m:
        return None
    run, info = m.groups()
    if run[0] == "`" and "`" in info:  # a backtick fence's info string has no backticks: this is inline code
        return None
    return run[0], len(run)


def fence_closes(line: str, fence: tuple[str, int]) -> bool:
    """Whether this line closes the open fence: the same character, at least as long, and nothing else."""
    m = _FENCE_LINE.match(line.rstrip("\r"))
    return bool(m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip())


def open_fence_at_end(text: str) -> tuple[str, int, str] | None:
    """The fence still open at the end of the text: its character, length and opening line."""
    fence: tuple[str, int] | None = None
    opener = ""
    for line in text.split("\n"):
        if fence is None:
            fence = fence_open(line)
            opener = line
        elif fence_closes(line, fence):
            fence = None
    return (fence[0], fence[1], opener) if fence else None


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
        before = len(rest)
        chunk, rest = rest[:cut], rest[cut:].lstrip("\n")
        open_ = open_fence_at_end(chunk)
        if open_:  # close an open fence and reopen it, language tag and all, in the next part
            char, size, opener = open_
            chunk += "\n" + char * size
            # Reopen with the language tag when it is short; a long or cut opening line is never repeated
            tag = opener.strip()[size:]
            keep = len(tag) <= 30 and " " not in tag
            rest = (char * size + (tag if keep else "")) + "\n" + rest
        if len(rest) >= before:  # no progress (limits too small for the fence lines): stop splitting
            parts.append(chunk)
            parts.append(rest)
            return parts
        parts.append(chunk)
    if rest:
        parts.append(rest)
    return parts


def close_fence(text: str) -> str:
    """Markdown text with a code block still open at its end closed, so what comes after it isn't code."""
    left = _tidy(text)[1]
    if left is None:
        return text
    char, size, indent = left
    text = text.rstrip("\n")
    return f"{text}\n{' ' * indent}{char * size}"


def cut_text(text: str, limit: int) -> str:
    """The start of Markdown text, with a code block that is open at the cut (or at its end) closed."""
    return close_fence(text[:limit])


def _short(value: Any, limit: int, note: bool = False) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = text.strip()
    if len(text) <= limit:
        return text
    if note:
        return text[:limit] + _left_out(text, limit)
    return text[: limit - 1] + "…"


def _left_out(text: str, limit: int) -> str:
    return f"\n[{len(text) - limit:,} more characters not shown]" if len(text) > limit else ""


# Characters that reorder or hide text (Trojan Source style), shown as visible markers instead
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad\u2028\u2029\u2800\u3164\uffa0"
                     "\u061c\u180e\u034f\u115f\u1160\ufe00-\ufe0f\U000e0000-\U000e007f\U000e0100-\U000e01ef"
                     # every control character but line break and tab, including carriage return:
                     # Markdown shows \r as a new line, the shell doesn't
                     "\x00-\x08\x0b-\x1f\x7f-\x9f]")


def reveal(text: str) -> str:
    """Make invisible and direction-changing characters visible, like ⟨U+202E⟩."""
    return _HIDDEN.sub(lambda m: f"⟨U+{ord(m.group()):04X}⟩", text)


def inline_code(text: str) -> str:
    """An inline code span that the text inside can't break out of, on one line."""
    text = reveal(text).replace("\r", "").replace("\n", "⏎")
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") or not text else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def plain(text: str, limit: int = 200) -> str:
    """Untrusted text as one plain line: no markdown, no line breaks, no padding.

    For normal text only, where to_html and plain_body take the backslashes away again. In code they would show:
    use code_line there, and one_line where nothing is Markdown (a poll, a file name)."""
    text = re.sub(r"\s+", " ", reveal(str(text))).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    # Only what can start formatting mid-line (and # or a list marker at the start), so the
    # plain-text copy apps show in notifications stays readable
    text = re.sub(r"([\\`*_\[\]|~<>])", r"\\\1", text)
    return re.sub(r"^(\d+(?=\.)|(?=[#+\-]))", r"\1\\", text)


ESCAPABLE = "\\`*_{}[]()>#+-.!~<|"  # what a backslash takes the meaning of, in to_html and plain_body
_ESCAPE_OR_CODE = re.compile(r"\\([" + re.escape(ESCAPABLE) + r"])|(`+)(?:(?!`).+?(?<!`)\2(?!`))?", re.S)


def plain_body(text: str) -> str:
    """Markdown for a message's plain body, which notifications and some apps show as it is: as written, but
    without the backslashes that only escape. Those in code are part of it and stay."""
    out: list[str] = []
    prose: list[str] = []
    fence: tuple[str, int] | None = None

    def flush() -> None:
        out.append(_ESCAPE_OR_CODE.sub(lambda m: m.group(1) or m.group(), "\n".join(prose)))
        prose.clear()

    for line in text.split("\n"):
        opened = fence_open(line.lstrip(" \t")) if fence is None else None
        if fence is None and opened is None and line.strip() and not line.startswith(("    ", "\t")):
            prose.append(line)
            continue
        if prose:
            flush()
        out.append(line)
        if fence is None:
            fence = opened
        elif fence_closes(line.lstrip(" \t"), fence):
            fence = None
    if prose:
        flush()
    return "\n".join(out)


def command_view(command: str, limit: int = 3000) -> tuple[str, bool]:
    """A command for display, and whether it was shortened (then the full one is attached).

    Runs of blank lines and long runs of spaces, which could push the real
    command out of view, are collapsed and counted."""
    text = reveal(command.strip())
    shortened = False

    def blank_lines(m: re.Match) -> str:
        nonlocal shortened
        shortened = True
        return f"\n⟨{m.group().count(chr(10)) - 1} blank lines removed⟩\n"

    def spaces(m: re.Match) -> str:
        nonlocal shortened
        shortened = True
        return f" ⟨{len(m.group())} spaces⟩ "

    # Any kind of space counts as padding (no-break and ideographic spaces too)
    text = re.sub(r"\n(?:[^\S\n]*\n){2,}", blank_lines, text)
    text = re.sub(r"[^\S\n]{40,}", spaces, text)
    if len(text) > limit:
        head, tail = text[: limit * 2 // 3], text[-limit // 4:]
        text = f"{head}\n⟨… {len(text) - len(head) - len(tail):,} characters not shown …⟩\n{tail}"
        shortened = True
    lines = command.count("\n") + 1
    if lines > 20:
        text = f"⟨{lines} lines⟩\n{text}"
    return text, shortened


def code_block(text: str) -> str:
    """A fenced block that the text inside can't break out of."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"


def tool_summary(name: str, tool_input: dict[str, Any], limit: int = 200) -> str:
    """One line describing a tool call, such as ``Bash: `git status` ``.

    The input is shown as inline code on one line, with hidden and direction-changing
    characters made visible: in modes that don't ask, this line is the only record of
    what ran, so a command must not be able to pose as a harmless step or a second one."""
    shown_name = tool_name(name)
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        if key in tool_input and tool_input[key]:
            return f"{shown_name}: {code_line(tool_input[key], limit)}"
    if tool_input:
        return f"{shown_name}: {code_line(tool_input, limit)}"
    return shown_name


def tool_name(name: str) -> str:
    """A tool's name as is when it is a plain name (``mcp__github__get_issue``), else as inline code."""
    name = str(name)
    if len(name) <= 80 and re.fullmatch(r"[A-Za-z0-9]([\w.:-]*[A-Za-z0-9])?", name, re.ASCII):
        return name  # underscores inside a word don't format, so the plain-text copy stays readable
    return inline_code(name[:80])


def one_line(text: Any, limit: int = 200) -> str:
    """Untrusted text on one line, hidden characters shown, cut to limit; no markdown escaping."""
    text = re.sub(r"\s+", " ", reveal(str(text))).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def code_line(value: Any, limit: int = 200) -> str:
    """Untrusted text as inline code on one line, hidden characters shown, cut to limit: for names, paths and
    commands, which must show exactly as they are."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = reveal(text.strip()).replace("\r", "").replace("\n", "⏎")
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return inline_code(text)


# The input fields each prompt shows itself; any other field is listed, so nothing that
# changes what runs is approved unseen.
SHOWN_FIELDS = {
    "Bash": {"command", "description"},
    "PowerShell": {"command", "description"},
    "Monitor": {"command", "description"},
    "Edit": {"file_path", "old_string", "new_string"},
    "MultiEdit": {"file_path", "edits"},
    "Write": {"file_path", "content"},
    "NotebookEdit": {"notebook_path", "new_source"},
    "ExitPlanMode": {"plan"},
}
WARNINGS = {
    "dangerouslyDisableSandbox": "⚠ **Runs outside the sandbox.**",
    "replace_all": "⚠ **Replaces every occurrence**, not only the one shown.",
    "run_in_background": "Runs in the background.",
}


def _path_line(path: str) -> str:
    import os

    shown = inline_code(os.path.normpath(path) if path else "")
    if path and (".." in path.replace("\\", "/").split("/") or "\n" in path or _HIDDEN.search(path)):
        shown += f" ⚠ as given: {inline_code(path)}"
    return shown


def _other_fields(name: str, tool_input: dict[str, Any], limit: int = 200) -> str:
    shown = SHOWN_FIELDS.get(name)
    if shown is None or (name in SHELLS and shell_command(name, tool_input) is None):
        return ""
    lines = []
    edits = tool_input.get("edits") if name == "MultiEdit" else None
    if any(isinstance(e, dict) and e.get("replace_all") for e in edits or []):
        lines.append(WARNINGS["replace_all"])
    for key, value in tool_input.items():
        if key in shown or value in (None, False, "", [], {}):
            continue
        lines.append(WARNINGS.get(key) or f"Also: {inline_code(key)} = {inline_code(_short(value, limit))}")
    return "\n".join(lines)


NEVER_REMEMBERED = {"ExitPlanMode", "AskUserQuestion"}  # always asked: no "don't ask again" for these
SHELLS = {"Bash", "PowerShell", "Monitor"}  # the tools that run a shell command, in their "command" field
MAX_RULE = 300  # characters; a longer rule couldn't be shown in full, so it isn't offered
# A "PREFIX:*" rule starting with one of these runs anything (or deletes anything), so it is never offered
LAUNCHERS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh", "env", "sudo", "doas", "su", "node",
             "perl", "ruby", "xargs", "eval", "exec", "nohup", "timeout", "powershell", "pwsh", "cmd", "iex",
             "invoke-expression", "command", "builtin", "nice", "setsid", "time", "watch", "source", ".",
             "uvx", "npx", "bunx", "pipx", "busybox", "awk", "gawk", "mawk", "nawk", "find", "ssh", "&",
             "start-process", "invoke-command", "invoke-item", "rm", "docker", "podman"}
# Tools that are fine on their own but run any program with these subcommands: "uv run X" is judged by X
RUNNERS = {("uv", "run"), ("pnpm", "dlx"), ("pnpm", "exec"), ("bun", "x"), ("npm", "exec"), ("yarn", "dlx")}
GLOB = re.compile(r"[*?\[{]")


def shell_command(name: str, tool_input: dict[str, Any]) -> str | None:
    """The command a shell tool was asked to run. None for any other tool, and for a Monitor without a command
    (it can watch a WebSocket instead)."""
    if name not in SHELLS or (name == "Monitor" and not tool_input.get("command")):
        return None
    return str(tool_input.get("command", ""))


def _launcher(word: str) -> bool:
    word = word.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].casefold().removesuffix(".exe")
    return word in LAUNCHERS or word.startswith("python")


def _plain_prefix(prefix: str) -> bool:
    """A prefix that starts with a plain command: no quotes, variables or VAR=value in front, not a launcher."""
    if not prefix or GLOB.search(prefix) or re.search(r"['\"`$\\]", prefix):
        return False
    words = prefix.split()
    if re.match(r"^\w+=", words[0]) or _launcher(words[0]):
        return False
    if len(words) >= 2 and (words[0].casefold(), words[1].casefold()) in RUNNERS:
        return _plain_prefix(" ".join(words[2:]))  # empty: runs anything
    return True


def _shell_rule_ok(content: str, command: str) -> bool:
    """A shell tool's rule the CLI suggested is offered only when it is the command asked about (or one
    of its parts), or "PREFIX:*" / "PREFIX *" where the command (or a part) starts with PREFIX and PREFIX is a
    plain command, not a launcher that runs anything. Labels like "mv files and folders in ..." and other wildcard
    rules are dropped, also when they are the command itself: Claude Code reads every * in a shell rule as "any
    text" and documents no way to write a plain one, so Bash(rm build/*) allows `rm build/a -r ../photos` too."""
    content, command = content.strip(), command.strip()
    if not content or not command:
        return False
    parts = [command] + [p.strip() for p in re.split(r"&&|\|\||[;|\n]", command) if p.strip()]
    if content in parts and "*" not in content:
        return True
    for tail in (":*", " *"):
        if content.endswith(tail):
            prefix = content[: -len(tail)].strip()
            break
    else:
        return False
    if not _plain_prefix(prefix):
        return False
    return any(p == prefix or p.startswith(prefix + " ") for p in parts)


def _web_rule_ok(content: str) -> bool:
    """A WebFetch/WebSearch rule: no wildcard, except a leading "*." on a real domain (two labels or more)."""
    if not GLOB.search(content):
        return True
    domain = content.removeprefix("domain:")
    if domain == content or not domain.startswith("*."):
        return False
    labels = domain[2:].split(".")
    return not GLOB.search(domain[2:]) and len(labels) >= 2 and all(labels)


def _too_wide(path: str, home: str | None = None, windows: bool | None = None, fold: bool | None = None) -> bool:
    """A folder or path rule that reaches /, a drive, your home or above, or has .. in it. A wildcard counts
    from the last whole folder before it: it is offered only below your home or outside it (//etc/**).

    Claude Code writes Windows paths as /c/Users/me, so on Windows those (and C:\\..., /C:/..., //C:\\...) are
    read as drive paths. Extra slashes in front count as one. Letter case is ignored on Windows and macOS,
    whose disks ignore it. home, windows and fold are for tests."""
    import os
    import posixpath
    import sys
    from pathlib import Path, PurePosixPath, PureWindowsPath

    native = windows is None and home is None
    windows = os.name == "nt" if windows is None else windows
    fold = (windows or sys.platform == "darwin") if fold is None else fold
    home = str(Path.home()) if home is None else home
    text = path.replace("\\", "/") if windows else path
    if ".." in text.split("/"):
        return True
    if text.startswith("/"):
        text = "/" + text.lstrip("/")  # //path is Claude Code's rule syntax for an absolute path; /// is the same
    if text == "~" or text.startswith("~/"):
        text = home.replace("\\", "/") + text[1:]
    elif text.startswith("~"):
        return True  # another account's home, ~user
    kind = PureWindowsPath if windows else PurePosixPath
    if windows:
        share = re.match(r"^/[^/]+/([A-Za-z])\$(?=/|$)", text)  # \\host\C$\...: a drive's admin share
        drive = share or (re.match(r"^/?([A-Za-z]):?(?=/|$)", text) if text.startswith("/") else None)
        if drive:
            text = f"{drive.group(1)}:" + (text[drive.end():] or "/")
        elif text.startswith("/"):
            text = PureWindowsPath(home).drive + text  # rooted on the current drive
        if ":" in text[2:] or re.search(r"~\d", path):
            return True  # a stream name (x::$DATA) or a short 8.3 name (ALICE~1) can name your home in disguise
        text = "/".join(p.rstrip(". ") if p not in (".", "..") else p for p in text.split("/"))  # Windows drops them
    parts = text.split("/")
    cut = next((i for i, p in enumerate(parts) if GLOB.search(p)), len(parts))
    base = "/".join(parts[:cut])
    if windows and re.fullmatch(r"[A-Za-z]:", base):
        base += "/"
    if windows and PureWindowsPath(base or ".").drive and not PureWindowsPath(base).root:
        return True  # C:folder: relative to whatever folder that drive is in
    if not kind(base or ".").is_absolute():
        return not base.strip("/.")  # "**", "./**": the whole project and more; other relative rules are fine

    def norm(p: str) -> Any:
        return kind(unicodedata.normalize("NFC", p).casefold() if fold else p)  # macOS may store names as NFD

    homes = {norm(home)}
    bases = {norm(posixpath.normpath(base) if not windows else base)}
    if native:
        homes.add(norm(os.path.realpath(home)))
        bases.add(norm(os.path.realpath(base)))
    for p in bases:
        if any(p == h or p in h.parents for h in homes) or p == kind(p.anchor):
            return True
    return False


def safe_suggestions(tool: str, suggestions: Any, tool_input: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The CLI's own "don't ask again" suggestions for a prompt, cut down to what the phone may give.

    Kept, and rebuilt from their known fields only: allow rules, acceptEdits, and extra working
    folders. Each is sent back with destination "session", so it lasts only while this chat's claude
    runs and nothing is written to a settings file (the CLI suggests most Bash rules for
    localSettings; for the session is the same rule, for less time). Dropped: any other mode
    (bypassPermissions, plan, ...), deny/ask rules, rule replacement or removal, a rule without
    content (every use of a tool), a shell rule that isn't the command asked about or a plain
    "PREFIX:*" of it, a folder or path rule for /, your home or above (and acceptEdits with such a
    folder), rules for plans and questions, anything too long to show, and every type this doesn't know."""
    if tool in NEVER_REMEMBERED or not isinstance(suggestions, list):
        return []
    command = str((tool_input or {}).get("command", "")) if tool in SHELLS else ""
    kept: list[dict[str, Any]] = []
    wide_folder = False
    for s in suggestions:
        if not isinstance(s, dict):
            continue
        kind = s.get("type")
        if kind == "addRules" and s.get("behavior") == "allow" and isinstance(s.get("rules"), list):
            rules = []
            for r in s["rules"]:
                name = r.get("toolName") if isinstance(r, dict) else None
                content = r.get("ruleContent") if isinstance(r, dict) else None
                if not isinstance(name, str) or not name or name in NEVER_REMEMBERED:
                    continue
                if not isinstance(content, str) or not content.strip() or len(name) + len(content) > MAX_RULE:
                    continue  # no content: every use of the tool
                if name in SHELLS:
                    if name != tool or not _shell_rule_ok(content, command):
                        continue
                elif name in ("WebFetch", "WebSearch"):
                    if not _web_rule_ok(content.strip()):
                        continue
                elif (content.lstrip().startswith(("/", "~", ".", "*")) or re.search(r"[/\\]", content)
                      or re.match(r"^[A-Za-z]:", content)) and _too_wide(content.strip()):
                    continue
                rules.append({"toolName": name, "ruleContent": content})
            if rules and len(rules) == len(s["rules"]):  # all or nothing, so no rule changes meaning
                kept.append({"type": "addRules", "rules": rules, "behavior": "allow", "destination": "session"})
        elif kind == "setMode" and s.get("mode") == "acceptEdits":
            kept.append({"type": "setMode", "mode": "acceptEdits", "destination": "session"})
        elif kind == "addDirectories" and isinstance(s.get("directories"), list):
            dirs = [d for d in s["directories"] if isinstance(d, str) and d and len(d) <= MAX_RULE]
            if any(_too_wide(d) for d in dirs):
                wide_folder = True
            elif dirs and len(dirs) == len(s["directories"]):
                kept.append({"type": "addDirectories", "directories": dirs, "destination": "session"})
    if wide_folder:  # acceptEdits is meant for that folder: without it, don't switch either
        kept = [s for s in kept if s["type"] != "setMode"]
    return kept


def describe_suggestions(kept: list[dict[str, Any]]) -> list[str]:
    """What each kept suggestion allows, in plain words, one line each."""
    lines = []
    for s in kept:
        if s["type"] == "addRules":
            rules = ", ".join(inline_code(f"{r['toolName']}({r['ruleContent']})") for r in s["rules"])
            lines.append(f"no more asking for {rules} until the chat restarts or sleeps")
        elif s["type"] == "setMode":
            lines.append("switch this chat to `acceptEdits`: file edits, and file commands such as rm, mv, mkdir "
                         "and touch, in its folders go ahead without asking, also after restarts, until `!mode default`")
        elif s["type"] == "addDirectories":
            dirs = ", ".join(inline_code(d) for d in s["directories"])
            lines.append(f"add {dirs} to Claude's working folders until the chat restarts or sleeps")
    return lines


MAX_RECORD = 24_000  # characters of a change shown in the record of a request that !trust allowed


def permission_prompt(name: str, tool_input: dict[str, Any], diff: str | None = None,
                      remember: list[str] | None = None, record: bool = False) -> str:
    """The question for a permission request. record: the note that it was allowed by itself instead, which says
    nothing about how to answer and shows up to MAX_RECORD characters."""
    limit = MAX_RECORD if record else 1500
    command = shell_command(name, tool_input)
    if command is not None:
        view, shortened = command_view(command)
        detail = code_block(view)
        if shortened:
            detail += "\n\nShortened for the phone: the full command is in the attached file."
        why = tool_input.get("description")
        head = f"**Allow {name}?** {plain(why)}" if why else f"**Allow {name}?**"
    elif name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        head = f"**Allow {name}?** {_path_line(str(tool_input.get('file_path') or tool_input.get('notebook_path') or ''))}"
        body = diff if diff is not None else edit_diff(name, tool_input)
        detail = code_block(reveal(_short(body, limit, note=True))) if body else ""
        if name == "Write":
            note = overwrite_note(tool_input.get("file_path", ""))
            if not body:
                note = note.replace(" The new content:", " It will be emptied.") if "Replaces" in note else "Creates an empty file."
            detail = (note + "\n\n" + detail).strip()
    elif name == "ExitPlanMode":
        head = "**Ready to start on this plan?**"
        plan = tool_input.get("plan", "")
        plan = (plan if isinstance(plan, str) else json.dumps(plan, ensure_ascii=False)).strip()
        detail = close_fence(reveal(plan[:6000])) + _left_out(plan, 6000)
    else:
        head = f"**Allow {plain(name, 80)}?**"
        detail = code_block(reveal(_short(tool_input, limit, note=True))) if tool_input else ""
    other = _other_fields(name, tool_input, limit if record else 200)
    if record:
        tail = ""
    elif name == "ExitPlanMode":
        tail = "Tap 👍 or 👎, or reply **yes** or **no** (**yes please** or **ok go ahead** count as yes). " \
                "Anything else, like **yes but ...**, is sent to Claude as the reason for no."
    else:
        tail = ("Tap 👍 or 👎, or reply **yes**, **no** or **always** (yes to everything in this chat until it restarts). "
                "**yes please** or **ok go ahead** count as yes. "
                "Anything else, like **yes but ...**, is sent to Claude as the reason for no.")
        if remember:
            tail = ("🔁 or **this**: yes, and don't ask again for this. That will:\n"
                    + "\n".join(f"- {line}" for line in remember) + "\n\n" + tail)
    return "\n\n".join(p for p in (head, detail, other, tail) if p)


YES = {"y", "yes", "ok", "okay", "allow", "sure", "go", "yep", "yeah", "approve", "👍"}
NO = {"n", "no", "deny", "nope", "stop", "cancel", "👎"}
ALWAYS = {"always", "yes always", "allow all", "yes all"}
THIS = {"this", "yes this", "yes, this", "dont ask again", "don't ask again", "🔁"}
# A yes (or "this") may come with these words and nothing else: a closed list, so "yes but not X" stays a no with
# a reason. Phrases are matched as whole words, after punctuation is dropped.
YES_PHRASES = {("go", "ahead"), ("go", "for", "it"), ("do", "it"), ("yup",), ("✅",), ("👌",),
               *((w,) for w in YES)}
FILLER = {("please",), ("pls",), ("thanks",), ("thank", "you"), ("thx",), *YES_PHRASES}
THIS_PHRASES = {("this",), ("dont", "ask", "again"), ("🔁",)}
SPOKEN_FILLER = {("yes",), ("please",), ("thanks",), ("thank", "you"), ("go", "ahead"), ("go", "for", "it"),
                 ("do", "it")}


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
        sizes = "\n".join(f"Replaces {len(a):,} characters with {len(b):,} characters." for a, b in pairs)
        return (f"{sizes}\nToo big to show here: the old and new text are in the attached file. "
                "Say no unless you expected an edit this big.")
    out: list[str] = []
    for old, new in pairs:
        # Both sides end in a line break, or a changed last line runs into the next one
        old = old if not old or old.endswith("\n") else old + "\n"
        new = new if not new or new.endswith("\n") else new + "\n"
        out += difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                    fromfile=f"a/{Path(path).name}", tofile=f"b/{Path(path).name}", n=2)
    return "".join(out).rstrip("\n")


def full_input_text(name: str, tool_input: dict[str, Any]) -> str | None:
    """For a prompt that shortens a tool's input, the whole input, for an attached file.
    (Edits and shell commands have their own attachments.)"""
    if name in ("Edit", "Write", "MultiEdit") or shell_command(name, tool_input) is not None:
        return None
    if name == "ExitPlanMode":
        plan = str(tool_input.get("plan", ""))
        return plan if len(plan.strip()) > 6000 else None
    if name == "NotebookEdit":
        body = str(tool_input.get("new_source") or "")
        full = json.dumps(tool_input, ensure_ascii=False, indent=2)
        return full if len(body.strip()) > 1500 else None
    full = json.dumps(tool_input, ensure_ascii=False, indent=2)
    return full if len(json.dumps(tool_input, ensure_ascii=False)) > 1500 else None


def big_edit_text(name: str, tool_input: dict[str, Any]) -> str | None:
    """For an edit too big to diff, its old and new text in full, for an attached file."""
    if name == "Edit":
        pairs = [(tool_input.get("old_string", ""), tool_input.get("new_string", ""))]
    elif name == "MultiEdit":
        pairs = [(e.get("old_string", ""), e.get("new_string", "")) for e in tool_input.get("edits") or []]
    else:
        return None
    if sum(len(a) + len(b) for a, b in pairs) <= MAX_DIFF_INPUT:
        return None
    parts = []
    for n, (old, new) in enumerate(pairs, 1):
        parts.append(f"===== edit {n}: old text =====\n{old}\n===== edit {n}: new text =====\n{new}\n")
    return "\n".join(parts)


REACTION_ANSWERS = {"👍": "yes", "✅": "yes", "👌": "yes", "👎": "no", "❌": "no", "🛑": "no", "🔁": "this"}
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


def _reply_words(text: str) -> list[str]:
    """A reply as lower-case words and emoji, with punctuation, apostrophes and emoji variations dropped."""
    text = re.sub(r"[\ufe0f\U0001F3FB-\U0001F3FF'\u2019]", "", text.casefold())
    words: list[str] = []
    for chunk in text.split():
        for part in re.findall(r"\w+|\W", chunk):
            if part.isspace() or unicodedata.category(part[0]).startswith("P"):
                continue
            words.append(part)
    return words


def _asks(text: str) -> bool:
    """Whether the text has a question mark of any script (?, ？, ¿, ؟, ‽, ⁉, ❓ and the like)."""
    return any(ch in "?¿؟‽" or "QUESTION" in unicodedata.name(ch, "") for ch in text)


def _only(words: list[str], allowed: set[tuple[str, ...]], needed: set[tuple[str, ...]]) -> bool:
    """Whether the words are made up of the allowed phrases alone, with at least one of the needed ones."""
    i, found = 0, False
    while i < len(words):
        for phrase in sorted(allowed, key=len, reverse=True):
            if tuple(words[i:i + len(phrase)]) == phrase:
                found = found or phrase in needed
                i += len(phrase)
                break
        else:
            return False
    return found


def parse_permission_reply(text: str, spoken: bool = False, this: bool = False) -> tuple[str, str]:
    """Return ("yes"|"no"|"always"|"this", message). Free text counts as no with a reason.

    A yes or "this" may carry words from a closed list ("yes please", "ok go ahead", "this please"); anything
    else with it ("yes but not that file") is free text, and so is any reply with a question mark ("yes?").
    "always" is never widened.
    spoken: a transcribed voice message. Only "yes", with nothing but please, thanks, go ahead or do it, or a
    plain "no" counts, so a misheard word (speech models write "Okay." for near silence) is never a yes,
    and "always" can't be said.
    this: the prompt offered "don't ask again for this"; without it, "this" is just a reason for no."""
    clean = text.strip()
    asking = _asks(clean)  # "yes?" or "go ahead?" is a question back, never an answer yes
    words = _reply_words(clean)
    if spoken:
        word = re.sub(r"[^\w ]", "", clean.casefold()).strip()
        if not asking and _only(words, SPOKEN_FILLER, {("yes",)}):
            return "yes", ""
        if word == "no":
            return "no", ""
        return "no", f"(voice message) {clean}"
    word = clean.casefold().rstrip(".!")
    if asking:
        return "no", clean
    if word in ALWAYS:
        return "always", ""
    if this and (word in THIS or _only(words, FILLER | THIS_PHRASES, THIS_PHRASES)):
        return "this", ""
    if word in YES or _only(words, FILLER, YES_PHRASES):
        return "yes", ""
    if word in NO:
        return "no", ""
    return "no", clean


def question_prompt(question: dict[str, Any], index: int, total: int) -> str:
    head = question.get("question", "")
    if total > 1:
        head = f"({index + 1}/{total}) {head}"
    # A question with code in it isn't made bold: the asterisks would stop its fence from closing
    code = any(fence_open(line) for line in head.split("\n"))
    lines = [close_fence(head) + "\n" if code else f"**{head}**"]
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


def _fence_info(line: str) -> tuple[str, str]:
    """What an opening fence line says after the fence: the language, and the rest (a file name, a title)."""
    info = line.strip().lstrip(line.strip()[0]).strip()
    m = re.match(r"\{?\.?([\w#.+-]*)", info)
    if m.end() < len(info) and info[m.end()] in "=/\\":  # title="..." or src/app.js: no language at all
        return "", info
    return m.group(1), info[m.end():].strip(" \t:,;}")


_LIST_ITEM = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+\S")
_RULE = re.compile(r"^ {0,3}([-*_][ \t]*){3,}$")
_TABLE_ROW = re.compile(r"^\|.*\|[ \t]*$")
_TABLE_SEPARATOR = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")


def _cells(row: str) -> int:
    """How many cells a table row has: bars in inline code or after a backslash don't count."""
    row = re.sub(r"\\.|(`+)(?!`).*?(?<!`)\1(?!`)", "x", row.strip())
    return row.removeprefix("|").removesuffix("|").count("|") + 1


def _starts_table(line: str, after: str) -> bool:
    """Whether this line is a table's first row: it has a bar, and the next line is a separator (``|---|---|``)
    with as many cells."""
    return ("|" in line and "|" in after and bool(_TABLE_SEPARATOR.match(after)) and not _TABLE_SEPARATOR.match(line)
            and _cells(line) == _cells(after))


def _dedent(line: str, columns: int) -> str:
    """The line with up to this many columns of leading space (tabs as 4) taken off."""
    lead = len(line) - len(line.lstrip(" \t"))
    spaces = line[:lead].expandtabs(4)
    return spaces[min(columns, len(spaces)):] + line[lead:]


def _tidy(text: str) -> tuple[str, tuple[str, int, int] | None]:
    """Make the lists Claude writes into lists Python-Markdown understands, outside code fences.

    A list straight after a text line gets a blank line before it, a numbered list straight after a
    bullet list (or the other way round) starts a new list, and nested items indented by 2 or 3
    spaces are indented by 4 per level. A code fence inside an item (which Python-Markdown only knows at the
    top level) becomes an indented code block in the item. Any other fence is written the one way
    Python-Markdown knows: not indented, with only a language after it (a file name or title there goes above
    the code), and closed at the end if it never was. A table straight after a text line gets a blank line
    before it, and one straight after a list ends the list.

    Returns the text, and that unclosed fence: its character, length and indent (None: there is none)."""
    out: list[str] = []
    fence: tuple[str, int] | None = None
    code: tuple[int, str] | None = None  # in a fence inside an item: the fence's indent, the code's new indent
    lead = 0  # in any other fence: the spaces before it, which the code loses too
    loose = False  # a fence in an item became code, so the list is loose: each item needs a blank line before
    levels: list[tuple[int, int]] = []  # per open list level: its marker's indent and where its text starts
    prev_kind = ""  # "item" or "text" for the last line, "" after a blank line
    prev_marker: dict[int, bool] = {}  # indent level -> whether the last item there was numbered
    lines = text.split("\n")
    for n, line in enumerate(lines):
        if fence is not None and code is not None:
            if fence_closes(_dedent(line, code[0]), fence):
                fence = code = None
                out.append("")
                prev_kind = ""
            else:
                out.append(code[1] + _dedent(line, code[0]) if line.strip() else "")
            continue
        if fence is not None:
            if fence_closes(line, fence):
                out.append(fence[0] * fence[1])
                fence = None
            else:
                out.append(line[min(lead, len(line) - len(line.lstrip(" "))):])
            continue
        if levels and line[:1] in (" ", "\t"):
            ind = len(line[: len(line) - len(line.lstrip(" \t"))].expandtabs(4))
            owners = [d for d, (start, _col) in enumerate(levels) if start < ind]
            opened = fence_open(_dedent(line, levels[owners[-1]][1])) if owners else None
            if opened and _LIST_ITEM.match(line) is None:
                if out and out[-1].strip():
                    out.append("")
                title = _fence_info(line)[1]
                if title:
                    out += [" " * (4 * len(owners)) + inline_code(title), ""]
                fence, code, loose = opened, (ind, " " * (4 * (len(owners) + 1))), True
                continue
        opened = fence_open(line)
        if opened:
            if prev_kind == "text" and not levels:
                out.append("")
            fence, prev_kind = opened, ""
            lead = len(line) - len(line.lstrip(" "))
            language, title = _fence_info(line)
            if title:
                out += [inline_code(title), ""]
            out.append(fence[0] * fence[1] + language)
            continue
        if not line.strip():
            out.append(line)
            prev_kind = ""
            continue
        m = None if _RULE.match(line) else _LIST_ITEM.match(line)
        indent = len(line[: len(m.group(1))].expandtabs(4)) if m else 0
        if m and (levels or indent < 4):
            was_open = bool(levels)
            while levels and indent < levels[-1][0]:
                levels.pop()
            if not levels or indent > levels[-1][0]:
                levels.append((indent, indent + len(m.group(2)) + 1))
            depth = len(levels) - 1
            numbered = m.group(2)[0].isdigit()
            for deeper in [d for d in prev_marker if d > depth]:
                del prev_marker[deeper]
            # a list right after a text line (a numbered one only when it starts at 1, as CommonMark has it)
            if prev_kind == "text" and not was_open and (not numbered or int(m.group(2)[:-1]) == 1):
                out.append("")
            elif prev_kind == "item" and prev_marker.get(depth) not in (None, numbered):
                out.append("")  # the other kind of list right after a list
            prev_marker[depth] = numbered
            if loose and out and out[-1].strip():
                out.append("")  # else a loose list takes the item as more text of the one before
            out.append("    " * depth + line[len(m.group(1)):])
            prev_kind = "item"
            continue
        table = bool(prev_kind) and _starts_table(line, lines[n + 1] if n + 1 < len(lines) else "")
        if line[0] not in " \t":
            if levels and prev_kind and (table or _TABLE_ROW.match(line)):  # a table right after a list isn't part of it
                out.append("")
                prev_kind = ""
            elif table:
                out.append("")
            if prev_kind == "":  # after a blank line, plain text ends the list; right after an item it continues it
                levels.clear()
                prev_marker.clear()
                loose = False
        elif levels:
            # a paragraph or code inside an item moves with the item's new indent
            ind = len(line[: len(line) - len(line.lstrip(" \t"))].expandtabs(4))
            owners = [d for d, (start, _col) in enumerate(levels) if start < ind]
            if owners:
                if table:
                    out.append("")
                    loose = True
                d = owners[-1]
                line = " " * (4 * (d + 1) + max(0, ind - levels[d][1])) + line.lstrip(" \t")
        elif table:  # indented by a few spaces
            out.append("")
        out.append(line)
        prev_kind = "text"
    if fence is None:
        return "\n".join(out), None
    if code is None:
        while out[-1] == "":
            out.pop()
        out.append(fence[0] * fence[1])
    return "\n".join(out), (*fence, lead if code is None else code[0])


def fix_lists(text: str) -> str:
    """Markdown as Claude writes it, made into what Python-Markdown understands (see _tidy)."""
    return _tidy(text)[0]


_SAFE_LINK = re.compile(r"(https?|mailto|matrix):", re.I)


def _link_target(url: str) -> str | None:
    """The link address when it is safe to leave in a message (web, mail, Matrix, or no scheme), else None."""
    clean = re.sub(r"[\x00-\x20\x7f-\x9f\u200b-\u200f\u2028\u2029\u2060\ufeff]", "", url)
    if _SAFE_LINK.match(clean) or not re.match(r"[A-Za-z][A-Za-z0-9+.\-]*:", clean):
        return url
    return None


def _sanitize_tree(root: Any) -> None:
    """Links keep only safe addresses, and images only mxc:// ones (a remote image tells its server who reads)."""
    for el in list(root.iter()):
        if el.tag == "a":
            if _link_target(el.get("href", "")) is None:
                del el.attrib["href"]
                el.tag = "span"
        elif el.tag == "img":
            src = el.get("src", "")
            if src.lower().startswith("mxc://"):
                continue
            alt = el.get("alt", "") or src
            target = _link_target(src) if re.match(r"https?:", src, re.I) else None
            el.attrib.clear()
            el.text = alt
            if target:
                el.set("href", target)
                el.tag = "a"
            else:
                el.tag = "span"


def to_html(markdown_text: str) -> str:
    try:
        import markdown
    except ImportError:  # pragma: no cover - markdown is a declared dependency
        from html import escape

        return "<p>" + escape(markdown_text).replace("\n", "<br>") + "</p>"
    md = markdown.Markdown(extensions=["fenced_code", "tables", "sane_lists", "nl2br"])
    # Show raw HTML and entities (like &nbsp;) as text, so tool input can't restyle,
    # pad out or hide parts of a prompt.
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    md.inlinePatterns.deregister("entity")
    # Python-Markdown knows fewer escapes than plain() writes: the other backslashes would show
    md.ESCAPED_CHARS = list(dict.fromkeys([*md.ESCAPED_CHARS, *ESCAPABLE]))
    from markdown.treeprocessors import Treeprocessor

    class _Sanitize(Treeprocessor):
        def run(self, root):
            _sanitize_tree(root)

    md.treeprocessors.register(_Sanitize(md), "wn_sanitize", 5)
    markdown_text = fix_lists(markdown_text)
    # Markdown still passes things like &nbsp; through: hide every & while converting,
    # then put it back escaped, so entities show as typed.
    amp = "\ue000"
    return md.convert(markdown_text.replace(amp, "").replace("&", amp)).replace(amp, "&amp;")


_REPLY_FALLBACK = re.compile(r"> (?:\* )?<@[^\s<>:]*:[^\s<>]+>")


def strip_reply_fallback(body: str) -> str:
    """Drop the quote older apps put before a reply: lines starting with ">", the first one naming who wrote it
    (``> <@user:server> ...``, or ``> * <@user:server> ...`` for an emote), then an empty line. Any other line
    starting with ">" is your own text and stays."""
    if not _REPLY_FALLBACK.match(body):
        return body
    lines = body.split("\n")
    i = next((n for n, line in enumerate(lines) if not line.startswith(">")), len(lines))
    return "\n".join(lines[i + 1:]) if i < len(lines) and not lines[i].strip() else body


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
