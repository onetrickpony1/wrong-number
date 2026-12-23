"""Command line: setup, run, notify, chats."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import shutil
import signal
import sys
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import Config, ConfigError, State, config_dir, env, load_config, save_config


def _ask(prompt: str, default: str = "") -> str:
    shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
    answer = input(shown).strip()
    return answer or default


def _safe_server(url: str) -> bool:
    from urllib.parse import urlparse

    u = urlparse(url)
    if u.scheme == "https":
        return True
    return u.scheme == "http" and (u.hostname or "") in ("127.0.0.1", "localhost", "::1")


EXIT_SIGNED_OUT = 3  # the service file tells systemd not to restart on this one


def cmd_setup(args: argparse.Namespace) -> int:
    from nio import AsyncClient, LoginResponse

    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"{exc}\nNothing was changed.", file=sys.stderr)
        return 2
    print("wrong-number setup. Press Enter to keep the value in brackets.\n")
    cfg.homeserver = (args.homeserver or _ask("Matrix server address (https://...)", cfg.homeserver)).rstrip("/")
    cfg.user_id = args.bot or _ask("Bot account, like @claude:example.org", cfg.user_id)
    cfg.owner = args.owner or _ask("Your own account, like @you:example.org", cfg.owner)
    cfg.default_cwd = args.folder or _ask("Folder new chats start in", cfg.default_cwd or str(Path.home()))
    if not (cfg.homeserver and cfg.user_id and cfg.owner):
        print("The server, the bot account and your account are all needed.", file=sys.stderr)
        return 2
    if not _safe_server(cfg.homeserver):
        print("The server address must start with https:// (plain http:// is only allowed for this computer, "
              "like http://127.0.0.1:6167), or the password and token would cross the network unencrypted.", file=sys.stderr)
        return 2
    old_token = cfg.access_token
    password = env("PASSWORD") or getpass.getpass(f"Password for {cfg.user_id}: ")

    async def login_and_lobby() -> int:
        client = AsyncClient(cfg.homeserver, cfg.user_id)
        try:
            resp = await client.login(password, device_name="wrong-number")
            if not isinstance(resp, LoginResponse):
                print(f"Sign-in failed: {getattr(resp, 'message', resp)}", file=sys.stderr)
                return 1
            cfg.access_token, cfg.device_id, cfg.user_id = resp.access_token, resp.device_id, resp.user_id
            path = save_config(cfg)
            print(f"Signed in. Settings saved to {path}")
            if old_token and old_token != cfg.access_token:
                # Sign out the device from the last setup, so its token stops working
                old = AsyncClient(cfg.homeserver, cfg.user_id)
                old.access_token = old_token
                try:
                    await old.logout()
                except Exception:
                    pass
                finally:
                    await old.close()
            state = State()
            if not state.lobby:
                from nio import RoomCreateError, RoomPreset

                from .core import LOBBY_TOPIC

                room = await client.room_create(
                    name="Lobby",
                    topic=LOBBY_TOPIC,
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
        print("\nNext: wrong-number run   (or install the background service: see docs/SETUP.md)")
    return code


def cmd_run(args: argparse.Namespace) -> int:
    path = config_dir() / "config.toml"
    try:
        cfg = load_config(path)
    except ConfigError as exc:
        print(f"{exc}\nCorrect it, then start wrong-number again.", file=sys.stderr)
        return 2
    if cfg.stops:
        print("\n".join([f"wrong-number can't start with these settings in {path}:", *(f"- {s}" for s in cfg.stops),
                         "Correct that, then start wrong-number again."]), file=sys.stderr)
        return 2
    if not (cfg.homeserver and cfg.access_token and cfg.owner):
        print("Not set up yet. Run: wrong-number setup", file=sys.stderr)
        return 2
    if not shutil.which(cfg.claude_command) and not Path(cfg.claude_command).exists():
        print(f"Can't find the Claude command {cfg.claude_command!r}. Set claude_command in {path}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # nio logs every malformed event in full at warning level: anyone in a room could fill the disk
    logging.getLogger("nio").setLevel(logging.ERROR)
    if not os.path.isdir(cfg.cwd):
        cfg.mistakes.append(f"`default_cwd`, the folder new chats start in, doesn't exist: {cfg.cwd}")
    for mistake in cfg.mistakes:
        logging.warning("in %s: %s", path, mistake)
    from .control import acquire_run_lock

    lock = acquire_run_lock()
    if lock is None:
        print("wrong-number is already running on this computer.", file=sys.stderr)
        return 1
    try:
        asyncio.run(_run(cfg))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        from .matrix import SignedOut

        if isinstance(exc, SignedOut):
            print(f"wrong-number: {exc}", file=sys.stderr)
            return EXIT_SIGNED_OUT
        raise
    finally:
        lock.close()
    return 0


async def _minute_check(bridge: Any, models: tuple = (), prune: bool = False) -> None:
    """What is looked at every minute. Each step by itself: one that fails doesn't keep the others from running."""
    async def unload() -> None:
        for model in models:
            if model:
                model.unload_if_idle()

    steps: list[tuple[str, Callable[[], Any]]] = [
        ("stopping quiet chats", bridge.reap_idle),
        ("closing unused chats", bridge.close_stale),
        ("keeping resident chats open", bridge.keep_residents),
        ("the summary after quiet hours", bridge.check_quiet),
        ("unloading the speech models", unload),
    ]
    if prune:
        steps.append(("deleting old files", lambda: asyncio.to_thread(bridge.prune_files)))
    for what, step in steps:
        try:
            await step()
        except Exception:
            logging.exception("the minute check: %s failed", what)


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
    from .accounts import AccountWatcher
    from .mirror import Mirrors
    from .session import resolve_command

    claude = resolve_command(cfg.claude_command)
    accounts = AccountWatcher(bridge, claude) if cfg.follow_account_switch else None
    if cfg.mirror_sessions:
        bridge.mirrors = Mirrors(bridge, claude)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows
            pass

    async def reaper() -> None:
        await bridge.announce("wrong-number is online.")
        if cfg.mistakes and state.lobby:
            try:
                await transport.send(state.lobby, "⚠ To correct in `config.toml` on the computer:\n\n"
                                     + "\n".join(f"- {m}" for m in cfg.mistakes), notice=True)
            except Exception:
                logging.exception("telling the lobby about config.toml failed")
        try:
            await bridge.dress_all()
        except Exception:
            logging.exception("giving chats their pictures failed")
        try:
            bridge.subchats.restore()  # subagent chats from before the restart
        except Exception:
            logging.exception("restoring subagent chats failed")
        try:
            await bridge.keep_residents()  # always-open chats from [[resident]] in config.toml
            bridge.resume_taps()  # taps on programs' posts that weren't handed over before the restart
        except Exception:
            logging.exception("opening resident chats failed")
        last = _time.time()
        last_prune = -1.0
        while True:
            await asyncio.sleep(60)
            now = _time.time()
            try:
                if now - last > 300:  # the clock jumped: the computer was asleep
                    await bridge.announce("Back online: the computer was asleep.")
            except Exception:
                logging.exception("saying the computer is back failed")
            last = now
            hour = now // 3600
            await _minute_check(bridge, (transcriber, speaker), prune=hour != last_prune)
            last_prune = hour

    async def account_watcher() -> None:
        """Every few seconds: a Claude account switch. Its own loop, as `claude auth status` can be slow."""
        await accounts.start()
        while True:
            try:
                await accounts.check()
                await bridge.apply_account_switch()  # chats still waiting to move over
                await bridge.apply_fresh()  # chats waiting to start a new conversation once idle
            except Exception:
                logging.exception("account watch failed")
            await asyncio.sleep(10)

    async def watcher() -> None:
        """Every few seconds: sessions to show in mirror chats."""
        while True:
            try:
                if bridge.mirrors is not None:
                    await bridge.mirrors.poll()
            except Exception:
                logging.exception("session watch failed")
            await asyncio.sleep(10)

    tasks = [asyncio.create_task(transport.run(bridge)), asyncio.create_task(reaper()),
             asyncio.create_task(watcher())]
    if accounts:
        tasks.append(asyncio.create_task(account_watcher()))
    waiter = asyncio.create_task(stop.wait())
    logging.info("wrong-number %s running as %s for %s", __version__, cfg.user_id, cfg.owner)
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
        control.close()  # no new `notify` connections while sessions stop (the bridge refuses wakes from now on)
        await bridge.shutdown()
        await control.wait_closed()
        state.control_port = 0
        state.save()
        await transport.close()


def cmd_notify(args: argparse.Namespace) -> int:
    from .control import TooOld, send_notify

    text = " ".join(args.text) if args.text else sys.stdin.read()
    if not text.strip():
        print("Nothing to send.", file=sys.stderr)
        return 2
    chat = args.chat if args.chat is not None else env("CHAT")
    try:
        made = send_notify(State(), text.strip(), chat=chat, wake=args.wake, voice=args.voice, **_reactions(args))
    except TooOld as exc:
        print(f"wrong-number notify: {exc}", file=sys.stderr)
        return 2
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrong-number notify: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({k: made.get(k) for k in ("room", "post", "reactions")}))
    return 0


def _reactions(args: argparse.Namespace) -> dict:
    return {"react": args.react or [], "fallback": args.fallback or "", "details": args.json}


def cmd_react(args: argparse.Namespace) -> int:
    from .control import TooOld, set_reactions

    try:
        set_reactions(State(), args.post, args.reactions)
    except (TooOld, LookupError, ValueError) as exc:  # trying again won't help
        print(f"wrong-number react: {exc}", file=sys.stderr)
        return 2
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrong-number react: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    from .control import TooOld, send_file

    path = os.path.abspath(os.path.expanduser(args.path))
    if not os.path.isfile(path):
        print(f"wrong-number send: no file at {path}", file=sys.stderr)
        return 2
    chat = args.chat if args.chat is not None else env("CHAT")
    try:
        made = send_file(State(), path, chat=chat, caption=args.caption or "", **_reactions(args))
    except TooOld as exc:
        print(f"wrong-number send: {exc}", file=sys.stderr)
        return 2
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrong-number send: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({k: made.get(k) for k in ("room", "post", "reactions")}))
    return 0


def cmd_fresh(args: argparse.Namespace) -> int:
    """`fresh` and `restart`: a new conversation, or Claude started again on this one, once the reply is done."""
    from .control import start_fresh

    restart = args.command == "restart"
    chat = args.chat if args.chat is not None else env("CHAT")
    try:
        result = start_fresh(State(), chat=chat, restart=restart)
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrong-number {args.command}: {exc}", file=sys.stderr)
        return 1
    if restart:
        print("Restarted: the next message carries on the conversation." if result.get("now")
              else "Claude restarts once the current reply is done; the conversation carries on.")
    elif result.get("now"):
        print("Started a new conversation: the next message begins it.")
    else:
        print("The new conversation starts once the current reply is done.")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    """A chat you use from this terminal and from your phone at once."""
    import threading

    from .control import events, open_chat, say

    state = State()
    cwd = os.path.abspath(os.path.expanduser(args.folder or os.getcwd()))
    try:
        info = open_chat(state, args.name or "", cwd, chat=args.chat or "")
    except (ConnectionError, RuntimeError) as exc:
        print(f"wrong-number open: {exc}", file=sys.stderr)
        return 1
    room = info["room"]
    print(f"Chat {info['name']!r} in {info['cwd']}. It is also in your chat app: type here or there.")
    try:
        from .config import load_config

        answers = load_config().terminal_answers
    except Exception:
        answers = False
    if answers:
        print("Answer questions with yes, no or always (terminal_answers is on). Commands: !stop, !status, "
              "!agents, !close. Ctrl+D leaves (the chat stays open).\n")
    else:
        print("Answer questions from your phone: lines typed here go to Claude as messages, never as answers. "
              "Commands here: !stop, !status, !agents, !help. Ctrl+D leaves (the chat stays open).\n")
    done = threading.Event()

    def typing() -> None:
        try:
            for line in sys.stdin:
                if line.strip():
                    try:
                        say(state, room, line.rstrip("\n"))
                    except (ConnectionError, RuntimeError) as exc:
                        print(f"(not sent: {exc})", flush=True)
        finally:
            done.set()

    threading.Thread(target=typing, daemon=True).start()
    after, shown = 0, {}
    try:
        while not done.is_set():
            try:
                got = events(state, room, after)
            except ConnectionError as exc:
                print(f"wrong-number open: {exc}", file=sys.stderr)
                return 1
            except RuntimeError:
                continue  # a slow answer: ask again
            for number, kind, text, event_id in got.get("items", []):
                after = max(after, number)
                _print_item(kind, text, event_id, shown)
            if got.get("closed"):
                print("The chat was closed.")
                return 0
    except KeyboardInterrupt:
        pass
    print("Left the chat. It stays open in your chat app.")
    return 0


def _print_item(kind: str, text: str, event_id: str, shown: dict) -> None:
    import re

    from .render import reveal

    # Escape codes in Claude's text could hide or rewrite what the terminal shows (or set the
    # clipboard), so every control character is shown as a marker, not passed through.
    text = reveal(text)

    def plain(t: str) -> str:
        return re.sub(r"\*\*(.+?)\*\*", r"\1", t)

    if kind == "terminal":
        return  # what was typed here
    if kind == "you":
        print(f"[phone] you: {text}", flush=True)
    elif kind == "edit":
        # Only what changed at the end, like "✓ Done in 3 s" or "→ Allowed"
        last = plain(text.strip().splitlines()[-1]) if text.strip() else ""
        if last and shown.get(event_id) != last:
            shown[event_id] = last
            print(f"  {last}", flush=True)
    elif kind == "file":
        print(f"[file] {text}", flush=True)
    else:
        if event_id:
            shown[event_id] = plain(text.strip().splitlines()[-1]) if text.strip() else ""
        print(plain(text), flush=True)
        print(flush=True)


def cmd_chats(args: argparse.Namespace) -> int:
    state = State()
    for chat in state.open_chats():
        print(f"{chat.name}\t{chat.cwd}\t{chat.session_id or '-'}")
    return 0


def cmd_auto_join(args: argparse.Namespace) -> int:
    from . import autojoin

    if args.action == "setup":
        return autojoin.setup(args.config or "", args.password_stdin)
    if args.action == "remove":
        return autojoin.remove()
    return autojoin.status()


def _reaction_options(p: argparse.ArgumentParser, words: str) -> None:
    p.add_argument("--react", action="append", metavar="EMOJI",
                   help="put this reaction under it for you to tap; may be given several times. A tap runs the chat's "
                   "on_reaction program (config.toml)")
    p.add_argument("--fallback", metavar="TEXT", help=f"the {words} to use when the reactions can't be there")
    p.add_argument("--json", action="store_true",
                   help="print what was posted as JSON: room, post (its ID) and reactions (those that are there)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wrong-number", description="Talk to Claude Code sessions on this computer through Matrix chats.")
    p.add_argument("--version", action="version", version=f"wrong-number {__version__}")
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
    n.add_argument("--voice", action="store_true",
                   help="also send it as a voice message, read like a spoken reply (needs the voice extra)")
    _reaction_options(n, "text")
    n.set_defaults(func=cmd_notify)

    f = sub.add_parser("send", help="post a file (an image shows inline) into a chat")
    f.add_argument("path")
    f.add_argument("--chat", help="chat name; default is the chat this command runs in, else the lobby")
    f.add_argument("--caption", help="text to go with the file")
    _reaction_options(f, "caption")
    f.set_defaults(func=cmd_send)

    rc = sub.add_parser("react", help="change the reactions under a message posted with --react")
    rc.add_argument("post", help="its ID, as --json gave it")
    rc.add_argument("reactions", nargs="*", help="what is there from now on, such as ✅; none takes them all away")
    rc.set_defaults(func=cmd_react)

    fr = sub.add_parser("fresh", help="start a new conversation in a chat, once its current reply is done")
    fr.add_argument("--chat", help="chat name; default is the chat this command runs in")
    fr.set_defaults(func=cmd_fresh)

    rs = sub.add_parser("restart", help="restart Claude in a chat, conversation intact, once its current reply is done")
    rs.add_argument("--chat", help="chat name; default is the chat this command runs in")
    rs.set_defaults(func=cmd_fresh)

    o = sub.add_parser("open", help="start (or join) a chat here in the terminal; it shows in your chat app too")
    o.add_argument("folder", nargs="?", help="folder Claude works in; default: this one")
    o.add_argument("-n", "--name", help="chat name; default: the folder's name")
    o.add_argument("--chat", help="join an open chat by name instead of starting one")
    o.set_defaults(func=cmd_open)

    c = sub.add_parser("chats", help="list open chats")
    c.set_defaults(func=cmd_chats)

    a = sub.add_parser("auto-join", help="join new chats without accepting an invite (Linux; prints the steps to run as root)")
    a.add_argument("action", choices=["setup", "remove", "status"])
    a.add_argument("--config", help="wrong-number's config.toml; default: yours")
    a.add_argument("--password-stdin", action="store_true", help="have the root step read your Matrix password from standard input")
    a.set_defaults(func=cmd_auto_join)
    return p


def main(argv: list[str] | None = None) -> int:
    for out in (sys.stdout, sys.stderr):  # to a file or a program, Windows writes its old encoding, which has no emoji
        if out is not None and hasattr(out, "reconfigure") and not out.isatty():
            out.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
