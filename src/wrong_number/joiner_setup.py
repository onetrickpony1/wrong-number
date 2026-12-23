"""Installs and removes the auto-join helper (joiner.py). Runs as root, on its own.

`wrong-number auto-join setup` never does root work itself: wrong-number lives in
your home folder, where any Claude session (running as you) could have changed
it, and root running that code would hand the session root and your Matrix
password. Instead it prints commands that copy this file and joiner.py into the
root-owned /usr/local/lib/wrong-number, show their SHA-256 sums to compare with
the release, and run this copy with the system's Python in isolated mode:

    sudo /usr/bin/python3 -I /usr/local/lib/wrong-number/joiner_setup.py setup --config ~/.config/wrong-number/config.toml
    sudo /usr/bin/python3 -I /usr/local/lib/wrong-number/joiner_setup.py remove

It uses only the standard library, imports nothing from wrong-number, and
refuses to run from anywhere but a root-owned copy in that folder.

config.toml is yours, so a Claude session could have changed the server in it
to one that collects your password. So the server is shown and must be
confirmed (or given with --server, which --password-stdin needs) before the
password is asked for.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

USER = "wrong-number-joiner"
STATE = Path("/var/lib") / USER
CONFIG = STATE / "joiner.json"
CODE_DIR = Path("/usr/local/lib/wrong-number")
CODE = CODE_DIR / "joiner.py"
SETUP = CODE_DIR / "joiner_setup.py"
UNIT = Path("/etc/systemd/system") / f"{USER}.service"
DEVICE_NAME = "wrong-number auto-join"
MAX_CONFIG_BYTES = 256 * 1024  # config.toml is a few lines; anything bigger isn't it
# What config.toml may hold: only addresses and names that read on the screen as what they are. So no user name
# in the address (https://yours@theirs), no ? or # part, and no control, invisible or look-alike characters.
SERVER = re.compile(r"([A-Za-z]+)://([A-Za-z0-9._-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])(:[0-9]{1,5})?(/[A-Za-z0-9._~%/-]*)?")
ACCOUNT = re.compile(r"[!-~]{1,255}")


def unit_text(python: str) -> str:
    return f"""[Unit]
Description=wrong-number auto-join (accepts the bot's invites to you)
After=network-online.target
Wants=network-online.target

[Service]
User={USER}
Group={USER}
ExecStart={python} -I {CODE} {CONFIG}
Restart=on-failure
RestartSec=10
RestartPreventExitStatus=3
StateDirectory={USER}
StateDirectoryMode=0700
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictSUIDSGID=yes
LockPersonality=yes
CapabilityBoundingSet=
SystemCallArchitectures=native

[Install]
WantedBy=multi-user.target
"""


def root_owned(path: Path) -> bool:
    """True when root owns the path and nobody else can write to it."""
    try:
        st = path.stat()
    except OSError:
        return False
    return st.st_uid == 0 and not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def root_owned_python() -> str:
    """The system's Python: root-owned and not writable by anyone else, so your account can't change
    what runs with the key. (The Python wrong-number itself runs in lives in your home folder.)"""
    for candidate in ("/usr/bin/python3", "/usr/local/bin/python3", "/bin/python3"):
        path = Path(candidate)
        if path.exists() and chain_root_owned(path):
            return candidate  # not the versioned file it links to, which goes away on a Python upgrade
    raise SystemExit("No root-owned python3 found in /usr/bin, /usr/local/bin or /bin.")


def chain_root_owned(path: Path) -> bool:
    """The file and every folder above it are root-owned and writable by root only."""
    path = path.resolve()
    return all(root_owned(p) for p in (path, *path.parents))


def _check_self() -> None:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        raise SystemExit("Auto-join needs Linux with systemd.")
    if os.geteuid() != 0:
        raise SystemExit(f"Run this with sudo: sudo /usr/bin/python3 -I {SETUP} ...")
    if not sys.flags.isolated:
        raise SystemExit(f"Run this in isolated mode, so nothing from your folders is loaded: "
                         f"sudo /usr/bin/python3 -I {SETUP} ...")
    here = Path(__file__).resolve()
    if here != SETUP or not chain_root_owned(here) or not chain_root_owned(Path(sys.executable)):
        raise SystemExit(f"Run the root-owned copy in {CODE_DIR} with the system's Python, not one from your "
                         "home folder: see `wrong-number auto-join setup`.")
    if not chain_root_owned(CODE):
        raise SystemExit(f"{CODE} is missing or not root-owned: copy it there first (see `wrong-number auto-join setup`).")


def server_host(url: str) -> str:
    """The host a plain server address leads to, or "" when the address is anything else than a scheme, a host
    and an optional port and path."""
    m = SERVER.fullmatch(url)
    return m[2].strip("[]").lower() if m else ""


def safe_server(url: str) -> bool:
    host = server_host(url)
    if not host:
        return False
    scheme = url.split(":", 1)[0].lower()
    return scheme == "https" or (scheme == "http" and host in ("127.0.0.1", "localhost", "::1"))


def _invoking_user_config() -> Path:
    """config.toml of the person who ran sudo, not root's."""
    import pwd

    name = os.environ.get("SUDO_USER") or ""
    if not name or name == "root":
        raise SystemExit("Run this with sudo from your own account, or pass --config PATH.")
    home = Path(pwd.getpwnam(name).pw_dir)
    return home / ".config" / "wrong-number" / "config.toml"


def config_owner(path: Path) -> int:
    """The account whose config.toml this must be: the one that ran sudo, or else the one whose home folder
    holds the file. Root reads it only if that account owns it, so it can't be pointed at someone else's
    file (or a root-only one) through a link."""
    uid = os.environ.get("SUDO_UID") or ""
    if uid.isdigit():
        return int(uid)
    import pwd

    path = Path(os.path.abspath(path))
    homes = [(Path(u.pw_dir), u.pw_uid) for u in pwd.getpwall() if u.pw_dir not in ("", "/")]
    owners = [(len(home.parts), uid) for home, uid in homes if home in path.parents]
    if not owners:
        raise SystemExit(f"{path} isn't in anyone's home folder: run this with sudo from your own account.")
    return max(owners)[1]


def _post(url: str, body: dict, token: str = "") -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def _run(*cmd: str) -> None:
    subprocess.run(cmd, check=True)


def read_owned(path: Path, uid: int, limit: int = MAX_CONFIG_BYTES) -> bytes:
    """A file's bytes, read as root without following a link at its end: it must be a regular file owned by
    uid and no bigger than limit, checked on the opened file itself."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        raise SystemExit(f"No wrong-number settings at {path}: run `wrong-number setup` first.") from None
    except OSError as exc:
        raise SystemExit(f"Can't open {path} ({exc.strerror}); it must be a plain file, not a link.") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SystemExit(f"{path} isn't a plain file.")
        if st.st_uid != uid:
            raise SystemExit(f"{path} isn't owned by your account, so it isn't read.")
        if st.st_size > limit:
            raise SystemExit(f"{path} is too big to be wrong-number's settings.")
        data = os.read(fd, limit + 1)
        if len(data) > limit:
            raise SystemExit(f"{path} is too big to be wrong-number's settings.")
        return data
    finally:
        os.close(fd)


def read_settings(path: Path, uid: int | None = None) -> tuple[str, str, str]:
    """The server, your account and the bot's account from wrong-number's config.toml (read as data only).
    uid: the account that must own it (default: see config_owner)."""
    try:
        import tomllib
    except ImportError:  # Python before 3.11
        raise SystemExit("The system's Python is older than 3.11; auto-join needs 3.11 or newer.") from None
    data = read_owned(path, config_owner(path) if uid is None else uid)
    try:
        cfg = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise SystemExit(f"{path} isn't valid TOML.") from None  # no details: they could quote the file
    server, owner, bot = (cfg.get(k) or "" for k in ("homeserver", "owner", "user_id"))
    if not (server and owner and bot):
        raise SystemExit(f"{path} is missing the server, your account or the bot's account.")
    # Refused without showing them: they could be written to change what the screen says
    fix = ("Nothing was sent. Run `wrong-number setup` to enter it again. If you didn't write it like that, a "
           "program on this computer may have changed config.toml.")
    if not isinstance(server, str) or not server_host(server):
        raise SystemExit(f"What {path} has as the server isn't a plain server address, like "
                         "https://matrix.example.org:8448 (a name with other letters than a to z is written in "
                         f"its xn-- form). {fix}")
    for whose, name in (("your", owner), ("the bot's", bot)):
        if not isinstance(name, str) or not ACCOUNT.fullmatch(name):
            raise SystemExit(f"What {path} has as {whose} account isn't a plain account name, like "
                             f"@you:example.org. {fix}")
    server = server.rstrip("/")
    if not safe_server(server):
        raise SystemExit("The server address must be https:// (or http:// on this computer).")
    return server, owner, bot


def confirm_server(server: str, given: str = "", password_stdin: bool = False, ask=input) -> None:
    """Make sure your password goes to the server you mean. config.toml is yours, so a Claude session could
    have changed the address in it to one of its own. With --server, it must match; without, you confirm
    the address shown, with its host by itself below it. --password-stdin can't ask, so it needs --server."""
    print(f"\nYour Matrix password will be sent to:\n\n    {server}\n\nThe computer that address leads to:\n\n"
          f"    {server_host(server)}\n")
    if given:
        if given.rstrip("/") != server:
            raise SystemExit(f"--server {given} doesn't match the server in config.toml ({server}). Nothing was "
                             "sent. If you didn't change config.toml, a program on this computer may have.")
        return
    if password_stdin:
        raise SystemExit("--password-stdin needs --server with your Matrix server's address, so the password "
                         "can't be sent to a server that config.toml was changed to.")
    try:
        answer = ask("Is this your own Matrix server's address? Type yes to go on: ")
    except EOFError:
        answer = ""
    if answer.strip().casefold() != "yes":
        raise SystemExit("Stopped; nothing was sent. If this isn't your server, a program on this computer may "
                         "have changed config.toml.")


def write_config(data: dict, uid: int, gid: int, state: Path | None = None, config: Path | None = None) -> None:
    """Write joiner.json in the helper's folder. The folder belongs to the helper's user, which could have left
    a link where the temporary file goes, so the old one is removed first, the new one is made fresh
    without following links, and it is handed over by its open file, never by name."""
    state, config = state or STATE, config or CONFIG
    if state.is_symlink():
        raise SystemExit(f"{state} is a link; remove it and run this again.")
    state.mkdir(mode=0o700, exist_ok=True)
    os.chown(state, uid, gid, follow_symlinks=False)
    os.chmod(state, 0o700)
    tmp = config.with_name(config.name + ".tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        os.fchown(fd, uid, gid)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            json.dump(data, fh)
            fh.flush()
            os.fsync(fh.fileno())
    finally:
        if fd != -1:
            os.close(fd)
    os.replace(tmp, config)


def helper_user() -> tuple[int, int]:
    """The helper's system user and group, made if they aren't there yet."""
    import pwd

    if subprocess.run(["id", "-u", USER], capture_output=True).returncode != 0:
        nologin = next((p for p in ("/usr/bin/nologin", "/usr/sbin/nologin", "/sbin/nologin") if Path(p).exists()), "/bin/false")
        try:
            _run("useradd", "--system", "--user-group", "--no-create-home", "--home-dir", str(STATE),
                 "--shell", nologin, USER)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f"Making the helper's system user failed (see above): {exc}\nNothing was signed in. If a "
                             f"group with that name is left over, remove it with `sudo groupdel {USER}`. Then run "
                             "this again.") from None
    pw = pwd.getpwnam(USER)
    return pw.pw_uid, pw.pw_gid


def setup(config: str = "", password_stdin: bool = False, server_given: str = "") -> int:
    _check_self()
    server, owner, bot = read_settings(Path(config) if config else _invoking_user_config())
    python = root_owned_python()

    print(f"Auto-join signs in as {owner} and accepts invites from {bot}, nothing else.")
    confirm_server(server, server_given, password_stdin)
    uid, gid = helper_user()  # before signing in: a sign-in made first would be left behind if this fails
    password = sys.stdin.readline().rstrip("\n") if password_stdin else getpass.getpass(f"Password for {owner}: ")
    try:
        login = _post(server + "/_matrix/client/v3/login", {
            "type": "m.login.password", "identifier": {"type": "m.id.user", "user": owner},
            "password": password, "initial_device_display_name": DEVICE_NAME})
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Signing in failed: {exc.code} {exc.reason}") from None
    finally:
        password = ""
    token = login.get("access_token")
    if not token:
        raise SystemExit("The server didn't give a sign-in token.")

    new = {"homeserver": server, "owner": owner, "bot": bot, "access_token": token}
    install(new, python, uid, gid)
    print(f"Done. New chats now appear in your list without an invite to accept.\n"
          f"Your sign-in for it is in {CONFIG}, readable only by the {USER} user.\n"
          "This only keeps it from Claude sessions if they can't become root: check that sudo asks for a password.")
    return 0


def install(new: dict, python: str, uid: int, gid: int) -> None:
    """Put the new sign-in in place and start the helper with it. Whatever fails, no sign-in is left behind
    unused: if joiner.json can't be written the new one is signed out, and once it is written the old one
    is signed out even when a systemctl step fails (it is only the helper's, and joiner.json no longer
    holds it). The old one is only sent to its server when that is the same server as the new one: the
    file is the helper user's, so its server address can't be trusted otherwise."""
    try:
        old = _read_config()
        write_config(new, uid, gid)
    except BaseException:
        _logout(new)
        raise
    try:
        UNIT.write_text(unit_text(python), encoding="utf-8")
        os.chmod(UNIT, 0o644)
        _run("systemctl", "daemon-reload")
        _run("systemctl", "enable", f"{USER}.service")
        _run("systemctl", "restart", f"{USER}.service")
    finally:
        old_token = old.get("access_token")
        if old_token and old_token != new["access_token"]:
            if str(old.get("homeserver") or "").rstrip("/") == new["homeserver"]:
                _logout(old)  # the previous sign-in isn't needed any more
            else:
                print("The old auto-join sign-in was for another server, so it wasn't signed out there; remove "
                      "it in that account's sessions list if it is still listed.")


def _read_config() -> dict:
    """The helper's current joiner.json, read without following a link at its end (the helper's user owns
    the folder), or {} when there is none."""
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return {}
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return {}
        cfg = json.loads(os.read(fd, MAX_CONFIG_BYTES))
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}
    finally:
        os.close(fd)


def _logout(cfg: dict) -> bool:
    """Sign one of the helper's sign-ins out. False, and a line saying so, when it may still work."""
    try:
        _post(cfg["homeserver"].rstrip("/") + "/_matrix/client/v3/logout", {}, cfg["access_token"])
        return True
    except Exception as exc:
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 401:
            return True  # the server had already ended it
        print(f"Signing an auto-join sign-in out failed ({exc}); remove \"{DEVICE_NAME}\" in your app's sessions "
              "list.")
        return False


def remove() -> int:
    _check_self()
    subprocess.run(["systemctl", "disable", "--now", f"{USER}.service"], capture_output=True)
    cfg = _read_config()
    signed_out = _logout(cfg) if cfg.get("access_token") else None
    for path in (UNIT, CONFIG, CONFIG.with_name(CONFIG.name + ".tmp"), CODE, SETUP):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    for folder in (STATE, CODE_DIR):
        try:
            folder.rmdir()
        except OSError:
            pass
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True)
    if subprocess.run(["id", "-u", USER], capture_output=True).returncode == 0:
        subprocess.run(["userdel", USER], capture_output=True)
    if signed_out:
        print("Auto-join removed and its sign-in signed out. Invites need accepting again.")
        return 0
    print("Auto-join removed. Invites need accepting again.")
    if signed_out is None:
        print(f"No saved sign-in was found to sign out. If your app's sessions list (all sessions of your account) "
              f"shows \"{DEVICE_NAME}\", remove it there.")
        return 0
    print(f"Its sign-in still works on the server, and running this again can't end it: remove \"{DEVICE_NAME}\" "
          "in your app's sessions list once the server is running.")
    return 1


def main(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="joiner_setup.py", description="Install or remove wrong-number's auto-join helper (as root).")
    p.add_argument("action", choices=["setup", "remove"])
    p.add_argument("--config", help="wrong-number's config.toml; default: that of the account that ran sudo")
    p.add_argument("--password-stdin", action="store_true",
                   help="read your Matrix password from standard input (needs --server)")
    p.add_argument("--server", default="", help="your Matrix server's address, typed by you; it must match "
                   "config.toml. Without it, the address is shown for you to confirm")
    args = p.parse_args(argv)
    if args.action == "setup":
        return setup(args.config or "", args.password_stdin, args.server)
    return remove()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
