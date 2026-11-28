"""`!screen`: a screenshot of this computer's screen, for the chat.

The first screenshot tool found is used, and the next one if it fails:
spectacle (KDE, Wayland and X11), grim (wlroots Wayland), gnome-screenshot,
then scrot or ImageMagick's import (X11). macOS has screencapture, and Windows
uses PowerShell with System.Drawing.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
from pathlib import Path

log = logging.getLogger(__name__)

TIMEOUT = 20.0  # seconds a screenshot tool may take

_WINDOWS_SCRIPT = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$b = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size)
$bmp.Save($env:WRONG_NUMBER_SHOT, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
"""


class ScreenshotError(Exception):
    """No screenshot could be taken. The message is meant for the chat."""


def candidates(kind: str, path: str) -> list[list[str]]:
    """Commands that save a screenshot to path, best first. kind: "screen" or "window"."""
    window = kind == "window"
    if sys.platform == "darwin":
        # -x: no sound. A window needs its ID or a click, so the active window isn't offered here.
        return [] if window else [["screencapture", "-x", path]]
    if sys.platform == "win32":
        if window:
            return []
        shell = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        return [[shell, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SCRIPT]]
    out = [["spectacle", "-b", "-n", "-a" if window else "-f", "-o", path]]
    if not window:
        out.append(["grim", path])
    out.append(["gnome-screenshot", *(["-w"] if window else []), "-f", path])
    out.append(["scrot", *(["-u"] if window else []), "-o", path])
    if not window:
        out.append(["import", "-window", "root", path])
    return out


def _env(path: str) -> dict[str, str]:
    env = dict(os.environ, WRONG_NUMBER_SHOT=path)
    if sys.platform.startswith("linux") and not env.get("WAYLAND_DISPLAY") and not env.get("DISPLAY"):
        # A service started before the desktop may not know the display: use the usual one
        runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        sockets = sorted(Path(runtime).glob("wayland-[0-9]")) if os.path.isdir(runtime) else []
        if sockets:
            env["WAYLAND_DISPLAY"] = sockets[0].name
        else:
            env["DISPLAY"] = ":0"
    return env


def is_image(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(8)
    except OSError:
        return False
    return head == b"\x89PNG\r\n\x1a\n"


async def capture(kind: str, path: Path, timeout: float = TIMEOUT) -> Path:
    """Take a screenshot into path (a PNG). Raises ScreenshotError with a reason for the chat."""
    commands = [c for c in candidates(kind, str(path)) if shutil.which(c[0])]
    if not commands:
        if kind == "window":
            raise ScreenshotError("I can't take a picture of just the active window on this computer. "
                                  "`!screen` takes the whole screen.")
        raise ScreenshotError("I couldn't find a screenshot tool on this computer. On Linux, install spectacle "
                              "(KDE), grim (Sway and other wlroots desktops), gnome-screenshot or scrot.")
    problems = []
    for argv in commands:
        tool = os.path.basename(argv[0])
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE, env=_env(str(path)))
        except OSError as exc:
            problems.append(f"{tool}: {exc.strerror or exc}")
            continue
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            problems.append(f"{tool} took longer than {timeout:.0f} seconds")
            continue
        if proc.returncode == 0 and is_image(path):
            try:
                path.chmod(0o600)  # the tool made it; only you should read it
            except OSError:
                pass
            return path
        detail = (err or b"").decode("utf-8", "replace").strip().splitlines()
        problems.append(f"{tool} failed" + (f": {detail[-1][:200]}" if detail else f" (exit code {proc.returncode})"))
        try:
            path.unlink()
        except OSError:
            pass
    raise ScreenshotError("I couldn't take a screenshot. " + "; ".join(problems) + ".")


async def post(bridge, room: str, args: list[str]) -> None:
    """The `!screen` command: take a screenshot and post it into room."""
    import uuid
    from datetime import datetime

    from .config import private_dir

    word = (args[0].casefold() if args else "")
    if not bridge.cfg.screenshots:
        await bridge.t.send(room, "Screenshots are turned off (`screenshots = false` in the settings).", notice=True)
        return
    if word not in ("", "window", "all", "screen"):
        await bridge.t.send(room, "Use `!screen` for the whole screen, or `!screen window` for the active window.",
                            notice=True)
        return
    kind = "window" if word == "window" else "screen"
    folder = bridge._files_folder() / "outgoing"
    private_dir(folder)
    # A name the file pruner knows, so old screenshots are deleted after files_keep_days
    now = datetime.now()
    path = folder / f"{now:%Y-%m-%d %H%M%S} {uuid.uuid4().hex[:6]} {kind}.png"
    try:
        await bridge.t.typing(room, True)
        await capture(kind, path)
    except ScreenshotError as exc:
        await bridge.t.send(room, str(exc), notice=True)
        return
    finally:
        try:
            await bridge.t.typing(room, False)
        except Exception:
            pass
    what = "Active window" if kind == "window" else "Screen"
    if not await bridge.t.send_file(room, str(path), f"{what} at {now:%H:%M:%S}"):
        await bridge.t.send(room, "I took the screenshot but the chat server didn't take the picture.", notice=True)
