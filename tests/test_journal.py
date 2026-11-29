import socket

import pytest

from agent_coord import identity, journal

K = "github.com/a/b"


def test_add_and_recent_newest_first(client):
    journal.add(client, K, "decision", "folosim Redis Streams", "laptop/p/a", now=1.0)
    journal.add(client, K, "note", "notă ă", "desktop/p/b", now=2.0)
    got = journal.recent(client, K, limit=5)
    assert [(e["kind"], e["text"], e["by"]) for e in got] == [
        ("note", "notă ă", "desktop/p/b"), ("decision", "folosim Redis Streams", "laptop/p/a")]


def test_unknown_kind_rejected(client):
    with pytest.raises(ValueError):
        journal.add(client, K, "gossip", "x", "m/p/s")


def test_text_clipped(client):
    journal.add(client, K, "note", "x" * 900, "m/p/s")
    text = journal.recent(client, K)[0]["text"]
    assert len(text) == journal.TEXT_MAX and text.endswith("…")


def test_stage(client):
    assert journal.get_stage(client, K) == {}
    journal.set_stage(client, K, "hub gata, urmează plugin", "m/p/s", now=5.0)
    got = journal.get_stage(client, K)
    assert int(got.pop("lc")) >= 1
    assert got == {"text": "hub gata, urmează plugin", "by": "m/p/s", "ts": "5.0",
                   "host": identity.normalize(socket.gethostname())}
    assert journal.recent(client, K)[0]["kind"] == "stage"


def test_todos_lifecycle(client):
    t1 = journal.add_todo(client, K, "scrie testele", "m/p/s", now=1.0)
    t2 = journal.add_todo(client, K, "deploy", "m/p/s", now=2.0)
    assert (t1, t2) == ("T1", "T2")
    assert [t["id"] for t in journal.open_todos(client, K)] == ["T2", "T1"]
    assert journal.done_todo(client, K, "t1", "desktop/p/b", now=3.0) is True
    assert journal.done_todo(client, K, "T1", "desktop/p/b") is False
    assert journal.done_todo(client, K, "T99", "desktop/p/b") is False
    assert [t["id"] for t in journal.open_todos(client, K)] == ["T2"]
    done = [t for t in journal.todos(client, K, include_done=True) if t["id"] == "T1"][0]
    assert (done["status"], done["done_by"]) == ("done", "desktop/p/b")
    kinds = [e["kind"] for e in journal.recent(client, K, limit=10)]
    assert kinds == ["done", "todo", "todo"]


def test_open_todos_limit_and_corrupt_entry(client):
    for i in range(12):
        journal.add_todo(client, K, f"t{i}", "m/p/s")
    client.call("HSET", f"ac:todos:{K}", "T999", "not json")
    assert len(journal.open_todos(client, K, limit=10)) == 10
    assert all(t["id"] != "T999" for t in journal.todos(client, K))


def test_record_commit_dedupes(client, hub_url):
    assert journal.record_commit(client, K, "abc123def", "feat: x", "m/p/s", now=1.0) is True
    assert journal.record_commit(client, K, "abc123def", "feat: x", "m/p/s", now=2.0) is False
    [e] = journal.recent(client, K)
    assert (e["kind"], e["ref"], e["text"]) == ("commit", "abc123def", "feat: x")
    if hub_url.startswith("redis://"):  # TTL is not in the hub subset; SQLite expiry: test_sqlite_hub
        assert 0 < client.call("TTL", f"ac:journal-seen:{K}:abc123def") <= journal.SEEN_TTL


def test_maxlen(client, monkeypatch):
    monkeypatch.setattr(journal, "MAXLEN", 10)
    for i in range(300):
        journal.add(client, K, "note", str(i), "m/p/s")
    assert client.call("XLEN", f"ac:journal:{K}") < 300


def test_keys_are_per_project(client):
    journal.add(client, "a/x", "note", "doar x", "m/p/s")
    assert journal.recent(client, "a/y") == []


def test_stage_older_lamport_never_overwrites_even_with_newer_wall_clock(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    journal.set_stage(client, K, "local, mai nou logic", "laptop/p/a", now=100.0)
    mine = journal.get_stage(client, K)
    lc = int(mine["lc"])
    # a peer whose clock runs far ahead in wall time but whose write never saw ours
    assert journal.merge_stage(client, K, "peer vechi", "desktop/p/b", ts=99999.0, lc=lc - 1, host="zzz") is False
    assert journal.merge_stage(client, K, "peer egal", "desktop/p/b", ts=99999.0, lc=lc, host="aaa") is False
    assert journal.get_stage(client, K)["text"] == "local, mai nou logic"
    # a peer write that saw ours wins even with an older wall clock; ties go to the greater host
    assert journal.merge_stage(client, K, "peer nou", "desktop/p/b", ts=1.0, lc=lc, host="zzz") is True
    got = journal.get_stage(client, K)
    assert (got["text"], got["host"], got["lc"], got["ts"]) == ("peer nou", "zzz", str(lc), "1.0")
    journal.set_stage(client, K, "după sync", "laptop/p/a", now=2.0)  # clock observed lc -> next tick wins
    assert journal.get_stage(client, K)["text"] == "după sync"
    assert int(journal.get_stage(client, K)["lc"]) > lc


def test_stage_legacy_without_lc_is_overwritten(client):
    client.call("HSET", f"ac:stage:{K}", "text", "vechi", "by", "m/p/s", "ts", "5.0", "host", "x")
    journal.set_stage(client, K, "nou", "m/p/s")
    assert journal.get_stage(client, K)["text"] == "nou"
