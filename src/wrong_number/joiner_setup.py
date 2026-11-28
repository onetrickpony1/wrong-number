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
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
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


def safe_server(url: str) -> bool:
    u = urllib.parse.urlparse(url)
    if u.scheme == "https":
        return True
    return u.scheme == "http" and (u.hostname or "") in ("127.0.0.1", "localhost", "::1")


def _invoking_user_config() -> Path:
    """config.toml of the person who ran sudo, not root's."""
    import pwd

    name = os.environ.get("SUDO_USER") or ""
    if not name or name == "root":
        raise SystemExit("Run this with sudo from your own account, or pass --config PATH.")
    home = Path(pwd.getpwnam(name).pw_dir)
    return home / ".config" / "wrong-number" / "config.toml"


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


def read_settings(path: Path) -> tuple[str, str, str]:
    """The server, your account and the bot's account from wrong-number's config.toml (read as data only)."""
    try:
        import tomllib
    except ImportError:  # Python before 3.11
        raise SystemExit("The system's Python is older than 3.11; auto-join needs 3.11 or newer.") from None
    if not path.is_file():
        raise SystemExit(f"No wrong-number settings at {path}: run `wrong-number setup` first.")
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    server, owner, bot = (cfg.get("homeserver") or "").rstrip("/"), cfg.get("owner") or "", cfg.get("user_id") or ""
    if not (server and owner and bot):
        raise SystemExit(f"{path} is missing the server, your account or the bot's account.")
    if not safe_server(server):
        raise SystemExit("The server address must be https:// (or http:// on this computer).")
    return server, owner, bot


def setup(config: str = "", password_stdin: bool = False) -> int:
    _check_self()
    server, owner, bot = read_settings(Path(config) if config else _invoking_user_config())
    python = root_owned_python()

    print(f"Auto-join signs in as {owner} and accepts invites from {bot}, nothing else.")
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

    if subprocess.run(["id", "-u", USER], capture_output=True).returncode != 0:
        nologin = next((p for p in ("/usr/bin/nologin", "/usr/sbin/nologin", "/sbin/nologin") if Path(p).exists()), "/bin/false")
        _run("useradd", "--system", "--user-group", "--no-create-home", "--home-dir", str(STATE),
             "--shell", nologin, USER)
    import pwd

    pw = pwd.getpwnam(USER)
    old = _read_config()
    STATE.mkdir(mode=0o700, exist_ok=True)
    os.chown(STATE, pw.pw_uid, pw.pw_gid)
    os.chmod(STATE, 0o700)
    fd = os.open(str(CONFIG) + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"homeserver": server, "owner": owner, "bot": bot, "access_token": token}, fh)
    os.chown(str(CONFIG) + ".tmp", pw.pw_uid, pw.pw_gid)
    os.replace(str(CONFIG) + ".tmp", CONFIG)

    UNIT.write_text(unit_text(python), encoding="utf-8")
    os.chmod(UNIT, 0o644)
    _run("systemctl", "daemon-reload")
    _run("systemctl", "enable", f"{USER}.service")
    _run("systemctl", "restart", f"{USER}.service")
    if old.get("access_token") and old.get("access_token") != token:
        _logout(old)  # the previous sign-in isn't needed any more
    print(f"Done. New chats now appear in your list without an invite to accept.\n"
          f"Your sign-in for it is in {CONFIG}, readable only by the {USER} user.\n"
          "This only keeps it from Claude sessions if they can't become root: check that sudo asks for a password.")
    return 0


def _read_config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _logout(cfg: dict) -> None:
    try:
        _post(cfg["homeserver"].rstrip("/") + "/_matrix/client/v3/logout", {}, cfg["access_token"])
    except Exception as exc:
        print(f"Signing the old auto-join device out failed ({exc}); remove it in Element's sessions list.")


def remove() -> int:
    _check_self()
    subprocess.run(["systemctl", "disable", "--now", f"{USER}.service"], capture_output=True)
    cfg = _read_config()
    if cfg.get("access_token"):
        _logout(cfg)
    for path in (UNIT, CONFIG, CODE, SETUP):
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
    print("Auto-join removed and its sign-in signed out. Invites need accepting again.")
    return 0


def main(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="joiner_setup.py", description="Install or remove wrong-number's auto-join helper (as root).")
    p.add_argument("action", choices=["setup", "remove"])
    p.add_argument("--config", help="wrong-number's config.toml; default: that of the account that ran sudo")
    p.add_argument("--password-stdin", action="store_true", help="read your Matrix password from standard input")
    args = p.parse_args(argv)
    if args.action == "setup":
        return setup(args.config or "", args.password_stdin)
    return remove()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
