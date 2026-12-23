"""cli.cmd_setup and cli.cmd_run / _run: happy and error paths, with the Matrix client and transport mocked."""
import argparse
import asyncio
import sys

import nio
import pytest

from wrong_number import cli, matrix
from wrong_number.config import Config, State, load_config, save_config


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


def write_config(extra):
    from wrong_number.config import config_dir
    config_dir().mkdir(parents=True, exist_ok=True)
    path = config_dir() / "config.toml"
    path.write_text('homeserver = "http://127.0.0.1:6167"\nuser_id = "@bot:test"\nowner = "@me:test"\n'
                    f'access_token = "sekrit"\nclaude_command = {sys.executable!r}\n{extra}\n', encoding="utf-8")
    return path


def test_run_with_a_broken_file_names_the_file_and_the_line(capsys):
    path = write_config("idle_minutes = ")
    assert cli.cmd_run(run_args()) == 2
    err = capsys.readouterr().err
    assert str(path) in err and "line 6" in err and "sekrit" not in err


def test_run_stops_on_a_setting_it_cannot_do_without(capsys):
    write_config('extra_args = "--disallowedTools Bash"')
    assert cli.cmd_run(run_args()) == 2
    err = capsys.readouterr().err
    assert "`extra_args` (line 6) must be a list" in err


def test_run_starts_with_a_lesser_mistake_and_logs_it(monkeypatch, caplog):
    write_config('idle_minutes = "45"')
    monkeypatch.setattr("wrong_number.control.acquire_run_lock", lambda: Lock())
    ran = []

    async def run(cfg):
        ran.append(cfg)

    monkeypatch.setattr(cli, "_run", run)
    assert cli.cmd_run(run_args()) == 0
    assert ran[0].idle_minutes == 45
    assert "`idle_minutes` (line 6) must be a number" in caplog.text


def test_the_lobby_hears_of_a_mistake_in_the_settings(monkeypatch, cfg):
    sent = []

    async def send(self, room, text, **kw):
        sent.append((room, text))
        return "$e"

    async def run(self, bridge):
        while not any("config.toml" in text for _, text in sent):
            await asyncio.sleep(0.01)
        raise matrix.SignedOut("enough")

    monkeypatch.setattr(matrix, "MatrixTransport", StubTransport)
    monkeypatch.setattr(StubTransport, "send", send, raising=False)
    monkeypatch.setattr(StubTransport, "run", run)
    state = State()
    state.lobby = "!lobby:test"
    state.save()
    cfg.mistakes = ["`idle_minutes` must be a number."]
    with pytest.raises(matrix.SignedOut):
        asyncio.run(asyncio.wait_for(cli._run(cfg), 10))
    assert any(room == "!lobby:test" and "`idle_minutes` must be" in text for room, text in sent)


def test_the_minute_check_goes_on_after_a_step_that_fails(caplog):
    done = []

    class Stub:
        async def reap_idle(self):
            raise TypeError("bad setting")

        async def close_stale(self):
            done.append("close")

        async def keep_residents(self):
            done.append("residents")

        async def check_quiet(self):
            done.append("quiet")

        def prune_files(self):
            done.append("files")

        def unload_if_idle(self):
            done.append("models")

    stub = Stub()
    asyncio.run(cli._minute_check(stub, (None, stub), prune=True))
    assert done == ["close", "residents", "quiet", "models", "files"]
    assert "stopping quiet chats failed" in caplog.text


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
