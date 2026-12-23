"""Command line: setup, run, notify, chats."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import re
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

    try:
        u = urlparse(url)
        host, _ = u.hostname, u.port
    except ValueError:  # a port that isn't a number, say
        return False
    if u.scheme == "https":
        return bool(host)
    return u.scheme == "http" and (host or "") in ("127.0.0.1", "localhost", "::1")


EXIT_SIGNED_OUT = 3  # the service file tells systemd not to restart on this one
GUIDE = "https://github.com/onetrickpony1/wrong-number/blob/main/docs/SETUP.md"
SETUP_WAIT = 60  # seconds for one request in setup, with the waits a busy server asks for
SIGN_OUT_WAIT = 10
SAME_ACCOUNT = ("The bot needs a Matrix account of its own: messages from the bot's account are never answered, so it "
                f"can't be yours too. Make a second account for it (section 2 of {GUIDE}).")


class SetupStop(Exception):
    """Setup can't go on. Says what is wrong and what to do about it; nothing was saved."""

    def __init__(self, why: str, code: int = 2):
        super().__init__(why)
        self.code = code


def _how(action: str) -> str:
    """How to stop or start wrong-number on this system."""
    if action == "stop":
        where = {"linux": "if it runs in the background, with: systemctl --user stop wrong-number",
                 "win32": "if it runs in the background, by ending its task in Task Scheduler"}.get(sys.platform)
        return "Stop it first: press Ctrl+C where it runs" + (f", or {where}" if where else "") + "."
    where = {"linux": "(in the background: systemctl --user start wrong-number)",
             "win32": "(in the background: start its task in Task Scheduler)"}.get(sys.platform, "")
    return f"wrong-number run   {where}".rstrip()


def _setting(given: str, option: str, prompt: str, default: str, wrong: Callable[[str], str]) -> str:
    """The option's value, or your answer. An answer that can't be right is asked again; an option stops setup."""
    while True:
        try:
            value = given.strip() if given else _ask(prompt, default)
        except EOFError:
            raise SetupStop(f"There was no answer to \"{prompt}\". You can give it as an option: {option}") from None
        why = wrong(value)
        if not why:
            return value
        if given or not value:
            raise SetupStop(why)
        print(why + "\n")


def _needed(value: str) -> str:
    return "" if value else "The server, the bot account and your account are all needed."


def _wrong_server(url: str) -> str:
    return _needed(url) or ("" if _safe_server(url) else (
        "The server address must start with https:// (plain http:// is only allowed for this computer, "
        "like http://127.0.0.1:6167), or the password and token would cross the network unencrypted."))


def _wrong_owner(account: str) -> str:
    return _needed(account) or ("" if re.fullmatch(r"@[^:\s]+:\S+", account) else (
        "Write your account in full, with the @ and the server's name, like @you:example.org. "
        "Your Matrix app shows it in its settings."))


def _wrong_folder(folder: str) -> str:
    if os.path.isdir(os.path.expanduser(folder)):
        return ""
    return f"There is no folder {folder} on this computer. Give one that exists, or make it first."


def _state_to_change() -> State:
    """state.json, when setup may change it: a running bridge would be signed out, and would write over it."""
    from .control import bridge_running

    if bridge_running():
        raise SetupStop("wrong-number is running, and setup would sign it out while chats may be at work. "
                        + _how("stop"))
    try:
        return State()
    except (OSError, ValueError) as exc:
        raise SetupStop(f"{config_dir() / 'state.json'}, which holds your chats, can't be read: {exc}") from None


def cmd_setup(args: argparse.Namespace) -> int:
    saved: list[bool] = []  # not empty once the new settings are on disk
    try:
        _setup(args, saved)
        return 0
    except SetupStop as exc:
        print(f"\n{exc}", file=sys.stderr)
        if not saved:
            print("Nothing was changed. After that, run setup again: wrong-number setup", file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("\nSetup stopped; " + ("the new settings were already saved." if saved else "nothing was changed."),
              file=sys.stderr)
        return 130


def _setup(args: argparse.Namespace, saved: list[bool]) -> None:
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise SetupStop(str(exc)) from None
    _state_to_change()
    old = Config(homeserver=cfg.homeserver, user_id=cfg.user_id, owner=cfg.owner, access_token=cfg.access_token)
    for mistake in cfg.mistakes + cfg.stops:
        print(f"Note: in {config_dir() / 'config.toml'}, {mistake}", file=sys.stderr)
    print("wrong-number setup. Press Enter to keep the value in brackets.\n")
    cfg.homeserver = _setting(args.homeserver, "--homeserver", "Matrix server address (https://...)", cfg.homeserver,
                              _wrong_server).rstrip("/")
    cfg.user_id = _setting(args.bot, "--bot", "Bot account, like @claude:example.org", cfg.user_id, _needed)
    cfg.owner = _setting(args.owner, "--owner", "Your own account, like @you:example.org", cfg.owner, _wrong_owner)
    if cfg.user_id.casefold() == cfg.owner.casefold():
        raise SetupStop(SAME_ACCOUNT)
    folder = _setting(args.folder, "--folder", "Folder new chats start in", cfg.default_cwd or str(Path.home()),
                      _wrong_folder)
    # A folder relative to this one would mean another folder to the background service
    cfg.default_cwd = folder if os.path.isabs(os.path.expanduser(folder)) else os.path.abspath(folder)
    try:
        password = env("PASSWORD") or getpass.getpass(f"Password for {cfg.user_id}: ")
    except EOFError:
        raise SetupStop("There was no password. You can give it in the environment variable "
                        "WRONG_NUMBER_PASSWORD.") from None
    asyncio.run(_sign_in(cfg, password, old, saved))
    if old.access_token:
        print("\nNext, start wrong-number again: " + _how("start"))
    else:
        print("\nNext: wrong-number run   (or install the background service: see docs/SETUP.md)")


def _setup_client(server: str, user_id: str) -> Any:
    from nio import AsyncClient, AsyncClientConfig

    # nio's own settings try again for ever. No second try after a lost connection: it could make a second lobby.
    return AsyncClient(server, user_id, config=AsyncClientConfig(
        store_sync_tokens=False, encryption_enabled=False, max_timeouts=0, max_limit_exceeded=3, request_timeout=30))


def _why_unreachable(exc: Exception) -> str:
    import errno
    import socket
    import ssl

    cause = getattr(exc, "os_error", None) or getattr(exc, "certificate_error", None) or exc
    if isinstance(exc, asyncio.TimeoutError):
        return "it didn't answer in time"
    if isinstance(cause, ssl.SSLCertVerificationError):
        return f"its certificate isn't valid ({cause.verify_message})"
    if isinstance(cause, ssl.SSLError):
        return "something answers there, but not over https"
    if isinstance(cause, socket.gaierror):
        return "there is no server by that name, or this computer is offline"
    if isinstance(cause, ConnectionRefusedError) or getattr(cause, "errno", None) == errno.ECONNREFUSED:
        return "connection refused, so nothing is listening there"
    return str(cause) or type(cause).__name__


async def _reach(request: Any, server: str) -> Any:
    """The server's answer to one request of setup."""
    import aiohttp

    try:
        return await asyncio.wait_for(request, SETUP_WAIT)
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
        raise SetupStop(f"Can't reach {server}: {_why_unreachable(exc)}. Check the address (with its port, if it has "
                        "one), and that the server is running.", 1) from None


async def _sign_out(client: Any) -> bool:
    """End a client's sign-in on the server. False when it may still be valid."""
    from nio import LogoutResponse

    try:
        resp = await asyncio.wait_for(client.logout(), SIGN_OUT_WAIT)
    except Exception:
        return False
    return isinstance(resp, LogoutResponse) or getattr(resp, "status_code", "") == "M_UNKNOWN_TOKEN"


async def _sign_in(cfg: Config, password: str, old: Config, saved: list[bool]) -> None:
    """Sign the bot in and make the lobby. Only once all of that worked are the settings saved and the old device
    signed out, so setup that fails or is stopped leaves what worked before."""
    from nio import LoginResponse

    print(f"Signing in to {cfg.homeserver} ...")
    client = _setup_client(cfg.homeserver, cfg.user_id)
    signed_in = False
    try:
        resp = await _reach(client.login(password, device_name="wrong-number"), cfg.homeserver)
        if not isinstance(resp, LoginResponse):
            why = str(getattr(resp, "message", resp))
            if why == "unknown error" and not getattr(resp, "status_code", None):
                raise SetupStop(f"Sign-in failed: something answers at {cfg.homeserver}, but not as a Matrix server. "
                                "Check the address (with its port, if it has one).", 1)
            raise SetupStop(f"Sign-in failed: {why}. Check the bot's account and its password.", 1)
        signed_in = True
        cfg.access_token, cfg.device_id, cfg.user_id = resp.access_token, resp.device_id, resp.user_id
        if cfg.user_id.casefold() == cfg.owner.casefold():
            raise SetupStop(SAME_ACCOUNT)
        state = _state_to_change()
        left = await _leave_old_rooms(client, cfg, old, state)
        new_lobby = not state.lobby
        if new_lobby:
            state.lobby = await _make_lobby(client, cfg)
        _state_to_change()  # it may have been started meanwhile
        try:
            path = save_config(cfg)
            saved.append(True)
            state.save()
        except OSError as exc:
            raise SetupStop(f"Couldn't save the settings in {config_dir()}: {exc.strerror or exc}."
                            + (" Run wrong-number setup again once that is solved." if saved else ""), 1) from None
    finally:
        if signed_in and not saved:
            await _sign_out(client)
        await client.close()
    print(f"Signed in. Settings saved to {path}")
    if new_lobby:
        print(f"Created the lobby room and invited {cfg.owner}. Accept the invite in your app.")
    if left:
        print(f"Your {left} open chat{'s' if left != 1 else ''} from before can't come along: "
              f"{'they stay' if left != 1 else 'it stays'} in your app, but nothing answers there any more. Send "
              "`recent` in the new lobby to carry on a conversation.")
    from .core import autojoin_active

    before_now = [(c.homeserver, c.user_id, c.owner) for c in (old, cfg)]
    if old.access_token and before_now[0] != before_now[1] and await asyncio.to_thread(autojoin_active):
        print("Auto-join still uses the server and accounts from before: run `wrong-number auto-join setup` again.")
    if old.access_token and old.access_token != cfg.access_token:
        # Sign out the device from the last setup, so its token stops working: where that account is
        server = cfg.homeserver if old.user_id == cfg.user_id else old.homeserver or cfg.homeserver
        before = _setup_client(server, old.user_id or cfg.user_id)
        before.access_token = old.access_token
        try:
            if not await _sign_out(before):
                print(f"Couldn't sign the bot's old device out at {server}. If that server still runs, sign in there "
                      f"as {old.user_id or cfg.user_id} and remove the session \"wrong-number\".")
        finally:
            await before.close()


async def _leave_old_rooms(client: Any, cfg: Config, old: Config, state: State) -> int:
    """After a change of server or account the old lobby and chats can't be reached any more: take them out of state,
    so that a new lobby is made. Returns how many open chats that closed."""
    from nio import JoinedRoomsResponse

    rooms = {r for r in (state.lobby, *(c.room_id for c in state.open_chats())) if r}
    if not rooms:
        return 0
    other_bot = bool(old.user_id) and old.user_id != cfg.user_id
    other_owner = bool(old.owner) and old.owner != cfg.owner
    resp = await _reach(client.joined_rooms(), cfg.homeserver)
    # The server knows best: the same server at a new address keeps its rooms, one that was made anew has none
    joined = set(resp.rooms) if isinstance(resp, JoinedRoomsResponse) else set() if other_bot else rooms
    if other_bot or other_owner or not joined & rooms:
        return state.leave_rooms(set() if other_owner else joined)  # rooms of another owner aren't yours to read
    if state.lobby not in joined:
        state.lobby, state.lobby_look, state.lobby_joined = "", 0, True
    return 0


async def _make_lobby(client: Any, cfg: Config) -> str:
    from nio import RoomCreateResponse, RoomPreset

    from .core import LOBBY_TOPIC

    room = await _reach(client.room_create(name="Lobby", topic=LOBBY_TOPIC, invite=[cfg.owner], is_direct=True,
                                           preset=RoomPreset.trusted_private_chat), cfg.homeserver)
    if not isinstance(room, RoomCreateResponse):
        raise SetupStop(f"Could not create the lobby room and invite {cfg.owner}: {getattr(room, 'message', room)}. "
                        "Check that this is your account, in full.", 1)
    return room.room_id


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
    if cfg.user_id == cfg.owner:
        print(f"{SAME_ACCOUNT} Then run: wrong-number setup", file=sys.stderr)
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

    def told_to_stop() -> None:
        # Known at once: a service manager stops the programs run for the chats at the same moment (see posts.py)
        bridge.closing = True
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, told_to_stop)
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
            await bridge.after_restart()  # what the last stop cut off, and what waited then
        except Exception:
            logging.exception("carrying on after the restart failed")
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
            except Exception:
                logging.exception("account watch failed")
            await asyncio.sleep(10)

    async def waiting() -> None:
        """Every few seconds: what waits for a chat to be idle. Its own loop, as a chat's own command can be slow."""
        while True:
            try:
                await bridge.apply_account_switch()  # moving to a new account or effort level
                await bridge.apply_fresh()  # a new conversation, a restart, commands and messages
            except Exception:
                logging.exception("looking after waiting chats failed")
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
             asyncio.create_task(watcher()), asyncio.create_task(waiting())]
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

    from .render import plain_body, reveal

    # Escape codes in Claude's text could hide or rewrite what the terminal shows (or set the
    # clipboard), so every control character is shown as a marker, not passed through.
    text = reveal(text)

    def plain(t: str) -> str:
        return re.sub(r"\*\*(.+?)\*\*", r"\1", plain_body(t))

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
