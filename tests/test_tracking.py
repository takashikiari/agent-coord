"""Live tracking: auto task, richer events, events CLI, cursor cleanup on purge."""
import io
import json
import os
import subprocess
import time

import pytest

from agent_coord import chat, events, identity, localstate, sessions
from agent_coord.plugin import dispatch, handlers, summary
from tests.conftest import free_port  # noqa: F401  (fixture module)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def env(redis_url, client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.setenv("AGENT_COORD_NO_HEARTBEATD", "1")
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    return client


def hook(event, payload):
    out, err = io.StringIO(), io.StringIO()
    dispatch.main([event], stdin=io.StringIO(json.dumps(payload)), stdout=out, stderr=err, plugin_root=ROOT)
    return out.getvalue()


def _start(sid):
    hook("SessionStart", {"session_id": sid, "cwd": ROOT, "source": "startup"})
    return localstate.identity_for_session(sid)


def _prompt(sid, text):
    hook("UserPromptSubmit", {"session_id": sid, "cwd": ROOT, "prompt": text})


def _types(c, who):
    return [(e["type"], e.get("new", "")) for e in events.read(c, count=500) if e["identity"] == who]


# ── B: auto task ──────────────────────────────────────────────────────────────

def test_first_real_prompt_becomes_task_and_event(env):
    me = _start("sess-t1")
    _prompt("sess-t1", "  repară   inbox-ul lui Bot\nși restul ")
    rec = sessions.get(env, me)
    assert rec["task"] == "repară inbox-ul lui Bot" and rec["task_auto"] == "1"
    assert ("task", "repară inbox-ul lui Bot") in _types(env, me)


def test_short_and_slash_prompts_do_not_overwrite(env):
    me = _start("sess-t2")
    _prompt("sess-t2", "fă deploy-ul pe staging azi")
    _prompt("sess-t2", "da")
    _prompt("sess-t2", "/reload-plugins acum te rog")
    assert sessions.get(env, me)["task"] == "fă deploy-ul pe staging azi"


def test_auto_task_follows_new_prompts_but_manual_task_wins(env):
    me = _start("sess-t3")
    _prompt("sess-t3", "primul subiect de lucru aici")
    _prompt("sess-t3", "al doilea subiect de lucru acum")
    assert sessions.get(env, me)["task"] == "al doilea subiect de lucru acum"
    sessions.set_task(env, me, "task setat manual")
    _prompt("sess-t3", "un al treilea subiect de lucru")
    rec = sessions.get(env, me)
    assert rec["task"] == "task setat manual" and rec["task_auto"] == "0"


def test_task_is_clipped_single_line(env):
    me = _start("sess-t4")
    _prompt("sess-t4", "x " * 200)
    assert len(sessions.get(env, me)["task"]) <= handlers.TASK_MAX


# ── C: richer events ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,inp,expected", [
    ("Bash", {"command": "FOO=1 git status && rm -rf /"}, "Bash git"),
    ("Bash", {"command": "set -e; cd ~/x && timeout 30 python3 -m pytest"}, "Bash python3"),
    ("Edit", {"file_path": "/home/x/proj/agent_coord/sessions.py"}, "Edit sessions.py"),
    ("Agent", {"subagent_type": "Explore", "prompt": "secret"}, "Agent Explore"),
    ("WebFetch", {"url": "https://example.com/a?token=zzz"}, "WebFetch example.com"),
    ("Grep", {"pattern": "password"}, "Grep"),
    ("Bash", {"command": "sudo -n systemctl restart x"}, "Bash systemctl"),
    ("Bash", {"command": "cd /tmp"}, "Bash"),
])
def test_tool_summary_never_leaks_arguments(name, inp, expected):
    assert summary.tool_summary({"tool_name": name, "tool_input": inp}) == expected


def test_post_tool_emits_throttled_tool_event(env):
    me = _start("sess-c1")
    for _ in range(3):
        hook("PostToolUse", {"session_id": "sess-c1", "cwd": ROOT, "tool_name": "Read",
                             "tool_input": {"file_path": "/a/b/notes.md"}})
    assert _types(env, me).count(("tool", "Read notes.md")) == 1


def test_events_cli_lists_recent(env, redis_url):
    me = _start("sess-c2")
    _prompt("sess-c2", "verific comanda de evenimente")
    r = subprocess.run([os.path.join(ROOT, "bin", "agent-coord"), "events", "--last", "5", "--json"],
                       capture_output=True, text=True, env={**os.environ, "AGENT_COORD_URL": redis_url})
    rows = json.loads(r.stdout)
    assert r.returncode == 0 and rows and rows[-1]["identity"] == me
    r = subprocess.run([os.path.join(ROOT, "bin", "agent-coord"), "events", "--last", "5"],
                       capture_output=True, text=True, env={**os.environ, "AGENT_COORD_URL": redis_url})
    assert "task" in r.stdout and me in r.stdout


# ── D: cursors removed with the session ───────────────────────────────────────

def test_purge_removes_cursors(env):
    old = identity.parse("laptop/gone/aaaaaa")
    sessions.register(env, old, "/tmp", now=1000.0)
    chat.seed_cursor(env, old.full, now=1000.0)
    env.call("SET", "ac:cursor:laptop/gone", "1-0")
    sessions.list_sessions(env, now=1000.0 + sessions.PURGE_AFTER + 200)
    assert not env.call("EXISTS", "ac:cursor:laptop/gone/aaaaaa")
    assert not env.call("EXISTS", "ac:cursor:laptop/gone")


def test_stable_cursor_kept_while_sibling_lives(env):
    now = time.time()
    a, b = identity.parse("laptop/proj/aaaaaa"), identity.parse("laptop/proj/bbbbbb")
    sessions.register(env, a, "/tmp", now=now - sessions.PURGE_AFTER - 500)
    sessions.register(env, b, "/tmp", now=now)
    env.call("SET", "ac:cursor:laptop/proj", "1-0")
    sessions.list_sessions(env, now=now)
    assert env.call("EXISTS", "ac:cursor:laptop/proj")


def test_prune_orphan_cursors(env):
    live = identity.parse("laptop/live/cccccc")
    sessions.register(env, live, "/tmp", now=time.time())
    for k in ("ac:cursor:laptop/live/cccccc", "ac:cursor:laptop/live", "ac:cursor:desktop/old/dddddd", "ac:cursor:desktop/old"):
        env.call("SET", k, "1-0")
    assert sessions.prune_cursors(env) == 2
    assert env.call("EXISTS", "ac:cursor:laptop/live/cccccc") and env.call("EXISTS", "ac:cursor:laptop/live")


# ── only active sessions ──────────────────────────────────────────────────────

def test_clean_exit_purged_after_ten_minutes_lost_after_a_day(env):
    now = 100_000.0
    for sid, reason in (("aaaaaa", "ended"), ("bbbbbb", "exited"), ("cccccc", "replaced")):
        ident = identity.parse(f"laptop/p/{sid}")
        sessions.register(env, ident, "/tmp", now=now)
        sessions.set_status(env, ident.full, "offline", reason=reason, now=now)
    sessions.register(env, identity.parse("laptop/p/dddddd"), "/tmp", now=now)  # will be 'lost'
    ids = lambda t: {r["identity"] for r in sessions.list_sessions(env, now=t)}
    assert ids(now + 300) == {"laptop/p/aaaaaa", "laptop/p/bbbbbb", "laptop/p/cccccc", "laptop/p/dddddd"}
    assert ids(now + sessions.PURGE_CLEAN + 60) == {"laptop/p/dddddd"}
    assert ids(now + sessions.PURGE_AFTER + 60) == set()


def test_sessions_cli_hides_offline_unless_all(env, redis_url):
    now = time.time()
    live, gone = identity.parse("laptop/q/eeeeee"), identity.parse("laptop/q/ffffff")
    sessions.register(env, live, "/tmp", now=now)
    sessions.register(env, gone, "/tmp", now=now)
    sessions.set_status(env, gone.full, "offline", reason="ended", now=now)
    run = lambda *a: subprocess.run([os.path.join(ROOT, "bin", "agent-coord"), "sessions", *a], capture_output=True,
                                    text=True, env={**os.environ, "AGENT_COORD_URL": redis_url}).stdout
    assert live.full in run() and gone.full not in run() and "+1 offline" in run()
    assert gone.full in run("--all")
    assert [r["identity"] for r in json.loads(run("--json"))] == [live.full]
    assert {r["identity"] for r in json.loads(run("--json", "--all"))} == {live.full, gone.full}


def test_manual_task_expires_after_ttl_then_auto_resumes(env):
    me = _start("sess-t5")
    sessions.set_task(env, me, "task manual", now=1000.0)
    rec = sessions.get(env, me)
    assert sessions.manual_task_active(rec, now=1000.0 + sessions.MANUAL_TASK_TTL - 1)
    assert not sessions.manual_task_active(rec, now=1000.0 + sessions.MANUAL_TASK_TTL + 1)
    env.call("HSET", "ac:session:" + me, "task_ts", 0)  # make it old
    _prompt("sess-t5", "lucrez acum la altceva important")
    assert sessions.get(env, me)["task"] == "lucrez acum la altceva important"


def test_legacy_manual_task_without_ts_counts_as_expired():
    assert not sessions.manual_task_active({"task": "vechi", "task_auto": "0"}, now=1_793_000_000.0)
    assert not sessions.manual_task_active({"task": "x", "task_auto": "1", "task_ts": "9999"}, now=1_793_000_000.0)


def test_header_rule_names_my_identity_for_set_task(env):
    out = hook("SessionStart", {"session_id": "sess-t6", "cwd": ROOT, "source": "startup"})
    me = localstate.identity_for_session("sess-t6")
    assert f"set-task --identity {me}" in out and "3h" in out


# ── last action next to the task ──────────────────────────────────────────────


def test_post_tool_records_last_action_without_arguments(env):
    me = _start("sess-la1")
    hook("PostToolUse", {"session_id": "sess-la1", "cwd": ROOT, "tool_name": "Bash",
                         "tool_input": {"command": "git push --token=s3cret origin main"}})
    rec = sessions.get(env, me)
    assert rec["last_action"] == "Bash git" and "s3cret" not in json.dumps(rec)
    assert float(rec["last_action_ts"]) > 0


def test_sessions_cli_shows_last_action(env, redis_url):
    me = _start("sess-la2")
    sessions.set_last_action(env, me, "Edit handlers.py", now=time.time() - 30)
    r = subprocess.run([os.path.join(ROOT, "bin", "agent-coord"), "sessions"],
                       capture_output=True, text=True, env={**os.environ, "AGENT_COORD_URL": redis_url})
    line = [ln for ln in r.stdout.splitlines() if me in ln][0]
    assert "ultima acțiune: Edit handlers.py, acum 3" in line


def test_last_action_text():
    from agent_coord.commands import last_action
    assert last_action({}) == ""
    assert last_action({"last_action": "Read a.md", "last_action_ts": "100"}, now=172) == "ultima acțiune: Read a.md, acum 1m"
