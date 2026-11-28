import asyncio
import threading

from wrong_number import cli
from wrong_number.config import State


def test_help_and_version(capsys):
    assert cli.main([]) == 0
    assert "notify" in capsys.readouterr().out


def test_notify_without_bridge_fails_cleanly(home, capsys):
    assert cli.main(["notify", "hi"]) == 1
    assert "isn't running" in capsys.readouterr().err


def test_notify_reaches_running_control_port(home, make_bridge, monkeypatch):
    from wrong_number.control import acquire_run_lock, start_control

    results = {}
    ready = threading.Event()
    done = threading.Event()

    def serve():
        async def go():
            b, t, _ = make_bridge()
            state = State()
            state.lobby = "!lobby:test"
            b.state = state
            lock = acquire_run_lock()
            runner = await start_control(b, state)
            ready.set()
            while not done.is_set():
                await asyncio.sleep(0.05)
            results["sent"] = t.texts()
            runner.close()
            await runner.wait_closed()
            lock.close()
        asyncio.run(go())

    th = threading.Thread(target=serve)
    th.start()
    ready.wait(10)
    monkeypatch.delenv("WRONG_NUMBER_CHAT", raising=False)
    assert cli.main(["notify", "build", "finished"]) == 0
    assert cli.main(["notify", "--chat", "nope", "x"]) == 1
    done.set()
    th.join(10)
    assert results["sent"] == ["📣 **Message from a program on your computer**\n\nbuild finished"]
