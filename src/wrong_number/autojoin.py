"""`wrong-number auto-join setup | remove | status`: install the invite helper (joiner.py).

Linux with systemd only, run with sudo. The helper runs as its own system user
from a root-owned copy of joiner.py with the system's Python, and its sign-in
for your account is readable by that user only. Your account (and any Claude
session running as you) can't read it or change the code that uses it, as long
as it can't become root: with passwordless sudo it can, so this protects
nothing on such a computer.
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
import urllib.request
from pathlib import Path

USER = "wrong-number-joiner"
STATE = Path("/var/lib") / USER
CONFIG = STATE / "joiner.json"
CODE_DIR = Path("/usr/local/lib/wrong-number")
CODE = CODE_DIR / "joiner.py"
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


def _root_owned_python() -> str:
    """The system's Python: root-owned and not writable by anyone else, so your account can't change
    what runs with the key. (The Python wrong-number itself runs in lives in your home folder.)"""
    for candidate in ("/usr/bin/python3", "/usr/local/bin/python3", "/bin/python3"):
        path = Path(candidate)
        if not path.exists():
            continue
        real = path.resolve()
        st = real.stat()
        if st.st_uid == 0 and not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return str(real)
    raise SystemExit("No root-owned python3 found in /usr/bin, /usr/local/bin or /bin.")


def _invoking_user_config() -> Path:
    """config.toml of the person who ran sudo, not root's."""
    import pwd

    name = os.environ.get("SUDO_USER") or ""
    if not name or name == "root":
        raise SystemExit("Run this with sudo from your own account: sudo wrong-number auto-join setup")
    home = Path(pwd.getpwnam(name).pw_dir)
    base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    if not str(base).startswith(str(home)):
        base = home / ".config"
    return base / "wrong-number" / "config.toml"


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


def _checks() -> None:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        raise SystemExit("Auto-join needs Linux with systemd.")
    if os.geteuid() != 0:
        raise SystemExit("Run this with sudo: sudo wrong-number auto-join ...")


def setup(config: str = "", password_stdin: bool = False) -> int:
    _checks()
    import tomllib

    from .cli import _safe_server

    path = Path(config) if config else _invoking_user_config()
    if not path.is_file():
        raise SystemExit(f"No wrong-number settings at {path}: run `wrong-number setup` first.")
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    server, owner, bot = (cfg.get("homeserver") or "").rstrip("/"), cfg.get("owner") or "", cfg.get("user_id") or ""
    if not (server and owner and bot):
        raise SystemExit(f"{path} is missing the server, your account or the bot's account.")
    if not _safe_server(server):
        raise SystemExit("The server address must be https:// (or http:// on this computer).")
    python = _root_owned_python()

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
    # the helper's code: a root-owned copy, so your account can't change what runs with the key
    CODE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CODE_DIR, 0o755)
    tmp = CODE.with_suffix(".tmp")
    shutil.copyfile(Path(__file__).with_name("joiner.py"), tmp)
    os.chown(tmp, 0, 0)
    os.chmod(tmp, 0o644)
    os.replace(tmp, CODE)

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
    _checks()
    subprocess.run(["systemctl", "disable", "--now", f"{USER}.service"], capture_output=True)
    cfg = _read_config()
    if cfg.get("access_token"):
        _logout(cfg)
    for path in (UNIT, CONFIG, CODE):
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


def status() -> int:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        print("Auto-join needs Linux with systemd.")
        return 1
    active = subprocess.run(["systemctl", "is-active", f"{USER}.service"], capture_output=True, text=True).stdout.strip()
    print(f"auto-join: {active or 'not installed'}")
    return 0 if active == "active" else 1
