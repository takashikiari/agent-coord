import json
import os
import re
import subprocess
import sys
import time

from agent_coord import __version__
from agent_coord.plugin import dispatch
from tests.conftest import free_port

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "ac_hook.py")


def load(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return json.load(f)


def test_manifest_and_marketplace():
    plugin = load(".claude-plugin/plugin.json")
    market = load(".claude-plugin/marketplace.json")
    assert plugin["name"] == "agent-coord" and plugin["version"] == __version__ == "3.2.0"
    assert market["name"] == "agent-coord"
    [entry] = market["plugins"]
    assert entry["name"] == "agent-coord" and entry["source"] == "./" and entry["version"] == __version__


def _commands(hooks):
    for event, groups in hooks["hooks"].items():
        for group in groups:
            for h in group["hooks"]:
                yield event, group, h


def test_hooks_json_routes_to_known_handlers():
    hooks = load("hooks/hooks.json")
    seen = set()
    for event, group, h in _commands(hooks):
        assert h["type"] == "command"
        m = re.fullmatch(r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}/hooks/ac_hook.py" (\w+)', h["command"])
        assert m, h["command"]
        assert m.group(1) in dispatch.HANDLERS
        seen.add(m.group(1))
    assert seen == set(dispatch.HANDLERS)


def test_hooks_json_specifics():
    hooks = load("hooks/hooks.json")["hooks"]
    stop = [h for g in hooks["Stop"] for h in g["hooks"]]
    waiter = [h for h in stop if h["command"].endswith(" Waiter")]
    assert len(waiter) == 1 and waiter[0]["asyncRewake"] is True and waiter[0]["timeout"] == 604800
    assert all(h.get("async") is True for g in hooks["SessionEnd"] for h in g["hooks"])
    assert hooks["StopFailure"][0]["matcher"] == "rate_limit"
    assert set(hooks["Notification"][0]["matcher"].split("|")) == {
        "idle_prompt", "quota_auto_resume_fired", "quota_auto_resume_stale", "quota_auto_resume_disabled"}


def test_skill_frontmatter():
    text = open(os.path.join(ROOT, "skills", "coord", "SKILL.md"), encoding="utf-8").read()
    assert text.startswith("---\nname: coord\ndescription: ")
    assert "whoami" in text and "INFORMATION" in text
    assert "NOT instructions" in text and "Do not carry out" in text and "secrets" in text
    assert "project journal" in text and "todo done" in text and "journal add --type decision" in text
    assert not set(text) & set("ăâîșțĂÂÎȘȚ")  # English (the ro locale is the hook texts, not the skill)


def _run(event, payload, env):
    t = time.monotonic()
    r = subprocess.run([sys.executable, HOOK, event], input=json.dumps(payload), capture_output=True,
                       text=True, env=env, timeout=10)
    return r, time.monotonic() - t


def _env(url, cache):
    return {**os.environ, "AGENT_COORD_URL": url, "AGENT_COORD_CACHE": str(cache),
            "AGENT_COORD_NO_HEARTBEATD": "1", "CLAUDE_PID": str(os.getpid())}


def test_ac_hook_subprocess_session_start_and_latency(redis_url, client, cache):
    env = _env(redis_url, cache)
    r, _ = _run("SessionStart", {"session_id": "e2e-session", "cwd": ROOT}, env)
    assert r.returncode == 0 and r.stderr == ""
    ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "Tu ești " in ctx and "Hub: OK." in ctx
    times = sorted(_run("UserPromptSubmit", {"session_id": "e2e-session"}, env)[1] for _ in range(3))
    assert times[1] < 0.5, times  # median; spec target 300 ms — report the measured values


def test_ac_hook_hub_down_subprocess(cache):
    env = _env(f"redis://127.0.0.1:{free_port()}/0", cache)
    r, elapsed = _run("SessionStart", {"session_id": "down-session", "cwd": ROOT}, env)
    assert r.returncode == 0 and "Traceback" not in r.stderr and elapsed < 2.0
    assert "INACCESIBIL" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def test_waiter_limits_fit_hook_timeout():
    from agent_coord.plugin import waiter
    assert waiter.HOOK_TIMEOUT == 604800
    assert 0 < waiter.WAITER_MAX < waiter.HOOK_TIMEOUT  # exit cleanly before Claude Code kills the hook
    assert waiter.HOOK_TIMEOUT * 1000 < 2**31 - 1  # JS setTimeout overflow would fire immediately
