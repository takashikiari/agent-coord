import os
import subprocess

from agent_coord import heartbeatd, sessions
from agent_coord.config import connect
from agent_coord.identity import Identity
from agent_coord.resp import Client
from tests.conftest import free_port

ID = Identity("laptop", "proj", "abcdef")


def test_pid_alive():
    assert heartbeatd.pid_alive(os.getpid())
    p = subprocess.Popen(["true"])
    p.wait()
    assert not heartbeatd.pid_alive(p.pid)


def test_lock_single_instance():
    first = heartbeatd.acquire_lock(ID.full)
    assert first is not None
    assert heartbeatd.acquire_lock(ID.full) is None
    first.close()
    assert heartbeatd.acquire_lock(ID.full) is not None


def test_state_since_changes_only_on_transition():
    assert heartbeatd.write_state("down", "boom", now=1.0) is True
    assert heartbeatd.write_state("down", "boom again", now=2.0) is False
    assert heartbeatd.read_state() == {"hub": "down", "since": 1.0, "checked": 2.0, "error": "boom again"}
    assert heartbeatd.write_state("up", now=3.0) is True


def test_is_hub_host(monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HUB_HOST", "hubbox")
    assert heartbeatd.is_hub_host("redis://127.0.0.1:6379/0", hostname="hubbox")
    assert not heartbeatd.is_hub_host("redis://127.0.0.1:6379/0", hostname="other")
    assert not heartbeatd.is_hub_host("redis://127.0.0.1:6380/0", hostname="hubbox")


def test_no_hub_host_by_default(monkeypatch):
    """R18: no machine is the hub unless AGENT_COORD_HUB_HOST names it (no personal default)."""
    monkeypatch.delenv("AGENT_COORD_HUB_HOST", raising=False)
    assert not heartbeatd.is_hub_host("redis://127.0.0.1:6379/0", hostname="anyhost")


def test_tick_heartbeats_and_decays(client):
    full = sessions.register(client, ID, "/w", now=0.0)
    sessions.activity(client, full, now=1.0)
    heartbeatd.tick(client, full, "/w", 1, now=200.0, on_hub=False)
    rec = sessions.get(client, full)
    assert float(rec["last_seen"]) == 200.0 and rec["status"] == "standby"
    assert client.call("GET", "ac:hub:heartbeat") is None


def test_tick_reregisters_missing_session(client):
    heartbeatd.tick(client, ID.full, "/w", 77, now=5.0, on_hub=True)
    rec = sessions.get(client, ID.full)
    assert rec["status"] == "standby" and rec["pid"] == "77" and rec["cwd"] == "/w"
    assert client.call("GET", "ac:hub:heartbeat") == "5.0"


def test_run_exits_when_pid_dies_and_marks_offline(redis_url, client):
    p = subprocess.Popen(["true"])
    p.wait()
    sessions.register(client, ID, "/w", now=0.0)
    out = heartbeatd.run(ID.full, p.pid, "/w", make_client=lambda: connect(redis_url),
                         sleep=lambda s: None, clock=lambda: 10.0)
    assert out == "exited"
    rec = sessions.get(client, ID.full)
    assert (rec["status"], rec["status_reason"]) == ("offline", "exited")


def test_run_exits_when_replaced(redis_url, client):
    sessions.register(client, ID, "/w", now=0.0)
    out = heartbeatd.run(ID.full, os.getpid(), "/w", make_client=lambda: connect(redis_url),
                         sleep=lambda s: None, clock=lambda: 10.0, max_ticks=5,
                         still_owner=lambda: False)
    assert out == "replaced"
    rec = sessions.get(client, ID.full)
    assert (rec["status"], rec["status_reason"]) == ("offline", "replaced")


def test_run_survives_hub_down():
    dead = f"redis://127.0.0.1:{free_port()}/0"
    out = heartbeatd.run(ID.full, os.getpid(), "/w", make_client=lambda: Client(dead, timeout=0.2),
                         sleep=lambda s: None, clock=lambda: 1.0, max_ticks=3)
    assert out == "max"
    assert heartbeatd.read_state()["hub"] == "down"


def test_up_twice_keeps_since_updates_checked():
    assert heartbeatd.write_state("up", now=10.0) is True
    assert heartbeatd.write_state("up", now=40.0) is False
    st = heartbeatd.read_state()
    assert st["since"] == 10.0 and st["checked"] == 40.0


def test_state_is_fresh():
    st = {"hub": "up", "since": 0.0, "checked": 100.0}
    assert heartbeatd.state_is_fresh(st, now=150.0)
    assert not heartbeatd.state_is_fresh(st, now=161.0)
    assert not heartbeatd.state_is_fresh({}, now=1.0)


class _Stub:
    url = "redis://10.0.0.1:6379/0"

    def __init__(self, exc_for):
        self.exc_for = exc_for
        self.n = 0

    def call(self, *a, **k):
        self.n += 1
        exc = self.exc_for(self.n)
        if exc:
            raise exc
        return 1 if a[0] == "EXISTS" else None

    def close(self):
        pass


def test_run_survives_redis_error(capsys):
    from agent_coord.resp import RedisError
    stub = _Stub(lambda n: RedisError("LOADING Redis is loading"))
    out = heartbeatd.run(ID.full, os.getpid(), "/w", make_client=lambda: stub,
                         sleep=lambda s: None, clock=lambda: 1.0, max_ticks=2)
    assert out == "max"
    st = heartbeatd.read_state()
    assert st["hub"] == "error" and "RedisError: LOADING" in st["error"]
    assert "LOADING" in capsys.readouterr().err


def test_run_survives_unexpected_exception():
    stub = _Stub(lambda n: ValueError("could not convert string to float"))
    out = heartbeatd.run(ID.full, os.getpid(), "/w", make_client=lambda: stub,
                         sleep=lambda s: None, clock=lambda: 1.0, max_ticks=2)
    assert out == "max" and heartbeatd.read_state()["hub"] == "error"


def test_run_recovers_down_to_up():
    from agent_coord.resp import HubUnavailable
    stub = _Stub(lambda n: HubUnavailable("refused") if n == 1 else None)
    seen = []
    heartbeatd.run(ID.full, os.getpid(), "/w", make_client=lambda: stub,
                   sleep=lambda s: seen.append(heartbeatd.read_state()["hub"]),
                   clock=lambda: 1.0, max_ticks=2)
    assert seen[0] == "down" and heartbeatd.read_state()["hub"] == "up"


def test_write_state_uses_per_process_tmp(monkeypatch):
    names = []
    from pathlib import Path
    orig = Path.replace
    monkeypatch.setattr(Path, "replace", lambda self, t: (names.append(self.name), orig(self, t))[1])
    heartbeatd.write_state("up", now=1.0)
    assert names == [f"state.json.{os.getpid()}.tmp"]
