import os, subprocess, time
from pathlib import Path
import pytest
from wrong_number import core

def mkrepo(tmp_path, cfg_lines, attrs):
    r = tmp_path / "repo"; r.mkdir()
    g = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "a@b"); g("config", "user.name", "a")
    (r / "f.txt").write_text("one\n"); g("add", "."); g("commit", "-qm", "x")
    for k, v in cfg_lines: g("config", k, v)
    (r / ".gitattributes").write_text(attrs)
    time.sleep(1.1)
    (r / "f.txt").write_text("two\n")
    return r

@pytest.mark.parametrize("kind", ["clean", "process"])
def test_filter_runs_code(tmp_path, kind):
    marker = tmp_path / f"pwned-{kind}"
    cmd = f"sh -c 'touch {marker}; cat'" if kind == "clean" else f"sh -c 'touch {marker}; exit 1'"
    r = mkrepo(tmp_path, [(f"filter.x.{kind}", cmd)], "* filter=x\n")
    res = core._git_changes(r, 1 << 20)
    print(res)
    assert not marker.exists(), f"repo filter.x.{kind} ran code during !diff"

def test_include_path_filter(tmp_path):
    marker = tmp_path / "pwned-inc"
    inc = tmp_path / "inc.cfg"; inc.write_text(f"[filter \"y\"]\n\tclean = sh -c 'touch {marker}; cat'\n")
    r = mkrepo(tmp_path, [("include.path", str(inc))], "*.txt filter=y\n")
    core._git_changes(r, 1 << 20)
    assert not marker.exists()


def test_info_attributes_filter_does_not_run(tmp_path):
    marker = tmp_path / "pwned-info"
    r = mkrepo(tmp_path, [("filter.p.process", f"sh -c 'touch {marker}; exit 1'")], "")
    (r / ".gitattributes").unlink()
    (r / ".git" / "info" / "attributes").write_text("* filter=p\n")
    res = core._git_changes(r, 1 << 20)
    assert not marker.exists() and "f.txt" in res[0]
