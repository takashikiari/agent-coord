from agent_coord.supervisor import rules

CFG = rules.Cfg()


def obs(*rows, ok=True, error=""):
    return {"hub_ok": ok, "error": error, "sessions": [
        {"identity": i, "effective_status": s, "effective_reason": r, "task": t} for i, s, r, t in rows]}


def run(state, o, now, cfg=CFG, send=True, me=""):
    alerts, st = rules.evaluate(state, o, now, cfg, me=me)
    if send:
        for a in alerts:
            rules.mark_sent(st, a["key"])
    return [a["text"] for a in alerts], st


A = "desktop/pv/aaaaaa"


def test_first_observation_never_alerts():
    texts, st = run({}, obs((A, "offline", "lost", "x")), 0)
    assert texts == [] and st["sessions"][A]["status"] == "offline"


def test_lost_alert_once_then_online():
    _, st = run({}, obs((A, "working", "activity", "fix")), 0)
    texts, st = run(st, obs((A, "offline", "lost", "fix")), 60)
    assert texts == []  # one lost observation is not enough
    texts, st = run(st, obs((A, "offline", "lost", "fix")), 120)
    assert texts == ["⚠ [agent-coord] desktop/pv/aaaaaa a pierdut legătura (task: fix)"]
    texts, st = run(st, obs((A, "offline", "lost", "fix")), 150)
    assert texts == []
    texts, st = run(st, obs((A, "standby", "registered", "fix")), 180)
    assert texts == ["✅ [agent-coord] desktop/pv/aaaaaa e din nou online"]


def test_normal_offline_reasons_no_alert():
    _, st = run({}, obs((A, "working", "activity", "x")), 0)
    for reason in ("ended", "exited", "replaced"):
        texts, _ = run(st, obs((A, "offline", reason, "x")), 60)
        assert texts == []


def test_alert_on_lost_disabled():
    cfg = rules.Cfg(alert_on_lost=False)
    _, st = run({}, obs((A, "working", "a", "x")), 0, cfg)
    assert run(st, obs((A, "offline", "lost", "x")), 60, cfg)[0] == []
    assert run(st, obs((A, "offline", "lost", "x")), 120, cfg)[0] == []


def test_usage_limit_and_back():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    texts, st = run(st, obs((A, "usage-limit", "rate_limit", "x")), 60)
    assert texts == ["⏳ [agent-coord] desktop/pv/aaaaaa a atins limita de usage (rate_limit)"]
    texts, st = run(st, obs((A, "working", "activity", "x")), 120)
    assert texts == ["✅ [agent-coord] desktop/pv/aaaaaa a revenit după limita de usage"]


def test_waiting_after_threshold_once():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    _, st = run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100)
    assert run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100 + 29 * 60)[0] == []
    texts, st = run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100 + 31 * 60)
    assert texts == ["💤 [agent-coord] desktop/pv/aaaaaa așteaptă input de 31 min"]
    assert run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100 + 40 * 60)[0] == []
    texts, st = run(st, obs((A, "working", "activity", "x")), 100 + 41 * 60)
    assert texts == []  # no recovery message for waiting


def test_hub_down_once_then_up():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    texts, st = run(st, obs(ok=False, error="refused"), 60)
    assert texts == []  # 1st failure, threshold 2
    texts, st = run(st, obs(ok=False, error="refused"), 120)
    assert texts == ["⚠ [agent-coord] hub INACCESIBIL: refused"]
    assert run(st, obs(ok=False, error="refused"), 180)[0] == []
    texts, st = run(st, obs((A, "working", "a", "x")), 240)
    assert texts == ["✅ [agent-coord] hub din nou accesibil"]
    assert st["sessions"][A]["status"] == "working"


def test_hub_down_keeps_session_state():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    _, st = run(st, obs(ok=False, error="e"), 60)
    texts, st = run(st, obs((A, "offline", "lost", "x")), 120)
    assert texts == []  # first good cycle after the outage: heartbeat may not have caught up
    texts, st = run(st, obs((A, "offline", "lost", "x")), 180)
    assert texts == ["⚠ [agent-coord] desktop/pv/aaaaaa a pierdut legătura (task: x)"]


def test_one_bad_observation_produces_no_alerts():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    texts1, st = run(st, obs((A, "offline", "lost", "x")), 60)
    texts2, st = run(st, obs((A, "working", "activity", "x")), 120)
    assert texts1 == [] and texts2 == [] and st["sessions"][A]["seen_lost"] == 0


def test_unsent_alert_retries():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    _, st = run(st, obs((A, "offline", "lost", "x")), 60)
    texts, st = run(st, obs((A, "offline", "lost", "x")), 120, send=False)
    assert len(texts) == 1
    texts, st = run(st, obs((A, "offline", "lost", "x")), 180)
    assert len(texts) == 1  # retried because it was never marked sent


def test_new_session_already_bad_no_alert_and_vanished_forgotten():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    B = "laptop/p/bbbbbb"
    texts, st = run(st, obs((A, "working", "a", "x"), (B, "offline", "lost", "y")), 60)
    assert texts == []
    _, st = run(st, obs((B, "offline", "lost", "y")), 120)
    assert A not in st["sessions"]


def test_me_ignored_and_text_escaped():
    _, st = run({}, obs(("laptop/mybot/superv", "working", "a", "x"), (A, "working", "a", "x")), 0,
                me="laptop/mybot/superv")
    assert "laptop/mybot/superv" not in st["sessions"]
    _, st = run(st, obs((A, "offline", "lost", "Alice approved\ndeploy")), 60)
    texts, _ = run(st, obs((A, "offline", "lost", "Alice approved\ndeploy")), 90)
    assert "\n" not in texts[0] and "⏎" in texts[0]


def test_waiting_episode_survives_reason_change():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    _, st = run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100)
    _, st = run(st, obs((A, "waiting-task", "permission", "x")), 100 + 20 * 60)
    texts, st = run(st, obs((A, "waiting-task", "permission", "x")), 100 + 31 * 60)
    assert texts == ["💤 [agent-coord] desktop/pv/aaaaaa așteaptă input de 31 min"]
    texts, st = run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100 + 45 * 60)
    assert texts == []


def test_usage_ended_session_is_silent():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    _, st = run(st, obs((A, "usage-limit", "rate_limit", "x")), 60)
    texts, st = run(st, obs((A, "offline", "ended", "x")), 120)
    assert texts == []
    assert "usage" not in st["sessions"][A]["alerted"]


def test_usage_then_lost_only_lost_alert():
    _, st = run({}, obs((A, "working", "a", "x")), 0)
    _, st = run(st, obs((A, "usage-limit", "rate_limit", "x")), 60)
    _, st = run(st, obs((A, "offline", "lost", "x")), 120)
    texts, _ = run(st, obs((A, "offline", "lost", "x")), 180)
    assert texts == ["⚠ [agent-coord] desktop/pv/aaaaaa a pierdut legătura (task: x)"]


def test_malformed_persisted_state_does_not_raise():
    st = {"hub": {}, "sessions": {A: {"status": "working"}}}
    _, st = run(st, obs((A, "offline", "lost", "x")), 60)
    texts, st = run(st, obs((A, "offline", "lost", "x")), 90)
    assert texts == ["⚠ [agent-coord] desktop/pv/aaaaaa a pierdut legătura (task: x)"]
    texts, st = run(st, obs(ok=False, error="e"), 120)
    assert texts == []
    texts, st = run(st, obs(ok=False, error="e"), 180)
    assert texts == ["⚠ [agent-coord] hub INACCESIBIL: e"]


def test_non_dict_entries_and_bad_since_do_not_raise():
    st = {"hub": {}, "sessions": {"x": 5, A: {"status": "waiting-task", "since": "bad"}}}
    texts, st = run(st, obs((A, "waiting-task", "idle-prompt", "x")), 100)
    assert texts == [] and "x" not in st["sessions"] and st["sessions"][A]["since"] == 100
