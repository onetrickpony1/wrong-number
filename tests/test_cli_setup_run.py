"""cli.cmd_setup and cli.cmd_run / _run: happy and error paths, with the Matrix client and transport mocked."""
import argparse
import asyncio
import sys

import nio
import pytest

from wrong_number import cli, matrix
from wrong_number.config import Config, load_config, save_config


def setup_args(**kw):
    base = dict(homeserver="http://127.0.0.1:6167/", bot="@bot:test", owner="@me:test", folder="/tmp")
    base.update(kw)
    return argparse.Namespace(**base)


class FakeClient:
    """Stands in for nio.AsyncClient during setup."""

    instances: list = []
    login_ok = True
    room_ok = True

    def __init__(self, homeserver, user_id=""):
        self.homeserver, self.user_id = homeserver, user_id
        self.access_token = ""
        self.closed = False
        self.logged_out = False
        self.created = []
        FakeClient.instances.append(self)

    async def login(self, password, device_name=""):
        self.password = password
        if not FakeClient.login_ok:
            return nio.LoginError("M_FORBIDDEN: bad password")
        return nio.LoginResponse(self.user_id, "DEV1", "newtoken")

    async def room_create(self, **kw):
        self.created.append(kw)
        if not FakeClient.room_ok:
            return nio.RoomCreateError("denied")
        return nio.RoomCreateResponse("!lobby:test")

    async def logout(self):
        self.logged_out = True

    async def close(self):
        self.closed = True


@pytest.fixture
def fake_client(monkeypatch):
    FakeClient.instances, FakeClient.login_ok, FakeClient.room_ok = [], True, True
    monkeypatch.setattr(nio, "AsyncClient", FakeClient)
    monkeypatch.setenv("WRONG_NUMBER_PASSWORD", "pw")
    return FakeClient


def test_setup_happy_path_saves_settings_and_makes_the_lobby(fake_client, capsys):
    assert cli.cmd_setup(setup_args()) == 0
    cfg = load_config()
    assert (cfg.homeserver, cfg.user_id, cfg.owner) == ("http://127.0.0.1:6167", "@bot:test", "@me:test")
    assert cfg.access_token == "newtoken" and cfg.device_id == "DEV1"
    from wrong_number.config import State
    assert State().lobby == "!lobby:test"
    client = fake_client.instances[0]
    assert client.password == "pw" and client.closed
    assert client.created[0]["invite"] == ["@me:test"]
    out = capsys.readouterr().out
    assert "Signed in" in out and "Accept the invite" in out


def test_setup_signs_out_the_previous_devices_token(fake_client):
    save_config(Config(homeserver="http://127.0.0.1:6167", user_id="@bot:test", owner="@me:test",
                       access_token="oldtoken", device_id="OLD"))
    assert cli.cmd_setup(setup_args()) == 0
    old = [c for c in fake_client.instances if c.access_token == "oldtoken"]
    assert len(old) == 1 and old[0].logged_out and old[0].closed
    assert load_config().access_token == "newtoken"


def test_setup_wrong_password_saves_nothing(fake_client, capsys):
    fake_client.login_ok = False
    assert cli.cmd_setup(setup_args()) == 1
    assert "Sign-in failed" in capsys.readouterr().err
    assert load_config().access_token == ""
    assert fake_client.instances[0].closed


def test_setup_lobby_failure_is_reported(fake_client, capsys):
    fake_client.room_ok = False
    assert cli.cmd_setup(setup_args()) == 1
    assert "Could not create the lobby" in capsys.readouterr().err


def test_setup_refuses_plain_http_to_another_computer(fake_client, capsys):
    assert cli.cmd_setup(setup_args(homeserver="http://matrix.example.org")) == 2
    assert "https://" in capsys.readouterr().err
    assert fake_client.instances == []  # the password never went anywhere


def test_setup_needs_server_bot_and_owner(fake_client, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert cli.cmd_setup(setup_args(homeserver="", bot="", owner="")) == 2
    assert "all needed" in capsys.readouterr().err
    assert fake_client.instances == []


# run


def ready_config(**kw):
    base = dict(homeserver="http://127.0.0.1:6167", user_id="@bot:test", owner="@me:test", access_token="t",
                device_id="D", claude_command=sys.executable)
    base.update(kw)
    save_config(Config(**base))


def run_args():
    return argparse.Namespace(verbose=False)


def test_run_before_setup_says_so(capsys):
    assert cli.cmd_run(run_args()) == 2
    assert "Not set up yet" in capsys.readouterr().err


def test_run_without_the_claude_command_says_so(capsys):
    ready_config(claude_command="definitely-not-installed-xyz")
    assert cli.cmd_run(run_args()) == 2
    assert "Can't find the Claude command" in capsys.readouterr().err


def test_run_refuses_a_second_copy(monkeypatch, capsys):
    ready_config()
    monkeypatch.setattr("wrong_number.control.acquire_run_lock", lambda: None)
    assert cli.cmd_run(run_args()) == 1
    assert "already running" in capsys.readouterr().err


class Lock:
    closed = False

    def close(self):
        self.closed = True


def test_run_signed_out_exits_with_the_no_restart_code(monkeypatch, capsys):
    ready_config()
    lock = Lock()
    monkeypatch.setattr("wrong_number.control.acquire_run_lock", lambda: lock)

    async def boom(cfg):
        raise matrix.SignedOut("The bot was signed out.")

    monkeypatch.setattr(cli, "_run", boom)
    assert cli.cmd_run(run_args()) == cli.EXIT_SIGNED_OUT == 3
    assert "signed out" in capsys.readouterr().err
    assert lock.closed


def test_run_other_errors_propagate_but_still_release_the_lock(monkeypatch):
    ready_config()
    lock = Lock()
    monkeypatch.setattr("wrong_number.control.acquire_run_lock", lambda: lock)

    async def boom(cfg):
        raise ValueError("bug")

    monkeypatch.setattr(cli, "_run", boom)
    with pytest.raises(ValueError):
        cli.cmd_run(run_args())
    assert lock.closed


def test_run_ctrl_c_is_a_clean_exit(monkeypatch):
    ready_config()
    lock = Lock()
    monkeypatch.setattr("wrong_number.control.acquire_run_lock", lambda: lock)

    async def interrupted(cfg):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", interrupted)
    assert cli.cmd_run(run_args()) == 0 and lock.closed


class StubTransport:
    """No network: records what _run does with it."""

    last = None

    def __init__(self, cfg, state):
        self.events = []
        self.fail = None
        StubTransport.last = self

    async def run(self, bridge):
        if self.fail:
            raise self.fail
        await asyncio.sleep(3600)

    async def stop_events(self):
        self.events.append("stop_events")

    async def close(self):
        self.events.append("close")

    def __getattr__(self, name):
        async def f(*a, **k):
            return ""
        return f


def test_run_shuts_everything_down_when_the_transport_fails(monkeypatch, cfg):
    monkeypatch.setattr(matrix, "MatrixTransport", StubTransport)
    err = matrix.SignedOut("gone")
    orig = StubTransport.__init__

    def init(self, c, s):
        orig(self, c, s)
        self.fail = err

    monkeypatch.setattr(StubTransport, "__init__", init)
    with pytest.raises(matrix.SignedOut):
        asyncio.run(cli._run(cfg))
    assert StubTransport.last.events == ["stop_events", "close"]
    from wrong_number.config import State
    assert State().control_port == 0  # the control port is released and recorded as gone
