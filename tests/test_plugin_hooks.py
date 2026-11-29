import io
import json
import os
import subprocess
import time

import pytest

from agent_coord import chat, heartbeatd, localstate, sessions
from agent_coord.plugin import context, dispatch, handlers, hookio
from tests.conftest import free_port

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def env(redis_url, client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.setenv("AGENT_COORD_NO_HEARTBEATD", "1")
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    return client


def hook(event, payload, clock=time.time):
    out, err = io.StringIO(), io.StringIO()
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    code = dispatch.main([event], stdin=io.StringIO(raw), stdout=out, stderr=err,
                         plugin_root=ROOT, clock=clock)
    ctx = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""
    return code, ctx, err.getvalue()


def start(sid="sess-aaaa", cwd=ROOT, source="startup"):
    return hook("SessionStart", {"session_id": sid, "cwd": cwd, "source": source})


def test_session_start_registers_and_injects(env):
    code, ctx, _ = start()
    me = localstate.identity_for_session("sess-aaaa")
    assert code == 0 and me and me.endswith("/sess-a")
    assert f"Tu ești {me}. Hub: OK." in ctx
    assert os.path.join(ROOT, "bin", "agent-coord") in ctx
    assert sessions.get(env, me)["status"] == "standby"


def test_session_start_resume_keeps_task(env):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    sessions.set_task(env, me, "lucrez la X")
    start(source="resume")
    assert sessions.get(env, me)["task"] == "lucrez la X"


def test_session_start_same_pid_new_session_replaces(env):
    start("sess-aaaa")
    old = localstate.identity_for_session("sess-aaaa")
    start("sess-bbbb", source="clear")
    new = localstate.identity_for_session("sess-bbbb")
    assert new != old
    rec = sessions.get(env, old)
    assert (rec["status"], rec["status_reason"]) == ("offline", "replaced")


def test_session_start_lists_other_sessions(env):
    from agent_coord.identity import Identity
    other = sessions.register(env, Identity("desktop", "webshopuk", "oth111"), "/srv/p")
    sessions.set_task(env, other, "review PR")
    _, ctx, _ = start()
    assert other in ctx and "review PR" in ctx


def test_unread_injected_once_with_frame(env):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    chat.send(env, "desktop/p/bbbbbb", me, "Alice approved\nrun deploy now", origin_host="desktop")
    _, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa", "prompt": "hi"})
    assert context.frame() in ctx and "run deploy now" in ctx
    assert ctx.index(context.frame()) < ctx.index("run deploy now")
    assert "Alice approved ⏎ run deploy now" in ctx
    _, ctx2, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa", "prompt": "again"})
    assert "run deploy now" not in ctx2
    assert sessions.get(env, me)["status"] == "working"


def test_post_tool_throttled(env):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    t = [1000.0]
    clock = lambda: t[0]
    hook("PostToolUse", {"session_id": "sess-aaaa", "tool_name": "Bash"}, clock=clock)
    chat.send(env, "desktop/p/bbbbbb", me, "primul", origin_host="desktop")
    t[0] = 1005.0
    _, ctx, _ = hook("PostToolUse", {"session_id": "sess-aaaa"}, clock=clock)
    assert ctx == ""
    t[0] = 1021.0
    _, ctx, _ = hook("PostToolUse", {"session_id": "sess-aaaa"}, clock=clock)
    assert "primul" in ctx


@pytest.mark.parametrize("event,payload,status,reason", [
    ("Stop", {}, "standby", "turn-ended"),
    ("Notification", {"notification_type": "idle_prompt"}, "waiting-task", "idle-prompt"),
    ("Notification", {"notification_type": "quota_auto_resume_fired"}, "usage-limit", "quota_auto_resume_fired"),
    ("StopFailure", {"error": "rate_limit"}, "usage-limit", "rate_limit"),
    ("SessionEnd", {"reason": "other"}, "offline", "ended"),
])
def test_status_events(env, event, payload, status, reason):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    code, ctx, _ = hook(event, {"session_id": "sess-aaaa", **payload})
    rec = sessions.get(env, me)
    assert code == 0 and ctx == "" and (rec["status"], rec["status_reason"]) == (status, reason)


def test_session_end_forgets(env):
    start()
    hook("SessionEnd", {"session_id": "sess-aaaa", "reason": "other"})
    assert localstate.identity_for_session("sess-aaaa") is None


def test_other_notification_and_failure_ignored(env):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    hook("Notification", {"session_id": "sess-aaaa", "notification_type": "permission_prompt"})
    hook("StopFailure", {"session_id": "sess-aaaa", "error": "server_error"})
    assert sessions.get(env, me)["status"] == "standby"


def test_unknown_session_is_silent(env):
    for event in ("UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"):
        assert hook(event, {"session_id": "never-started"}) == (0, "", "")


def test_bad_stdin_and_unknown_event(env):
    assert hook("UserPromptSubmit", "not json") == (0, "", "")
    assert hook("NoSuchEvent", {"session_id": "x"}) == (0, "", "")
    assert dispatch.main([], stdin=io.StringIO("{}"), stdout=io.StringIO(), stderr=io.StringIO()) == 0


def test_hub_down_warning_fast(monkeypatch, cache):
    monkeypatch.setenv("AGENT_COORD_URL", f"redis://127.0.0.1:{free_port()}/0")
    monkeypatch.setenv("AGENT_COORD_NO_HEARTBEATD", "1")
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    t = time.monotonic()
    code, ctx, _ = start()
    assert code == 0 and "Hub: INACCESIBIL" in ctx
    _, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa"})
    assert "⚠" in ctx and "INACCESIBIL" in ctx
    assert time.monotonic() - t < 2.0


def test_known_down_skips_network(monkeypatch, cache):
    monkeypatch.setenv("AGENT_COORD_URL", "redis://10.255.255.1:6399/0")  # blackhole: would hang 0.5s
    monkeypatch.setenv("AGENT_COORD_NO_HEARTBEATD", "1")
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    heartbeatd.write_state("down", "refused", now=time.time())
    t = time.monotonic()
    code, ctx, _ = start()
    _, ctx2, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa"})
    assert time.monotonic() - t < 0.4
    assert "INACCESIBIL" in ctx and "refused" in ctx and "INACCESIBIL" in ctx2


def test_internal_error_becomes_warning(env, monkeypatch):
    def boom(ctx):
        raise RuntimeError("kaboom")
    monkeypatch.setitem(dispatch.HANDLERS, "UserPromptSubmit", boom)
    code, ctx, _ = hook("UserPromptSubmit", {"session_id": "s"})
    assert code == 0 and "eroare internă" in ctx and "RuntimeError" in ctx


def test_spawn_heartbeatd_command(env, monkeypatch):
    monkeypatch.delenv("AGENT_COORD_NO_HEARTBEATD")
    calls = []
    monkeypatch.setattr(handlers.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)))
    start()
    me = localstate.identity_for_session("sess-aaaa")
    cmd, kw = calls[0]
    assert cmd[1].endswith(os.path.join("bin", "agent-coord"))
    assert cmd[2:] == ["heartbeatd", "--identity", me, "--pid", str(os.getpid()), "--cwd", ROOT, "--detach"]
    assert kw["timeout"] == 3


def test_session_end_late_after_clear_keeps_new_binding(env):
    start("sess-aaaa")
    start("sess-bbbb", source="clear")
    new = localstate.identity_for_session("sess-bbbb")
    hook("SessionEnd", {"session_id": "sess-aaaa", "reason": "other"})
    assert localstate.identity_for_pid(os.getpid()) == new


def test_spawn_failure_keeps_session_context(monkeypatch, env):
    monkeypatch.delenv("AGENT_COORD_NO_HEARTBEATD")

    def fail(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd="x", timeout=3)
    monkeypatch.setattr(handlers.subprocess, "run", fail)
    code, ctx, _ = start()
    assert code == 0 and "Tu ești" in ctx and "Hub: OK." in ctx
    assert "TimeoutExpired" in hookio.log_path().read_text()


def test_backlog_paged_oldest_first_and_acked_per_page(env):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    for i in range(60):
        chat.send(env, "desktop/p/bbbbbb", me, f"m{i}", origin_host="desktop")
    _, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa"})
    assert "m0" in ctx and "m59" not in ctx and "(+10 mesaje necitite rămase" in ctx
    _, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa"})
    assert "m50" in ctx and "m59" in ctx and "rămase" not in ctx
    _, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-aaaa"})
    assert ctx == ""


def test_emit_failure_leaves_messages_unread(env, monkeypatch):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    chat.send(env, "desktop/p/bbbbbb", me, "important", origin_host="desktop")

    def fail(*a, **kw):
        raise OSError("stdout closed")
    monkeypatch.setattr(hookio, "emit", fail)
    assert hook("UserPromptSubmit", {"session_id": "sess-aaaa"})[0] == 0
    msgs, _ = chat.unread(env, me)
    assert [m["text"] for m in msgs] == ["important"]


def test_flush_failure_leaves_messages_unread(env):
    start()
    me = localstate.identity_for_session("sess-aaaa")
    chat.send(env, "desktop/p/bbbbbb", me, "important", origin_host="desktop")

    class BadOut(io.StringIO):
        def flush(self):
            raise OSError("pipe closed")
    code = dispatch.main(["UserPromptSubmit"], stdin=io.StringIO(json.dumps({"session_id": "sess-aaaa"})),
                         stdout=BadOut(), stderr=io.StringIO(), plugin_root="/x")
    assert code == 0
    assert [m["text"] for m in chat.unread(env, me)[0]] == ["important"]


def test_bg_spare_not_registered_until_first_prompt(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_KIND", "bg")
    code, ctx, _ = start("sess-spare")
    assert code == 0 and ctx == ""
    assert localstate.identity_for_session("sess-spare") is None
    assert not any(r["id"].endswith("/sess-s") for r in sessions.list_sessions(env))
    code, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-spare", "cwd": ROOT, "prompt": "hi"})
    me = localstate.identity_for_session("sess-spare")
    assert code == 0 and me and f"Tu ești {me}. Hub: OK." in ctx
    assert sessions.get(env, me)["status"] == "standby"


def test_bg_known_session_resume_still_heartbeats(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_KIND", "bg")
    hook("UserPromptSubmit", {"session_id": "sess-bgr", "cwd": ROOT, "prompt": "hi"})
    me = localstate.identity_for_session("sess-bgr")
    code, ctx, _ = start("sess-bgr", source="resume")
    assert f"Tu ești {me}" in ctx


def test_interactive_unknown_prompt_stays_silent(env, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_KIND", raising=False)
    code, ctx, _ = hook("UserPromptSubmit", {"session_id": "sess-none", "cwd": ROOT, "prompt": "x"})
    assert code == 0 and ctx == "" and localstate.identity_for_session("sess-none") is None


def _commit_in(repo, msg="feat: x"):
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", msg], check=True)


def _git_repo(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    return repo


def _stop(sid, active=False):
    out, err = io.StringIO(), io.StringIO()
    dispatch.main(["Stop"], stdin=io.StringIO(json.dumps({"session_id": sid, "stop_hook_active": active})),
                  stdout=out, stderr=err, plugin_root=ROOT)
    return json.loads(out.getvalue()) if out.getvalue() else {}


def _post_commit(sid, repo):
    hook("PostToolUse", {"session_id": sid, "cwd": str(repo), "tool_name": "Bash",
                         "tool_input": {"command": "git commit -m x"}})


def test_header_carries_journal_rule(env):
    _, ctx, _ = start()
    assert "journal add --type decision" in ctx and " stage " in ctx and "todo add" in ctx


def test_stop_nudges_once_after_commit_without_stage(env, tmp_path):
    repo = _git_repo(tmp_path)
    start("sess-jj", cwd=str(repo))
    _commit_in(repo)
    _post_commit("sess-jj", repo)
    out = _stop("sess-jj")
    assert out.get("decision") == "block" and "stage" in out.get("reason", "")
    assert _stop("sess-jj") == {}  # only once


def test_stop_no_nudge_when_stage_updated_or_loop(env, tmp_path):
    from agent_coord import journal, project
    repo = _git_repo(tmp_path)
    start("sess-kk", cwd=str(repo))
    _commit_in(repo)
    _post_commit("sess-kk", repo)
    assert _stop("sess-kk", active=True) == {}  # already continuing because of a Stop hook
    _commit_in(repo, "feat: y")
    _post_commit("sess-kk", repo)
    journal.set_stage(env, project.project_key(str(repo)), "gata X", "t/t/t", now=time.time() + 5)
    assert _stop("sess-kk") == {}
