import os
import sqlite3
import stat
import subprocess
import sys
import time

import pytest

from agent_coord import config
from agent_coord.config import connect
from agent_coord import sqlite_hub
from agent_coord.resp import Client, HubUnavailable, RedisError
from agent_coord.sqlite_hub import SqliteClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Every command and option agent-coord sends, plus the edge cases its callers rely on.
SCRIPT = [
    ("PING",),
    ("SET", "k", "v"), ("GET", "k"), ("GET", "missing"),
    ("SET", "k", "v2", "NX"), ("GET", "k"), ("SET", "n1", 1, "NX"), ("SET", "e", 1, "NX", "EX", 100),
    ("SET", "k", 5), ("INCR", "k"), ("INCR", "fresh"), ("SET", "s", "abc"), ("INCR", "s"),
    ("INCRBY", "k", 40), ("INCRBY", "k", -2), ("INCRBY", "newc", 7), ("INCRBY", "s", 1), ("INCRBY", "k", "x"),
    ("SET", "e2", 3, "EX", 100), ("INCRBY", "e2", 2), ("EXISTS", "e2"),
    ("SET", "f", 1.5), ("GET", "f"),
    ("EXISTS", "n1"), ("EXISTS", "n1", "e", "missing"), ("DEL", "k", "missing"), ("DEL", "nothing"),
    ("HSET", "h", "a", 1, "b", 2), ("HSET", "h", "a", 3, "c", 4), ("HGET", "h", "a"), ("HGET", "h", "zz"),
    ("HGET", "nope", "a"), ("HGETALL", "h"), ("HGETALL", "nope"), ("HSET", "h", "a"),
    ("GET", "h"), ("HGETALL", "s"), ("HGET", "s", "a"), ("HSET", "s", "a", 1), ("INCR", "h"),
    ("HSET", "hd", "a", 1, "b", 2), ("HDEL", "hd", "a", "a", "zz"), ("HGETALL", "hd"), ("HDEL", "nope", "a"),
    ("HDEL", "hd", "b"), ("EXISTS", "hd"), ("HDEL", "s", "a"),
    ("HMGET", "h", "a", "zz", "c"), ("HMGET", "nope", "a"), ("HMGET", "s", "a"), ("HLEN", "h"), ("HLEN", "nope"),
    ("HLEN", "s"),
    ("ZADD", "z", 3, "c", 1, "a", 2, "b"), ("ZADD", "z", 1, "a"), ("ZADD", "z", 5, "a"), ("ZADD", "z", 2, "bb"),
    ("ZRANGE", "z", 0, -1), ("ZRANGE", "z", 1, 1), ("ZRANGE", "z", -2, -1), ("ZRANGE", "z", 5, 10),
    ("ZRANGE", "nope", 0, -1), ("ZCARD", "z"), ("ZREM", "z", "a", "nope"), ("ZRANGE", "z", 0, -1),
    ("ZCARD", "nope"), ("ZADD", "z", "x", "m"), ("ZRANGE", "h", 0, -1),
    ("XADD", "st", "1-1", "f", "v"), ("XADD", "st", "1-2", "f", "v", "g", "w"), ("XADD", "st", "2-0", "a", "b"),
    ("XADD", "st", "1-0", "x", "y"), ("XADD", "st", "2-0", "x", "y"),
    ("XADD", "st", "MAXLEN", "~", 1000, "3-*", "a", "b"), ("XADD", "st", "3-*", "a", "ă"),
    ("XLEN", "st"), ("XLEN", "nope"),
    ("XRANGE", "st", "-", "+"), ("XRANGE", "st", "-", "+", "COUNT", 2), ("XRANGE", "st", "(1-1", "+"),
    ("XRANGE", "st", "1", "1"), ("XRANGE", "st", "(2-0", "+", "COUNT", 1), ("XRANGE", "nope", "-", "+"),
    ("XREVRANGE", "st", "+", "-", "COUNT", 1), ("XREVRANGE", "st", "+", "-"), ("XREVRANGE", "st", "2", "-"),
    ("XREVRANGE", "nope", "+", "-", "COUNT", 1), ("XRANGE", "h", "-", "+"), ("XADD", "h", "*", "a", "b"),
    ("XREAD", "COUNT", 10, "STREAMS", "st", "1-2"), ("XREAD", "COUNT", 1, "STREAMS", "st", "0-0"),
    ("XREAD", "STREAMS", "st", "nope", "0-0", "0-0"), ("XREAD", "STREAMS", "st", "3-1"),
    ("XREAD", "COUNT", 10, "BLOCK", 100, "STREAMS", "st", "3-1"),
    ("XADD", "st2", "5-0", "a", "b"), ("XREAD", "COUNT", 100, "STREAMS", "st", "st2", "3-0", "0-0"),
    ("LRANGE", "nope", 0, -1), ("LRANGE", "h", 0, -1),
    ("SET", "h", "now-a-string"), ("HGET", "h", "a"), ("GET", "h"),
    ("DEL", "st"), ("XLEN", "st"), ("EXISTS", "st"), ("XADD", "st", "1-0", "again", "1"), ("XLEN", "st"),
    ("GET",), ("SET", "k"), ("SET", "k", "v", "BOGUS"), ("SET", "k", "v", "EX", "soon"), ("XRANGE", "st", "bad", "+"),
    ("XREAD", "STREAMS", "st"),
]


def _run(c, script):
    out = []
    for args in script:
        try:
            out.append(c.call(*args))
        except RedisError as e:
            out.append(("error", str(e).split()[0]))  # the error code: ERR / WRONGTYPE
    return out


def test_replies_match_redis(redis_server, tmp_path):
    r = Client(redis_server)
    r.call("FLUSHALL")
    s = SqliteClient(f"sqlite://{tmp_path}/hub.db")
    try:
        got, want = _run(s, SCRIPT), _run(r, SCRIPT)
    finally:
        r.close()
        s.close()
    for args, g, w in zip(SCRIPT, got, want):
        assert g == w, args


def test_scan_match_and_generated_ids(client):
    c = client  # flushed (Redis) or a fresh file (SQLite)
    for k in ("ac:cursor:a", "ac:cursor:b/c", "ac:other", "ac:cursorx"):
        c.call("SET", k, "1-0")
    c.call("HSET", "ac:cursor:h", "f", "v")
    keys, cursor = [], "0"
    while True:
        cursor, batch = c.call("SCAN", cursor, "MATCH", "ac:cursor:*", "COUNT", 2)
        keys += batch
        if cursor == "0":
            break
    assert sorted(set(keys)) == ["ac:cursor:a", "ac:cursor:b/c", "ac:cursor:h"]
    before = int(time.time() * 1000)
    first = c.call("XADD", "s", "MAXLEN", "~", 10, "*", "a", "1")
    second = c.call("XADD", "s", "MAXLEN", "~", 10, "*", "a", "2")
    ms, seq = (int(x) for x in first.split("-"))
    assert before - 5 <= ms <= int(time.time() * 1000) + 5 and seq >= 0
    assert tuple(int(x) for x in second.split("-")) > (ms, seq)
    c.close()


def test_info_shape(client):
    assert isinstance(client.call("INFO", "server"), str)  # flushed (Redis) or a fresh file (SQLite)
    client.close()


@pytest.mark.redis_only
def test_config_shape_doctor_reads_on_redis(client):
    """doctor asks CONFIG GET appendonly of a Redis hub only; the SQLite hub has no CONFIG (R32)."""
    reply = client.call("CONFIG", "GET", "appendonly")
    assert reply[0] == "appendonly" and reply[1] in ("yes", "no")
    client.close()


def test_sqlite_hub_has_no_config_command(tmp_path):
    c = connect(f"sqlite://{tmp_path}/hub.db")
    with pytest.raises(RedisError):
        c.call("CONFIG", "GET", "appendonly")
    c.close()


def test_set_ex_expires(client):
    c = client  # flushed (Redis) or a fresh file (SQLite)
    assert c.call("SET", "t", 1, "NX", "EX", 1) == "OK"
    assert c.call("SET", "t", 1, "NX", "EX", 1) is None
    time.sleep(1.2)
    assert c.call("GET", "t") is None and c.call("EXISTS", "t") == 0
    assert c.call("SET", "t", 1, "NX", "EX", 1) == "OK"
    c.close()


def test_maxlen_trims(client):
    c = client  # flushed (Redis) or a fresh file (SQLite)
    for i in range(300):
        c.call("XADD", "s", "MAXLEN", "~", 10, "*", "i", i)
    assert 10 <= c.call("XLEN", "s") < 300
    [[_id, fields]] = c.call("XREVRANGE", "s", "+", "-", "COUNT", 1)
    assert fields == ["i", "299"]
    c.close()


def test_unknown_command(tmp_path):
    c = SqliteClient(f"sqlite://{tmp_path}/hub.db")
    with pytest.raises(RedisError) as e:
        c.call("FLUSHALL")
    assert str(e.value) == "unknown command"


def _xadd_later(url, delay):
    """Another process XADDs after `delay` s and prints the wall time right after its XADD returned."""
    code = ("import sys, time; sys.path.insert(0, %r); from agent_coord.config import connect;"
            "c = connect(%r); c.call('PING'); time.sleep(%r); c.call('XADD', 'ac:chat', '*', 'text', 'hi');"
            "print(time.time(), flush=True)") % (ROOT, url, delay)
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)


def test_xread_block_wakes_on_other_process_write(client, hub_url):
    c = client  # flushed (Redis) or a fresh file (SQLite)
    c.call("XADD", "ac:chat", "*", "text", "old")
    [[last, _]] = c.call("XREVRANGE", "ac:chat", "+", "-", "COUNT", 1)
    p = _xadd_later(hub_url, 0.6)
    reply = c.call("XREAD", "COUNT", 100, "BLOCK", 2000, "STREAMS", "ac:chat", last, timeout=4)
    woke = time.time()
    written = float(p.communicate(timeout=5)[0])
    [[stream, [[_id, fields]]]] = reply
    assert stream == "ac:chat" and fields == ["text", "hi"]
    assert woke - written < 0.35  # target 0.25 s (POLL is 0.1 s); 0.1 s slack for CI noise
    c.close()


def test_xread_block_times_out(client):
    c = client  # flushed (Redis) or a fresh file (SQLite)
    t = time.monotonic()
    assert c.call("XREAD", "COUNT", 1, "BLOCK", 300, "STREAMS", "ac:chat", "0-0", timeout=3) is None
    assert 0.25 <= time.monotonic() - t < 1.0
    c.close()


def test_concurrent_writers_never_locked(tmp_path):
    url = f"sqlite://{tmp_path}/fresh/hub.db"  # both processes also race to create the file and schema
    code = ("import sys; sys.path.insert(0, %r); from agent_coord.config import connect\n"
            "c = connect(%r, timeout=0.5)\n"  # the hooks' timeout (dispatch.HOOK_TIMEOUT)
            "for i in range(300):\n"
            "    c.call('INCR', 'n'); c.call('XADD', 's', 'MAXLEN', '~', 1000, '*', 'i', i)\n"
            "    c.call('HSET', 'h', sys.argv[1] + str(i), i)\n") % (ROOT, url)
    procs = [subprocess.Popen([sys.executable, "-c", code, tag], stderr=subprocess.PIPE, text=True)
             for tag in ("a", "b")]
    errors = [p.communicate(timeout=60)[1] for p in procs]
    assert [p.returncode for p in procs] == [0, 0], errors
    c = connect(url)
    assert c.call("GET", "n") == "600" and c.call("XLEN", "s") == 600
    assert len(c.call("HGETALL", "h")) == 1200
    c.close()


def test_parent_directory_created(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    c = connect(config.DEFAULT_URL)
    assert c.call("PING") == "PONG"
    c.close()
    assert (tmp_path / ".local" / "share" / "agent-coord" / "hub.db").is_file()
    deep = tmp_path / "a" / "b" / "c" / "hub.db"
    c = connect(f"sqlite://{deep}")
    c.call("SET", "x", 1)
    c.close()
    assert deep.is_file()


def test_reopens_after_close(client):
    c = client  # flushed (Redis) or a fresh file (SQLite)
    c.call("SET", "k", "v")
    c.close()
    assert c.call("GET", "k") == "v"
    c.close()


def test_connect_picks_backend_by_scheme():
    assert isinstance(connect("redis://127.0.0.1:1/0"), Client)
    assert isinstance(connect("sqlite:///tmp/x.db"), SqliteClient)
    with pytest.raises(ValueError):
        connect("mysql://x")
    assert config.DEFAULT_URL == "sqlite:///~/.local/share/agent-coord/hub.db"


def test_non_hub_sqlite_errors_are_not_hub_down(tmp_path, monkeypatch):
    """Lock/IO/corruption -> HubUnavailable; any other sqlite3 error is a bug and surfaces as itself."""
    def broken(db, now, args):
        raise sqlite3.IntegrityError("constraint failed")
    monkeypatch.setitem(sqlite_hub.COMMANDS, "GET", (broken, 1, 1, False))
    c = SqliteClient(f"sqlite://{tmp_path}/hub.db")
    with pytest.raises(sqlite3.IntegrityError):
        c.call("GET", "k")
    assert c.call("PING") == "PONG"  # the transaction was rolled back; the client still works
    c.close()
    (tmp_path / "junk.db").write_bytes(b"not a sqlite database at all" * 100)
    with pytest.raises(HubUnavailable):
        SqliteClient(f"sqlite://{tmp_path}/junk.db").call("PING")


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_hub_file_private(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    path = home / "hub.db"
    path.write_bytes(b"")
    path.chmod(0o644)  # an existing, too-open hub file is tightened on open
    c = SqliteClient("sqlite:///~/hub.db")
    c.call("SET", "k", "secret chat")  # a write creates -wal and -shm
    files = [path, home / "hub.db-wal", home / "hub.db-shm"]
    assert all(f.exists() for f in files)
    assert [_mode(f) for f in files] == [0o600] * 3
    assert _mode(home) == 0o755  # a directory agent-coord did not create keeps its mode
    c.close()
    default_dir = home / ".local" / "share" / "agent-coord"
    default_dir.mkdir(parents=True)
    default_dir.chmod(0o755)
    c = SqliteClient(config.DEFAULT_URL)
    c.call("SET", "k", "v")
    assert _mode(default_dir) == 0o700 and _mode(default_dir / "hub.db") == 0o600  # the default dir is ours
    c.close()
    fresh = tmp_path / "new" / "dir" / "hub.db"
    c = SqliteClient(f"sqlite://{fresh}")
    c.call("SET", "k", "v")
    assert _mode(fresh) == 0o600 and _mode(fresh.parent) == 0o700  # created by agent-coord in this call
    c.close()
