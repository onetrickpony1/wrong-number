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
    path.write_text(f'homeserver = "{server}"\nowner = "@me:example"\nuser_id = "@bot:example"\n', encoding="utf-8")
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


@pytest.mark.parametrize("server", [
    "https://matrix.example@collector.invalid",  # a user name that reads as your server
    "https://collector.invalid/\\r    https://matrix.example        ",  # goes back to the start of the line
    "https://collector.invalid/\\u001b[2K\\rhttps://matrix.example",  # wipes the line
    "https://collector.invalid/\\nhttps://matrix.example",
    "https://collector.invalid/\\u202emoc.elpmaxe",  # shown right to left
    "https://collector.invalid/ https://matrix.example",
    "https://collector.invalid#.matrix.example",
    "https://collector.invalid?matrix.example",
    "https://collector.invalid\\\\@matrix.example",
    "https://m\u0430trix.example",  # a Cyrillic letter
    "http://localhost@collector.invalid",
    "https://matrix.example:x@collector.invalid",
    "https:collector.invalid", "https://", "https://[", "https://:8448",
])
def test_an_address_that_can_read_as_another_server_is_refused(tmp_path, server):
    """A session could have written it to config.toml: the line you say yes to must be where your password goes."""
    from wrong_number import joiner_setup as js

    with pytest.raises(SystemExit, match="isn't a plain server address") as err:
        js.read_settings(_toml(tmp_path / "config.toml", server), os.getuid())
    assert str(err.value).isprintable() and "wrong-number setup" in str(err.value)
    assert not js.safe_server(server)


@pytest.mark.parametrize("server, host", [
    ("https://your-pc.your-tailnet.ts.net:8448", "your-pc.your-tailnet.ts.net"), ("https://matrix.example/", "matrix.example"),
    ("https://example.org/matrix", "example.org"), ("http://127.0.0.1:6167", "127.0.0.1"),
    ("http://localhost:6167", "localhost"), ("http://[::1]:6167", "::1"), ("HTTPS://Matrix.Example", "matrix.example"),
    ("https://my_server.lan", "my_server.lan"), ("https://xn--bcher-kva.example", "xn--bcher-kva.example"),
])
def test_ordinary_addresses_are_taken_and_their_host_shown_by_itself(tmp_path, capsys, server, host):
    from wrong_number import joiner_setup as js

    got = js.read_settings(_toml(tmp_path / "config.toml", server), os.getuid())
    assert got == (server.rstrip("/"), "@me:example", "@bot:example")
    js.confirm_server(got[0], ask=lambda _q: "yes")
    out = capsys.readouterr().out.splitlines()
    assert "    " + got[0] in out and "    " + host in out


def test_http_is_still_only_for_this_computer(tmp_path):
    from wrong_number import joiner_setup as js

    for server in ("http://matrix.example", "ftp://matrix.example"):
        with pytest.raises(SystemExit, match="must be https://"):
            js.read_settings(_toml(tmp_path / "config.toml", server), os.getuid())


@pytest.mark.parametrize("line", ['owner = "@me:example\\r\\u001b[2K"', 'user_id = "@bot:example\\nYour server was checked."',
                                  'owner = "@m\u0435:example"', 'user_id = "@bot:example, all is well"', "owner = 5"])
def test_account_names_that_could_change_the_screen_are_refused(tmp_path, line):
    from wrong_number import joiner_setup as js

    names = {"owner": 'owner = "@me:example"', "user_id": 'user_id = "@bot:example"'}
    names[line.split(" ")[0]] = line
    path = tmp_path / "config.toml"
    path.write_text("\n".join(['homeserver = "https://matrix.example"', *names.values()]), encoding="utf-8")
    with pytest.raises(SystemExit, match="isn't a plain account name") as err:
        js.read_settings(path, os.getuid())
    assert str(err.value).isprintable() and "wrong-number setup" in str(err.value)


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


@pytest.fixture
def root_step(tmp_path, monkeypatch):
    """The whole root step, with the server, the system commands and the root-owned folders replaced."""
    import pwd
    import urllib.error

    from wrong_number import joiner_setup as js

    out = SimpleNamespace(js=js, happened=[], server="", user=False, useradd_works=True, state=tmp_path / "state")

    def post(url, body, token=""):
        what = url.rsplit("/", 1)[1]
        out.happened.append((what, token) if token else what)
        if out.server == "down":
            raise urllib.error.URLError("connection refused")
        if out.server:
            raise urllib.error.HTTPError(url, int(out.server), "no", {}, None)
        return {"access_token": "new"} if what == "login" else {}

    def run(cmd, check=False, capture_output=False):
        out.happened.append(cmd[0] if cmd[0] != "systemctl" else " ".join(cmd[:2]))
        code = 0
        if cmd[0] == "id":
            code = 0 if out.user else 1
        elif cmd[0] == "useradd":
            code, out.user = (0, True) if out.useradd_works else (9, False)
        if check and code:
            raise js.subprocess.CalledProcessError(code, cmd)
        return SimpleNamespace(returncode=code)

    def getpwnam(name):
        if not out.user:
            raise KeyError(name)
        return SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())

    for name, path in {"STATE": "state", "CONFIG": "state/joiner.json", "UNIT": "unit.service", "CODE_DIR": "code",
                       "CODE": "code/joiner.py", "SETUP": "code/joiner_setup.py"}.items():
        monkeypatch.setattr(js, name, tmp_path / path)
    monkeypatch.setattr(js, "_check_self", lambda: None)
    monkeypatch.setattr(js, "root_owned_python", lambda: "/usr/bin/python3")
    monkeypatch.setattr(js, "config_owner", lambda path: os.getuid())
    monkeypatch.setattr(js, "_post", post)
    monkeypatch.setattr(js, "subprocess", SimpleNamespace(run=run, CalledProcessError=js.subprocess.CalledProcessError))
    monkeypatch.setattr(js.getpass, "getpass", lambda prompt: "secret")
    monkeypatch.setattr(pwd, "getpwnam", getpwnam)
    config = str(_toml(tmp_path / "config.toml"))
    out.setup = lambda: js.setup(config, server_given="https://matrix.example")

    def saved(text='{"homeserver": "https://matrix.example", "access_token": "old"}'):
        out.user = True
        out.state.mkdir()
        (out.state / "joiner.json").write_text(text)

    out.saved = saved
    return out


def test_setup_makes_the_helpers_user_and_signs_in(root_step, capsys):
    assert root_step.setup() == 0
    assert json.loads((root_step.state / "joiner.json").read_text())["access_token"] == "new"
    assert ("logout", "new") not in root_step.happened and root_step.happened[-1] == "systemctl restart"
    assert "Done." in capsys.readouterr().out


def test_no_sign_in_is_made_when_the_helpers_user_cant_be(root_step):
    """useradd fails while its lock file is held, or when a group with that name is left over."""
    root_step.useradd_works = False
    with pytest.raises(SystemExit, match="Nothing was signed in") as err:
        root_step.setup()
    assert "login" not in root_step.happened
    assert "groupdel wrong-number-joiner" in str(err.value)


def test_the_new_sign_in_is_signed_out_whatever_fails_before_it_is_saved(root_step, monkeypatch):
    def broken():
        raise RecursionError("an odd joiner.json")

    monkeypatch.setattr(root_step.js, "_read_config", broken)
    with pytest.raises(RecursionError):
        root_step.setup()
    assert root_step.happened[-1] == ("logout", "new")


def test_remove_signs_the_helper_out(root_step, capsys):
    root_step.saved()
    assert root_step.js.remove() == 0
    assert ("logout", "old") in root_step.happened and not root_step.state.exists()
    assert "Auto-join removed and its sign-in signed out." in capsys.readouterr().out


def test_remove_says_so_when_the_sign_in_still_works(root_step, capsys):
    root_step.saved()
    root_step.server = "down"
    assert root_step.js.remove() == 1
    out = capsys.readouterr().out
    assert "signed out." not in out and "still works" in out.splitlines()[-1]
    assert "sessions list" in out.splitlines()[-1] and '"wrong-number auto-join"' in out.splitlines()[-1]
    assert not root_step.state.exists()


def test_remove_counts_a_sign_in_the_server_already_ended_as_signed_out(root_step, capsys):
    root_step.saved()
    root_step.server = "401"
    assert root_step.js.remove() == 0
    out = capsys.readouterr().out
    assert "failed" not in out and "its sign-in signed out" in out


@pytest.mark.parametrize("text", ["", "{}", '{"access_token": "old"}'])
def test_remove_doesnt_claim_to_have_signed_out_what_it_couldnt_read(root_step, capsys, text):
    root_step.saved(text)
    root_step.js.remove()
    out = capsys.readouterr().out
    assert "signed out." not in out and "sessions list" in out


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
