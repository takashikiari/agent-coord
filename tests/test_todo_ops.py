import itertools
import json

from agent_coord import clock, journal, todo_log

K = "github.com/a/b"


def _op(op, tid, lc, host, gid, ref="", text="t", by="m/p/s", ts=1.0):
    return {"gid": gid, "lc": str(lc), "host": host, "op": op, "tid": tid, "ref": ref,
            "text": text, "by": by, "ts": str(ts)}


OPS = [
    _op("add", "T1", 1, "laptop", "laptop:a1", text="scrie testele"),
    _op("add", "T2", 2, "laptop", "laptop:a2", text="deploy"),
    _op("add", "T2", 3, "desktop", "desktop:b2", text="docs"),
    _op("done", "T1", 4, "desktop", "desktop:d1", ref="laptop:a1", by="desktop/p/b", ts=9.0),
    _op("reopen", "T1", 5, "laptop", "laptop:r1", ref="laptop:a1"),
    _op("done", "T2-desktop", 6, "laptop", "laptop:d2", ref="desktop:b2", ts=7.0),
]


def test_materialize_is_order_independent():
    views = {json.dumps(todo_log.materialize(list(p)), sort_keys=True) for p in itertools.permutations(OPS)}
    assert len(views) == 1
    view = todo_log.materialize(OPS)
    assert view["T1"]["status"] == "open" and "done_by" not in view["T1"]
    assert "T2" not in view  # R9: two adds claimed T2, so both carry their host
    assert view["T2-laptop"]["text"] == "deploy" and view["T2-laptop"]["status"] == "open"
    assert (view["T2-desktop"]["text"], view["T2-desktop"]["status"], view["T2-desktop"]["done_ts"]) == ("docs", "done", 7.0)


def test_state_is_greatest_lc_host_not_arrival_or_wall_clock():
    ops = [_op("add", "T1", 1, "a", "a:1"),
           _op("done", "T1", 9, "b", "b:9", ref="a:1", ts=1.0),       # older wall clock, newer version
           _op("reopen", "T1", 3, "a", "a:3", ref="a:1", ts=9999.0)]  # newer wall clock, older version
    assert todo_log.materialize(ops)["T1"]["status"] == "done"
    ops.append(_op("reopen", "T1", 9, "c", "c:9", ref="a:1"))       # same lc: host decides
    assert todo_log.materialize(ops)["T1"]["status"] == "open"


def test_duplicate_ops_and_orphans_are_harmless():
    ops = [_op("add", "T1", 1, "a", "a:1"), _op("add", "T1", 1, "a", "a:1"),
           _op("done", "T5", 2, "b", "b:2", ref="x:unknown")]
    assert list(todo_log.materialize(ops)) == ["T1"]


def _push(c, key, ops):
    for op in ops:
        todo_log.append(c, key, op)


def test_two_machines_any_order_same_view(client):
    _push(client, "a/x", OPS)
    _push(client, "a/y", list(reversed(OPS)))
    journal.apply_todo_ops(client, "a/x")
    journal.apply_todo_ops(client, "a/y")
    view = lambda k: {t["id"]: (t["text"], t["status"]) for t in journal.todos(client, k, include_done=True)}  # noqa: E731
    assert view("a/x") == view("a/y") == {"T1": ("scrie testele", "open"), "T2-laptop": ("deploy", "open"),
                                          "T2-desktop": ("docs", "done")}


def _peer_add(c, key, tid, text, lc, host="desktop"):
    _push(c, key, [_op("add", tid, lc, host, f"{host}:{tid}", text=text, by=f"{host}/p/b")])


def test_collision_suffixes_every_claimant_and_plain_id_is_ambiguous(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    client.call("SET", f"ac:todo-seq:{K}", 40)
    assert journal.add_todo(client, K, "de pe laptop", "laptop/p/a") == "T41"
    _peer_add(client, K, "T41", "de pe desktop", clock.tick(client) + 5)
    journal.apply_todo_ops(client, K)
    got = {t["id"]: t["text"] for t in journal.open_todos(client, K)}
    assert got == {"T41-laptop": "de pe laptop", "T41-desktop": "de pe desktop"}  # the stale plain T41 is gone
    amb = journal.done_todo(client, K, "t41", "laptop/p/a")
    assert isinstance(amb, journal.Ambiguous) and not amb
    assert sorted(t["id"] for t in amb) == ["T41-desktop", "T41-laptop"]
    assert len(journal.open_todos(client, K)) == 2 and len(todo_log.read(client, K)) == 2  # nothing done
    assert journal.done_todo(client, K, "t41-DESKTOP", "laptop/p/a") is True
    assert journal.done_todo(client, K, "T41-desktop", "laptop/p/a") is False
    assert [t["id"] for t in journal.open_todos(client, K)] == ["T41-laptop"]
    assert isinstance(journal.done_todo(client, K, "T41", "laptop/p/a"), journal.Ambiguous)  # closed ones count too
    assert journal.done_todo(client, K, "T41-laptop", "laptop/p/a") is True
    assert journal.open_todos(client, K) == []


def test_collision_names_are_the_same_on_both_hubs(client):
    a = [_op("add", "T1", 1, "laptop", "laptop:1", text="a"), _op("add", "T1", 2, "desktop", "desktop:1", text="b")]
    _push(client, "h/laptop", a)
    _push(client, "h/desktop", list(reversed(a)))
    for k in ("h/laptop", "h/desktop"):
        journal.apply_todo_ops(client, k)
    ids = lambda k: {t["id"]: t["text"] for t in journal.open_todos(client, k)}  # noqa: E731
    assert ids("h/laptop") == ids("h/desktop") == {"T1-laptop": "a", "T1-desktop": "b"}


def test_non_colliding_ids_stay_plain(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    assert journal.add_todo(client, K, "a", "laptop/p/a") == "T1"
    _peer_add(client, K, "T7", "b", 3)
    journal.apply_todo_ops(client, K)
    assert sorted(t["id"] for t in journal.open_todos(client, K)) == ["T1", "T7"]


def test_seq_advances_past_ids_seen_from_peers(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    assert journal.add_todo(client, K, "local", "laptop/p/a") == "T1"
    for n in (1, 2, 3):
        _peer_add(client, K, f"T{n}", f"peer {n}", 10 + n)
    journal.apply_todo_ops(client, K)
    assert journal.add_todo(client, K, "next", "laptop/p/a") == "T4"
    assert sorted(t["id"] for t in journal.open_todos(client, K)) == ["T1-desktop", "T1-laptop", "T2", "T3", "T4"]


def test_newer_local_add_in_collision_gets_suffix_too(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    _peer_add(client, K, "T1", "older", 1, host="zzz")
    journal.apply_todo_ops(client, K)
    client.call("SET", f"ac:todo-seq:{K}", 0)  # force the collision
    assert journal.add_todo(client, K, "newer", "laptop/p/a") == "T1-laptop"  # returns the real id
    got = {t["id"]: t["text"] for t in journal.open_todos(client, K)}
    assert got == {"T1-zzz": "older", "T1-laptop": "newer"}


def test_add_and_done_are_logged_as_ops(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    tid = journal.add_todo(client, K, "x", "laptop/p/a", now=1.0)
    assert journal.done_todo(client, K, tid, "laptop/p/a", now=2.0)
    ops = todo_log.read(client, K)
    assert [(o["op"], o["tid"], o["host"]) for o in ops] == [("add", "T1", "laptop"), ("done", "T1", "laptop")]
    assert ops[1]["ref"] == ops[0]["gid"] and int(ops[1]["lc"]) > int(ops[0]["lc"])


def test_legacy_view_entries_survive_rebuild_and_can_be_closed(client):
    legacy = {"text": "vechi", "by": "m/p/s", "ts": 1.0, "status": "open"}
    client.call("HSET", f"ac:todos:{K}", "T7", json.dumps(legacy))
    client.call("SET", f"ac:todo-seq:{K}", 7)
    assert journal.add_todo(client, K, "nou", "m/p/s") == "T8"
    assert [t["id"] for t in journal.open_todos(client, K)] == ["T8", "T7"]
    assert journal.done_todo(client, K, "T7", "desktop/p/b") is True
    journal.apply_todo_ops(client, K)
    done = [t for t in journal.todos(client, K, include_done=True) if t["id"] == "T7"][0]
    assert (done["status"], done["done_by"], done["text"]) == ("done", "desktop/p/b", "vechi")


def test_concurrent_done_closes_once_and_adds_never_lose_ops(hub_url, client):
    import threading

    from agent_coord.config import connect
    tid = journal.add_todo(client, K, "x", "m/p/s")
    results, ids, lock = [], [], threading.Lock()

    def work(i):
        c = connect(hub_url)
        try:
            r = journal.done_todo(c, K, tid, f"m/p/{i}")
            new = journal.add_todo(c, K, f"n{i}", "m/p/s")
        finally:
            c.close()
        with lock:
            results.append(r)
            ids.append(new)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1
    assert sorted(t["id"] for t in journal.open_todos(client, K)) == sorted(ids) and len(set(ids)) == 6


def test_imported_legacy_add_replaces_the_legacy_view_entry_and_takes_empty_ref_ops():
    """R6: a hub that still holds the legacy view entry and also gets the imported add/done ops shows the
    same view as a hub that only has the ops; a done with ref="" (written before the import) targets the add."""
    gid = "legacy:ac:todos:k:T1"
    legacy = {"T1": {"text": "old", "by": "a", "ts": 1.0, "status": "open"}}
    ops = [_op("add", "T1", 0, "", gid, text="old", by="a"),
           _op("done", "T1", 7, "desktop", "desktop:d", by="desktop/p/c", ts=8.0),  # ref=""
           _op("reopen", "T1", 5, "laptop", "laptop:r", ref=gid)]
    only_ops = todo_log.materialize(ops)
    assert todo_log.materialize(ops, legacy) == only_ops
    assert (only_ops["T1"]["status"], only_ops["T1"]["done_by"], only_ops["T1"]["gid"]) == ("done", "desktop/p/c", gid)
    real = [_op("add", "T1", 1, "legacy", "legacy:abcdef123456")]  # a real host named "legacy" is not an import
    assert todo_log.materialize(real, legacy).keys() == {"T1", "T1-legacy"}


def test_imported_add_colliding_with_a_peer_add_is_labelled_legacy():
    ops = [_op("add", "T4", 0, "", "legacy:ac:todos:k:T4", text="old"),
           _op("add", "T4", 3, "desktop", "desktop:a4", text="new")]
    view = todo_log.materialize(ops)
    assert set(view) == {"T4-legacy", "T4-desktop"} and view["T4-legacy"]["text"] == "old"


def test_an_exact_id_wins_over_longer_ids_it_prefixes(client, monkeypatch):
    """R33a: `done T1-a` closes T1-a even though T1-a-<hex> also starts with it; only a plain id that names no
    todo itself but is claimed by several stays ambiguous (R9)."""
    monkeypatch.setenv("AGENT_COORD_HOST", "a")
    _push(client, K, [_op("add", "T1", 1, "a", "a:0001", text="one"), _op("add", "T1", 2, "a", "a:0002", text="two"),
                      _op("add", "T1", 3, "b", "b:0003", text="three")])
    journal.apply_todo_ops(client, K)
    assert {t["id"] for t in journal.open_todos(client, K)} == {"T1-a", "T1-a-0002", "T1-b"}
    assert isinstance(journal.done_todo(client, K, "T1", "a/p/s"), journal.Ambiguous)
    assert journal.done_todo(client, K, "t1-A", "a/p/s") is True
    assert {t["id"] for t in journal.open_todos(client, K)} == {"T1-a-0002", "T1-b"}


def test_a_legacy_plain_id_beside_a_suffixed_add_is_closed_exactly(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "a")
    client.call("HSET", f"ac:todos:{K}", "T1", json.dumps({"text": "legacy", "by": "x", "ts": 1, "status": "open"}))
    _push(client, K, [_op("add", "T1", 1, "b", "b:0001", text="new")])
    journal.apply_todo_ops(client, K)
    assert {t["id"] for t in journal.open_todos(client, K)} == {"T1", "T1-b"}
    assert journal.done_todo(client, K, "T1", "a/p/s") is True
    assert [t["id"] for t in journal.open_todos(client, K)] == ["T1-b"]
