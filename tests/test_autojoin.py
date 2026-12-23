"""The auto-join helper: which invites it accepts, and how it is installed."""

import sys

import pytest

from wrong_number.autojoin import CODE, CONFIG, USER, unit_text
from wrong_number.joiner import invites_to_accept

OWNER, BOT = "@me:test", "@bot:test"

# Installing auto-join needs Linux with systemd (root-owned files, a system user, POSIX paths), so the tests of
# the installer itself only run there. Choosing which invites to accept is plain Python and is tested everywhere.
linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="auto-join is installed with systemd, so it runs on Linux only")


def invite(room, sender, state_key=OWNER, membership="invite"):
    return {room: {"invite_state": {"events": [
        {"type": "m.room.name", "sender": sender, "state_key": "", "content": {"name": "x"}},
        {"type": "m.room.member", "sender": sender, "state_key": state_key, "content": {"membership": membership}},
    ]}}}


def test_only_the_bots_invites_to_you_are_accepted():
    sync = {"rooms": {"invite": {**invite("!a", BOT), **invite("!b", "@stranger:test"),
                                 **invite("!c", BOT, state_key="@other:test"), **invite("!d", BOT, membership="join")}}}
    assert invites_to_accept(sync, OWNER, BOT) == ["!a"]


def test_a_forged_bot_invite_in_another_servers_invite_state_is_not_accepted():
    # Another server's unsigned room summary comes first, then your server adds the real invite (sender: them)
    forged = {"type": "m.room.member", "sender": BOT, "state_key": OWNER, "content": {"membership": "invite"}}
    real = {"type": "m.room.member", "sender": "@x:evil.test", "state_key": OWNER, "content": {"membership": "invite"},
            "event_id": "$real", "origin_server_ts": 1}
    create = {"type": "m.room.create", "sender": "@x:evil.test", "state_key": "", "content": {}}
    for events in ([create, forged, real], [create, real, forged]):
        sync = {"rooms": {"invite": {"!evil:evil.test": {"invite_state": {"events": events}}}}}
        assert invites_to_accept(sync, OWNER, BOT) == []
    # The bot's own invite, with the bot's member event next to it, is still accepted
    bot_member = {"type": "m.room.member", "sender": BOT, "state_key": BOT, "content": {"membership": "join"}}
    own = {**forged, "event_id": "$i"}
    sync = {"rooms": {"invite": {"!ok": {"invite_state": {"events": [create, bot_member, own]}}}}}
    assert invites_to_accept(sync, OWNER, BOT) == ["!ok"]


def test_odd_sync_responses_accept_nothing():
    for sync in ({}, {"rooms": None}, {"rooms": {"invite": []}}, {"rooms": {"invite": {"!a": None}}}, [],
                 {"rooms": {"invite": {"!a": []}}}, {"rooms": {"invite": {"!a": {"invite_state": {"events": None}}}}},
                 {"rooms": {"invite": {"!a": {"invite_state": {"events": [None, "x"]}}}}}):
        assert invites_to_accept(sync, OWNER, BOT) == []


@linux_only
def test_the_service_runs_as_its_own_user_from_root_owned_code():
    text = unit_text("/usr/bin/python3.14")
    assert f"User={USER}" in text and f"ExecStart=/usr/bin/python3.14 -I {CODE} {CONFIG}" in text
    assert "ProtectHome=yes" in text and "NoNewPrivileges=yes" in text and "RestartPreventExitStatus=3" in text
    assert str(CODE).startswith("/usr/local/lib/") and str(CONFIG).startswith("/var/lib/")


def test_the_helper_uses_only_the_standard_library():
    import ast
    from pathlib import Path

    import wrong_number.joiner as joiner

    tree = ast.parse(Path(joiner.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in {"__future__", "urllib"}
        elif isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in {"json", "sys", "time", "urllib"} for a in node.names)


# The root step runs from root-owned copies, never from wrong-number in your home folder


def test_the_installer_uses_only_the_standard_library():
    import ast
    from pathlib import Path

    import wrong_number.joiner_setup as js

    tree = ast.parse(Path(js.__file__).read_text())
    allowed = {"__future__", "getpass", "json", "os", "re", "shutil", "stat", "subprocess", "sys", "urllib", "pathlib",
               "pwd", "tomllib", "argparse"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in allowed, node.module
        elif isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in allowed for a in node.names)


@linux_only
def test_setup_prints_the_steps_and_does_no_root_work(monkeypatch, capsys, tmp_path):
    import hashlib

    from wrong_number import autojoin

    monkeypatch.setattr(autojoin.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(autojoin.sys, "platform", "linux")
    ran = []
    monkeypatch.setattr(autojoin.subprocess, "run", lambda *a, **k: ran.append(a))
    assert autojoin.setup(str(tmp_path / "config.toml")) == 0
    out = capsys.readouterr().out
    assert ran == []  # nothing run, nothing written
    assert "sudo install -m 644 -o root -g root" in out and "/usr/local/lib/wrong-number/" in out
    assert f"-I {autojoin.SETUP} setup --config {tmp_path / 'config.toml'}" in out
    for path in autojoin.SOURCES:
        assert f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}" in out
    assert "release notes" in out


@linux_only
def test_setup_and_remove_refuse_to_run_as_root(monkeypatch):
    import pytest

    from wrong_number import autojoin

    monkeypatch.setattr(autojoin.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(autojoin.sys, "platform", "linux")
    monkeypatch.setattr(autojoin.os, "geteuid", lambda: 0)
    for action in (autojoin.setup, autojoin.remove):
        with pytest.raises(SystemExit, match="with sudo"):
            action()


@linux_only
def test_the_root_step_refuses_a_copy_in_your_home_folder(monkeypatch):
    from types import SimpleNamespace

    import pytest

    from wrong_number import joiner_setup as js

    monkeypatch.setattr(js.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(js.sys, "platform", "linux")
    monkeypatch.setattr(js.os, "geteuid", lambda: 0)
    monkeypatch.setattr(js.sys, "flags", SimpleNamespace(isolated=0))
    with pytest.raises(SystemExit, match="isolated"):
        js.setup()
    monkeypatch.setattr(js.sys, "flags", SimpleNamespace(isolated=1))
    with pytest.raises(SystemExit, match="root-owned copy"):
        js.setup()  # this copy is in the project folder, owned by you
    with pytest.raises(SystemExit, match="root-owned copy"):
        js.remove()


def test_other_systems_are_told_it_needs_linux(monkeypatch, capsys):
    """On Windows and macOS `wrong-number auto-join` says so plainly, before anything that only Linux has."""
    from wrong_number import autojoin, cli

    for platform in ("win32", "darwin"):
        monkeypatch.setattr(autojoin.sys, "platform", platform)
        monkeypatch.delattr(autojoin.os, "geteuid", raising=False)
        for action in ("setup", "remove"):
            with pytest.raises(SystemExit, match="needs Linux with systemd"):
                cli.main(["auto-join", action])
        assert cli.main(["auto-join", "status"]) == 1
        assert "needs Linux with systemd" in capsys.readouterr().out


def test_root_owned_checks(tmp_path):
    from pathlib import Path

    from wrong_number.joiner_setup import chain_root_owned, safe_server

    mine = tmp_path / "x.py"
    mine.write_text("")
    assert not chain_root_owned(mine)
    if Path("/usr/bin/env").exists() and Path("/usr/bin/env").stat().st_uid == 0:
        assert chain_root_owned(Path("/usr/bin/env"))
    assert safe_server("https://x") and safe_server("http://127.0.0.1:6167") and not safe_server("http://x")


# Closed chats: rooms the bot removed you from are forgotten, so they leave Element X's list


def left_room(room, *members, where="timeline"):
    events = [{"type": "m.room.member", "sender": sender, "state_key": key, "content": {"membership": m}}
              for sender, key, m in members]
    return {room: {where: {"events": events}}}


def test_the_sync_filter_brings_only_membership_changes():
    from wrong_number.joiner import SYNC_FILTER

    room = SYNC_FILTER["room"]
    # include_leave makes continuwuity send every room you ever left on every sync, so the long-poll never waited
    assert not room.get("include_leave") and room["timeline"]["types"] == ["m.room.member"]
    assert 0 < room["timeline"]["limit"] <= 10
    assert room["state"]["types"] == [] and room["ephemeral"]["types"] == []
    assert SYNC_FILTER["presence"]["types"] == [] and SYNC_FILTER["account_data"]["types"] == []


def joined_room(room, *changes, where="timeline"):
    """A joined room whose sync carries these membership changes: (sender, state_key, membership, reason)."""
    events = [{"type": "m.room.member", "sender": snd, "state_key": key,
               "content": {"membership": m, **({"reason": r} if r else {})}} for snd, key, m, r in changes]
    return {room: {where: {"events": events}}}


def test_only_chats_the_bot_closed_are_left():
    from wrong_number.joiner import CLOSED_REASON, rooms_to_leave

    sync = {"rooms": {"join": {
        **joined_room("!closed", (BOT, BOT, "leave", CLOSED_REASON)),
        **joined_room("!closed-state", (BOT, BOT, "leave", CLOSED_REASON), where="state"),
        **joined_room("!bot-just-left", (BOT, BOT, "leave", "")),
        **joined_room("!other-reason", (BOT, BOT, "leave", "bye")),
        **joined_room("!kicked-bot", ("@admin:test", BOT, "leave", CLOSED_REASON)),
        **joined_room("!back-again", (BOT, BOT, "leave", CLOSED_REASON), (BOT, BOT, "join", "")),
        "!no-events": {},
    }}}
    assert sorted(rooms_to_leave(sync, OWNER, BOT)) == ["!closed", "!closed-state"]


def test_odd_sync_responses_leave_nothing():
    from wrong_number.joiner import rooms_to_leave

    for sync in ({}, {"rooms": None}, {"rooms": {"join": []}}, {"rooms": {"join": {"!a": None}}},
                 {"rooms": {"join": {"!a": {"timeline": {"events": [None, "x"]}}}}}, []):
        assert rooms_to_leave(sync, OWNER, BOT) == []


def test_only_rooms_the_bot_made_are_left():
    from wrong_number.joiner import made_by

    assert made_by([{"type": "m.room.create", "state_key": "", "sender": BOT, "content": {}}], BOT)
    assert made_by([{"type": "m.room.create", "state_key": "", "sender": BOT, "content": {"creator": BOT}}], BOT)
    assert not made_by([{"type": "m.room.create", "state_key": "", "sender": OWNER, "content": {}}], BOT)
    assert not made_by([{"type": "m.room.create", "state_key": "", "sender": BOT, "content": {"creator": OWNER}}], BOT)
    assert not made_by([], BOT) and not made_by({}, BOT) and not made_by([None], BOT)


def test_the_helper_joins_invites_and_leaves_closed_chats(tmp_path, monkeypatch):
    import json

    from wrong_number import joiner

    cfg = tmp_path / "joiner.json"
    cfg.write_text(json.dumps({"homeserver": "http://127.0.0.1:1", "access_token": "t", "owner": OWNER, "bot": BOT}))
    calls = []
    syncs = [{"next_batch": "s1", "rooms": {"invite": invite("!new", BOT), "join": {
        **joined_room("!closed", (BOT, BOT, "leave", joiner.CLOSED_REASON)),
        **joined_room("!yours", (BOT, BOT, "leave", joiner.CLOSED_REASON))}}}]
    made = {"!closed": BOT, "!yours": OWNER}

    def call(server, token, method, path, body=None, timeout=60):
        calls.append((method, path.split("?")[0], body))
        if "/sync" in path:
            if not syncs:
                raise joiner.SignedOut()
            return syncs.pop(0)
        if path.endswith("/state"):
            room = "!closed" if "closed" in path else "!yours"
            return [{"type": "m.room.create", "state_key": "", "sender": made[room], "content": {}}]
        return {}

    monkeypatch.setattr(joiner, "_call", call)
    monkeypatch.setattr(joiner, "LEAVE_DELAY", 0)
    monkeypatch.setattr(joiner.time, "sleep", lambda s: None)
    assert joiner.run(str(cfg)) == joiner.EXIT_SIGNED_OUT
    posts = [(m, p) for m, p, _ in calls if m == "POST"]
    assert ("POST", "/_matrix/client/v3/rooms/%21new/join") in posts
    assert ("POST", "/_matrix/client/v3/rooms/%21closed/leave") in posts
    assert not any("yours" in p for _, p in posts)  # you made it: you stay
    assert not any("forget" in p for _, p in posts)
    assert all(b == {} for m, _, b in calls if m == "POST")  # nothing is ever sent but empty bodies


def helper_config(tmp_path):
    import json

    cfg = tmp_path / "joiner.json"
    cfg.write_text(json.dumps({"homeserver": "http://127.0.0.1:1", "access_token": "t", "owner": OWNER, "bot": BOT}))
    return str(cfg)


def leaving_run(tmp_path, monkeypatch, syncs, failures):
    """Run the helper over the syncs, with failures (exceptions, by request) raised first; the leaves sent, by sync."""
    from wrong_number import joiner

    leaves, done = [], []

    def call(server, token, method, path, body=None, timeout=60):
        if "/sync" in path:
            if not syncs:
                raise joiner.SignedOut()
            done.append(1)
            return syncs.pop(0)
        what = path.rsplit("/", 1)[1]
        if failures.get(what):
            raise failures[what].pop(0)
        if what == "leave":
            leaves.append((len(done), path))
        return [{"type": "m.room.create", "state_key": "", "sender": BOT, "content": {}}] if what == "state" else {}

    monkeypatch.setattr(joiner, "_call", call)
    monkeypatch.setattr(joiner.time, "sleep", lambda s: None)
    assert joiner.run(helper_config(tmp_path)) == joiner.EXIT_SIGNED_OUT
    return leaves


def http_error(code):
    import urllib.error

    return urllib.error.HTTPError("http://127.0.0.1:1", code, "no", {}, None)


def closed_sync(token="s1"):
    from wrong_number.joiner import CLOSED_REASON

    return {"next_batch": token, "rooms": {"join": joined_room("!closed", (BOT, BOT, "leave", CLOSED_REASON))}}


LEAVE_CLOSED = "/_matrix/client/v3/rooms/%21closed/leave"


@pytest.mark.parametrize("failures", [{"state": [502]}, {"leave": [429]}, {"state": [None], "leave": [None, 500]}])
def test_leaving_a_closed_chat_is_tried_again_after_a_failure(tmp_path, monkeypatch, failures):
    tries = sum(len(v) for v in failures.values())
    failures = {k: [http_error(c) if c else OSError("connection refused") for c in v] for k, v in failures.items()}
    later = [{"next_batch": f"s{n}"} for n in range(2, 7)]
    # Left once, on the first sync where nothing fails, and not again after that
    assert leaving_run(tmp_path, monkeypatch, [closed_sync(), *later], failures) == [(tries + 1, LEAVE_CLOSED)]


@pytest.mark.parametrize("code", [403, 404])
def test_a_closed_chat_you_already_left_isnt_tried_again(tmp_path, monkeypatch, code):
    failures = {"state": [http_error(code)]}
    assert leaving_run(tmp_path, monkeypatch, [closed_sync(), {"next_batch": "s2"}], failures) == []


@pytest.mark.parametrize("rooms", [
    {"leave": {"!closed": {}}},  # you left it on your phone
    {"join": {"!closed": {"timeline": {"events": [
        {"type": "m.room.member", "state_key": BOT, "sender": BOT, "content": {"membership": "join"}}]}}}},
])
def test_a_chat_that_is_no_longer_closed_isnt_left_later(tmp_path, monkeypatch, rooms):
    syncs = [closed_sync(), {"next_batch": "s2", "rooms": rooms}, {"next_batch": "s3"}]
    assert leaving_run(tmp_path, monkeypatch, syncs, {"state": [http_error(502)]}) == []


def test_the_helper_never_spins_when_the_server_answers_at_once(tmp_path, monkeypatch):
    from wrong_number import joiner

    # The first sync moves on; the next ones come back at once with the same token, as continuwuity did
    syncs = [{"next_batch": "s1"}, {"next_batch": "s1", "rooms": {"leave": {"!old": {}}}}, {"next_batch": "s1"},
             {"next_batch": "s2"}]
    sleeps = []

    def call(server, token, method, path, body=None, timeout=60):
        if not syncs:
            raise joiner.SignedOut()
        return syncs.pop(0)

    monkeypatch.setattr(joiner, "_call", call)
    monkeypatch.setattr(joiner.time, "sleep", sleeps.append)
    assert joiner.run(helper_config(tmp_path)) == joiner.EXIT_SIGNED_OUT
    # One pause per round: a long one when the token didn't move, the rest of a second when it did
    assert len(sleeps) == 4 and sleeps[1:3] == [joiner.NO_PROGRESS_WAIT] * 2 and joiner.NO_PROGRESS_WAIT >= 1
    assert all(0.5 < s <= 1 for s in (sleeps[0], sleeps[3]))

    # A server that never gives a token, or a new token on every instant answer, can't make it spin either
    for answers, long_waits in (([{}] * 3, 3), ([{"next_batch": str(i)} for i in range(3)], 0)):
        syncs[:] = answers
        sleeps.clear()
        assert joiner.run(helper_config(tmp_path)) == joiner.EXIT_SIGNED_OUT
        assert len(sleeps) == 3 and sleeps.count(joiner.NO_PROGRESS_WAIT) == long_waits
        assert all(s > 0.5 for s in sleeps)


def test_a_withdrawn_invite_is_not_joined(tmp_path, monkeypatch):
    from wrong_number import joiner

    syncs = [{"next_batch": "s1", "rooms": {"invite": invite("!gone", BOT), "leave": {"!gone": {}}}}]
    posts = []

    def call(server, token, method, path, body=None, timeout=60):
        if method == "POST":
            posts.append(path)
            return {}
        if not syncs:
            raise joiner.SignedOut()
        return syncs.pop(0)

    monkeypatch.setattr(joiner, "_call", call)
    monkeypatch.setattr(joiner.time, "sleep", lambda s: None)
    assert joiner.run(helper_config(tmp_path)) == joiner.EXIT_SIGNED_OUT
    assert posts == []
