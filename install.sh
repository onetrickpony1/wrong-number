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
# Run it again to update, then restart wrong-number if it is running.
# Uninstall: follow "Uninstall" in https://github.com/onetrickpony1/wrong-number/blob/main/docs/SETUP.md
# (uv tool uninstall wrong-number removes only the program: not its service, sign-ins, auto-join helper or settings)
#
# Everything is inside main(), which runs on the last line: if the download is cut off
# part way, nothing runs at all.

main() {
    set -eu
    VERSION="0.3.0"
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
    else
        had_voice && HAD_VOICE=1 || HAD_VOICE=""
        if ! install_with_voice; then
            say "That failed; trying once more"
            if ! install_with_voice; then
                # Installing without voice messages takes them away, so never do that to an install that has them
                [ -z "$HAD_VOICE" ] || fail "the update was stopped to keep the voice messages you have, because installing it with them failed (see above). Check your connection and free disk space, then run this again. To go on without voice messages, run '$UV tool uninstall wrong-number' first (your settings stay)."
                say "Installing with voice messages failed (see above): a download failed, or they aren't made for this computer. Installing without them; run this again to retry."
                "$UV" tool install --force --python "$PYTHON" "wrong-number @ $WHEEL" || fail "installing wrong-number failed (see above)"
            fi
        fi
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
    printf '\nIf wrong-number is already running, restart it to use this version. With the Linux service from the guide:\n'
    printf '  systemctl --user restart wrong-number\n'
    # The guide of the installed version: the one on main can describe what isn't in a release yet
    DOCS="v$VERSION"
    [ -z "${WRONG_NUMBER_SOURCE:-}" ] || DOCS="main"
    printf '\nNext:   wrong-number setup\nGuide:  https://github.com/onetrickpony1/wrong-number/blob/%s/docs/SETUP.md\n' "$DOCS"
}

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nwrong-number installer: %s\n' "$*" >&2; exit 1; }

install_with_voice() { "$UV" tool install --force --python "$PYTHON" "wrong-number[voice] @ $WHEEL"; }

# Whether the wrong-number that is installed now has the packages for voice messages
had_voice() {
    TOOLS="$("$UV" tool dir 2>/dev/null)" || return 1
    for d in "$TOOLS"/wrong-number/lib/python*/site-packages/faster_whisper; do
        [ ! -d "$d" ] || return 0
    done
    return 1
}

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
