"""One sync round between two SQLite hubs (spec §5): the peer is a real `python -m agent_coord.cli sync-serve`."""
import threading
import time

import pytest

from agent_coord import chat, config, journal, sessions
from agent_coord.identity import Identity
from agent_coord.sync_client import sync_once
from agent_coord.sync_wire import PeerUnavailable
from tests.sync_helpers import K, as_host, chat_gids, serve_cmd


def test_message_reaches_peer_chat_and_unread(hubs, monkeypatch):
    urls, c = hubs
    chat.send(c["a"], "a/p/s1", "b/q/s2", "hello from a")
    as_host(monkeypatch, "b")
    chat.send(c["b"], "b/q/s2", "a/p/s1", "hello from b")
    as_host(monkeypatch, "a")

    res = sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert (res["sent"], res["received"], res["host"]) == (1, 1, "b")
    texts_b = [m["text"] for m in chat.unread(c["b"], "b/q/s2")[0]]
    assert texts_b == ["hello from a"]
    assert [m["text"] for m in chat.unread(c["a"], "a/p/s1")[0]] == ["hello from b"]
    assert sorted(chat_gids(c["a"])) == sorted(chat_gids(c["b"])) and len(chat_gids(c["a"])) == 2

    again = sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))  # watermarks: nothing re-sent, nothing bounced
    assert (again["sent"], again["received"]) == (0, 0)
    assert len(chat_gids(c["b"])) == 2


def test_received_entries_observe_the_clock(hubs, monkeypatch):
    urls, c = hubs
    as_host(monkeypatch, "b")
    for i in range(20):
        chat.send(c["b"], "b/q/s", "all", f"m{i}")
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert int(c["a"].call("GET", "ac:clock")) >= int(c["b"].call("GET", "ac:clock"))


def test_sessions_only_flow_from_their_owner(hubs, monkeypatch):
    urls, c = hubs
    sessions.register(c["a"], Identity("a", "p", "s1"), "/w")
    c["a"].call("HSET", "ac:session:c/p/x", "machine", "c", "last_seen", time.time())  # a stale copy of c's
    c["a"].call("ZADD", "ac:sessions", time.time(), "c/p/x")
    as_host(monkeypatch, "b")
    sessions.register(c["b"], Identity("b", "q", "s2"), "/w")
    as_host(monkeypatch, "a")

    res = sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert res["sessions"] == 1
    on_b = set(c["b"].call("ZRANGE", "ac:sessions", 0, -1))
    assert on_b == {"a/p/s1", "b/q/s2"}  # c's session is c's to send, not a's
    assert sessions.get(c["b"], "a/p/s1")["cwd"] == "/w"
    assert set(c["a"].call("ZRANGE", "ac:sessions", 0, -1)) == {"a/p/s1", "b/q/s2", "c/p/x"}


def test_todos_created_on_both_sides_while_apart_both_survive(hubs, monkeypatch):
    urls, c = hubs
    journal.add_todo(c["a"], K, "fix on a", "a/p/s")
    as_host(monkeypatch, "b")
    journal.add_todo(c["b"], K, "fix on b", "b/p/s")
    as_host(monkeypatch, "a")

    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    for hub in c.values():
        assert {t["id"]: t["text"] for t in journal.todos(hub, K)} == {"T1-a": "fix on a", "T1-b": "fix on b"}

    assert journal.done_todo(c["a"], K, "T1-b", "a/p/s")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert [t["id"] for t in journal.todos(c["b"], K)] == ["T1-a"]
    assert c["b"].call("XLEN", "ac:todo-ops:" + K) == c["a"].call("XLEN", "ac:todo-ops:" + K) == 3


def test_skew_is_reported_and_never_decides_a_stage(hubs, monkeypatch):
    urls, c = hubs
    behind = "import time\n_t = time.time\ntime.time = lambda: _t() - 300"
    as_host(monkeypatch, "b")
    journal.set_stage(c["b"], K, "b, written first", "b/p/s", now=time.time() - 300)
    as_host(monkeypatch, "a")
    for i in range(5):  # a's clock runs ahead of b's: a's later write has the greater version
        chat.send(c["a"], "a/p/s", "all", f"m{i}")
    journal.set_stage(c["a"], K, "a, written after", "a/p/s")

    res = sync_once(c["a"], "b", serve_cmd(urls["b"], "b", pre=behind))
    assert abs(res["skew_s"] - 300) < 5
    assert journal.get_stage(c["b"], K)["text"] == journal.get_stage(c["a"], K)["text"] == "a, written after"

    as_host(monkeypatch, "b")  # b has now seen a's version: its next write wins although its clock says older
    journal.set_stage(c["b"], K, "b, after seeing a", "b/p/s", now=time.time() - 300)
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b", pre=behind))
    assert journal.get_stage(c["a"], K)["text"] == "b, after seeing a"


KILL_WHILE_APPLYING = """
import os
from agent_coord import sync_apply
_orig = sync_apply.apply_entries
def apply_entries(*a, **k):
    n = _orig(*a, **k)
    os._exit(9)
sync_apply.apply_entries = apply_entries
"""

KILL_WHILE_PUSHING = """
import os
from agent_coord import sync_wire
_orig = sync_wire.Wire.send
_n = [0]
def send(self, msg):
    _orig(self, msg)
    _n[0] += msg.get("t") == "entry"
    if _n[0] == 150:
        self.flush()
        os._exit(9)
sync_wire.Wire.send = send
"""


def test_killing_the_peer_midway_then_rerunning_gives_no_duplicates(hubs, monkeypatch):
    urls, c = hubs
    for i in range(300):
        chat.send(c["a"], "a/p/s", "all", f"a{i}")
    journal.add_todo(c["a"], K, "todo on a", "a/p/s")
    as_host(monkeypatch, "b")
    for i in range(300):
        chat.send(c["b"], "b/q/s", "all", f"b{i}")
    as_host(monkeypatch, "a")

    with pytest.raises(PeerUnavailable):  # b dies after applying its first batch of a's entries
        sync_once(c["a"], "b", serve_cmd(urls["b"], "b", pre=KILL_WHILE_APPLYING))
    assert 0 < len(chat_gids(c["b"])) - 300 < 300
    assert c["a"].call("HGETALL", "ac:sync:b") == []  # no watermark moved
    with pytest.raises(PeerUnavailable):  # b dies halfway through pushing its entries to a
        sync_once(c["a"], "b", serve_cmd(urls["b"], "b", pre=KILL_WHILE_PUSHING))
    assert 0 < len(chat_gids(c["a"])) - 300 < 300

    res = sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert res["sent"] + res["received"] > 0
    for hub in c.values():
        gids = chat_gids(hub)
        assert len(gids) == len(set(gids)) == 600
        assert [t["id"] for t in journal.todos(hub, K)] == ["T1"]
    assert sorted(chat_gids(c["a"])) == sorted(chat_gids(c["b"]))
    assert (sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))["sent"]) == 0


def test_rounds_running_at_once_append_each_entry_once(hubs, monkeypatch):
    urls, c = hubs
    for i in range(400):
        chat.send(c["a"], "a/p/s", "all", f"a{i}")
    as_host(monkeypatch, "b")
    for i in range(400):
        chat.send(c["b"], "b/q/s", "all", f"b{i}")
    as_host(monkeypatch, "a")
    errors = []

    def one_round():
        own = config.connect(urls["a"])
        try:
            sync_once(own, "b", serve_cmd(urls["b"], "b"))
        except Exception as e:  # noqa: BLE001 - reported below
            errors.append(e)
        finally:
            own.close()

    threads = [threading.Thread(target=one_round) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    for hub in c.values():
        gids = chat_gids(hub)
        assert len(gids) == len(set(gids)) == 800


LOSE_THE_BYE = """
import os
from agent_coord import sync_wire
_orig = sync_wire.Wire.expect
def expect(self, *types):
    if types == ("bye",):
        os._exit(0)
    return _orig(self, *types)
sync_wire.Wire.expect = expect
"""


def test_a_lost_bye_makes_the_peer_offer_again_and_nothing_doubles(hubs, monkeypatch):
    urls, c = hubs
    chat.send(c["a"], "a/p/s", "all", "from a")
    as_host(monkeypatch, "b")
    chat.send(c["b"], "b/q/s", "all", "from b")
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b", pre=LOSE_THE_BYE))  # a is done; b never hears it
    assert c["b"].call("HGETALL", "ac:sync:a") == []
    res = sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert res["received"] == 0  # b re-offered "from a" (a's watermark is past it): recognised by gid
    for hub in c.values():
        assert sorted(m["text"] for m in chat.parse_entries(hub.call("XRANGE", "ac:chat", "-", "+"))) == \
            ["from a", "from b"]
    assert sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))["sent"] == 0


def test_a_commit_recorded_on_both_machines_is_one_entry(hubs, monkeypatch):
    urls, c = hubs
    journal.record_commit(c["a"], K, "abc1234", "fix", "a/p/s")
    as_host(monkeypatch, "b")
    journal.record_commit(c["b"], K, "abc1234", "fix", "b/p/s")
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    for hub in c.values():
        commits = [e for e in journal.recent(hub, K, 10) if e["kind"] == "commit"]
        assert [e["gid"] for e in commits] == [journal.commit_gid(K, "abc1234")]


def test_local_keys_are_never_sent(hubs, monkeypatch):
    urls, c = hubs
    a = c["a"]
    journal.add_todo(a, K, "t", "a/p/s")
    journal.record_commit(a, K, "abc123", "subject", "a/p/s")
    for key in ("ac:cursor:a/p/s", "ac:hub:heartbeat", "ac:lock:x", "ac:sync:zz", "ac:migrated:v1",
                "ac:import-mark:src:ac:chat"):
        a.call("SET", key, "1-0")
    sync_once(a, "b", serve_cmd(urls["b"], "b"))
    keys = set(c["b"].call("SCAN", "0", "MATCH", "ac:*", "COUNT", 1000)[1])
    assert not {k for k in keys if k.startswith(("ac:cursor:", "ac:hub:", "ac:migrated:", "ac:import-mark:",
                                                 "ac:journal-seen:", "ac:sync:zz"))}
    assert {"ac:todo-ops:" + K, "ac:journal:" + K, "ac:todos:" + K, "ac:sync:a"} <= keys  # view rebuilt on b
