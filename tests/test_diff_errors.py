"""!diff says so when git is killed or fails, instead of "No changes"."""
import os
import shutil
import subprocess

from wrong_number import core


def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "a"]):
        subprocess.run(["git", "-C", str(r), *args], check=True, capture_output=True)
    (r / "f").write_text("x\n")
    subprocess.run(["git", "-C", str(r), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(r), "commit", "-qm", "x"], check=True, capture_output=True)
    return r


def fake_git(tmp_path, monkeypatch, on_status):
    real = shutil.which("git")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "git"
    script.write_text(f"#!/bin/sh\nif [ \"$2\" = status ]; then {on_status}; fi\nexec {real} \"$@\"\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")


def test_a_killed_git_is_reported(tmp_path, monkeypatch):
    r = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "exec sleep 30")
    monkeypatch.setattr(core, "GIT_TIMEOUT", 1)
    res = core._git_changes(r, 1 << 20)
    assert isinstance(res, str) and "took longer" in res


def test_a_failing_git_is_reported(tmp_path, monkeypatch):
    r = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "exit 3")
    res = core._git_changes(r, 1 << 20)
    assert isinstance(res, str) and "git failed" in res and "3" in res
