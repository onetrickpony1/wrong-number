# wrong-number: notes for AI assistants

Project-specific rules. [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) has the design and a code map.

## Ground rules

- Only the configured `owner` account is obeyed. Every new entry point must check the sender first.
- Nothing listens beyond 127.0.0.1. The control port needs the token from `state.json`.
- Never log, print or commit access tokens, the control token or passwords. `config.toml` and `state.json` are
  written with owner-only permissions.
- A permission request must always get an answer (allow or deny), even when the chat closes or the handler fails.
  A request left unanswered hangs the session.
- `core.py` stays free of Matrix code, so it can be tested with the fake transport.
- Old `config.toml` and `state.json` files must keep working: unknown keys are kept.

## The claude protocol

wrong-number drives `claude -p` with stream-json on both sides and `--permission-prompt-tool stdio`. Permission
prompts arrive as `control_request` / `can_use_tool` events and are answered with `control_response` events. When
the CLI changes, check with a real run (see Tests) before trusting the fake.

## Releases

- Bump the version in `pyproject.toml`, `src/wrong_number/__init__.py`, and `VERSION` / `$Version` in `install.sh`
  and `install.ps1`: the installers install that release's wheel, so the release must attach
  `wrong_number-X.Y.Z-py3-none-any.whl`.
- Put the SHA-256 sums of `src/wrong_number/joiner.py` and `src/wrong_number/joiner_setup.py` in the release
  notes: owners compare their root-owned copies with them before running the auto-join installer as root.
- `joiner.py` and `joiner_setup.py` use the standard library only and import nothing from wrong-number. Nothing
  else in wrong-number may run as root.

## Tests

- `pip install -e ".[test]"`, then `pytest -q`. Tests run offline: `tests/fake_claude.py` stands in for the CLI
  and `FakeTransport` in `tests/conftest.py` for Matrix.
- Before a release, also try a real session against a real server: open a chat, approve a Bash prompt, sleep and
  resume a chat, and send `wrong-number notify --wake`.
