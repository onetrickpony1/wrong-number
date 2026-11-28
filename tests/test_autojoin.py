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


# The root step runs from root-owned copies, never from wrong-number in your home folder


def test_the_installer_uses_only_the_standard_library():
    import ast
    from pathlib import Path

    import wrong_number.joiner_setup as js

    tree = ast.parse(Path(js.__file__).read_text())
    allowed = {"__future__", "getpass", "json", "os", "shutil", "stat", "subprocess", "sys", "urllib", "pathlib",
               "pwd", "tomllib", "argparse"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in allowed, node.module
        elif isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in allowed for a in node.names)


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


def test_setup_and_remove_refuse_to_run_as_root(monkeypatch):
    import pytest

    from wrong_number import autojoin

    monkeypatch.setattr(autojoin.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(autojoin.sys, "platform", "linux")
    monkeypatch.setattr(autojoin.os, "geteuid", lambda: 0)
    for action in (autojoin.setup, autojoin.remove):
        with pytest.raises(SystemExit, match="with sudo"):
            action()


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


def test_root_owned_checks(tmp_path):
    from pathlib import Path

    from wrong_number.joiner_setup import chain_root_owned, safe_server

    mine = tmp_path / "x.py"
    mine.write_text("")
    assert not chain_root_owned(mine)
    if Path("/usr/bin/env").exists() and Path("/usr/bin/env").stat().st_uid == 0:
        assert chain_root_owned(Path("/usr/bin/env"))
    assert safe_server("https://x") and safe_server("http://127.0.0.1:6167") and not safe_server("http://x")
