"""cli.cmd_setup and cli.cmd_run / _run: happy and error paths, with the Matrix client and transport mocked."""
import argparse
import asyncio
import sys
import tempfile

import nio
import pytest

from wrong_number import cli, matrix
from wrong_number.config import Chat, Config, State, load_config, save_config


def setup_args(**kw):
    base = dict(homeserver="http://127.0.0.1:6167/", bot="@bot:test", owner="@me:test",
                folder=tempfile.gettempdir())  # setup wants a folder that exists on every system
    base.update(kw)
    return argparse.Namespace(**base)


class FakeClient:
    """Stands in for nio.AsyncClient during setup."""

    instances: list = []
    login_ok = True
    room_ok = True
    real_id = ""  # the ID the server gives, when it isn't the one typed
    rooms: list = []  # the rooms the bot is in there
    down: tuple = ()  # servers that don't answer

    def __init__(self, homeserver, user_id="", config=None):
        self.homeserver, self.user_id = homeserver, user_id
        self.access_token = ""
        self.closed = False
        self.logged_out = False
        self.created = []
        FakeClient.instances.append(self)

    async def login(self, password, device_name=""):
        self.password = password
        self._answer()
        if not FakeClient.login_ok:
            return nio.LoginError("M_FORBIDDEN: bad password")
        return nio.LoginResponse(FakeClient.real_id or self.user_id, "DEV1", "newtoken")

    def _answer(self):
        if self.homeserver in FakeClient.down:
            raise ConnectionRefusedError(111, "refused")

    async def joined_rooms(self):
        return nio.JoinedRoomsResponse(list(FakeClient.rooms))

    async def room_create(self, **kw):
        self.created.append(kw)
        if not FakeClient.room_ok:
            return nio.RoomCreateError("denied")
        return nio.RoomCreateResponse("!lobby:test")

    async def logout(self):
        self._answer()
        self.logged_out = True
        return nio.LogoutResponse()

    async def close(self):
        self.closed = True


@pytest.fixture
def fake_client(monkeypatch):
    FakeClient.instances, FakeClient.login_ok, FakeClient.room_ok = [], True, True
    FakeClient.real_id, FakeClient.rooms, FakeClient.down = "", [], ()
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


def set_up_before(**kw):
    """What an earlier setup left, with a lobby and an open chat."""
    base = dict(homeserver="https://old.test", user_id="@bot:old", owner="@me:test", access_token="oldtoken",
                device_id="OLD")
    base.update(kw)
    save_config(Config(**base))
    state = State()
    state.lobby, state.lobby_look, state.since = "!oldlobby:old", 9, "s_old"
    state.chats["!c:old"] = Chat("!c:old", "site", "/tmp", session_id="abc")
    state.save()


def files():
    from wrong_number.config import config_dir
    return {p.name: p.read_bytes() for p in config_dir().iterdir()}


def test_setup_that_fails_leaves_the_earlier_sign_in_working(fake_client, capsys):
    set_up_before()
    before = files()
    fake_client.room_ok = False
    assert cli.cmd_setup(setup_args()) == 1
    assert "Nothing was changed" in capsys.readouterr().err
    assert files() == before
    assert [c.access_token for c in fake_client.instances] == [""]  # the old device wasn't signed out
    assert fake_client.instances[0].logged_out  # the sign-in made just now was


def test_setup_with_another_bot_makes_a_new_lobby_and_signs_out_on_the_old_server(fake_client, capsys):
    set_up_before()
    assert cli.cmd_setup(setup_args()) == 0
    state = State()
    assert (state.lobby, state.lobby_look, state.since) == ("!lobby:test", 0, "")
    assert state.chats["!c:old"].closed and state.chats["!c:old"].session_id == "abc"
    old = fake_client.instances[1]
    assert (old.homeserver, old.user_id, old.access_token) == ("https://old.test", "@bot:old", "oldtoken")
    assert old.logged_out
    assert "can't come along" in capsys.readouterr().out


def test_setup_says_when_the_old_device_could_not_be_signed_out(fake_client, capsys):
    set_up_before()
    fake_client.down = ("https://old.test",)
    assert cli.cmd_setup(setup_args()) == 0
    out = capsys.readouterr().out
    assert "Couldn't sign the bot's old device out at https://old.test" in out


def test_setup_with_the_same_server_at_a_new_address_keeps_lobby_and_chats(fake_client):
    set_up_before(user_id="@bot:test")
    fake_client.rooms = ["!oldlobby:old", "!c:old"]
    assert cli.cmd_setup(setup_args()) == 0
    state = State()
    assert state.lobby == "!oldlobby:old" and state.since == "s_old" and state.find("site")
    assert not any(c.created for c in fake_client.instances)
    assert fake_client.instances[1].homeserver == "http://127.0.0.1:6167"  # where that account is now


def test_setup_with_another_owner_invites_them_to_a_new_lobby(fake_client):
    set_up_before(user_id="@bot:test", owner="@mee:test")
    fake_client.rooms = ["!oldlobby:old", "!c:old"]
    assert cli.cmd_setup(setup_args()) == 0
    assert fake_client.instances[0].created[0]["invite"] == ["@me:test"]
    assert State().lobby == "!lobby:test" and not State().open_chats()


def test_setup_says_when_auto_join_must_be_set_up_again(fake_client, monkeypatch, capsys):
    monkeypatch.setattr("wrong_number.core.autojoin_active", lambda: True)
    set_up_before()
    assert cli.cmd_setup(setup_args()) == 0
    assert "wrong-number auto-join setup" in capsys.readouterr().out
    assert cli.cmd_setup(setup_args()) == 0  # the same accounts and server now
    assert "auto-join" not in capsys.readouterr().out


def test_setup_makes_a_lobby_when_the_bot_is_no_longer_in_it(fake_client):
    set_up_before(user_id="@bot:test")
    fake_client.rooms = ["!c:old"]
    assert cli.cmd_setup(setup_args()) == 0
    assert State().lobby == "!lobby:test" and State().find("site")


def test_setup_does_not_touch_a_running_bridge(fake_client, capsys):
    from wrong_number.control import acquire_run_lock

    set_up_before()
    before = files()
    lock = acquire_run_lock()
    try:
        assert cli.cmd_setup(setup_args()) == 2
    finally:
        lock.close()
    err = capsys.readouterr().err
    assert "wrong-number is running" in err and "Stop it first" in err
    assert fake_client.instances == []
    assert {k: v for k, v in files().items() if k != "run.lock"} == before


def test_setup_stops_when_the_bridge_is_started_meanwhile(fake_client, monkeypatch):
    set_up_before()
    running = iter([False, False, True])
    monkeypatch.setattr("wrong_number.control.bridge_running", lambda: next(running))
    assert cli.cmd_setup(setup_args()) == 2
    assert load_config().access_token == "oldtoken" and State().lobby == "!oldlobby:old"


def test_setup_again_ends_with_how_to_start_it_again(fake_client, capsys):
    set_up_before()
    assert cli.cmd_setup(setup_args()) == 0
    assert "start wrong-number again" in capsys.readouterr().out


def test_setup_refuses_your_own_account_as_the_bots(fake_client, capsys):
    assert cli.cmd_setup(setup_args(bot="@sam:example.org", owner="@sam:example.org")) == 2
    assert "account of its own" in capsys.readouterr().err
    assert fake_client.instances == []


def test_setup_compares_the_accounts_again_after_signing_in(fake_client, capsys):
    fake_client.real_id = "@sam:example.org"
    assert cli.cmd_setup(setup_args(bot="sam", owner="@sam:example.org")) == 2
    assert "account of its own" in capsys.readouterr().err
    assert fake_client.instances[0].logged_out and not fake_client.instances[0].created
    assert load_config().access_token == ""


def free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_setup_ends_when_nothing_answers_at_the_address(monkeypatch, capsys):
    import time

    monkeypatch.setenv("WRONG_NUMBER_PASSWORD", "pw")
    url = f"http://127.0.0.1:{free_port()}"
    start = time.monotonic()
    assert cli.cmd_setup(setup_args(homeserver=url)) == 1  # the real nio client
    assert time.monotonic() - start < 20
    err = capsys.readouterr().err
    assert f"Can't reach {url}: connection refused" in err and "Check the address" in err


def test_setup_says_when_what_answers_is_not_a_matrix_server(monkeypatch, capsys):
    import http.server
    import threading

    class Page(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>hello</p>")

        def log_message(self, *a):
            pass

    monkeypatch.setenv("WRONG_NUMBER_PASSWORD", "pw")
    server = http.server.HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert cli.cmd_setup(setup_args(homeserver=f"http://127.0.0.1:{server.server_port}")) == 1
    finally:
        server.shutdown()
        server.server_close()
    assert "not as a Matrix server" in capsys.readouterr().err


def test_setup_gives_the_reason_a_server_cannot_be_reached():
    import socket
    import ssl

    assert "by that name" in cli._why_unreachable(socket.gaierror(-2, "Name or service not known"))
    assert "in time" in cli._why_unreachable(asyncio.TimeoutError())
    assert "https" in cli._why_unreachable(ssl.SSLError(1, "wrong version number"))


@pytest.mark.parametrize("url", ["https://", "https://[bad", "https://host:port", "matrix.example.org"])
def test_setup_refuses_an_address_that_is_none(fake_client, url):
    assert cli.cmd_setup(setup_args(homeserver=url)) == 2
    assert fake_client.instances == []


def test_ctrl_c_at_a_question_or_the_password_is_one_line(fake_client, monkeypatch, capsys):
    def interrupted(prompt=""):
        raise KeyboardInterrupt

    set_up_before()
    before = files()
    monkeypatch.setattr("builtins.input", interrupted)
    assert cli.cmd_setup(setup_args(homeserver="")) == 130
    assert capsys.readouterr().err.strip() == "Setup stopped; nothing was changed."
    monkeypatch.delenv("WRONG_NUMBER_PASSWORD")
    monkeypatch.setattr("getpass.getpass", interrupted)
    assert cli.cmd_setup(setup_args()) == 130
    assert "nothing was changed" in capsys.readouterr().err
    assert files() == before


@pytest.mark.parametrize("missing", ["homeserver", "bot", "owner", "folder"])
def test_no_input_names_the_option_that_was_missing(fake_client, monkeypatch, capsys, missing):
    def ended(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", ended)
    assert cli.cmd_setup(setup_args(**{missing: ""})) == 2
    assert f"--{missing}" in capsys.readouterr().err


def test_no_password_names_the_variable(fake_client, monkeypatch, capsys):
    def ended(prompt=""):
        raise EOFError

    monkeypatch.delenv("WRONG_NUMBER_PASSWORD")
    monkeypatch.setattr("getpass.getpass", ended)
    assert cli.cmd_setup(setup_args()) == 2
    assert "WRONG_NUMBER_PASSWORD" in capsys.readouterr().err


def test_setup_asks_again_for_an_answer_that_cannot_be_right(fake_client, monkeypatch, capsys, isolated_home):
    (isolated_home / "Projects").mkdir()
    answers = iter(["matrix.example.org", "https://matrix.example.org", "", "~/Nowhere", "~/Projects"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    save_config(Config(owner="@me:test"))
    assert cli.cmd_setup(setup_args(homeserver="", owner="", folder="")) == 0
    out = capsys.readouterr().out
    assert "must start with https://" in out and "There is no folder ~/Nowhere" in out
    cfg = load_config()
    assert (cfg.homeserver, cfg.owner) == ("https://matrix.example.org", "@me:test")
    assert cfg.cwd == str(isolated_home / "Projects")


def test_setup_refuses_a_folder_option_that_does_not_exist(fake_client, tmp_path, capsys):
    assert cli.cmd_setup(setup_args(folder=str(tmp_path / "nowhere"))) == 2
    assert "There is no folder" in capsys.readouterr().err


def test_setup_saves_a_folder_beside_the_terminal_in_full(fake_client, tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_setup(setup_args(folder="work")) == 0
    assert load_config().default_cwd == str(tmp_path / "work")


def test_setup_keeps_a_file_it_cannot_read(fake_client, capsys):
    save_config(Config())
    from wrong_number.config import config_dir
    path = config_dir() / "config.toml"
    path.write_text("idle_minutes = \n")
    assert cli.cmd_setup(setup_args()) == 2
    err = capsys.readouterr().err
    assert str(path) in err and "line 1" in err
    assert path.read_text() == "idle_minutes = \n" and fake_client.instances == []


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
                    f"access_token = 'sekrit'\nclaude_command = '{sys.executable}'\n{extra}\n", encoding="utf-8")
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


def test_run_refuses_a_bot_that_is_you(capsys):
    ready_config(user_id="@me:test")
    assert cli.cmd_run(run_args()) == 2
    assert "account of its own" in capsys.readouterr().err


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
