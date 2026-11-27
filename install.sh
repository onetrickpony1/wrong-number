#!/bin/sh
# agentroom installer for macOS and Linux. No admin rights needed.
#
#   curl -LsSf https://raw.githubusercontent.com/onetrickpony1/agentroom/main/install.sh | sh
#
# What it does:
#   1. installs uv (https://docs.astral.sh/uv/) if missing: it manages Python for agentroom
#   2. installs agentroom in its own isolated environment, with its own Python if needed
#   3. puts the agentroom command on your PATH
# Run it again to update. Uninstall: uv tool uninstall agentroom
set -eu

SOURCE="${AGENTROOM_SOURCE:-agentroom @ https://github.com/onetrickpony1/agentroom/archive/refs/heads/main.zip}"
PYTHON="${AGENTROOM_PYTHON:-3.12}"

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nagentroom installer: %s\n' "$*" >&2; exit 1; }

say "Installing agentroom"

if command -v uv >/dev/null 2>&1; then
    UV="$(command -v uv)"
elif [ -x "$HOME/.local/bin/uv" ]; then
    UV="$HOME/.local/bin/uv"
else
    say "Installing uv (Python manager, from astral.sh)"
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        fail "needs curl or wget to download uv"
    fi
    for c in "$HOME/.local/bin/uv" "${XDG_BIN_HOME:-$HOME/.local/bin}/uv" "$HOME/.cargo/bin/uv"; do
        [ -x "$c" ] && UV="$c" && break
    done
    [ -n "${UV:-}" ] || fail "uv was installed but can't be found; open a new terminal and run this again"
fi

say "Installing agentroom and its packages (Python $PYTHON is downloaded if needed)"
"$UV" tool install --force --python "$PYTHON" "$SOURCE" || fail "installing agentroom failed (see above)"

"$UV" tool update-shell >/dev/null 2>&1 || true
BIN="$("$UV" tool dir --bin)"
AR="$BIN/agentroom"
[ -x "$AR" ] || fail "agentroom was installed but $AR is missing"

say "Done: $("$AR" --version)"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) printf 'Open a NEW terminal so the command is found (it is in %s).\n' "$BIN" ;;
esac
command -v claude >/dev/null 2>&1 || printf '\nClaude Code (claude) was not found. Install it and sign in before using agentroom.\n'
cat <<'EOF2'

Next:   agentroom setup
Guide:  https://github.com/onetrickpony1/agentroom/blob/main/docs/SETUP.md
EOF2
