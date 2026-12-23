"""The installers. install.sh runs here with a stand-in uv in a temporary home folder; install.ps1 needs Windows, so
only what it has in common with install.sh is compared."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
SH = (ROOT / "install.sh").read_text(encoding="utf-8")
PS1 = (ROOT / "install.ps1").read_text(encoding="utf-8")

# Fails as often as the file "failures" says for an install with voice, and keeps faster_whisper as the real one does
FAKE_UV = """#!/bin/sh
echo "$*" >>"$FAKE/log"
case "$*" in
    "tool dir --bin") echo "$FAKE/bin" ;;
    "tool dir") echo "$FAKE/tools" ;;
    "tool install "*)
        PACKAGES="$FAKE/tools/wrong-number/lib/python3.12/site-packages"
        case "$*" in
            *"[voice]"*)
                left="$(cat "$FAKE/failures")"
                if [ "$left" -gt 0 ]; then
                    echo $((left - 1)) >"$FAKE/failures"
                    echo "error: Failed to download faster-whisper" >&2
                    exit 2
                fi
                mkdir -p "$PACKAGES/faster_whisper" ;;
            *) rm -rf "$PACKAGES/faster_whisper"; mkdir -p "$PACKAGES" ;;
        esac
        printf '#!/bin/sh\\necho wrong-number 9.9.9\\n' >"$FAKE/bin/wrong-number"
        chmod +x "$FAKE/bin/wrong-number" ;;
esac
"""


@pytest.fixture
def install(tmp_path):
    if sys.platform == "win32" or not shutil.which("sh"):
        pytest.skip("install.sh is for Linux and macOS")
    fake = tmp_path / "fake"
    for name in ("bin", "tools", "path", "home"):
        (fake / name).mkdir(parents=True)
    (fake / "path" / "uv").write_text(FAKE_UV)
    (fake / "path" / "uv").chmod(0o755)
    voice = fake / "tools/wrong-number/lib/python3.12/site-packages/faster_whisper"

    def run(failures=0, had_voice=False, **env):
        (fake / "failures").write_text(f"{failures}\n")
        (fake / "log").write_text("")
        if had_voice:
            voice.mkdir(parents=True)
        got = subprocess.run(["sh", str(ROOT / "install.sh")], capture_output=True, text=True, timeout=60, env={
            "PATH": f"{fake / 'path'}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(fake / "home"),
            "FAKE": str(fake), **env})
        installs = [line for line in (fake / "log").read_text().splitlines() if line.startswith("tool install")]
        return SimpleNamespace(code=got.returncode, out=got.stdout + got.stderr, voice=voice.exists(),
                               installs=["[voice]" in line for line in installs])

    return run


def test_an_ordinary_install_and_update_have_voice_messages(install):
    for had_voice in (False, False):
        got = install(had_voice=had_voice)
        assert got.code == 0 and got.voice and got.installs == [True], got.out
        assert "==> Done: wrong-number 9.9.9" in got.out


def test_one_failed_download_is_tried_again(install):
    got = install(failures=1, had_voice=True)
    assert got.code == 0 and got.voice and got.installs == [True, True], got.out


def test_an_update_never_takes_voice_messages_away(install):
    got = install(failures=9, had_voice=True)
    assert got.code != 0 and got.voice and got.installs == [True, True], got.out
    assert "Done" not in got.out and "run this again" in got.out
    assert "tool uninstall wrong-number" in got.out  # how to go on without voice on purpose


def test_a_computer_without_voice_packages_still_gets_the_rest(install):
    got = install(failures=9)
    assert got.code == 0 and not got.voice and got.installs == [True, True, False], got.out
    assert "can't be installed on this computer" not in got.out  # it may just have been the download
    assert "run this again to retry" in got.out and "Done" in got.out


def test_a_source_of_your_own_is_installed_as_it_is(install):
    got = install(WRONG_NUMBER_SOURCE="/somewhere/wrong-number")
    assert got.code == 0 and got.installs == [False], got.out
