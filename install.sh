#!/bin/sh
# wrong-number installer for macOS and Linux. No admin rights needed.
#
#   curl -LsSf https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.sh | sh
#
# What it does:
#   1. installs uv (https://docs.astral.sh/uv/) if missing: it manages Python for wrong-number
#   2. installs the latest wrong-number release in its own isolated environment, with voice
#      messages if your computer can run them, and its own Python if needed
#   3. puts the wrong-number command on your PATH
# Run it again to update. Uninstall: uv tool uninstall wrong-number
#
# Everything is inside main(), which runs on the last line: if the download is cut off
# part way, nothing runs at all.

main() {
    set -eu
    VERSION="0.1.1"
    WHEEL="https://github.com/onetrickpony1/wrong-number/releases/download/v$VERSION/wrong_number-$VERSION-py3-none-any.whl"
    PYTHON="${WRONG_NUMBER_PYTHON:-3.12}"

    say "Installing wrong-number $VERSION"
    if [ -n "${WRONG_NUMBER_SOURCE:-}" ]; then
        say "Using WRONG_NUMBER_SOURCE from your environment: $WRONG_NUMBER_SOURCE"
    fi
    if [ -n "${WRONG_NUMBER_PYTHON:-}" ]; then
        say "Using WRONG_NUMBER_PYTHON from your environment: $WRONG_NUMBER_PYTHON"
    fi

    find_uv
    if [ -z "${UV:-}" ]; then
        say "Installing uv (Python manager, from astral.sh)"
        if command -v curl >/dev/null 2>&1; then
            curl -LsSf https://astral.sh/uv/install.sh | sh
        elif command -v wget >/dev/null 2>&1; then
            wget -qO- https://astral.sh/uv/install.sh | sh
        else
            fail "needs curl or wget to download uv"
        fi
        find_uv
        [ -n "${UV:-}" ] || fail "uv was installed but can't be found; open a new terminal and run this again"
    fi

    # Before 0.1.1 it was called wrongnumber: remove that copy (settings are kept and moved over)
    "$UV" tool uninstall wrongnumber >/dev/null 2>&1 || true

    say "Installing wrong-number and its packages (Python $PYTHON is downloaded if needed)"
    if [ -n "${WRONG_NUMBER_SOURCE:-}" ]; then
        "$UV" tool install --force --python "$PYTHON" "$WRONG_NUMBER_SOURCE" || fail "installing wrong-number failed (see above)"
    elif ! "$UV" tool install --force --python "$PYTHON" "wrong-number[voice] @ $WHEEL"; then
        say "Voice messages can't be installed on this computer; installing without them"
        "$UV" tool install --force --python "$PYTHON" "wrong-number @ $WHEEL" || fail "installing wrong-number failed (see above)"
    fi

    "$UV" tool update-shell >/dev/null 2>&1 || true
    BIN="$("$UV" tool dir --bin)"
    AR="$BIN/wrong-number"
    [ -x "$AR" ] || fail "wrong-number was installed but $AR is missing"

    say "Done: $("$AR" --version)"
    case ":$PATH:" in
        *":$BIN:"*) ;;
        *) printf 'Open a NEW terminal so the command is found (it is in %s).\n' "$BIN" ;;
    esac
    command -v claude >/dev/null 2>&1 || printf '\nClaude Code (claude) was not found. Install it and sign in before using wrong-number.\n'
    printf '\nNext:   wrong-number setup\nGuide:  https://github.com/onetrickpony1/wrong-number/blob/main/docs/SETUP.md\n'
}

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nwrong-number installer: %s\n' "$*" >&2; exit 1; }

find_uv() {
    UV=""
    if command -v uv >/dev/null 2>&1; then
        UV="$(command -v uv)"
        return
    fi
    for c in "${UV_INSTALL_DIR:-}/uv" "${UV_INSTALL_DIR:-}/bin/uv" "${XDG_BIN_HOME:-$HOME/.local/bin}/uv" \
             "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
        if [ -x "$c" ]; then
            UV="$c"
            return
        fi
    done
}

main "$@"
