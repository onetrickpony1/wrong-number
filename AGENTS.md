# wrongnumber: notes for AI assistants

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

wrongnumber drives `claude -p` with stream-json on both sides and `--permission-prompt-tool stdio`. Permission
prompts arrive as `control_request` / `can_use_tool` events and are answered with `control_response` events. When
the CLI changes, check with a real run (see Tests) before trusting the fake.

## Tests

- `pip install -e ".[test]"`, then `pytest -q`. Tests run offline: `tests/fake_claude.py` stands in for the CLI
  and `FakeTransport` in `tests/conftest.py` for Matrix.
- Before a release, also try a real session against a real server: open a chat, approve a Bash prompt, sleep and
  resume a chat, and send `wrongnumber notify --wake`.
