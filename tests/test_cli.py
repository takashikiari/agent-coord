import json
import os
import subprocess
import sys
import time

import pytest

from agent_coord import cli
from tests.conftest import free_port

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def env(redis_url, client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    return redis_url


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, capsys.readouterr()


def test_register_send_unread_flow(env, capsys, tmp_path):
    code, out = run(capsys, "register", "--session-id", "abcdef99", "--cwd", str(tmp_path), "--json")
    assert code == 0
    me = json.loads(out.out)["identity"]
    assert me.endswith("/abcdef")
    _, o = run(capsys, "register", "--session-id", "sender1", "--cwd", str(tmp_path))
    assert run(capsys, "send", "--from", o.out.strip(), "--to", me, "salut ă")[0] == 0
    code, out = run(capsys, "unread", "--identity", me, "--ack")
    assert code == 0 and "salut ă" in out.out
    code, out = run(capsys, "unread", "--identity", me)
    assert out.out.strip() == ""


def test_sessions_and_status(env, capsys, tmp_path):
    _, out = run(capsys, "register", "--session-id", "zzzzzz", "--cwd", str(tmp_path))
    me = out.out.strip()
    assert run(capsys, "set-task", "--identity", me, "reviewing PR")[0] == 0
    assert run(capsys, "set-status", "--identity", me, "waiting-task")[0] == 0
    code, out = run(capsys, "sessions")
    assert me in out.out and "waiting-task" in out.out and "reviewing PR" in out.out
    code, out = run(capsys, "sessions", "--json")
    assert json.loads(out.out)[0]["effective_status"] == "waiting-task"


def test_bad_status_exit_1(env, capsys, tmp_path):
    _, out = run(capsys, "register", "--session-id", "qqqqqq", "--cwd", str(tmp_path))
    code, out = run(capsys, "set-status", "--identity", out.out.strip(), "sleeping")
    assert code == 1 and "unknown status" in out.err


def test_set_status_unknown_session_exit_1(env, capsys):
    code, out = run(capsys, "set-status", "--identity", "nobody/x/yyyyyy", "waiting-task")
    assert code == 1 and "nobody/x/yyyyyy" in out.err


def test_hub_down_exit_3(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", f"redis://127.0.0.1:{free_port()}/0")
    t = time.monotonic()
    code, out = run(capsys, "sessions")
    assert code == 3 and "hub" in out.err
    assert time.monotonic() - t < 2.5


def test_doctor(env, capsys):
    code, out = run(capsys, "doctor")
    assert code == 0
    if env.startswith("redis://"):
        assert "appendonly" in out.out
        assert "redis_version:" in out.out and "redis_version:?" not in out.out
    else:
        assert "sqlite_version:" in out.out and "sqlite_version:?" not in out.out


def test_humanize():
    from agent_coord.commands import humanize_age
    assert [humanize_age(s) for s in (5, 300, 7200, 200000)] == ["5s", "5m", "2h", "2d"]


def test_shim_runs(env):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "agent-coord"), "sessions"],
                       capture_output=True, text=True, env={**os.environ, "AGENT_COORD_URL": env})
    assert r.returncode == 0


def test_send_requires_registered_local_identity(env, capsys, tmp_path, client):
    code, out = run(capsys, "send", "--from", "laptop/x/yyyyyy", "--to", "all", "hi")
    assert code == 1 and "laptop/x/yyyyyy" in out.err
    _, o = run(capsys, "register", "--session-id", "remote1", "--cwd", str(tmp_path))
    me = o.out.strip()
    client.call("HSET", "ac:session:" + me, "machine", "desktop-not-here")
    code, out = run(capsys, "send", "--from", me, "--to", "all", "hi")
    assert code == 1 and "machine" in out.err
    client.call("HSET", "ac:session:" + me, "machine", me.split("/")[0])
    assert run(capsys, "send", "--from", me, "--to", "all", "hi")[0] == 0
    assert client.call("XLEN", "ac:chat") == 1


def test_bad_config_toml_exit_1(monkeypatch, capsys, tmp_path):
    from agent_coord import config
    bad = tmp_path / "config.toml"
    bad.write_text("url = = nope")
    monkeypatch.delenv("AGENT_COORD_URL", raising=False)
    monkeypatch.setattr(config, "DEFAULT_CONFIG", bad)
    code, out = run(capsys, "sessions")
    assert code == 1 and out.err.startswith("agent-coord:") and "Traceback" not in out.err


def test_bad_url_port_exit_1(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", "redis://127.0.0.1:notaport/0")
    code, out = run(capsys, "sessions")
    assert code == 1 and "Traceback" not in out.err


def test_whoami_by_env_session(monkeypatch, capsys):
    from agent_coord import localstate
    localstate.bind("sess-w", os.getpid(), "laptop/p/sess-w")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-w")
    code, out = run(capsys, "whoami")
    assert code == 0 and out.out.strip() == "laptop/p/sess-w"
    code, out = run(capsys, "whoami", "--json")
    assert json.loads(out.out) == {"identity": "laptop/p/sess-w", "stable_name": "laptop/p"}


def test_whoami_by_pid(monkeypatch, capsys):
    from agent_coord import localstate
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    localstate.bind("other", os.getpid(), "laptop/p/byppid")
    code, out = run(capsys, "whoami")
    assert code == 0 and out.out.strip() == "laptop/p/byppid"


def test_whoami_unknown_exit_1(monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    code, out = run(capsys, "whoami")
    assert code == 1 and "identitate" in out.err
