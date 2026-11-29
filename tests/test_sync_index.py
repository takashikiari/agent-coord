"""The persistent gid index: a round reads only what is new, and trimmed entries are still recognised."""
from agent_coord import chat, sync_index
from agent_coord.sync_client import sync_once
from tests.sync_helpers import as_host, chat_gids, fake_peer, msg, serve_cmd

WRITES = {"SET", "DEL", "INCR", "INCRBY", "HSET", "HDEL", "ZADD", "ZREM", "XADD"}


class Counting:
    """Wraps a hub client and tallies its calls and the stream entries XRANGE/XREVRANGE returned."""

    def __init__(self, c):
        self.c, self.calls, self.read = c, [], 0

    def call(self, *args, **kw):
        reply = self.c.call(*args, **kw)
        self.calls.append(args)
        if str(args[0]).upper() in ("XRANGE", "XREVRANGE"):
            self.read += len(reply or [])
        return reply

    def writes(self):
        return [a for a in self.calls if str(a[0]).upper() in WRITES]


def test_a_round_that_receives_one_entry_does_not_re_read_the_stream(hubs, monkeypatch):
    urls, c = hubs
    for i in range(1200):
        chat.send(c["a"], "a/p/s", "all", f"a{i}")
    as_host(monkeypatch, "b")
    chat.send(c["b"], "b/q/s", "all", "first")
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))  # the first round indexes the stream once

    as_host(monkeypatch, "b")
    chat.send(c["b"], "b/q/s", "all", "second")
    as_host(monkeypatch, "a")
    counted = Counting(c["a"])
    res = sync_once(counted, "b", serve_cmd(urls["b"], "b"))
    assert res["received"] == 1
    assert counted.read < 20, counted.read  # not the 1200 entries already indexed
    assert len(chat_gids(c["a"])) == 1202


def test_an_idle_round_reads_no_entries_and_writes_only_bookkeeping(hubs, monkeypatch):
    urls, c = hubs
    for i in range(700):
        chat.send(c["a"], "a/p/s", "all", f"a{i}")
    as_host(monkeypatch, "b")
    chat.send(c["b"], "b/q/s", "all", "from b")
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))  # both clocks have seen each other now

    counted = Counting(c["a"])
    res = sync_once(counted, "b", serve_cmd(urls["b"], "b"))
    assert (res["sent"], res["received"]) == (0, 0)
    assert counted.read == 0
    assert counted.writes() == []  # sync_once itself writes nothing when idle (the daemon adds one HSET)
    assert len(counted.calls) < 15, counted.calls  # a fixed handful, whatever the stream length


def test_an_entry_trimmed_here_and_pushed_again_is_not_appended(hubs, tmp_path):
    _urls, c = hubs
    old = msg("old one", "b:0000000000aa")
    assert sync_once(c["a"], "b", fake_peer(tmp_path, [old, {"t": "done", "n": 1}]))["received"] == 1
    c["a"].call("XADD", "ac:chat", "MAXLEN", "1", "*", "from", "a/p/s", "to", "all", "text", "trim", "gid", "a:1")
    assert "b:0000000000aa" not in chat_gids(c["a"])  # trimmed out of the stream
    res = sync_once(c["a"], "b", fake_peer(tmp_path, [old, {"t": "done", "n": 1}]))  # after a long outage
    assert res["received"] == 0
    assert chat.unread(c["a"], "a/p/s")[0] == []
    assert "b:0000000000aa" not in chat_gids(c["a"])


def test_the_index_keeps_a_bounded_history_of_the_newest_gids(client):
    stream = "ac:chat"
    for i in range(40):
        client.call("XADD", stream, "*", "gid", f"x:{i:02d}")
    idx = sync_index.Gids(client, stream, maxlen=10)
    idx.refresh()
    assert client.call("HLEN", sync_index.INDEX + stream) == sync_index.KEEP * 10  # pruned to KEEP x MAXLEN
    assert idx.known([f"x:{i:02d}" for i in range(40)]) == {f"x:{i:02d}" for i in range(40 - 2 * 10, 40)}
    client.call("XADD", stream, "*", "gid", "x:new")
    idx.refresh()
    assert "x:new" in idx.known(["x:new"]) and client.call("HLEN", sync_index.INDEX + stream) == 21  # under slack


def test_the_op_log_index_is_never_pruned(client):
    stream = "ac:todo-ops:github.com/a/b"
    for i in range(30):
        client.call("XADD", stream, "*", "gid", f"t:{i}")
    idx = sync_index.Gids(client, stream)
    idx.refresh()
    assert len(idx.known([f"t:{i}" for i in range(30)])) == 30


def test_sync_never_sends_the_index_or_the_sync_state(hubs, monkeypatch):
    from agent_coord import sync_proto, sync_status
    from agent_coord.hubkeys import HUB_LOCAL
    urls, c = hubs
    chat.send(c["a"], "a/p/s", "all", "x")
    sync_status.record_ok(c["a"], "zz", {"host": "zz", "skew_s": 0})
    c["a"].call("HSET", "ac:gidx:ac:chat", "foreign:1", "1-0")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert c["b"].call("HGET", "ac:gidx:ac:chat", "foreign:1") is None
    assert c["b"].call("EXISTS", "ac:sync-state:zz") == 0
    assert all(name.startswith(sync_proto.NEVER) for name in ("ac:gidx-pos", "ac:sync-state:x", *HUB_LOCAL))
