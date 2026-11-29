import pytest

from agent_coord import identity


def test_git_root_name(tmp_path):
    repo = tmp_path / "WebshopUK"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "backend" / "app"
    sub.mkdir(parents=True)
    assert identity.project_name(str(sub)) == "webshopuk"


def test_worktree_maps_to_parent(tmp_path):
    repo = tmp_path / "agent-coord"
    (repo / ".git").mkdir(parents=True)
    wt = repo / ".claude" / "worktrees" / "hub-protocol"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: ../../..\n")
    assert identity.project_name(str(wt)) == "agent-coord"


def test_no_git_uses_cwd_name(tmp_path):
    d = tmp_path / "Some Dir"
    d.mkdir()
    assert identity.project_name(str(d)) == "some-dir"


def test_home_is_home(tmp_path):
    assert identity.project_name(str(tmp_path), home=str(tmp_path)) == "home"


def test_normalize():
    assert identity.normalize("Bot 2.0!") == "bot-2.0"
    assert identity.normalize("///") == "unknown"


def test_make_identity(tmp_path):
    ident = identity.make_identity("a3f9c1d2-xxxx", str(tmp_path), machine="Laptop")
    assert ident.machine == "laptop" and ident.sid == "a3f9c1"
    assert ident.full == f"laptop/{ident.project}/a3f9c1"
    assert ident.stable == f"laptop/{ident.project}"


def test_make_identity_random_sid(tmp_path):
    a = identity.make_identity(None, str(tmp_path), machine="m")
    b = identity.make_identity(None, str(tmp_path), machine="m")
    assert len(a.sid) == 6 and a.sid != b.sid


def test_parse_roundtrip():
    assert identity.parse("desktop/webshopuk/abc123").stable == "desktop/webshopuk"
    with pytest.raises(ValueError):
        identity.parse("desktop/only")


def test_local_host_env_override_then_hostname(monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "Box One")
    assert identity.local_host() == "box-one"
    monkeypatch.delenv("AGENT_COORD_HOST")
    monkeypatch.setattr(identity.socket, "gethostname", lambda: "My.Laptop")
    assert identity.local_host() == "my.laptop"


def test_agent_coord_host_reaches_identity_and_project_key(monkeypatch, tmp_path):
    from agent_coord import project
    monkeypatch.setenv("AGENT_COORD_HOST", "Desktop")
    assert identity.make_identity("abcdef99", str(tmp_path)).machine == "desktop"
    assert project.project_key(str(tmp_path)).startswith("local/desktop/")
