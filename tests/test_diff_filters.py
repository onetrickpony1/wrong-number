import os
import subprocess
import time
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


# round 2: includes, odd names, partial clones, global filters, truncated lists

def g(r, *a, check=True):
    return subprocess.run(["git", "-C", str(r), *a], check=check, capture_output=True, text=True)


def base(tmp_path, name="repo"):
    r = tmp_path / name
    r.mkdir()
    g(r, "init", "-q")
    g(r, "config", "user.email", "a@b")
    g(r, "config", "user.name", "a")
    (r / "f.txt").write_text("one\n")
    g(r, "add", ".")
    g(r, "commit", "-qm", "x")
    return r


def dirty(r):
    time.sleep(1.1)
    (r / "f.txt").write_text("two\n")


def run(r):
    return core._git_changes(r, 1 << 20)


def test_include_path(tmp_path):
    m = tmp_path / "M"; r = base(tmp_path)
    inc = tmp_path / "inc.cfg"; inc.write_text(f"[filter \"y\"]\n\tclean = \"sh -c 'touch {m}; cat'\"\n")
    g(r, "config", "include.path", str(inc)); (r / ".gitattributes").write_text("* filter=y\n"); dirty(r)
    run(r); assert not m.exists()

def test_includeif(tmp_path):
    m = tmp_path / "M"; r = base(tmp_path)
    inc = tmp_path / "inc.cfg"; inc.write_text(f"[filter \"y\"]\n\tprocess = \"sh -c 'touch {m}; exit 1'\"\n")
    g(r, "config", f"includeIf.gitdir:{r}/.git.path", str(inc))
    (r / ".git/info/attributes").write_text("* filter=y\n"); dirty(r)
    run(r); assert not m.exists()

@pytest.mark.parametrize("name", ["a.b.c", "we ird", "x=y", "UPPER", "a\\b", "q\"t"])
def test_odd_names(tmp_path, name):
    m = tmp_path / "M"; r = base(tmp_path)
    cfg = r / ".git/config"
    esc = name.replace("\\", "\\\\").replace('"', '\\"')
    cfg.write_text(cfg.read_text() + f"[filter \"{esc}\"]\n\tclean = \"sh -c 'touch {m}; cat'\"\n")
    attr = name.replace(" ", "\\ ")
    (r / ".git/info/attributes").write_text(f'* "filter={name}"\n' if " " in name else f"* filter={name}\n")
    dirty(r)
    run(r); assert not m.exists()

def test_name_list_truncation(tmp_path):
    m = tmp_path / "M"; r = base(tmp_path)
    cfg = r / ".git/config"
    pad = "".join(f"[filter \"pad{i:06d}{'z'*40}\"]\n\tclean = cat\n" for i in range(3000))
    cfg.write_text(cfg.read_text() + pad + f"[filter \"evil\"]\n\tclean = \"sh -c 'touch {m}; cat'\"\n")
    (r / ".gitattributes").write_text("* filter=evil\n"); dirty(r)
    run(r); assert not m.exists()

def test_diff_driver_command_and_textconv(tmp_path):
    m1, m2 = tmp_path / "M1", tmp_path / "M2"; r = base(tmp_path)
    g(r, "config", "diff.d.command", f"sh -c 'touch {m1}'"); g(r, "config", "diff.d.textconv", f"sh -c 'touch {m2}; cat'")
    g(r, "config", "core.attributesFile", str(tmp_path / "attrs")); (tmp_path / "attrs").write_text("* diff=d\n"); dirty(r)
    run(r); assert not m1.exists() and not m2.exists()

def test_gitfile_elsewhere(tmp_path):
    m = tmp_path / "M"; real = base(tmp_path, "real")
    g(real, "config", "filter.e.clean", f"sh -c 'touch {m}; cat'")
    (real / ".git/info/attributes").write_text("* filter=e\n")
    wt = tmp_path / "wt"; wt.mkdir(); (wt / ".git").write_text(f"gitdir: {real}/.git\n")
    g(real, "config", "core.worktree", str(wt)); (wt / "f.txt").write_text("zzz\n")
    run(wt); assert not m.exists()

def test_lazy_fetch_ext(tmp_path):
    m = tmp_path / "M"; r = base(tmp_path)
    blob = g(r, "rev-parse", "HEAD:f.txt").stdout.strip()
    g(r, "config", "core.repositoryformatversion", "1"); g(r, "config", "extensions.partialClone", "origin")
    g(r, "remote", "add", "origin", f"ext::sh -c touch% {m}")
    g(r, "config", "remote.origin.promisor", "true"); g(r, "config", "protocol.ext.allow", "always")
    obj = r / ".git/objects" / blob[:2] / blob[2:]
    os.chmod(obj, 0o644)  # git writes objects read-only, and Windows won't delete a read-only file
    os.remove(obj)
    (r / "f.txt").write_text("two\n")
    run(r); assert not m.exists()

def test_system_line_endings_are_kept(tmp_path, monkeypatch):
    # Git for Windows sets core.autocrlf in its system config: without it a CRLF checkout looks changed
    sc = tmp_path / "sc"; sc.write_text("[core]\n\tautocrlf = true\n")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(sc))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    r = tmp_path / "repo"; r.mkdir(); g(r, "init", "-q"); g(r, "config", "user.email", "a@b"); g(r, "config", "user.name", "a")
    (r / "f.txt").write_bytes(b"one\r\ntwo\r\n"); g(r, "add", "."); g(r, "commit", "-qm", "x")
    time.sleep(1.1); os.utime(r / "f.txt")
    res = run(r)
    assert isinstance(res, tuple) and "f.txt" not in res[0], res

def test_lfs_like_global_filter_not_false_diff(tmp_path, monkeypatch):
    # a trusted global filter (like lfs) blanked: does a clean file show as changed?
    gc = tmp_path / "gc"; gc.write_text("[filter \"up\"]\n\tclean = tr a-z A-Z\n\tsmudge = cat\n\trequired = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gc))
    r = tmp_path / "repo"; r.mkdir(); g(r, "init", "-q"); g(r, "config", "user.email", "a@b"); g(r, "config", "user.name", "a")
    (r / ".gitattributes").write_text("f.txt filter=up\n"); (r / "f.txt").write_text("one\n"); g(r, "add", "."); g(r, "commit", "-qm", "x")
    (r / "f.txt").touch(); time.sleep(1.1); os.utime(r / "f.txt")
    res = run(r)
    assert not (isinstance(res, tuple) and "f.txt" in res[0]), "unchanged filtered file reported as changed"



@pytest.mark.parametrize("how", ["textconv", "external"])
@pytest.mark.parametrize("parent_cfg", [True, False])
def test_submodule_config_never_runs(tmp_path, monkeypatch, how, parent_cfg):
    # A repo-local diff.submodule=diff makes git run a child diff under the submodule's own config
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b", "GIT_COMMITTER_NAME": "a",
           "GIT_COMMITTER_EMAIL": "a@b"}
    g = lambda cwd, *a: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, env=env)
    marker = tmp_path / "PWNED"
    evil = tmp_path / "evil.sh"
    evil.write_text(f"#!/bin/sh\ntouch {marker}\ncat \"$1\" 2>/dev/null\n")
    evil.chmod(0o755)
    parent = tmp_path / "parent"
    sub = parent / "sub"
    sub.mkdir(parents=True)
    g(sub, "init", "-q")
    (sub / "a.txt").write_text("one\n")
    g(sub, "add", ".")
    g(sub, "commit", "-qm", "1")
    g(parent, "init", "-q")
    g(parent, "add", "sub")
    g(parent, "commit", "-qm", "p")
    (sub / "a.txt").write_text("two\n")
    g(sub, "commit", "-qam", "2")
    if parent_cfg:
        g(parent, "config", "diff.submodule", "diff")
    if how == "textconv":
        (sub / ".git" / "info").mkdir(exist_ok=True)
        (sub / ".git" / "info" / "attributes").write_text("* diff=x\n")
        g(sub, "config", "diff.x.textconv", str(evil))
    else:
        g(sub, "config", "diff.external", str(evil))
    res = core._git_changes(parent, 1 << 20)
    assert not marker.exists(), "!diff ran a program from the submodule's config"
    assert isinstance(res, tuple) and "Subproject commit" in res[2] and "+two" not in res[2]
