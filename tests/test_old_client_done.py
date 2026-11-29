"""R29: a v2.7.3 client closes a todo by rewriting its view entry (HGET + HSET status=done); the op log must learn it."""
import json

from agent_coord import journal, todo_log
from agent_coord.sync_client import sync_once
from tests.sync_helpers import K, serve_cmd


def _old_client_done(c, key, tid, by="old/p/s", now=50.0):
    """What v2.7.3 done_todo does: no lock, no op, just the view entry rewritten with the gid kept."""
    item = json.loads(c.call("HGET", f"ac:todos:{key}", tid))
    item.update(status="done", done_by=by, done_ts=now)
    c.call("HSET", f"ac:todos:{key}", tid, json.dumps(item))


def _status(c, key):
    return {t["id"]: t["status"] for t in journal.todos(c, key, include_done=True)}


def test_old_client_done_survives_the_next_rebuild_once(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "m")
    journal.add_todo(client, K, "first", "m/p/s")
    _old_client_done(client, K, "T1")
    journal.add_todo(client, K, "second", "m/p/s")
    assert _status(client, K) == {"T1": "done", "T2": "open"}
    ops = todo_log.read(client, K)
    synth = [op for op in ops if op["op"] == "done"]
    assert len(synth) == 1
    gid = json.loads(client.call("HGET", f"ac:todos:{K}", "T1"))["gid"]
    assert (synth[0]["ref"], synth[0]["tid"], synth[0]["by"], float(synth[0]["ts"])) == (gid, "T1", "old/p/s", 50.0)
    assert synth[0]["gid"] != gid and int(synth[0]["lc"]) > max(int(op["lc"]) for op in ops if op["op"] == "add")
    journal.apply_todo_ops(client, K)
    journal.apply_todo_ops(client, K)
    assert len(todo_log.read(client, K)) == 3  # idempotent: two adds + one synthesized done
    item = json.loads(client.call("HGET", f"ac:todos:{K}", "T1"))
    assert (item["status"], item["done_by"]) == ("done", "old/p/s")


def test_a_reopen_after_the_old_done_is_not_overridden(client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_HOST", "m")
    journal.add_todo(client, K, "first", "m/p/s")
    gid = json.loads(client.call("HGET", f"ac:todos:{K}", "T1"))["gid"]
    todo_log.append(client, K, {"gid": "m:r1", "lc": 99, "host": "m", "op": "reopen", "tid": "T1", "ref": gid,
                                "text": "first", "by": "m/p/s", "ts": 60})
    _old_client_done(client, K, "T1")  # a stale view entry the op log already decided
    journal.apply_todo_ops(client, K)
    assert _status(client, K) == {"T1": "open"}
    assert len(todo_log.read(client, K)) == 2


def test_sync_carries_the_synthesized_done(hubs):
    urls, c = hubs
    journal.add_todo(c["a"], K, "first", "a/p/s")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    _old_client_done(c["a"], K, "T1")
    journal.add_todo(c["a"], K, "second", "a/p/s")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    assert _status(c["b"], K) == _status(c["a"], K) == {"T1": "done", "T2": "open"}
