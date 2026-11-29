import json
import os
import socket

import pytest

from agent_coord import cli, identity, journal, localstate, sessions

K = "github.com/a/b"


@pytest.fixture
def env(redis_url, client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return client


@pytest.fixture
def me_id(env, capsys, tmp_path):
    code = cli.main(["register", "--session-id", "aaaaaa", "--cwd", str(tmp_path)])
    out = capsys.readouterr().out.strip()
    assert code == 0 and "/" in out
    return out


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, capsys.readouterr()


def test_current_identity(monkeypatch):
    localstate.bind("sid-1", os.getpid(), "laptop/p/sid-1")
    assert localstate.current_identity(env={"CLAUDE_CODE_SESSION_ID": "sid-1"}) == "laptop/p/sid-1"
    assert localstate.current_identity(env={"CLAUDE_PID": str(os.getpid())}) == "laptop/p/sid-1"


def test_write_without_identity_refused(env, capsys):
    for argv in (["journal", "add", "--type", "note", "x", "--project", K],
                 ["stage", "x", "--project", K], ["todo", "add", "x", "--project", K]):
        code, out = run(capsys, *argv)
        assert code == 1 and "identitate" in out.err
    assert journal.recent(env, K) == []


def test_full_flow(env, capsys, me_id):
    me = ["--identity", me_id, "--project", K]
    assert run(capsys, "journal", "add", "--type", "decision", "folosim Streams", *me)[0] == 0
    assert run(capsys, "stage", "hub gata", *me)[0] == 0
    code, out = run(capsys, "todo", "add", "scrie", "testele", *me)
    assert code == 0 and out.out.strip() == "T1"
    code, out = run(capsys, "todo", "list", "--project", K)
    assert "T1 [open] scrie testele" in out.out
    assert run(capsys, "todo", "done", "T1", *me)[0] == 0
    code, out = run(capsys, "todo", "done", "T1", *me)
    assert code == 1 and "T1" in out.err
    code, out = run(capsys, "journal", "--project", K, "--last", "10")
    assert "Proiect: github.com/a/b" in out.out and "Stadiu: hub gata" in out.out
    assert "decision: folosim Streams" in out.out and "Deschise (0)" in out.out
    code, out = run(capsys, "journal", "--project", K, "--json")
    data = json.loads(out.out)
    assert data["project"] == K and data["stage"]["text"] == "hub gata" and data["todos"] == []


def test_todo_list_all(env, capsys, me_id):
    me = ["--identity", me_id, "--project", K]
    run(capsys, "todo", "add", "a", *me)
    run(capsys, "todo", "done", "T1", *me)
    assert "(niciun todo)" in run(capsys, "todo", "list", "--project", K)[1].out
    assert "T1 [done] a" in run(capsys, "todo", "list", "--all", "--project", K)[1].out


def test_identity_from_session_env(env, capsys, monkeypatch, me_id):
    localstate.bind("sid-2", os.getpid(), me_id)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sid-2")
    assert run(capsys, "journal", "add", "--type", "note", "salut", "--project", K)[0] == 0
    assert journal.recent(env, K)[0]["by"] == me_id


def test_project_key_cmd(capsys, tmp_path):
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:x/y.git\n')
    code, out = run(capsys, "project-key", "--cwd", str(repo))
    assert code == 0 and out.out.strip() == "github.com/x/y"


def test_project_defaults_to_cwd(env, capsys, tmp_path, monkeypatch, me_id):
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:x/y.git\n')
    monkeypatch.chdir(repo)
    run(capsys, "stage", "local", "--identity", me_id)
    assert journal.get_stage(env, "github.com/x/y")["text"] == "local"


def test_project_before_add_subaction(env, capsys, me_id):
    assert run(capsys, "journal", "--project", K, "add", "--type", "note", "x", "--identity", me_id)[0] == 0
    assert journal.recent(env, K)[0]["text"] == "x"


def test_forged_identity_refused(env, capsys):
    for argv in (["journal", "add", "--type", "note", "x"], ["stage", "x"], ["todo", "add", "x"]):
        code, out = run(capsys, *argv, "--identity", "Alice", "--project", K)
        assert code == 1 and "identitate" in out.err
    assert journal.recent(env, K) == [] and journal.get_stage(env, K) == {}
    assert journal.todos(env, K) == []


def test_identity_of_other_machine_refused(env, capsys, tmp_path):
    sessions.register(env, identity.make_identity("bbbbbb", str(tmp_path), machine="otherbox"), str(tmp_path))
    code, out = run(capsys, "stage", "x", "--identity", "otherbox/" + tmp_path.name + "/bbbbbb", "--project", K)
    assert code == 1 and "identitate" in out.err
    assert journal.get_stage(env, K) == {}


def test_writer_records_real_host(env, capsys, me_id):
    assert run(capsys, "stage", "s", "--identity", me_id, "--project", K)[0] == 0
    host = identity.normalize(socket.gethostname())
    assert journal.get_stage(env, K)["host"] == host and journal.recent(env, K)[0]["host"] == host


def test_todo_add_blank_refused(env, capsys, me_id):
    for extra in ([], [" "], [""]):
        code, out = run(capsys, "todo", "add", *extra, "--identity", me_id, "--project", K)
        assert code == 1 and out.err and out.out == ""
    assert journal.todos(env, K, include_done=True) == []


def test_todo_done_ambiguous_lists_candidates_and_closes_nothing(env, capsys, me_id):
    from agent_coord import todo_log
    me = ["--identity", me_id, "--project", K]
    assert run(capsys, "todo", "add", "local", *me)[1].out.strip() == "T1"
    todo_log.append(env, K, {"gid": "peer:x1", "lc": 999, "host": "peer", "op": "add", "tid": "T1",
                             "text": "from peer", "by": "peer/p/b", "ts": 1.0})
    journal.apply_todo_ops(env, K)
    code, out = run(capsys, "todo", "done", "T1", *me)
    assert code == 1 and "T1-peer" in out.err and "from peer" in out.err and "local" in out.err
    assert len(journal.open_todos(env, K)) == 2
    assert run(capsys, "todo", "done", "T1-peer", *me)[0] == 0
    assert [t["text"] for t in journal.open_todos(env, K)] == ["local"]
