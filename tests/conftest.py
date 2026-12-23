import asyncio
import sys
from pathlib import Path

import pytest

from wrong_number.config import Config, State

FAKE = Path(__file__).with_name("fake_claude.py")
REAL_HOME = Path.home()  # read at import time, before any fixture moves HOME


class FakeTransport:
    def __init__(self):
        self.sent: list[tuple[str, str, bool]] = []
        self.rooms = 0
        self.left: list[str] = []
        self.typing_log: list[tuple[str, bool]] = []
        self.files: list[tuple[str, str, str]] = []
        self.names: list[str] = []  # what each file is called there, when that isn't its own name
        self.refuse_files = False  # the "server" doesn't take files
        self.edits: list[tuple[str, str, str]] = []
        self.reactions: list[tuple[str, str, str]] = []
        self.unreacted: list[str] = []  # the reactions' event IDs
        self.refused: set[str] = set()  # reactions the "server" doesn't take
        self.archived: list[str] = []
        self.renamed: list[tuple[str, str]] = []
        self.looks: list[tuple[str, str, str]] = []  # (room, Claude's name there, picture file)
        self.replies: list[tuple[str, str, str]] = []  # (room, the reply's event, the event it replies to)
        self.created: list[tuple[str, str, str]] = []  # (room, name, topic)
        self.polls: list[tuple[str, str, list]] = []  # polls the bot posted
        self.ended: list[tuple[str, str]] = []
        self.votes: list[tuple[str, str, list, bool]] = []
        self.tombstones: list[tuple[str, str, str]] = []  # (room, replacement room, body)
        self.not_ours: set[str] = set()  # rooms the bot didn't make: tombstone refuses them
        self.event = asyncio.Event()
        self.server_events: dict[tuple[str, str], dict] = {}  # what get_event finds on the "server"
        self.fetched: list[tuple[str, str]] = []
        self.fetch_fails = False

    async def get_event(self, room_id, event_id):
        self.fetched.append((room_id, event_id))
        if self.fetch_fails:
            raise RuntimeError("the server didn't answer")
        return self.server_events.get((room_id, event_id))

    async def send(self, room_id, text, *, notice=False, reply_to=""):
        self.sent.append((room_id, text, notice))
        if reply_to:
            self.replies.append((room_id, f"$ev{len(self.sent)}", reply_to))
        self.event.set()
        return f"$ev{len(self.sent)}"

    async def edit(self, room_id, event_id, text, *, notice=True):
        self.edits.append((room_id, event_id, text))
        self.event.set()
        return True

    async def send_poll(self, room_id, question, answers):
        self.polls.append((room_id, question, list(answers)))
        self.event.set()
        return f"$poll{len(self.polls)}"

    async def end_poll(self, room_id, poll_id, text=""):
        self.ended.append((room_id, poll_id))
        self.event.set()

    async def vote(self, room_id, poll_id, answer_ids, unstable):
        self.votes.append((room_id, poll_id, list(answer_ids), unstable))
        self.event.set()
        return True

    async def react(self, room_id, event_id, key):
        if key in self.refused:
            return ""
        self.reactions.append((room_id, event_id, key))
        return f"$react{len(self.reactions)}"

    async def unreact(self, room_id, reaction_id):
        self.unreacted.append(reaction_id)
        return True

    async def send_file(self, room_id, path, caption="", voice_seconds=None, fileobj=None, name=""):
        if self.refuse_files:
            return ""
        self.files.append((room_id, path, caption))
        self.names.append(name)
        self.event.set()
        return "$file"

    async def typing(self, room_id, on):
        self.typing_log.append((room_id, on))

    async def create_room(self, name, topic="", from_invite=False):
        self.rooms += 1
        self.created.append((f"!room{self.rooms}:test", name, topic))
        return f"!room{self.rooms}:test"

    async def rename_room(self, room_id, name):
        self.renamed.append((room_id, name))

    async def set_look(self, room_id, name, picture):
        self.looks.append((room_id, name, picture.name if picture else ""))

    async def tombstone(self, room_id, replacement, body):
        if room_id in self.not_ours:
            return False
        self.tombstones.append((room_id, replacement, body))
        return True

    async def leave(self, room_id, reason=""):
        self.left.append(room_id)
        if reason:
            self.archived.append(room_id)  # left as a closed chat: the auto-join helper takes you out too

    def texts(self, room=None):
        return [t for r, t, _ in self.sent if room is None or r == room]

    async def until(self, predicate, timeout=10):
        """Poll for a condition that no message signals, like a turn having ended."""
        end = asyncio.get_running_loop().time() + timeout
        while not predicate():
            if asyncio.get_running_loop().time() > end:
                raise TimeoutError("condition not met")
            await asyncio.sleep(0.02)

    async def wait_for(self, predicate, timeout=10):
        async def loop():
            while not predicate():
                self.event.clear()
                await self.event.wait()
        await asyncio.wait_for(loop(), timeout)


@pytest.fixture(autouse=True)
def no_autojoin_here(monkeypatch):
    """Tests don't depend on whether this computer runs the auto-join helper."""
    monkeypatch.setattr("wrong_number.core.autojoin_active", lambda: False)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """No test may touch the real home: every home-like variable points into a per-test temp folder."""
    h = tmp_path_factory.mktemp("home")  # beside tmp_path, not inside it: chats work in tmp_path and must not "hold" home
    for name in ("WRONGNUMBER_HOME", "WRONG_NUMBER_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WRONG_NUMBER_HOME", str(h / "wrong-number"))
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("APPDATA", str(h / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(h / "AppData" / "Local"))
    for var, sub in (("CONFIG", ".config"), ("STATE", ".local/state"), ("DATA", ".local/share"), ("CACHE", ".cache")):
        monkeypatch.setenv(f"XDG_{var}_HOME", str(h / sub))
    return h


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("WRONG_NUMBER_HOME", str(tmp_path / "cfg"))
    return tmp_path


@pytest.fixture
def cfg(tmp_path):
    return Config(
        homeserver="http://localhost",
        user_id="@bot:test",
        access_token="x",
        owner="@me:test",
        default_cwd=str(tmp_path),
        claude_command=sys.executable,
        extra_args=[],
        idle_minutes=30,
        max_running=4,
        files_dir=str(tmp_path / "files"),
        close_leave_delay_hours=0,  # leave closed rooms at once; tests of the delay set it themselves
    )


@pytest.fixture
def make_bridge(cfg, tmp_path):
    from wrong_number import session
    from wrong_number.core import Bridge

    def factory(handlers, **kw):
        s = session.ClaudeSession(handlers, **kw)
        return s

    def make():
        state = State(tmp_path / "state.json")
        state.lobby = "!lobby:test"
        t = FakeTransport()
        b = Bridge(cfg, state, t, session_factory=factory)
        b.answer_gap = 0  # tests answer at once; test_security checks the gap itself
        return b, t, state

    return make


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    """Make build_argv run the fake script with the configured Python."""
    from wrong_number import session

    real = session.build_argv

    def argv(command, **kw):
        return [sys.executable, str(FAKE)] + real(command, **kw)[1:]

    monkeypatch.setattr(session, "build_argv", argv)
