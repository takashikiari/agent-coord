import pytest

from agent_coord import events, sessions
from agent_coord.identity import Identity

ID = Identity("laptop", "webshopuk", "a3f9c1")


def test_register_creates_standby(client):
    full = sessions.register(client, ID, "/w/p", pid=42, model="opus", now=1000.0)
    rec = sessions.get(client, full)
    assert rec["status"] == "standby" and rec["pid"] == "42" and rec["cwd"] == "/w/p"
    assert rec["machine"] == "laptop" and rec["project"] == "webshopuk"
    assert events.read(client)[0]["type"] == "register"


def test_heartbeat_missing_returns_false(client):
    assert sessions.heartbeat(client, "x/y/z", now=1.0) is False
    assert sessions.get(client, "x/y/z") == {}


def test_effective_offline_after_threshold(client):
    full = sessions.register(client, ID, "/w", now=1000.0)
    [rec] = sessions.list_sessions(client, now=1000.0 + 89)
    assert rec["effective_status"] == "standby"
    [rec] = sessions.list_sessions(client, now=1000.0 + 91)
    assert (rec["effective_status"], rec["effective_reason"]) == ("offline", "lost")
    sessions.heartbeat(client, full, now=1100.0)
    [rec] = sessions.list_sessions(client, now=1101.0)
    assert rec["effective_status"] == "standby"


def test_activity_sets_working_and_emits(client):
    full = sessions.register(client, ID, "/w", now=1.0)
    sessions.activity(client, full, now=2.0)
    assert sessions.get(client, full)["status"] == "working"
    assert [e["new"] for e in events.read(client)] == ["standby", "working"]
    sessions.activity(client, full, now=3.0)
    assert len(events.read(client)) == 2  # no event when status unchanged


def test_decay_idle(client):
    full = sessions.register(client, ID, "/w", now=0.0)
    sessions.activity(client, full, now=10.0)
    assert sessions.decay_idle(client, full, now=100.0) is False
    assert sessions.decay_idle(client, full, now=131.0) is True
    assert sessions.get(client, full)["status"] == "standby"


def test_usage_limit_cleared_by_activity(client):
    full = sessions.register(client, ID, "/w", now=0.0)
    sessions.set_status(client, full, "usage-limit", reason="rate_limit", now=1.0)
    assert sessions.get(client, full)["status_reason"] == "rate_limit"
    sessions.activity(client, full, now=2.0)
    assert sessions.get(client, full)["status"] == "working"


def test_set_status_rejects_unknown(client):
    full = sessions.register(client, ID, "/w", now=0.0)
    with pytest.raises(ValueError):
        sessions.set_status(client, full, "sleeping")


def test_explicit_offline_keeps_reason(client):
    full = sessions.register(client, ID, "/w", now=0.0)
    sessions.set_status(client, full, "offline", reason="ended", now=1.0)
    [rec] = sessions.list_sessions(client, now=500.0)
    assert (rec["effective_status"], rec["effective_reason"]) == ("offline", "ended")


def test_purge_old_offline(client):
    sessions.register(client, ID, "/w", now=0.0)
    assert sessions.list_sessions(client, now=8 * 86400) == []
    assert client.call("ZCARD", "ac:sessions") == 0


def test_set_task_and_order(client):
    a = sessions.register(client, ID, "/w", now=1.0)
    b = sessions.register(client, Identity("desktop", "mybot2", "bbbbbb"), "/g", now=2.0)
    assert sessions.set_task(client, a, "fixing ăîș") is True
    got = sessions.list_sessions(client, now=3.0)
    assert [r["identity"] for r in got] == [b, a]
    assert got[1]["task"] == "fixing ăîș"


def test_set_status_missing_session_writes_nothing(client):
    assert sessions.set_status(client, "x/y/z", "offline", reason="exited", now=1.0) is False
    assert sessions.get(client, "x/y/z") == {}
    assert client.call("ZCARD", "ac:sessions") == 0
    assert events.read(client) == []


def test_list_sessions_survives_garbage_fields(client):
    ident = Identity("laptop", "proj", "abcdef")
    sessions.register(client, ident, "/w", now=1.0)
    client.call("HSET", "ac:session:" + ident.full, "last_seen", "garbage", "last_activity", "x", "status", "working")
    rows = sessions.list_sessions(client, now=1000.0)
    assert rows and rows[0]["effective_status"] == "offline"
    assert sessions.decay_idle(client, ident.full, now=1000.0) is True
    assert sessions._f("") == 0.0 and sessions._f(None, 5) == 5 and sessions._f("1.5") == 1.5
