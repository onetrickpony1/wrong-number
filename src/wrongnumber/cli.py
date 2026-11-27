"""Command line: setup, run, notify, chats."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import shutil
import signal
import sys
from pathlib import Path

from . import __version__
from .config import Config, State, config_dir, load_config, save_config


def _ask(prompt: str, default: str = "") -> str:
    shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
    answer = input(shown).strip()
    return answer or default


def cmd_setup(args: argparse.Namespace) -> int:
    from nio import AsyncClient, LoginResponse

    cfg = load_config()
    print("wrongnumber setup. Press Enter to keep the value in brackets.\n")
    cfg.homeserver = (args.homeserver or _ask("Matrix server address (https://...)", cfg.homeserver)).rstrip("/")
    cfg.user_id = args.bot or _ask("Bot account, like @claude:example.org", cfg.user_id)
    cfg.owner = args.owner or _ask("Your own account, like @you:example.org", cfg.owner)
    cfg.default_cwd = args.folder or _ask("Folder new chats start in", cfg.default_cwd or str(Path.home()))
    if not (cfg.homeserver and cfg.user_id and cfg.owner):
        print("The server, the bot account and your account are all needed.", file=sys.stderr)
        return 2
    password = os.environ.get("WRONGNUMBER_PASSWORD") or getpass.getpass(f"Password for {cfg.user_id}: ")

    async def login_and_lobby() -> int:
        client = AsyncClient(cfg.homeserver, cfg.user_id)
        try:
            resp = await client.login(password, device_name="wrongnumber")
            if not isinstance(resp, LoginResponse):
                print(f"Sign-in failed: {getattr(resp, 'message', resp)}", file=sys.stderr)
                return 1
            cfg.access_token, cfg.device_id, cfg.user_id = resp.access_token, resp.device_id, resp.user_id
            path = save_config(cfg)
            print(f"Signed in. Settings saved to {path}")
            state = State()
            if not state.lobby:
                from nio import RoomCreateError, RoomPreset

                room = await client.room_create(
                    name="wrongnumber",
                    topic="Open and manage Claude chats here. Send help.",
                    invite=[cfg.owner],
                    is_direct=True,
                    preset=RoomPreset.trusted_private_chat,
                )
                if isinstance(room, RoomCreateError):
                    print(f"Could not create the lobby room: {room.message}", file=sys.stderr)
                    return 1
                state.lobby = room.room_id
                state.save()
                print(f"Created the lobby room and invited {cfg.owner}. Accept the invite in your app.")
            return 0
        finally:
            await client.close()

    code = asyncio.run(login_and_lobby())
    if code == 0:
        print("\nNext: wrongnumber run   (or install the background service: see docs/SETUP.md)")
    return code


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config()
    if not (cfg.homeserver and cfg.access_token and cfg.owner):
        print("Not set up yet. Run: wrongnumber setup", file=sys.stderr)
        return 2
    if not shutil.which(cfg.claude_command) and not Path(cfg.claude_command).exists():
        print(f"Can't find the Claude command {cfg.claude_command!r}. Set claude_command in {config_dir() / 'config.toml'}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("nio").setLevel(logging.WARNING)
    from .control import list_chats

    state = State()
    try:
        list_chats(state)
    except (ConnectionError, RuntimeError):
        pass
    else:
        print("wrongnumber is already running on this computer.", file=sys.stderr)
        return 1
    try:
        asyncio.run(_run(cfg))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        from .matrix import SignedOut

        if isinstance(exc, SignedOut):
            print(f"wrongnumber: {exc}", file=sys.stderr)
            return 1
        raise
    return 0


async def _run(cfg: Config) -> None:
    from .control import start_control
    from .core import Bridge
    from .matrix import MatrixTransport

    import time as _time

    from .speech import Speaker
    from .voice import Transcriber

    state = State()
    transport = MatrixTransport(cfg, state)
    transcriber = Transcriber(cfg.voice_model, cfg.voice_language) if Transcriber.available() else None
    if transcriber is None:
        logging.info("voice messages are off: install the voice extra to turn them on")
    speaker = Speaker(cfg.tts_voice) if cfg.voice_replies and Speaker.available() else None
    bridge = Bridge(cfg, state, transport, transcriber=transcriber, speaker=speaker)
    control = await start_control(bridge, state)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows
            pass

    async def reaper() -> None:
        await bridge.announce("wrongnumber is online.")
        last = _time.time()
        last_prune = -1.0
        while True:
            await asyncio.sleep(60)
            now = _time.time()
            try:
                if now - last > 300:  # the clock jumped: the computer was asleep
                    await bridge.announce("Back online: the computer was asleep.")
                last = now
                await bridge.reap_idle()
                if now // 3600 != last_prune:
                    last_prune = now // 3600
                    await asyncio.to_thread(bridge.prune_files)
                for model in (transcriber, speaker):
                    if model:
                        model.unload_if_idle()
            except Exception:
                logging.exception("idle check failed")

    tasks = [asyncio.create_task(transport.run(bridge)), asyncio.create_task(reaper())]
    waiter = asyncio.create_task(stop.wait())
    logging.info("wrongnumber %s running as %s for %s", __version__, cfg.user_id, cfg.owner)
    try:
        done, _ = await asyncio.wait([waiter, *tasks], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t is not waiter and t.exception():
                raise t.exception()
    finally:
        logging.info("shutting down")
        await transport.stop_events()  # no new work starts while sessions stop
        for t in tasks + [waiter]:
            t.cancel()
        await bridge.shutdown()
        await control.cleanup()
        state.control_port = 0
        state.save()
        await transport.close()


def cmd_notify(args: argparse.Namespace) -> int:
    from .control import send_notify

    text = " ".join(args.text) if args.text else sys.stdin.read()
    if not text.strip():
        print("Nothing to send.", file=sys.stderr)
        return 2
    chat = args.chat if args.chat is not None else os.environ.get("WRONGNUMBER_CHAT", "")
    try:
        send_notify(State(), text.strip(), chat=chat, wake=args.wake)
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrongnumber notify: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    from .control import send_file

    path = os.path.abspath(os.path.expanduser(args.path))
    if not os.path.isfile(path):
        print(f"wrongnumber send: no file at {path}", file=sys.stderr)
        return 2
    chat = args.chat if args.chat is not None else os.environ.get("WRONGNUMBER_CHAT", "")
    try:
        send_file(State(), path, chat=chat, caption=args.caption or "")
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrongnumber send: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_chats(args: argparse.Namespace) -> int:
    state = State()
    for chat in state.open_chats():
        print(f"{chat.name}\t{chat.cwd}\t{chat.session_id or '-'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wrongnumber", description="Talk to Claude Code sessions on this computer through Matrix chats.")
    p.add_argument("--version", action="version", version=f"wrongnumber {__version__}")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("setup", help="sign the bot in and create the lobby chat")
    s.add_argument("--homeserver")
    s.add_argument("--bot", help="the bot's Matrix ID")
    s.add_argument("--owner", help="your own Matrix ID; only its messages are obeyed")
    s.add_argument("--folder", help="folder new chats start in")
    s.set_defaults(func=cmd_setup)

    r = sub.add_parser("run", help="run the bridge (stays running)")
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=cmd_run)

    n = sub.add_parser("notify", help="post a message into a chat")
    n.add_argument("text", nargs="*", help="message text; read from standard input when left out")
    n.add_argument("--chat", help="chat name; default is the chat this command runs in, else the lobby")
    n.add_argument("--wake", action="store_true", help="also hand the message to Claude in that chat")
    n.set_defaults(func=cmd_notify)

    f = sub.add_parser("send", help="post a file (an image shows inline) into a chat")
    f.add_argument("path")
    f.add_argument("--chat", help="chat name; default is the chat this command runs in, else the lobby")
    f.add_argument("--caption", help="text to go with the file")
    f.set_defaults(func=cmd_send)

    c = sub.add_parser("chats", help="list open chats")
    c.set_defaults(func=cmd_chats)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
