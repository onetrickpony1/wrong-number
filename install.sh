#!/bin/sh
# wrongnumber installer for macOS and Linux. No admin rights needed.
#
#   curl -LsSf https://raw.githubusercontent.com/onetrickpony1/wrongnumber/main/install.sh | sh
#
# What it does:
#   1. installs uv (https://docs.astral.sh/uv/) if missing: it manages Python for wrongnumber
#   2. installs wrongnumber in its own isolated environment, with its own Python if needed
#   3. puts the wrongnumber command on your PATH
# Run it again to update. Uninstall: uv tool uninstall wrongnumber
set -eu

SOURCE="${WRONGNUMBER_SOURCE:-wrongnumber[voice] @ https://github.com/onetrickpony1/wrongnumber/archive/refs/heads/main.zip}"
PYTHON="${WRONGNUMBER_PYTHON:-3.12}"

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nwrongnumber installer: %s\n' "$*" >&2; exit 1; }

say "Installing wrongnumber"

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

say "Installing wrongnumber and its packages (Python $PYTHON is downloaded if needed)"
"$UV" tool install --force --python "$PYTHON" "$SOURCE" || fail "installing wrongnumber failed (see above)"

"$UV" tool update-shell >/dev/null 2>&1 || true
BIN="$("$UV" tool dir --bin)"
AR="$BIN/wrongnumber"
[ -x "$AR" ] || fail "wrongnumber was installed but $AR is missing"

say "Done: $("$AR" --version)"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) printf 'Open a NEW terminal so the command is found (it is in %s).\n' "$BIN" ;;
esac
command -v claude >/dev/null 2>&1 || printf '\nClaude Code (claude) was not found. Install it and sign in before using wrongnumber.\n'
cat <<'EOF2'

Next:   wrongnumber setup
Guide:  https://github.com/onetrickpony1/wrongnumber/blob/main/docs/SETUP.md
EOF2
