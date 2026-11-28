"""`wrong-number auto-join setup | remove | status`: the invite helper (joiner.py).

Linux with systemd only. The helper runs as its own system user from a
root-owned copy of joiner.py with the system's Python, and its sign-in for your
account is readable by that user only.

None of this runs as root. wrong-number is installed in your home folder, where
any Claude session (running as you) could have changed it, so running it with
sudo would hand such a session root and your Matrix password. `setup` and
`remove` print the commands to run instead: they copy joiner.py and the
standalone installer joiner_setup.py into the root-owned
/usr/local/lib/wrong-number with the system's `install`, show their SHA-256 sums
to compare with the release, and run that root-owned copy with the system's
Python in isolated mode.

The server address is never put in the printed command: config.toml (and this
code) could have been changed by a Claude session, so the root step shows the
address your password goes to and you confirm it, or you type it yourself with
--server.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .joiner_setup import CODE, CODE_DIR, CONFIG, SETUP, USER, chain_root_owned, unit_text  # noqa: F401

HERE = Path(__file__).resolve().parent
SOURCES = (HERE / "joiner.py", HERE / "joiner_setup.py")


def _python() -> str:
    """The system's Python to name in the root step (its own check repeats this as root)."""
    for candidate in ("/usr/bin/python3", "/usr/local/bin/python3", "/bin/python3"):
        if Path(candidate).exists() and chain_root_owned(Path(candidate)):
            return candidate
    return "/usr/bin/python3"


def sums() -> list[tuple[str, str]]:
    """(SHA-256, file name) of the two files the root step uses, as shipped in this copy of wrong-number."""
    return [(hashlib.sha256(p.read_bytes()).hexdigest(), p.name) for p in SOURCES]


def _not_root(command: str) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise SystemExit(f"Don't run `wrong-number auto-join {command}` with sudo: it would run code from your home "
                         f"folder as root. Run `wrong-number auto-join {command}` as yourself and follow its steps.")


def _copy_steps() -> list[str]:
    q = shlex.quote
    return [f"sudo install -d -m 755 -o root -g root {CODE_DIR}",
            f"sudo install -m 644 -o root -g root {' '.join(q(str(p)) for p in SOURCES)} {CODE_DIR}/",
            f"sha256sum {CODE} {SETUP}"]


def steps(action: str, config: str = "", password_stdin: bool = False) -> str:
    """What to run, as text: copy the two files into the root-owned folder, check their sums, run the copy."""
    py = _python()
    run = f"sudo {py} -I {SETUP} {action}"
    if action == "setup":
        from .config import config_dir

        run += f" --config {shlex.quote(config or str(config_dir() / 'config.toml'))}"
        if password_stdin:
            run += " --password-stdin --server YOUR-SERVER-ADDRESS"
    lines = []
    if action == "setup" or not chain_root_owned(SETUP):
        if action == "remove":
            lines.append("The installed helper is from an older version, so first copy the current files over:")
        else:
            lines.append("Auto-join is installed by root from root-owned copies, so nothing in your home folder runs "
                         "as root. Run these yourself:")
        lines += ["", *("  " + s for s in _copy_steps()), ""]
        lines.append("Before the next step, compare the two sums with these, and with the ones in the release notes "
                     "(this list comes from your home folder, so a changed copy could print changed sums):")
        lines += [f"  {digest}  {name}" for digest, name in sums()]
        lines.append("You can also read the two files first: they are short and use only Python's standard library.")
        lines.append("")
        lines.append("Then:" if action == "setup" else "Then remove it:")
    else:
        lines.append("Run this to remove auto-join (it runs the root-owned copy installed with it):")
    lines += ["", f"  {run}"]
    if action == "setup" and password_stdin:
        lines += ["", "Put your Matrix server's address in place of YOUR-SERVER-ADDRESS, typed by you, not copied "
                  "from config.toml: it must match config.toml, and your password is only sent if it does."]
    elif action == "setup":
        lines += ["", "It shows the server address your password goes to: check it is your own Matrix server "
                  "before typing yes (a program on this computer could have changed config.toml). Then it asks "
                  "for your own Matrix password once."]
    return "\n".join(lines)


def setup(config: str = "", password_stdin: bool = False) -> int:
    _checks()
    _not_root("setup")
    print(steps("setup", config, password_stdin))
    return 0


def remove() -> int:
    _checks()
    _not_root("remove")
    if not (CODE.exists() or SETUP.exists()):
        print("Auto-join isn't installed.")
        return 0
    print(steps("remove"))
    return 0


def _checks() -> None:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        raise SystemExit("Auto-join needs Linux with systemd.")


def status() -> int:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        print("Auto-join needs Linux with systemd.")
        return 1
    active = subprocess.run(["systemctl", "is-active", f"{USER}.service"], capture_output=True, text=True).stdout.strip()
    print(f"auto-join: {active or 'not installed'}")
    if CODE.exists() and active == "active":
        installed = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (CODE, SETUP) if p.exists()}
        shipped = dict((name, digest) for digest, name in sums())
        if any(installed.get(n) != d for n, d in shipped.items()):
            print("The installed helper differs from this version's: run `wrong-number auto-join setup` to update it.")
    return 0 if active == "active" else 1
