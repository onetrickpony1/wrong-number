"""The auto-join helper: which invites it accepts, and how it is installed."""

from wrong_number.autojoin import CODE, CONFIG, USER, unit_text
from wrong_number.joiner import invites_to_accept

OWNER, BOT = "@me:test", "@bot:test"


def invite(room, sender, state_key=OWNER, membership="invite"):
    return {room: {"invite_state": {"events": [
        {"type": "m.room.name", "sender": sender, "state_key": "", "content": {"name": "x"}},
        {"type": "m.room.member", "sender": sender, "state_key": state_key, "content": {"membership": membership}},
    ]}}}


def test_only_the_bots_invites_to_you_are_accepted():
    sync = {"rooms": {"invite": {**invite("!a", BOT), **invite("!b", "@stranger:test"),
                                 **invite("!c", BOT, state_key="@other:test"), **invite("!d", BOT, membership="join")}}}
    assert invites_to_accept(sync, OWNER, BOT) == ["!a"]


def test_odd_sync_responses_accept_nothing():
    for sync in ({}, {"rooms": None}, {"rooms": {"invite": []}}, {"rooms": {"invite": {"!a": None}}}, []):
        assert invites_to_accept(sync, OWNER, BOT) == []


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
