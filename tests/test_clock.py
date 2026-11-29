import threading

from agent_coord import chat, clock, events, journal
from agent_coord.config import connect
from agent_coord.streams import parse_entries

K = "github.com/a/b"


def test_tick_is_strictly_increasing(client):
    got = [clock.tick(client) for _ in range(5)]
    assert got == sorted(set(got)) and got[0] >= 1


def test_observe_moves_clock_forward_never_back(client):
    clock.tick(client)
    clock.observe(client, 40)
    assert clock.tick(client) == 41  # max(local, seen) + 1
    clock.observe(client, 3)  # an older peer clock never moves ours back
    assert clock.tick(client) == 42
    clock.observe(client, 42)
    assert clock.tick(client) == 43


def test_observe_ignores_garbage(client):
    clock.observe(client, "x")
    clock.observe(client, None)
    assert clock.tick(client) == 1


def test_concurrent_ticks_are_unique(hub_url, client):
    out, lock = [], threading.Lock()

    def work():
        c = connect(hub_url)
        try:
            mine = [clock.tick(c) for _ in range(20)]
        finally:
            c.close()
        with lock:
            out.extend(mine)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(out) == len(set(out)) == 80


def test_newer_orders_by_lc_then_host_never_wall_clock():
    assert clock.newer(5, "a", 4, "z")
    assert not clock.newer(4, "z", 5, "a")
    assert clock.newer(5, "b", 5, "a")
    assert not clock.newer(5, "a", 5, "a")
    assert clock.newer("2", "", None, "")  # missing lc = 0, missing host = ""
    assert clock.newer(1, "a", "", None)


def test_host_and_gid_follow_agent_coord_host(monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "Desktop.Local")
    assert clock.host() == "desktop.local"
    gid = clock.gid()
    host, _, tail = gid.partition(":")
    assert host == "desktop.local" and len(tail) == 12 and clock.gid() != gid


def _last(client, stream):
    return parse_entries(client.call("XREVRANGE", stream, "+", "-", "COUNT", 1))[0]


def test_new_stream_entries_carry_gid_and_lc(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    chat.send(client, "laptop/p/a", "all", "hi")
    events.emit(client, "status", "laptop/p/a", new="working")
    journal.add(client, K, "note", "n", "laptop/p/a")
    lcs = []
    for stream in ("ac:chat", "ac:events", f"ac:journal:{K}"):
        e = _last(client, stream)
        assert e["gid"].startswith("laptop:")
        lcs.append(int(e["lc"]))
    assert lcs == sorted(set(lcs))


def test_chat_gid_uses_origin_host(client):
    chat.send(client, "desktop/p/a", "all", "hi", origin_host="desktop")
    assert _last(client, "ac:chat")["gid"].startswith("desktop:")


def test_old_entries_without_gid_still_read(client):
    client.call("XADD", "ac:chat", "*", "from", "x/p/s", "to", "all", "text", "old",
                "origin_host", "x", "kind", "msg", "ts", "1")
    client.call("XADD", f"ac:journal:{K}", "*", "kind", "note", "text", "old", "by", "x/p/s",
                "ref", "", "ts", "1", "host", "x")
    assert chat.inbox(client, "y/p/s")[0]["text"] == "old"
    assert journal.recent(client, K)[0]["text"] == "old"
