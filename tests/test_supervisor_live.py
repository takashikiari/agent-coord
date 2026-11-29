import threading
import time

from agent_coord import events, identity, sessions
from agent_coord.config import connect
from agent_coord.resp import Client
from agent_coord.supervisor import live


def test_tail_logs_new_events_live_and_stops_on_deadline(redis_url, client):
    lines = []
    tail = live.Tail(lines.append)
    stop = threading.Event()
    threading.Timer(0.4, lambda: events.emit(connect(redis_url), "status", "laptop/x/aaaaaa",
                                             old="standby", new="working", reason="activity")).start()
    t0 = time.time()
    tail.wait(connect(redis_url), 1.5, stop)
    assert 1.4 <= time.time() - t0 < 4
    assert any("laptop/x/aaaaaa status: standby → working" in line for line in lines)


def test_tail_only_logs_events_after_start(redis_url, client):
    events.emit(client, "status", "laptop/old/bbbbbb", new="working")
    lines = []
    live.Tail(lines.append).wait(connect(redis_url), 0.3, threading.Event())
    assert not any("laptop/old/bbbbbb" in line for line in lines)


def test_stop_ends_wait_at_once(redis_url):
    stop = threading.Event()
    stop.set()
    t0 = time.time()
    live.Tail(lambda m: None).wait(connect(redis_url), 30, stop)
    assert time.time() - t0 < 0.5


def test_tail_survives_hub_down():
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    live.Tail(lambda m: None).wait(Client("redis://127.0.0.1:1/0", timeout=0.1), 10, stop)


def test_prune_once_per_hour(client):
    sessions.register(client, identity.parse("laptop/live/cccccc"), "/tmp")
    client.call("SET", "ac:cursor:desktop/old/dddddd", "1-0")
    lines = []
    tail = live.Tail(lines.append)
    assert tail.maybe_prune(client, 10_000.0) == 1
    client.call("SET", "ac:cursor:desktop/old2/eeeeee", "1-0")
    assert tail.maybe_prune(client, 10_100.0) == 0
