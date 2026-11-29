import os
import socket
from pathlib import Path

import pytest

from agent_coord import identity, project

CFG = """[core]
\trepositoryformatversion = 0
[remote "desktop"]
\turl = desktop:git/agent-coord.git
\tfetch = +refs/heads/*:refs/remotes/desktop/*
[remote "github"]
\turl = https://github.com/Takashikiari/agent-coord.git
"""


@pytest.mark.parametrize("url,key", [
    ("git@github.com:a/B.git", "github.com/a/b"),
    ("https://u@github.com/a/b.git", "github.com/a/b"),
    ("https://github.com/a/b/", "github.com/a/b"),
    ("ssh://git@github.com:22/a/b.git", "github.com/a/b"),
    ("desktop:git/agent-coord.git", "desktop/git/agent-coord"),
    ("/srv/x/repo.git", "local/srv/x/repo"),
])
def test_normalize_url(url, key):
    assert project.normalize_url(url) == key


def test_remotes_parser_handles_tabs_and_order():
    assert project.remotes(CFG) == {"desktop": "desktop:git/agent-coord.git",
                                    "github": "https://github.com/Takashikiari/agent-coord.git"}


def test_pick_remote_prefers_origin_then_hosted_then_first():
    assert project.pick_remote({"x": "a:b", "origin": "git@h:o/r"}) == "git@h:o/r"
    assert project.pick_remote({"desktop": "desktop:x", "github": "https://github.com/a/b"}) == "https://github.com/a/b"
    assert project.pick_remote({"desktop": "desktop:x"}) == "desktop:x"
    assert project.pick_remote({}) is None


def test_pick_remote_skips_empty_urls():
    assert project.pick_remote({"origin": "", "desktop": "desktop:x"}) == "desktop:x"
    assert project.pick_remote({"origin": "   ", "github": "https://github.com/a/b"}) == "https://github.com/a/b"
    assert project.pick_remote({"origin": ""}) is None


def _repo(path: Path, config: str):
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "config").write_text(config)
    return path


def test_project_key_from_origin(tmp_path):
    repo = _repo(tmp_path / "WebshopUK", '[remote "origin"]\n\turl = git@github.com:desktop/webshopuk.git\n')
    (repo / "backend").mkdir()
    assert project.project_key(str(repo / "backend")) == "github.com/desktop/webshopuk"


def test_same_remote_same_key(tmp_path):
    cfg = '[remote "origin"]\n\turl = git@github.com:desktop/webshopuk.git\n'
    a = _repo(tmp_path / "webshopuk", cfg)
    b = _repo(tmp_path / "webshopuk-leshuttle-test", cfg)
    assert project.project_key(str(a)) == project.project_key(str(b))


def test_worktree_uses_common_config(tmp_path):
    main = _repo(tmp_path / "agent-coord", CFG)
    wt_git = main / ".git" / "worktrees" / "plugin"
    wt_git.mkdir(parents=True)
    (wt_git / "commondir").write_text("../..\n")
    other = tmp_path / "elsewhere" / "plugin-wt"
    other.mkdir(parents=True)
    (other / ".git").write_text(f"gitdir: {wt_git}\n")
    assert project.project_key(str(other)) == "github.com/takashikiari/agent-coord"


def test_claude_worktree_dir_maps_to_parent(tmp_path):
    main = _repo(tmp_path / "agent-coord", CFG)
    wt = main / ".claude" / "worktrees" / "x"
    wt.mkdir(parents=True)
    assert project.project_key(str(wt)) == "github.com/takashikiari/agent-coord"


def _host():
    return identity.normalize(socket.gethostname())


def test_no_remote_and_no_git_fall_back_to_name(tmp_path):
    repo = _repo(tmp_path / "Local Only", "[core]\n\tbare = false\n")
    assert project.project_key(str(repo)) == f"local/{_host()}/local-only"
    plain = tmp_path / "Plain Dir"
    plain.mkdir()
    assert project.project_key(str(plain)) == f"local/{_host()}/plain-dir"


def test_fallback_key_includes_hostname(tmp_path, monkeypatch):
    monkeypatch.setattr(identity.socket, "gethostname", lambda: "Desktop")
    solo = tmp_path / "Solo App"
    solo.mkdir()
    assert project.project_key(str(solo)) == "local/desktop/solo-app"


def test_empty_origin_falls_through_to_next_remote(tmp_path):
    repo = _repo(tmp_path / "fallthrough", '[remote "origin"]\n\turl =\n[remote "desktop"]\n\turl = desktop:x/y.git\n')
    assert project.project_key(str(repo)) == "desktop/x/y"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read mode-000 files")
def test_unreadable_git_file_falls_back(tmp_path):
    repo = tmp_path / "odd-git"
    repo.mkdir()
    dot = repo / ".git"
    dot.write_text("gitdir: /nonexistent\n")
    dot.chmod(0)
    try:
        assert project.project_key(str(repo)) == f"local/{_host()}/odd-git"
    finally:
        dot.chmod(0o644)


def test_nul_byte_in_gitdir_falls_back(tmp_path):
    repo = tmp_path / "nul-gitdir"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: \x00x\n")
    assert project.project_key(str(repo)) == f"local/{_host()}/nul-gitdir"


def test_nul_byte_in_cwd_does_not_raise():
    key = project.project_key("/tmp/bad\x00dir")
    assert isinstance(key, str) and key.startswith("local/")
