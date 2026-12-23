"""Answering a permission prompt with "yes, and don't ask again for this" (issue #36), from the CLI's own
permission_suggestions."""
import asyncio
import json
from pathlib import Path

from wrong_number import render

OWNER = "@me:test"
ROOM = "!room1:test"


def run(coro):
    return asyncio.run(coro)


async def ask(b, t, s, what="suggest"):
    await b.on_message(s.lobby, OWNER, "new c")
    await b.on_message(ROOM, OWNER, what)
    await t.wait_for(lambda: any("Allow Bash?" in x or "plan?" in x for x in t.texts(ROOM)))
    prompt_id, prompt = next((f"$ev{i}", x) for i, (r, x, _) in enumerate(t.sent, 1)
                             if r == ROOM and ("Allow Bash?" in x or "plan?" in x))
    await t.until(lambda: b.live[ROOM].waiting)
    return prompt_id, prompt


def perms(t):
    line = next(x for x in t.texts(ROOM) if ":perms=" in x)
    behavior, _, raw = line.partition(":perms=")
    return behavior, json.loads(raw)


SAFE = [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git status:*"}],
         "behavior": "allow", "destination": "session"},
        {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
        {"type": "addDirectories", "directories": ["/work/other"], "destination": "session"}]


def test_prompt_shows_exactly_what_this_allows_and_this_sends_it(make_bridge):
    async def go():
        b, t, s = make_bridge()
        prompt_id, prompt = await ask(b, t, s)
        assert "🔁 or **this**" in prompt
        assert "`Bash(git status:*)`" in prompt and "until the chat restarts or sleeps" in prompt
        assert "`acceptEdits`" in prompt and "`/work/other`" in prompt
        assert "bypassPermissions" not in prompt and "rm:*" not in prompt
        assert (ROOM, prompt_id, "🔁") in t.reactions
        await b.on_message(ROOM, OWNER, "this")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("allow", SAFE)  # Bash rule moved from localSettings to the session, unsafe ones gone
        await t.wait_for(lambda: s.chats[ROOM].mode == "acceptEdits")  # the CLI's switch is saved as usual
        assert any("not asked again for this" in x for _, _, x in t.edits)
        await b.shutdown()
    run(go())


def test_reaction_counts_only_from_the_owner(make_bridge):
    async def go():
        b, t, s = make_bridge()
        prompt_id, _ = await ask(b, t, s)
        await b.on_reaction(ROOM, "@someone:else", prompt_id, "🔁")
        await asyncio.sleep(0.1)
        assert b.live[ROOM].waiting
        await b.on_reaction(ROOM, OWNER, prompt_id, "🔁")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("allow", SAFE)
        await b.shutdown()
    run(go())


def test_plain_yes_sends_no_rules(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await ask(b, t, s)
        await b.on_message(ROOM, OWNER, "yes")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("allow", None)
        assert s.chats[ROOM].mode != "acceptEdits"
        await b.shutdown()
    run(go())


def test_only_unsafe_suggestions_offer_nothing(make_bridge):
    async def go():
        b, t, s = make_bridge()
        prompt_id, prompt = await ask(b, t, s, "suggest unsafe")
        assert "🔁" not in prompt and "**this**" not in prompt
        assert (ROOM, prompt_id, "🔁") not in t.reactions
        await b.on_reaction(ROOM, OWNER, prompt_id, "🔁")  # not offered: doesn't count
        await asyncio.sleep(0.1)
        assert b.live[ROOM].waiting
        await b.on_message(ROOM, OWNER, "this")  # without an offer, just a reason for no
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t) == ("deny", None)
        await b.shutdown()
    run(go())


def test_never_offered_for_a_plan(make_bridge):
    async def go():
        b, t, s = make_bridge()
        _, prompt = await ask(b, t, s, "suggest plan")
        assert "🔁" not in prompt
        await b.on_message(ROOM, OWNER, "this")
        await t.wait_for(lambda: any(":perms=" in x for x in t.texts(ROOM)))
        assert perms(t)[0] == "deny"
        await b.shutdown()
    run(go())


def test_voice_and_terminal_cant_say_this(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await ask(b, t, s)
        await b.from_terminal(ROOM, "this")
        await asyncio.sleep(0.1)
        assert b.live[ROOM].waiting
        assert render.parse_permission_reply("this", spoken=True, this=True)[0] == "no"
        await b.shutdown()
    run(go())


def test_closing_mid_choice_still_answers_no(make_bridge):
    async def go():
        b, t, s = make_bridge()
        await ask(b, t, s)
        session = b.live[ROOM].session
        written = []
        real = session._write

        async def spy(obj):
            written.append(obj)
            await real(obj)
        session._write = spy
        await b.on_message(s.lobby, OWNER, "close c")
        await t.until(lambda: any(w.get("type") == "control_response" for w in written))
        body = next(w for w in written if w.get("type") == "control_response")["response"]["response"]
        assert body["behavior"] == "deny" and "updatedPermissions" not in body
        await b.shutdown()
    run(go())


def rule(tool, content, dest="localSettings"):
    return {"type": "addRules", "rules": [{"toolName": tool, "ruleContent": content}], "behavior": "allow",
            "destination": dest}


def kept_rules(tool, tool_input, *suggestions):
    return [r["ruleContent"] for s in render.safe_suggestions(tool, list(suggestions), tool_input)
            if s["type"] == "addRules" for r in s["rules"]]


def test_filter_kinds_modes_and_destinations():
    ok = render.safe_suggestions("Bash", [
        rule("Bash", "npm test", "userSettings"),
        {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test"}, {"toolName": "ExitPlanMode"}],
         "behavior": "allow", "destination": "session"},
        rule("Bash", "x" * 400),
        {"type": "setMode", "mode": "acceptEdits", "destination": "projectSettings", "extra": "dropped"},
        {"type": "setMode", "mode": "dontAsk", "destination": "session"},
        {"type": "setMode", "mode": "bypassPermissions", "destination": "session"},
        {"type": "setMode", "mode": "plan", "destination": "session"},
        {"type": "addDirectories", "directories": ["/srv/a", 3], "destination": "session"},
        "junk", None,
    ], {"command": "npm test"})
    assert ok == [rule("Bash", "npm test", "session"),
                  {"type": "setMode", "mode": "acceptEdits", "destination": "session"}]
    assert render.safe_suggestions("AskUserQuestion", [{"type": "setMode", "mode": "acceptEdits"}]) == []
    assert render.safe_suggestions("Bash", None) == []


def test_bare_tool_names_are_never_offered():
    for tool in ("Bash", "Write", "Edit", "WebFetch", "mcp__server__tool"):
        bare = {"type": "addRules", "rules": [{"toolName": tool}], "behavior": "allow", "destination": "session"}
        assert render.safe_suggestions(tool, [bare], {"command": "ls"}) == []


def test_shell_rules_only_the_command_or_a_plain_prefix():
    cmd = {"command": "git init -q repo && git -C repo log --oneline -1"}
    # real shapes (critic probe H.txt and the first probe): exact commands and command prefixes are kept
    assert kept_rules("Bash", {"command": "python3 -c 'print(1)'"}, rule("Bash", "python3 -c 'print(1)'")) == \
        ["python3 -c 'print(1)'"]
    assert kept_rules("Bash", {"command": "rm b.txt"}, rule("Bash", "rm b.txt")) == ["rm b.txt"]
    both = {"type": "addRules", "behavior": "allow", "destination": "localSettings",
            "rules": [{"toolName": "Bash", "ruleContent": "git init *"},
                      {"toolName": "Bash", "ruleContent": "git -C repo log --oneline -1"}]}
    assert kept_rules("Bash", cmd, both) == ["git init *", "git -C repo log --oneline -1"]
    assert kept_rules("Bash", {"command": "git status"}, rule("Bash", "git status:*")) == ["git status:*"]
    # a label (critic G.txt/I.txt), a rule for another command, wildcards, launchers: dropped
    mv = {"command": "mv a.txt c.txt"}
    assert kept_rules("Bash", mv, rule("Bash", "mv files and folders in Accept edits this session", "session")) == []
    assert kept_rules("Bash", mv, rule("Bash", "rm:*")) == []
    for wild in ("**", "*:*", "* *", "*", ":*", "mv *.txt:*", "m? *"):
        assert kept_rules("Bash", mv, rule("Bash", wild)) == [], wild
    for launcher in ("sh", "bash -c", "zsh", "fish", "env", "sudo", "doas", "su", "python3", "/usr/bin/python",
                     "node", "perl", "ruby", "xargs", "eval", "exec", "nohup", "timeout 5", "powershell",
                     "pwsh", "cmd"):
        command = {"command": f"{launcher} something"}
        assert kept_rules("Bash", command, rule("Bash", f"{launcher}:*")) == [], launcher
        assert kept_rules("Bash", command, rule("Bash", f"{launcher} *")) == [], launcher
    # Monitor runs shell commands too, so its rules are checked the same way
    assert kept_rules("Monitor", {"command": "python3 x.py"}, rule("Monitor", "python3:*")) == []
    assert kept_rules("Monitor", {"command": "npm test"}, rule("Monitor", "npm test")) == ["npm test"]
    # a Bash rule on a prompt for another tool has no command to compare with
    assert kept_rules("Write", {"file_path": "/srv/x"}, rule("Bash", "ls")) == []


def test_home_wide_and_root_paths_are_dropped():
    home = str(Path.home())
    # real shapes (critic J.txt): Read of ~/.bashrc, and Write of ~/x.txt with acceptEdits and the whole home
    assert render.safe_suggestions("Read", [rule("Read", f"/{home}/**", "session")], {}) == []
    write_home = [{"type": "setMode", "mode": "acceptEdits", "destination": "session"},
                  {"type": "addDirectories", "directories": [home], "destination": "session"}]
    assert render.safe_suggestions("Write", write_home, {}) == []
    for wide in ("//**", "/**", "~/**", "~", "**", "./**", f"/{home}/../x/**", f"/{Path(home).parent}/**",
                 f"/{Path(home).parent}/*/x", "src/../../**"):
        assert kept_rules("Read", {}, rule("Read", wide)) == [], wide
    for folder in ("/", home, home + "/", str(Path(home).parent), "~", f"{home}/a/../..", "/tmp/../"):
        got = render.safe_suggestions("Write", [{"type": "addDirectories", "directories": [folder],
                                                 "destination": "session"}], {})
        assert got == [], folder
    # narrower ones stay: a folder under home, /etc (critic F.txt), a relative project rule, a domain
    assert kept_rules("Read", {}, rule("Read", f"/{home}/Apps/site/**")) == [f"/{home}/Apps/site/**"]
    assert kept_rules("Read", {}, rule("Read", "//etc/**")) == ["//etc/**"]
    assert kept_rules("Edit", {}, rule("Edit", "src/**")) == ["src/**"]
    assert kept_rules("WebFetch", {}, rule("WebFetch", "domain:example.com")) == ["domain:example.com"]
    sub = [{"type": "addDirectories", "directories": [f"{home}/Apps/x"], "destination": "session"},
           {"type": "setMode", "mode": "acceptEdits", "destination": "session"}]
    assert len(render.safe_suggestions("Write", sub, {})) == 2


def test_accept_edits_text_says_what_it_grants():
    line = render.describe_suggestions([{"type": "setMode", "mode": "acceptEdits", "destination": "session"}])[0]
    assert "rm, mv, mkdir" in line and "after restarts" in line and "`!mode default`" in line


def test_windows_paths_are_checked_as_drive_paths():
    home = r"C:\Users\alice"
    for wide in ("//c/Users/alice/**", "/c/Users/alice", "/C/users/ALICE/", r"C:\Users\alice\**", "C:/Users/**",
                 "//c/**", "/c", "c:", "D:/", r"\Users\alice\**", "~/**", "/c/Users/alice/../bob/**"):
        assert render._too_wide(wide, home=home, windows=True), wide
    for narrow in ("//c/Users/alice/proj/**", r"C:\Users\alice\proj\src", "//d/data/**", "src/**"):
        assert not render._too_wide(narrow, home=home, windows=True), narrow


def test_wildcards_only_below_a_concrete_folder():
    home = "/home/alice"
    for wide in ("//h*/**", "//home/ali?e/**", "//home/[a]lice/**", "/home/*/x", "//*/etc"):
        assert render._too_wide(wide, home=home, windows=False), wide
    for narrow in ("//home/alice/proj/**", "//home/alice/proj/*.py", "//etc/**", "//etc/host?"):
        assert not render._too_wide(narrow, home=home, windows=False), narrow


def test_more_launchers_quotes_and_assignments_are_refused():
    for prefix in ("uv run", "uvx", "npx", "pnpm dlx", "bunx", "busybox", "awk", "find", "ssh",
                   "docker run", "docker exec", "podman run", "podman exec", "&", "Start-Process", "rm",
                   "uv run bash", "'bash'", '"sh"', "FOO=1 sh", "FOO=1 make", "$X", "`x`"):
        command = {"command": f"{prefix} something"}
        assert kept_rules("Bash", command, rule("Bash", f"{prefix}:*")) == [], prefix
        assert kept_rules("PowerShell", command, rule("PowerShell", f"{prefix}:*")) == [], prefix
    # exact rm commands and normal tools stay
    assert kept_rules("Bash", {"command": "rm build/out.txt"}, rule("Bash", "rm build/out.txt")) == ["rm build/out.txt"]
    for prefix in ("uv run pytest", "npm test", "npm run", "pytest", "make test", "cargo build"):
        assert kept_rules("Bash", {"command": f"{prefix} -q"}, rule("Bash", f"{prefix}:*")) == [f"{prefix}:*"], prefix


def test_a_star_in_the_command_itself_is_not_an_exact_rule():
    """Claude Code reads every * in a shell rule as "any text", so the command's own text is a wide rule."""
    for tool in ("Bash", "PowerShell"):
        for command in ("rm build/*", "rm *", "python3 *", "ls build/*.txt", "cp * ../backup", "git * main",
                        "find . -name '*.tmp' -delete", r"rm build/\*", "echo a*b"):
            assert kept_rules(tool, {"command": command}, rule(tool, command)) == [], command
            both = {"command": f"cd site && {command}"}
            assert kept_rules(tool, both, rule(tool, command)) == [], command
        # a * at the end after a plain command is the ordinary prefix rule, and other glob characters are plain text
        assert kept_rules(tool, {"command": "git add *"}, rule(tool, "git add *")) == ["git add *"]
        assert kept_rules(tool, {"command": "rm build/a?.txt"}, rule(tool, "rm build/a?.txt")) == ["rm build/a?.txt"]
        assert kept_rules(tool, {"command": "npm test"}, rule(tool, "npm test")) == ["npm test"]


def test_web_rules_without_wide_wildcards():
    ok = ("domain:example.com", "domain:*.example.com", "domain:docs.python.org")
    for content in ok:
        assert kept_rules("WebFetch", {}, rule("WebFetch", content)) == [content], content
    for content in ("domain:*", "domain:*.com", "domain:*.", "domain:ex*mple.com", "domain:*.*.com", "*",
                    "domain:example.*", "domain:*..com"):
        assert kept_rules("WebFetch", {}, rule("WebFetch", content)) == [], content
        assert kept_rules("WebSearch", {}, rule("WebSearch", content)) == [], content


def test_more_windows_forms_of_your_home_or_a_drive_are_too_wide():
    home = r"C:\Users\alice"
    for wide in ("/C:\\Users\\alice/**", "//C:/Users/alice/**", "///c/Users/alice/**", "/c:/users/Alice/**",
                 "C:Users/alice", "c:users", "C:/Users/ALICE~1/**", "C:/Users/alice::$INDEX_ALLOCATION/x/**",
                 "C:/Users/alice./**", "C:/Users/alice /**", "//?/C:/Users/alice/proj/**", "//./C:/**"):
        assert render._too_wide(wide, home=home, windows=True), wide
    for narrow in ("C:/Users/alice/proj/**", "/C:/Users/alice/proj/**", "//c/Users/alice/proj/**"):
        assert not render._too_wide(narrow, home=home, windows=True), narrow


def test_extra_slashes_and_letter_case_on_posix():
    home = "/Users/alice"
    for wide in ("///Users/alice/**", "////**", "///Users/*/x"):
        assert render._too_wide(wide, home=home, windows=False, fold=False), wide
    # macOS disks ignore letter case: /users/ALICE is your home there
    assert render._too_wide("//users/ALICE/**", home=home, windows=False, fold=True)
    assert not render._too_wide("//users/ALICE/proj/**", home=home, windows=False, fold=True)
    # and may store a name decomposed (NFD): é as e + accent
    assert render._too_wide("//Users/Ren\u0065\u0301/**", home="/Users/Ren\u00e9", windows=False, fold=True)


def test_admin_shares_of_your_home_or_a_drive_are_too_wide():
    home = r"C:\Users\alice"
    for wide in ("//localhost/C$/Users/alice/**", r"\\localhost\c$\Users\alice\**", "//host/C$/**",
                 r"\\127.0.0.1\C$", "//?/UNC/localhost/C$/Users/alice/**"):
        assert render._too_wide(wide, home=home, windows=True), wide
    assert not render._too_wide("//localhost/C$/Users/alice/proj/**", home=home, windows=True)
