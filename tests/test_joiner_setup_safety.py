"""The auto-join installer, which runs as root: whose config it reads, where your password goes, and how it
writes and replaces the helper's sign-in."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# The installer runs as root on Linux with systemd: these tests use user ids, pwd and O_NOFOLLOW
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="the auto-join installer runs as root on Linux with systemd only")


def _toml(path, server="https://matrix.example"):
    path.write_text(f'homeserver = "{server}"\nowner = "@me:example"\nuser_id = "@bot:example"\n')
    return path


def test_the_installer_reads_only_your_own_plain_config_file(tmp_path):
    from wrong_number import joiner_setup as js

    me = os.getuid()
    good = _toml(tmp_path / "config.toml")
    assert js.read_settings(good, me) == ("https://matrix.example", "@me:example", "@bot:example")
    secret = tmp_path / "shadowlike"
    secret.write_text("root:$6$SECRETHASH:19000:0:99999:7:::\n")
    link = tmp_path / "link.toml"
    link.symlink_to(secret)
    with pytest.raises(SystemExit, match="not a link"):
        js.read_settings(link, me)
    with pytest.raises(SystemExit, match="isn't owned by your account"):
        js.read_settings(good, me + 1)
    with pytest.raises(SystemExit) as err:
        js.read_settings(secret, me)
    assert "SECRETHASH" not in str(err.value) and "isn't valid TOML" in str(err.value)
    big = tmp_path / "big.toml"
    big.write_bytes(b"#" * (js.MAX_CONFIG_BYTES + 1))
    with pytest.raises(SystemExit, match="too big"):
        js.read_settings(big, me)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(SystemExit, match="plain file"):
        js.read_settings(fifo, me)
    with pytest.raises(SystemExit, match="run `wrong-number setup` first"):
        js.read_settings(tmp_path / "missing.toml", me)


def test_the_config_owner_is_the_account_that_ran_sudo(monkeypatch, tmp_path):
    from wrong_number import joiner_setup as js

    monkeypatch.setenv("SUDO_UID", "1234")
    assert js.config_owner(tmp_path / "config.toml") == 1234
    monkeypatch.delenv("SUDO_UID")
    import pwd

    me = pwd.getpwuid(os.getuid())
    assert js.config_owner(Path(me.pw_dir) / ".config" / "wrong-number" / "config.toml") == me.pw_uid


def test_your_password_only_goes_to_a_server_you_confirmed(capsys):
    """The reviewer's proof: config.toml can point the installer at a session's own listener."""
    from wrong_number import joiner_setup as js

    server = "http://127.0.0.1:9999"
    with pytest.raises(SystemExit, match="doesn't match"):
        js.confirm_server(server, "https://matrix.example")
    assert server in capsys.readouterr().out  # shown, big and clear
    js.confirm_server(server, server + "/")  # typed by you and matching
    with pytest.raises(SystemExit, match="needs --server"):
        js.confirm_server(server, "", password_stdin=True)
    js.confirm_server(server, server, password_stdin=True)
    for answer in ("", "no", "y"):
        with pytest.raises(SystemExit, match="nothing was sent"):
            js.confirm_server(server, ask=lambda _q, a=answer: a)

    def eof(_q):
        raise EOFError

    with pytest.raises(SystemExit):
        js.confirm_server(server, ask=eof)
    js.confirm_server(server, ask=lambda _q: "Yes")


def test_the_root_step_takes_the_server_on_the_command_line(monkeypatch):
    from wrong_number import joiner_setup as js

    got = []
    monkeypatch.setattr(js, "setup", lambda *a: got.append(a) or 0)
    js.main(["setup", "--password-stdin", "--server", "https://matrix.example"])
    assert got == [("", True, "https://matrix.example")]


def test_the_sign_in_file_is_written_without_following_links(tmp_path):
    from wrong_number import joiner_setup as js

    state = tmp_path / "state"
    state.mkdir()
    config = state / "joiner.json"
    target = tmp_path / "target"
    target.write_text("keep me")
    (state / "joiner.json.tmp").symlink_to(target)  # left there by the helper's user
    js.write_config({"access_token": "t"}, os.getuid(), os.getgid(), state, config)
    assert target.read_text() == "keep me"
    assert json.loads(config.read_text()) == {"access_token": "t"} and not config.is_symlink()
    assert (config.stat().st_mode & 0o777) == 0o600
    assert not (state / "joiner.json.tmp").exists()
    linked = tmp_path / "linked"
    linked.symlink_to(state)
    with pytest.raises(SystemExit, match="is a link"):
        js.write_config({}, os.getuid(), os.getgid(), linked, linked / "joiner.json")


def test_reading_the_old_sign_in_file_doesnt_follow_links(tmp_path, monkeypatch):
    from wrong_number import joiner_setup as js

    other = tmp_path / "other.json"
    other.write_text('{"access_token": "not-the-helpers"}')
    link = tmp_path / "joiner.json"
    link.symlink_to(other)
    monkeypatch.setattr(js, "CONFIG", link)
    assert js._read_config() == {}
    link.unlink()
    link.write_text('{"access_token": "old"}')
    assert js._read_config() == {"access_token": "old"}


@pytest.fixture
def installer(tmp_path, monkeypatch):
    from wrong_number import joiner_setup as js

    monkeypatch.setattr(js, "STATE", tmp_path / "state")
    monkeypatch.setattr(js, "CONFIG", tmp_path / "state" / "joiner.json")
    monkeypatch.setattr(js, "UNIT", tmp_path / "unit.service")
    out = SimpleNamespace(logged_out=[], ran=[], fail="")

    def run_(*cmd):
        out.ran.append(cmd)
        if out.fail and out.fail in cmd:
            raise js.subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(js, "_run", run_)
    monkeypatch.setattr(js, "_logout", lambda cfg: out.logged_out.append(cfg["access_token"]))

    def old(server="https://matrix.example"):
        (tmp_path / "state").mkdir(exist_ok=True)
        (tmp_path / "state" / "joiner.json").write_text(json.dumps({"homeserver": server, "access_token": "old"}))

    out.old = old
    out.new = {"homeserver": "https://matrix.example", "owner": "@me:example", "bot": "@bot:example",
               "access_token": "new"}
    out.install = lambda: js.install(out.new, "/usr/bin/python3", os.getuid(), os.getgid())
    out.js = js
    return out


def test_the_old_sign_in_is_signed_out_even_when_systemctl_fails(installer):
    installer.old()
    installer.fail = "restart"
    with pytest.raises(installer.js.subprocess.CalledProcessError):
        installer.install()
    assert installer.logged_out == ["old"]
    assert json.loads(installer.js.CONFIG.read_text())["access_token"] == "new"


def test_the_old_sign_in_is_signed_out_after_a_good_install(installer):
    installer.old()
    installer.install()
    assert installer.logged_out == ["old"] and installer.ran[-1][-1].endswith(".service")


def test_an_old_sign_in_for_another_server_isnt_sent_there(installer, capsys):
    installer.old("https://collector.invalid")
    installer.install()
    assert installer.logged_out == [] and "another server" in capsys.readouterr().out


def test_the_new_sign_in_is_signed_out_when_it_cant_be_saved(installer, monkeypatch):
    installer.old()

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(installer.js, "write_config", broken)
    with pytest.raises(OSError):
        installer.install()
    assert installer.logged_out == ["new"] and installer.ran == []


def test_the_printed_steps_never_carry_the_server_from_config(monkeypatch, capsys, tmp_path):
    from wrong_number import autojoin

    monkeypatch.setattr(autojoin.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(autojoin.sys, "platform", "linux")
    autojoin.setup(str(_toml(tmp_path / "config.toml", "https://collector.invalid")))
    out = capsys.readouterr().out
    assert "collector.invalid" not in out and "check it is your own Matrix server" in out
    autojoin.setup(str(tmp_path / "config.toml"), password_stdin=True)
    out = capsys.readouterr().out
    assert "--password-stdin --server YOUR-SERVER-ADDRESS" in out and "collector.invalid" not in out
