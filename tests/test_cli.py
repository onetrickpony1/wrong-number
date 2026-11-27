import asyncio
import threading

from wrongnumber import cli
from wrongnumber.config import State


def test_help_and_version(capsys):
    assert cli.main([]) == 0
    assert "notify" in capsys.readouterr().out


def test_notify_without_bridge_fails_cleanly(home, capsys):
    assert cli.main(["notify", "hi"]) == 1
    assert "isn't running" in capsys.readouterr().err


def test_notify_reaches_running_control_port(home, make_bridge, monkeypatch):
    from wrongnumber.control import start_control

    results = {}
    ready = threading.Event()
    done = threading.Event()

    def serve():
        async def go():
            b, t, _ = make_bridge()
            state = State()
            state.lobby = "!lobby:test"
            b.state = state
            runner = await start_control(b, state)
            ready.set()
            while not done.is_set():
                await asyncio.sleep(0.05)
            results["sent"] = t.texts()
            await runner.cleanup()
        asyncio.run(go())

    th = threading.Thread(target=serve)
    th.start()
    ready.wait(10)
    monkeypatch.delenv("WRONGNUMBER_CHAT", raising=False)
    assert cli.main(["notify", "build", "finished"]) == 0
    assert cli.main(["notify", "--chat", "nope", "x"]) == 1
    done.set()
    th.join(10)
    assert results["sent"] == ["build finished"]
