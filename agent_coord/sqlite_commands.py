"""SQLite hub keyspace and the non-stream commands (strings, sorted sets, SCAN, server info).

Every handler takes (db, now, args) with `args` already turned into str, runs inside the
transaction the client opened, and returns exactly what Redis would return through resp.Client.
"""
import re
import sqlite3

from agent_coord.resp import RedisError

WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"
NOT_INT = "ERR value is not an integer or out of range"
INT_RE = re.compile(r"-?(0|[1-9][0-9]*)")
INT64 = 2 ** 63
VALUE_TABLES = {"string": "strings", "hash": "hashes", "zset": "zsets", "stream": "streams"}


def to_int(s, error=NOT_INT):
    if not INT_RE.fullmatch(s) or not -INT64 <= int(s) < INT64:
        raise RedisError(error)
    return int(s)


def key_type(db, key, now):
    """The type of a live key (expired keys are invisible), or None."""
    row = db.execute("SELECT type FROM keys WHERE key = ? AND (expires IS NULL OR expires > ?)",
                     (key, now)).fetchone()
    return row[0] if row else None


def check(db, key, now, want):
    """True if `key` holds a `want`, False if it is missing; WRONGTYPE otherwise."""
    t = key_type(db, key, now)
    if t is not None and t != want:
        raise RedisError(WRONGTYPE)
    return t is not None


def create(db, key, kind, expires=None):
    db.execute("INSERT INTO keys (key, type, expires) VALUES (?, ?, ?) "
               "ON CONFLICT (key) DO UPDATE SET type = excluded.type, expires = excluded.expires",
               (key, kind, expires))


def drop(db, key):
    """Delete a key of any type; True if it existed."""
    row = db.execute("SELECT type FROM keys WHERE key = ?", (key,)).fetchone()
    if row is None:
        return False
    db.execute(f"DELETE FROM {VALUE_TABLES[row[0]]} WHERE key = ?", (key,))
    if row[0] == "stream":
        db.execute("DELETE FROM stream_tops WHERE key = ?", (key,))
    db.execute("DELETE FROM keys WHERE key = ?", (key,))
    return True


def purge_expired(db, now):
    for (key,) in db.execute("SELECT key FROM keys WHERE expires IS NOT NULL AND expires <= ?",
                             (now,)).fetchall():
        drop(db, key)


def get(db, now, args):
    if not check(db, args[0], now, "string"):
        return None
    return db.execute("SELECT value FROM strings WHERE key = ?", (args[0],)).fetchone()[0]


def set_(db, now, args):
    key, value, opts = args[0], args[1], [a.upper() for a in args[2:]]
    nx, expires, i = False, None, 0
    while i < len(opts):
        if opts[i] == "NX":
            nx = True
        elif opts[i] == "EX" and i + 1 < len(opts):
            seconds = to_int(args[3 + i])
            if seconds <= 0:
                raise RedisError("ERR invalid expire time in 'set' command")
            expires, i = now + seconds, i + 1
        else:
            raise RedisError("ERR syntax error")
        i += 1
    if nx and key_type(db, key, now) is not None:
        return None
    drop(db, key)
    create(db, key, "string", expires)
    db.execute("INSERT INTO strings (key, value) VALUES (?, ?)", (key, value))
    return "OK"


def del_(db, now, args):
    return sum(drop(db, k) for k in args)


def exists(db, now, args):
    return sum(key_type(db, k, now) is not None for k in args)


def incrby(db, now, args):
    key, step = args[0], to_int(args[1])
    old = 0
    if check(db, key, now, "string"):
        old = to_int(db.execute("SELECT value FROM strings WHERE key = ?", (key,)).fetchone()[0])
    else:
        create(db, key, "string")
    value = old + step
    if not -INT64 <= value < INT64:
        raise RedisError("ERR increment or decrement would overflow")
    db.execute("INSERT INTO strings (key, value) VALUES (?, ?) "
               "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, str(value)))
    return value


def incr(db, now, args):
    return incrby(db, now, [args[0], "1"])


def field_pairs(args, name):
    if len(args) % 2:
        raise RedisError(f"ERR wrong number of arguments for '{name}' command")
    return list(zip(args[0::2], args[1::2]))


def _score(s):
    try:
        score = float(s)
    except ValueError:
        score = float("nan")
    if score != score:
        raise RedisError("ERR value is not a valid float")
    return score


def zadd(db, now, args):
    key, pairs = args[0], field_pairs(args[1:], "zadd")
    scored = [(_score(s), m) for s, m in pairs]
    if not check(db, key, now, "zset"):
        create(db, key, "zset")
    added = 0
    for score, member in scored:
        added += db.execute("SELECT 1 FROM zsets WHERE key = ? AND member = ?", (key, member)).fetchone() is None
        db.execute("INSERT INTO zsets (key, member, score) VALUES (?, ?, ?) "
                   "ON CONFLICT (key, member) DO UPDATE SET score = excluded.score", (key, member, score))
    return added


def _card(db, key):
    return db.execute("SELECT count(*) FROM zsets WHERE key = ?", (key,)).fetchone()[0]


def zrange(db, now, args):
    key, start, stop = args[0], to_int(args[1]), to_int(args[2])
    if len(args) > 3:
        raise RedisError("ERR syntax error")
    if not check(db, key, now, "zset"):
        return []
    n = _card(db, key)
    start, stop = start + n if start < 0 else start, stop + n if stop < 0 else stop
    start, stop = max(start, 0), min(stop, n - 1)
    if start > stop:
        return []
    rows = db.execute("SELECT member FROM zsets WHERE key = ? ORDER BY score, member LIMIT ? OFFSET ?",
                      (key, stop - start + 1, start))
    return [r[0] for r in rows]


def zrem(db, now, args):
    key = args[0]
    if not check(db, key, now, "zset"):
        return 0
    removed = sum(db.execute("DELETE FROM zsets WHERE key = ? AND member = ?", (key, m)).rowcount
                  for m in dict.fromkeys(args[1:]))
    if _card(db, key) == 0:
        drop(db, key)  # Redis deletes a sorted set when it becomes empty
    return removed


def zcard(db, now, args):
    return _card(db, args[0]) if check(db, args[0], now, "zset") else 0


def lrange(db, now, args):
    to_int(args[1]), to_int(args[2])
    if key_type(db, args[0], now) is not None:
        raise RedisError(WRONGTYPE)  # this hub never creates lists: any existing key is another type
    return []


def scan(db, now, args):
    cursor, pattern, count = to_int(args[0], "ERR invalid cursor"), "*", 10
    opts = args[1:]
    if len(opts) % 2:
        raise RedisError("ERR syntax error")
    for name, value in zip(opts[0::2], opts[1::2]):
        if name.upper() == "MATCH":
            pattern = value
        elif name.upper() == "COUNT" and to_int(value) >= 1:
            count = int(value)
        else:
            raise RedisError("ERR syntax error")
    rows = db.execute("SELECT id, key, key GLOB ? FROM keys WHERE id > ? AND (expires IS NULL OR expires > ?) "
                      "ORDER BY id LIMIT ?", (pattern, cursor, now, count)).fetchall()
    nxt = rows[-1][0] if len(rows) == count else 0
    return [str(nxt), [k for _id, k, hit in rows if hit]]


def ping(db, now, args):
    return "PONG"


def info(db, now, args):
    return f"# Server\r\nhub_backend:sqlite\r\nsqlite_version:{sqlite3.sqlite_version}\r\n"


