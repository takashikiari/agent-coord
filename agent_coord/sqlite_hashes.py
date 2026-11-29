"""SQLite hub hash commands: HSET, HGET, HGETALL, HDEL (same replies as Redis through resp.Client)."""
from agent_coord.sqlite_commands import field_pairs, check, create, drop


def hset(db, now, args):
    key, pairs = args[0], field_pairs(args[1:], "hset")
    if not check(db, key, now, "hash"):
        create(db, key, "hash")
    added = 0
    for field, value in pairs:
        added += db.execute("SELECT 1 FROM hashes WHERE key = ? AND field = ?", (key, field)).fetchone() is None
        db.execute("INSERT INTO hashes (key, field, value) VALUES (?, ?, ?) "
                   "ON CONFLICT (key, field) DO UPDATE SET value = excluded.value", (key, field, value))
    return added


def hget(db, now, args):
    if not check(db, args[0], now, "hash"):
        return None
    row = db.execute("SELECT value FROM hashes WHERE key = ? AND field = ?", (args[0], args[1])).fetchone()
    return row[0] if row else None


def hgetall(db, now, args):
    if not check(db, args[0], now, "hash"):
        return []
    rows = db.execute("SELECT field, value FROM hashes WHERE key = ? ORDER BY rowid", (args[0],))
    return [x for row in rows for x in row]  # insertion order, like a small Redis hash


def hdel(db, now, args):
    key = args[0]
    if not check(db, key, now, "hash"):
        return 0
    removed = sum(db.execute("DELETE FROM hashes WHERE key = ? AND field = ?", (key, f)).rowcount
                  for f in dict.fromkeys(args[1:]))
    if db.execute("SELECT 1 FROM hashes WHERE key = ? LIMIT 1", (key,)).fetchone() is None:
        drop(db, key)  # Redis deletes a hash when it becomes empty
    return removed


def hmget(db, now, args):
    if not check(db, args[0], now, "hash"):
        return [None] * len(args[1:])
    found = dict(db.execute(f"SELECT field, value FROM hashes WHERE key = ? AND field IN "
                            f"({', '.join('?' * len(args[1:]))})", args).fetchall())
    return [found.get(f) for f in args[1:]]


def hlen(db, now, args):
    if not check(db, args[0], now, "hash"):
        return 0
    return db.execute("SELECT COUNT(*) FROM hashes WHERE key = ?", (args[0],)).fetchone()[0]
