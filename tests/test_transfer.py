"""Export / import from an existing Redis hub (spec §6): backup first, source only read, paced, verified, re-runnable."""
import json
import re
import sqlite3
import threading
import time

import pytest

from agent_coord import chat, cli, config, journal, sessions, todo_log, transfer, transfer_read, transfer_write
from agent_coord.resp import Client
from agent_coord.sqlite_hub import db_path

K = "github.com/a/b"
WRITES = {"SET", "DEL", "HSET", "HDEL", "XADD", "ZADD", "ZREM", "INCR", "INCRBY", "EXPIRE", "FLUSHALL",
          "FLUSHDB", "XTRIM", "XDEL", "RENAME", "UNLINK", "LPUSH", "RPUSH", "SADD"}


class Spy:
    """A client that records every command sent through it."""

    def __init__(self, inner):
        self.inner, self.sent, self.url = inner, [], getattr(inner, "url", "")

    def call(self, *args, timeout=None):
        self.sent.append((str(args[0]).upper(), args[1:], timeout))
        return self.inner.call(*args, timeout=timeout)

    def close(self):
        self.inner.close()


@pytest.fixture
def src_url(redis_server):
    c = Client(redis_server)
    c.call("FLUSHALL")
    c.close()
    return redis_server


@pytest.fixture
def src(src_url):
    c = Client(src_url)
    yield c
    c.close()


@pytest.fixture
def dst_url(tmp_path):
    return f"sqlite://{tmp_path}/local/hub.db"


@pytest.fixture
def dst(dst_url):
    c = config.connect(dst_url)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(transfer_read, "PAUSE", 0)


def _legacy_todo(c, tid, text, status="open", **extra):
    c.call("HSET", f"ac:todos:{K}", tid, json.dumps({"text": text, "by": "m/p/s", "ts": 5.0, "status": status,
                                                     **extra}))


def _seed(c):
    """A source hub as it looks today: entries from before global ids next to new ones."""
    c.call("XADD", "ac:chat", "1000-0", "from", "a/p/s", "to", "all", "text", "old", "kind", "msg", "ts", 1)
    chat.send(c, "a/p/s", "all", "new one", origin_host="desktop")
    c.call("XADD", "ac:events", "1000-0", "type", "register", "identity", "a/p/s", "ts", 1)
    c.call("XADD", f"ac:journal:{K}", "1000-0", "kind", "note", "text", "legacy note", "by", "a", "ts", 1)
    journal.add(c, K, "decision", "new note", "a/p/s", host="desktop")
    c.call("HSET", f"ac:stage:{K}", "text", "legacy stage", "by", "a", "ts", 1)
    sessions._touch(c, "desktop/p/s1", 100.0, machine="desktop", project="p", status="working")
    c.call("SET", "ac:cursor:desktop/p/s1", "1000-0")
    _legacy_todo(c, "T1", "legacy open")
    _legacy_todo(c, "T2", "legacy done", status="done", done_by="m/p/x", done_ts=6.0)
    c.call("SET", f"ac:todo-seq:{K}", 2)
    journal.add_todo(c, K, "after upgrade", "m/p/s")  # T3 as an op
    c.call("SET", "ac:lock:todos:x", "tok", "EX", 60)  # transient, local to the old hub
    c.call("SET", "ac:hub:heartbeat", 1)


def _dump(c):
    """Every ac:* key and value, to prove the source is unchanged."""
    out = {}
    cursor = "0"
    while True:
        cursor, keys = c.call("SCAN", cursor, "MATCH", "ac:*", "COUNT", 500)
        for k in keys:
            t = c.call("TYPE", k)
            out[k] = {"string": lambda: c.call("GET", k), "hash": lambda: sorted(c.call("HGETALL", k)),
                      "zset": lambda: c.call("ZRANGE", k, 0, -1, "WITHSCORES"),
                      "stream": lambda: c.call("XRANGE", k, "-", "+")}[t]()
        if cursor == "0":
            return out


def _stream(c, key):
    return [dict(zip(f[0::2], f[1::2]), id=i) for i, f in c.call("XRANGE", key, "-", "+")]


def _import(src_url, dst, tmp_path, monkeypatch=None, spy=None):
    if spy is not None:
        monkeypatch.setattr(config, "connect", lambda url, timeout=2.0: spy)
    return transfer.import_(src_url, dst, tmp_path / "backups")


def test_export_reads_only_and_writes_dated_json(src, tmp_path):
    _seed(src)
    spy = Spy(src)
    counts = transfer.export_file(spy, tmp_path / "bk")[1]
    assert {name for name, _a, _t in spy.sent} <= transfer_read.READ_COMMANDS
    assert all(t == transfer_read.TIMEOUT for _n, _a, t in spy.sent)  # every read has its own timeout
    [path] = (tmp_path / "bk").glob("agent-coord-backup-*.json")
    assert re.fullmatch(r"agent-coord-backup-\d{4}-\d\d-\d\dT\d{6}Z\.json", path.name)  # UTC date and time
    data = json.loads(path.read_text())
    keys = {e["key"] for e in data["keys"]}
    assert {"ac:chat", "ac:events", f"ac:journal:{K}", f"ac:stage:{K}", f"ac:todos:{K}", f"ac:todo-ops:{K}",
            "ac:sessions", "ac:session:desktop/p/s1", "ac:cursor:desktop/p/s1", "ac:lock:todos:x"} <= keys
    assert counts["chat"] == 2 and counts["journal"] == 3 and counts["todos"] == 3 and counts["sessions"] == 1
    assert path.stat().st_mode & 0o077 == 0
    transfer.export_file(src, tmp_path / "bk")  # the same second again: a second file, the first one kept
    assert len(list((tmp_path / "bk").glob("agent-coord-backup-*.json"))) == 2
    assert json.loads(path.read_text()) == data


def test_export_pages_streams_in_batches_of_500_with_pauses(src, tmp_path, monkeypatch):
    for i in range(1, 1201):
        src.call("XADD", "ac:events", f"{i}-0", "type", "t", "ts", i)
    pauses = []
    monkeypatch.setattr(transfer_read.time, "sleep", pauses.append)
    monkeypatch.setattr(transfer_read, "PAUSE", 0.02)
    spy = Spy(src)
    assert transfer.export_file(spy, tmp_path)[1]["events"] == 1200
    pages = [a for n, a, _t in spy.sent if n == "XRANGE"]
    assert len(pages) == 3 and all(a[-2:] == ("COUNT", 500) for a in pages)
    assert len(pauses) >= 3 and set(pauses) == {0.02}


def test_import_sends_only_read_commands_to_source(src, src_url, dst, tmp_path, monkeypatch):
    _seed(src)
    before = _dump(src)
    spy = Spy(Client(src_url))
    res = _import(src_url, dst, tmp_path, monkeypatch, spy)
    assert res["equal"] is True
    sent = {name for name, _a, _t in spy.sent}
    assert sent <= transfer_read.READ_COMMANDS and not sent & WRITES
    assert _dump(src) == before


def test_source_server_sees_no_write_during_import(src, src_url, dst, tmp_path):
    """MONITOR on the real Redis: every command the server receives while importing is a read."""
    _seed(src)
    mon = Client(src_url)
    mon.call("MONITOR")
    seen, stop = [], threading.Event()

    def tail():
        mon._sock.settimeout(0.2)
        while not stop.is_set():
            try:
                seen.append(mon._reader.read())
            except Exception:
                continue

    t = threading.Thread(target=tail)
    t.start()
    try:
        transfer.import_(src_url, dst, tmp_path / "bk")
        time.sleep(0.3)
    finally:
        stop.set()
        t.join()
        mon.close()
    names = {line.split('"')[1].upper() for line in seen if isinstance(line, str) and '"' in line}
    assert "XRANGE" in names and names <= transfer_read.READ_COMMANDS | {"MONITOR"}


def test_import_twice_makes_no_duplicates_and_counts_equal(src, src_url, dst, tmp_path):
    _seed(src)
    first = transfer.import_(src_url, dst, tmp_path / "bk")
    assert first["equal"] is True and first["source"] == first["dest"]
    snapshot = {k: _stream(dst, k) for k in ("ac:chat", "ac:events", f"ac:journal:{K}", f"ac:todo-ops:{K}")}
    second = transfer.import_(src_url, dst, tmp_path / "bk")
    assert second["equal"] is True and second["source"] == first["source"]
    assert {k: _stream(dst, k) for k in snapshot} == snapshot
    assert len(journal.todos(dst, K, include_done=True)) == 3


def test_import_into_another_redis_db(src, src_url, tmp_path):
    _seed(src)
    other = Client(src_url.rsplit("/", 1)[0] + "/3")
    try:
        assert transfer.import_(src_url, other, tmp_path / "bk")["equal"] is True
        assert transfer.import_(src_url, other, tmp_path / "bk")["equal"] is True
        assert len(_stream(other, "ac:chat")) == 2
    finally:
        other.close()


def test_import_refuses_the_same_hub_as_destination(src, src_url, tmp_path):
    _seed(src)
    before = _dump(src)
    same = Client(src_url.replace("127.0.0.1", "localhost"))
    try:
        with pytest.raises(transfer.ImportRefused):
            transfer.import_(src_url, same, tmp_path / "bk")
    finally:
        same.close()
    assert _dump(src) == before


def test_import_refused_never_shows_the_source_password(src, dst, tmp_path, monkeypatch):
    """R33b: the refusal names the source through safe_url, so a password in it is never printed."""
    monkeypatch.setattr(config, "connect", lambda url, timeout=None: src)
    monkeypatch.setattr(transfer, "_same_hub", lambda *a: True)
    with pytest.raises(transfer.ImportRefused) as err:
        transfer.import_("redis://:s3cret@10.0.0.2:6380/0", dst, tmp_path / "bk")
    assert "s3cret" not in str(err.value) and "redis://10.0.0.2:6380/0" in str(err.value)


def test_import_refuses_without_a_successful_backup(src, src_url, dst, dst_url, tmp_path):
    _seed(src)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    with pytest.raises(transfer.ImportRefused):
        transfer.import_(src_url, dst, blocker)
    assert not db_path(dst_url).exists()  # nothing was written to the destination
    with pytest.raises(transfer.ImportRefused):
        transfer.import_("redis://127.0.0.1:1/0", dst, tmp_path / "bk")  # source unreachable: no backup


def test_cli_import_exits_1_when_backup_fails(src, src_url, dst_url, tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "f"
    blocker.write_text("x")
    assert cli.main(["import", "--from", src_url, "--to", dst_url, "--backup-dir", str(blocker)]) == 1
    assert "backup" in capsys.readouterr().err


def test_existing_destination_sqlite_is_backed_up_first(src, src_url, dst, dst_url, tmp_path):
    _seed(src)
    chat.send(dst, "laptop/p/s", "all", "local before import", origin_host="laptop")
    res = transfer.import_(src_url, dst, tmp_path / "bk")
    copy = res["dest_backup"]
    assert copy.endswith(".backup")
    db = sqlite3.connect(copy)
    try:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        rows = [json.loads(f) for (f,) in db.execute("SELECT fields FROM streams WHERE key = 'ac:chat'")]
    finally:
        db.close()
    assert [r[r.index("text") + 1] for r in rows] == ["local before import"]  # the state before the import


def test_backup_of_destination_failing_refuses(src, src_url, dst, tmp_path, monkeypatch):
    _seed(src)
    chat.send(dst, "laptop/p/s", "all", "x", origin_host="laptop")

    def broken(*_a, **_k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(transfer, "_backup_sqlite", broken)
    with pytest.raises(transfer.ImportRefused):
        transfer.import_(src_url, dst, tmp_path / "bk")
    assert len(_stream(dst, "ac:chat")) == 1


def test_legacy_stream_entries_get_deterministic_gid_and_keep_ids(src, src_url, dst, tmp_path):
    _seed(src)
    transfer.import_(src_url, dst, tmp_path / "bk")
    rows = _stream(dst, "ac:chat")
    assert [r["id"] for r in rows] == [i for i, _f in src.call("XRANGE", "ac:chat", "-", "+")]
    assert (rows[0]["gid"], rows[0]["lc"]) == ("legacy:ac:chat:1000-0", "0")
    assert rows[1]["gid"] == _stream(src, "ac:chat")[1]["gid"]
    assert dst.call("GET", "ac:cursor:desktop/p/s1") == "1000-0"
    assert not dst.call("EXISTS", "ac:lock:todos:x") and not dst.call("EXISTS", "ac:hub:heartbeat")


def test_ids_shift_when_destination_is_ahead_and_cursors_follow(src, src_url, dst, tmp_path):
    chat.send(dst, "laptop/p/s", "all", "local first", origin_host="laptop")  # dest top > every source id
    src.call("XADD", "ac:chat", "1000-0", "from", "a", "to", "all", "text", "m1", "ts", 1)
    src.call("XADD", "ac:chat", "2000-0", "from", "a", "to", "all", "text", "m2", "ts", 2)
    src.call("SET", "ac:cursor:desktop/p/s1", "1000-0")
    assert transfer.import_(src_url, dst, tmp_path / "bk")["equal"] is True
    rows = {r["text"]: r["id"] for r in _stream(dst, "ac:chat")}
    assert dst.call("GET", "ac:cursor:desktop/p/s1") == rows["m1"]  # same message, its id in this hub


def test_rerun_does_not_resurrect_entries_trimmed_locally(src, src_url, dst, tmp_path):
    for i in range(1, 6):
        src.call("XADD", "ac:chat", f"{i}-0", "from", "a", "to", "all", "text", f"m{i}", "ts", i)
    transfer.import_(src_url, dst, tmp_path / "bk")
    dst.call("XADD", "ac:chat", "MAXLEN", "~", 3, "*", "from", "b", "to", "all", "text", "local", "ts", 9)
    transfer.import_(src_url, dst, tmp_path / "bk")
    assert [r["text"] for r in _stream(dst, "ac:chat")] == ["m4", "m5", "local"]


def test_newer_local_session_and_stage_are_not_regressed(src, src_url, dst, tmp_path):
    sessions._touch(src, "desktop/p/s1", 100.0, status="working")
    src.call("HSET", f"ac:stage:{K}", "text", "old stage", "by", "a", "ts", 1)
    sessions._touch(dst, "desktop/p/s1", 500.0, status="standby")
    journal.set_stage(dst, K, "new stage", "b", host="laptop")
    assert transfer.import_(src_url, dst, tmp_path / "bk")["equal"] is True
    assert sessions.get(dst, "desktop/p/s1")["status"] == "standby"
    assert journal.get_stage(dst, K)["text"] == "new stage"


def test_legacy_todos_become_ops_plain_ids_and_two_hubs_agree(src, src_url, tmp_path):
    _seed(src)
    hubs = [config.connect(f"sqlite://{tmp_path}/{n}/hub.db") for n in ("a", "b")]
    try:
        for h in hubs:
            assert transfer.import_(src_url, h, tmp_path / "bk")["equal"] is True
        views = [{t["id"]: (t["status"], t["gid"]) for t in journal.todos(h, K, include_done=True)} for h in hubs]
        ops = [sorted(op["gid"] for op in todo_log.read(h, K)) for h in hubs]
    finally:
        for h in hubs:
            h.close()
    assert views[0] == views[1] and ops[0] == ops[1]
    gid = f"legacy:ac:todos:{K}"
    assert views[0]["T1"] == ("open", f"{gid}:T1")  # R11: no collision, the plain id stays
    assert views[0]["T2"] == ("done", f"{gid}:T2")
    assert views[0]["T3"][0] == "open"
    assert f"{gid}:T2:done" in ops[0]


def test_done_with_empty_ref_written_after_upgrade_resolves_to_the_imported_add(src, src_url, dst, tmp_path):
    """The source's ref="" done (lc 11) must order against a reopen made on this hub (lc 5): done wins.
    Unresolved, only the imported done (lc 0) would count and the reopen would win."""
    _legacy_todo(src, "T1", "legacy open")
    src.call("SET", f"ac:todo-seq:{K}", 1)
    transfer.import_(src_url, dst, tmp_path / "bk")
    add_gid = f"legacy:ac:todos:{K}:T1"
    todo_log.append(dst, K, {"gid": "laptop:r5", "lc": 5, "host": "laptop", "op": "reopen", "tid": "T1",
                             "ref": add_gid, "text": "legacy open", "by": "laptop/p/r", "ts": 4})
    src.call("SET", "ac:clock", 10)
    assert journal.done_todo(src, K, "T1", "desktop/p/closer") is True  # Task 2 code: an op with ref=""
    assert [(op["ref"], op["lc"]) for op in todo_log.read(src, K)] == [("", "11")]
    transfer.import_(src_url, dst, tmp_path / "bk")
    items = journal.todos(dst, K, include_done=True)
    assert [(t["id"], t["status"], t["done_by"]) for t in items] == [("T1", "done", "desktop/p/closer")]


def test_empty_ref_reopen_supersedes_an_imported_done_like_on_the_source(src, src_url, dst, tmp_path):
    _legacy_todo(src, "T1", "legacy open")
    _legacy_todo(src, "T2", "legacy done", status="done", done_by="old", done_ts=2.0)
    src.call("SET", f"ac:todo-seq:{K}", 2)
    transfer.import_(src_url, dst, tmp_path / "bk")  # T2 arrives as add + done (lc 0)
    todo_log.append(src, K, {"gid": "desktop:r1", "lc": 99, "host": "desktop", "op": "reopen", "tid": "T2",
                             "ref": "", "text": "legacy done", "by": "desktop/p/b", "ts": 3})
    todo_log.append(src, K, {"gid": "desktop:o1", "lc": 98, "host": "desktop", "op": "done", "tid": "T9",
                             "ref": "", "text": "?", "by": "x", "ts": 3})  # orphan: nothing to close
    source_view = journal.apply_todo_ops(src, K)
    assert transfer.import_(src_url, dst, tmp_path / "bk")["equal"] is True
    dest_view = {t["id"]: t for t in journal.todos(dst, K, include_done=True)}
    assert set(dest_view) == set(source_view) == {"T1", "T2"}
    for tid in source_view:
        assert dest_view[tid]["status"] == source_view[tid]["status"]
    assert dest_view["T2"]["status"] == "open"


def test_cli_export_and_import_print_counts_and_equal(src, src_url, dst_url, tmp_path, monkeypatch, capsys):
    _seed(src)
    configured = tmp_path / "configured" / "hub.db"
    monkeypatch.setenv("AGENT_COORD_URL", f"sqlite://{configured}")
    assert cli.main(["export", "--from", src_url, "--to", str(tmp_path / "e")]) == 0
    out = capsys.readouterr().out
    assert "chat: 2" in out and "agent-coord-backup-" in out
    assert cli.main(["import", "--from", src_url, "--to", dst_url, "--backup-dir", str(tmp_path / "i")]) == 0
    out = capsys.readouterr().out
    assert "chat: 2 -> 2" in out and "equal: yes" in out
    assert db_path(dst_url).exists() and not configured.exists()  # R12: never the configured hub


def test_cli_import_exits_1_when_counts_differ(src, src_url, dst_url, tmp_path, monkeypatch, capsys):
    _seed(src)
    real = transfer.verify

    def short(c, keys):
        counts = real(c, keys)
        counts["chat"] -= 1
        return counts

    monkeypatch.setattr(transfer, "verify", short)
    assert cli.main(["import", "--from", src_url, "--to", dst_url, "--backup-dir", str(tmp_path / "i")]) == 1
    assert "equal: no" in capsys.readouterr().out


def test_cli_import_without_to_is_a_usage_error(src_url, dst_url, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", dst_url)
    assert cli.main(["import", "--from", src_url, "--backup-dir", str(tmp_path / "i")]) == 1
    assert "--to" in capsys.readouterr().err
    assert not db_path(dst_url).exists() and not (tmp_path / "i").exists()


def test_cli_export_does_not_need_the_configured_hub(src, src_url, tmp_path, monkeypatch, capsys):
    _seed(src)
    bad = tmp_path / "config.toml"
    bad.write_text("url = [broken")
    monkeypatch.setattr(config, "DEFAULT_CONFIG", bad)
    monkeypatch.delenv("AGENT_COORD_URL", raising=False)
    assert cli.main(["export", "--from", src_url, "--to", str(tmp_path / "e")]) == 0
    assert "chat: 2" in capsys.readouterr().out


def test_cli_import_interrupted_exits_1_and_a_rerun_finishes(src, src_url, dst_url, tmp_path, monkeypatch, capsys):
    _seed(src)
    real = transfer_write.copy_stream
    calls = []

    def stop_midway(c, key, entries, source=""):
        calls.append(key)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(c, key, entries, source)

    monkeypatch.setattr(transfer_write, "copy_stream", stop_midway)
    args = ["import", "--from", src_url, "--to", dst_url, "--backup-dir", str(tmp_path / "i")]
    assert cli.main(args) == 1
    assert "interrupted; re-run to finish" in capsys.readouterr().err
    monkeypatch.setattr(transfer_write, "copy_stream", real)
    assert cli.main(args) == 0
    assert "equal: yes" in capsys.readouterr().out


class NoRunId(Client):
    """A Redis destination whose INFO does not show a run_id."""

    def call(self, *args, timeout=None):
        if str(args[0]).upper() == "INFO":
            return "# Server\r\nredis_version:7.0.0\r\n"
        return super().call(*args, timeout=timeout)


def test_same_hub_guard_fails_closed_without_run_id(src, src_url, tmp_path):
    _seed(src)
    before = _dump(src)
    dst = NoRunId(src_url)  # the source itself, unrecognisable without run_id
    try:
        with pytest.raises(transfer.ImportRefused, match="run_id"):
            transfer.import_(src_url, dst, tmp_path / "bk")
    finally:
        dst.close()
    assert _dump(src) == before and not (tmp_path / "bk").exists()


def test_watermark_is_per_source(src, src_url, dst, tmp_path):
    """A second, different source with older ids is still imported (the first source's mark is its own)."""
    for i in range(5, 10):
        src.call("XADD", "ac:chat", f"{i}-0", "from", "a", "to", "all", "text", f"a{i}", "gid", f"a:{i}", "lc", 1)
    transfer.import_(src_url, dst, tmp_path / "bk")
    other_url = src_url.rsplit("/", 1)[0] + "/4"
    other = Client(other_url)
    try:
        for i in range(1, 4):
            other.call("XADD", "ac:chat", f"{i}-0", "from", "b", "to", "all", "text", f"b{i}", "gid", f"b:{i}",
                       "lc", 1)
        assert transfer.import_(other_url, dst, tmp_path / "bk")["equal"] is True
    finally:
        other.close()
    assert {r["text"] for r in _stream(dst, "ac:chat")} == {f"a{i}" for i in range(5, 10)} | {"b1", "b2", "b3"}


def test_lists_and_sets_stay_in_the_backup_and_do_not_break_equal(src, src_url, dst, tmp_path):
    _seed(src)
    src.call("RPUSH", "ac:oddlist", "x", "y")
    src.call("SADD", "ac:oddset", "z")
    res = transfer.import_(src_url, dst, tmp_path / "bk")
    assert res["equal"] is True and sorted(res["skipped"]) == ["ac:oddlist", "ac:oddset"]
    data = json.loads(open(res["backup"]).read())
    assert {e["key"]: e["value"] for e in data["keys"] if e["type"] in ("list", "set")} == \
           {"ac:oddlist": ["x", "y"], "ac:oddset": ["z"]}


def test_failed_destination_backup_leaves_no_partial_file(src, src_url, dst, tmp_path, monkeypatch):
    _seed(src)
    chat.send(dst, "laptop/p/s", "all", "x", origin_host="laptop")
    dst.close()
    real = sqlite3.connect

    class Broken:
        def __init__(self, conn):
            self.conn = conn

        def backup(self, _other):
            raise sqlite3.OperationalError("disk I/O error")

        def close(self):
            self.conn.close()

    monkeypatch.setattr(transfer.sqlite3, "connect", lambda *a, **k: Broken(real(*a, **k)))
    with pytest.raises(transfer.ImportRefused):
        transfer.import_(src_url, dst, tmp_path / "bk")
    monkeypatch.setattr(transfer.sqlite3, "connect", real)
    assert not list((tmp_path / "bk").glob("*.backup"))
    assert len(_stream(dst, "ac:chat")) == 1


def test_an_import_of_a_synced_hub_copies_none_of_its_hub_local_keys(src, src_url, dst, tmp_path):
    from agent_coord.hubkeys import HUB_LOCAL
    _seed(src)
    local = {"ac:gidx:ac:chat": ("legacy:ac:chat:1000-0", "1000-0"), "ac:gidx-pos": ("ac:chat", "1000-0"),
             "ac:sync-state:b": ("last_ok", "1"), "ac:sync:b": ("ac:chat", "1000-0")}
    for key, (field, value) in local.items():
        src.call("HSET", key, field, value)
    transfer.import_(src_url, dst, tmp_path / "bk")
    keys = dst.call("SCAN", "0", "MATCH", "ac:*", "COUNT", 10000)[1]
    assert not [k for k in keys if k.startswith(HUB_LOCAL) and not k.startswith("ac:import-mark:")]  # its own
    assert all(transfer_write.category(k, "hash") == "local" for k in local)
