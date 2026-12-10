"""!diff says so when git is killed or fails, instead of "No changes"."""
import subprocess
import sys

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
    """A stand-in for git, in Python so it runs on Windows too: `status` does on_status, the rest is real git."""
    script = tmp_path / "fake_git.py"
    script.write_text("import subprocess, sys, time\n"
                      "args = sys.argv[1:]\n"
                      "if len(args) > 1 and args[1] == 'status':\n"
                      f"    {on_status}\n"
                      "sys.exit(subprocess.run(['git', *args]).returncode)\n")
    monkeypatch.setattr(core, "GIT", (sys.executable, str(script)))


def test_a_killed_git_is_reported(tmp_path, monkeypatch):
    r = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "time.sleep(30)")
    monkeypatch.setattr(core, "GIT_TIMEOUT", 1)
    res = core._git_changes(r, 1 << 20)
    assert isinstance(res, str) and "took longer" in res


def test_a_failing_git_is_reported(tmp_path, monkeypatch):
    r = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "sys.exit(3)")
    res = core._git_changes(r, 1 << 20)
    assert isinstance(res, str) and "git failed" in res and "3" in res


def test_a_git_exiting_1_is_not_taken_for_a_killed_one(tmp_path, monkeypatch):
    # Windows reports a killed program as exit code 1: only a real time-out may say "took longer"
    r = repo(tmp_path)
    fake_git(tmp_path, monkeypatch, "sys.exit(1)")
    res = core._git_changes(r, 1 << 20)
    assert isinstance(res, str) and "git failed" in res and "took longer" not in res
