import os
import subprocess

from agent_coord import localstate


def _dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def test_bind_and_lookup():
    assert localstate.bind("sess-1", os.getpid(), "laptop/p/sess-1") is None
    assert localstate.identity_for_session("sess-1") == "laptop/p/sess-1"
    assert localstate.identity_for_pid(os.getpid()) == "laptop/p/sess-1"
    assert localstate.identity_for_session("nope") is None
    assert localstate.identity_for_session(None) is None


def test_bind_same_pid_new_identity_returns_replaced():
    localstate.bind("a", os.getpid(), "m/p/aaaaaa")
    assert localstate.bind("a", os.getpid(), "m/p/aaaaaa") is None
    assert localstate.bind("b", os.getpid(), "m/p/bbbbbb") == "m/p/aaaaaa"
    assert localstate.identity_for_pid(os.getpid()) == "m/p/bbbbbb"


def test_bind_prunes_dead_pids():
    dead = _dead_pid()
    localstate.bind("x", dead, "m/p/xxxxxx")
    localstate.bind("y", os.getpid(), "m/p/yyyyyy")
    assert localstate.identity_for_pid(dead) is None


def test_by_session_capped():
    for i in range(510):
        localstate.bind(f"s{i}", os.getpid(), f"m/p/s{i}")
    assert localstate.identity_for_session("s0") is None
    assert localstate.identity_for_session("s509") == "m/p/s509"


def test_forget():
    localstate.bind("f", os.getpid(), "m/p/ffffff")
    localstate.forget("f", os.getpid())
    assert localstate.identity_for_session("f") is None
    assert localstate.identity_for_pid(os.getpid()) is None


def test_forget_other_identity_keeps_pid_binding():
    localstate.bind("old", os.getpid(), "m/p/aaaaaa")
    localstate.bind("new", os.getpid(), "m/p/bbbbbb")
    localstate.forget("old", os.getpid(), identity="m/p/aaaaaa")
    assert localstate.identity_for_session("old") is None
    assert localstate.identity_for_pid(os.getpid()) == "m/p/bbbbbb"


def test_corrupt_cache_file_is_tolerated(cache):
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "sessions.json").write_text("{not json")
    assert localstate.identity_for_session("x") is None
    assert localstate.bind("x", os.getpid(), "m/p/xxxxxx") is None


def test_due_throttle():
    assert localstate.due("k", 20, now=100.0) is True
    assert localstate.due("k", 20, now=110.0) is False
    assert localstate.due("k", 20, now=121.0) is True
    assert localstate.due("other", 20, now=110.0) is True


def test_is_claude_argv0():
    assert localstate.is_claude_argv0("claude")
    assert localstate.is_claude_argv0("/home/u/.local/bin/claude")
    assert localstate.is_claude_argv0("/home/u/.local/share/claude/versions/2.1.318")
    assert localstate.is_claude_argv0("2.1.318")
    assert not localstate.is_claude_argv0("python3")
    assert not localstate.is_claude_argv0("/usr/bin/bash")


def test_claude_pid_prefers_env():
    assert localstate.claude_pid(env={"CLAUDE_PID": str(os.getpid())}) == os.getpid()


def test_claude_pid_ignores_dead_or_bad_env():
    pid = localstate.claude_pid(env={"CLAUDE_PID": str(_dead_pid())}, start=os.getpid())
    assert isinstance(pid, int) and pid > 1
    assert localstate.claude_pid(env={"CLAUDE_PID": "abc"}, start=os.getpid()) > 1


def test_due_false_does_not_rewrite_file():
    assert localstate.due("k", 1000, now=5000.0)
    before = localstate._path().stat().st_mtime_ns
    assert not localstate.due("k", 1000, now=5001.0)
    assert localstate._path().stat().st_mtime_ns == before


def test_forget_with_identity_removes_stamps():
    me = "m/p/aaaaaa"
    localstate.bind("s1", os.getpid(), me)
    localstate.due(f"activity:{me}", 10)
    localstate.due(f"unread:{me}", 10)
    localstate.due("activity:other", 10)
    localstate.forget("s1", os.getpid(), identity=me)
    stamps = localstate._load()["stamps"]
    assert f"activity:{me}" not in stamps and f"unread:{me}" not in stamps
    assert "activity:other" in stamps


def test_is_claude_cmdline():
    f = localstate.is_claude_cmdline
    assert f(["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"])
    assert f(["node", "/home/u/.local/bin/claude"])
    assert f(["/home/u/.local/share/claude/versions/2.1.0"])
    assert not f(["python3", "/home/u/.claude/plugins/x/hooks/ac_hook.py", "Stop"])
    assert not f(["bash", "-c", "python3 /home/u/.claude/x.py"])
    assert not f([])


def test_is_background_env_and_cmdline(monkeypatch):
    assert localstate.is_background({"CLAUDE_CODE_SESSION_KIND": "bg"}, pid=1)
    monkeypatch.setattr(localstate, "_argv", lambda pid: ["claude", "bg-spare", "--bg-spare", "/x.sock"])
    assert localstate.is_background({}, pid=123)
    monkeypatch.setattr(localstate, "_argv", lambda pid: ["claude"])
    assert not localstate.is_background({}, pid=123)
