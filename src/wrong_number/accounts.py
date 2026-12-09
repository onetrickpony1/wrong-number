"""Following a switch of the Claude account this computer is signed in with.

A running ``claude`` process keeps the account it started with. When you sign
in to another account (``claude auth login``, or ``/login`` in a terminal),
each chat moves to the new account: an idle chat is stopped at once and its
next message carries on the conversation on the new account; a busy one
finishes its turn (and any background subagents) first. Each chat says so.

The check is cheap: ``claude auth status --json`` only runs when the
credentials file changed, or every few minutes where there is no such file
(the macOS keychain).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .core import Bridge

log = logging.getLogger(__name__)

POLL_WITHOUT_FILE = 300  # seconds between checks when there is no credentials file to watch
STATUS_TIMEOUT = 30  # seconds `claude auth status` may take
RETRY_FIRST, RETRY_MAX = 10, 300  # seconds before a failed check is tried again, doubling up to the most


def identity(status: dict[str, Any]) -> tuple:
    """What makes two sign-ins the same account. Token refreshes don't change it."""
    if not status.get("loggedIn"):
        return ("signed out",)
    return (status.get("authMethod"), status.get("email"), status.get("orgId"), status.get("apiProvider"))


def describe(status: dict[str, Any]) -> str:
    if not status.get("loggedIn"):
        return "signed out"
    who = status.get("email") or status.get("orgName") or "an API key"
    plan = status.get("subscriptionType") or status.get("planTier")
    return f"{who} ({plan})" if plan else str(who)


class AccountWatcher:
    def __init__(self, bridge: "Bridge", command: list[str], credentials: Path | None = None):
        self.bridge = bridge
        self.command = command
        self.credentials = credentials or Path.home() / ".claude" / ".credentials.json"
        self.current: tuple | None = None
        self.status: dict[str, Any] = {}
        self._stamp: tuple | None = None
        self._checked = 0.0
        self._retry_at = 0.0  # after a failed check: not before then
        self._retry_wait = 0.0

    async def read_status(self) -> dict[str, Any] | None:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command, "auth", "status", "--json",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), STATUS_TIMEOUT)
            data = json.loads(out or b"{}")
            return data if isinstance(data, dict) else None
        except (OSError, ValueError, asyncio.TimeoutError):
            log.debug("claude auth status failed", exc_info=True)
            if proc is not None and proc.returncode is None:
                # Timed out: don't leave it running
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            return None

    def _file_stamp(self) -> tuple | None:
        try:
            st = self.credentials.stat()
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    async def start(self) -> None:
        """Learn the account the chats start on."""
        self._stamp = self._file_stamp()
        status = await self.read_status()
        if status is not None:
            self.status, self.current = status, identity(status)
            self.signed_in_as = self.current
        self._checked = time.monotonic()

    async def check(self) -> bool:
        """Look for a switch. Returns True when the account changed."""
        stamp = self._file_stamp()
        due = stamp != self._stamp or (stamp is None and time.monotonic() - self._checked > POLL_WITHOUT_FILE)
        if not due or time.monotonic() < self._retry_at:
            return False
        self._checked = time.monotonic()
        status = await self.read_status()
        if status is None:
            # Tried again later, as the file still looks changed: sooner at first, less often if it keeps failing
            self._retry_wait = min(RETRY_MAX, max(RETRY_FIRST, self._retry_wait * 2))
            self._retry_at = time.monotonic() + self._retry_wait
            return False
        self._retry_wait, self._retry_at = 0.0, 0.0
        self._stamp = stamp
        new = identity(status)
        old, self.current, self.status = self.current, new, status
        if old is None or new == old:
            return False
        if new != ("signed out",):
            last, self.signed_in_as = getattr(self, "signed_in_as", old), new
            if old == ("signed out",) and new == last:
                # Signed back in to the same account: nothing to move
                await self.bridge.announce("Claude is signed in again.")
                return False
        log.info("the Claude account changed to %s", describe(status))
        await self.bridge.on_account_switch(describe(status), signed_in=bool(status.get("loggedIn")))
        return True
