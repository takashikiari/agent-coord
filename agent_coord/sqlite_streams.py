"""SQLite hub stream commands: XADD, XLEN, XRANGE, XREVRANGE and one non-blocking XREAD pass.

Stream ids are "<ms>-<seq>" exactly like Redis; entries keep their field/value pairs in order.
"""
import json
import re

from agent_coord.resp import RedisError
from agent_coord.sqlite_commands import NOT_INT, check, create, to_int

MAX = 2 ** 63 - 1  # SQLite integers are signed 64-bit; time-based ids never get near it
ID_RE = re.compile(r"(\d+)(?:-(\d+))?")
BAD_ID = "ERR Invalid stream ID specified as stream command argument"


def _parse(s, missing_seq=0):
    m = ID_RE.fullmatch(s)
    if not m or int(m.group(1)) > MAX or (m.group(2) and int(m.group(2)) > MAX):
        raise RedisError(BAD_ID)
    return int(m.group(1)), int(m.group(2)) if m.group(2) is not None else missing_seq


def _bound(s, start):
    """A range bound: '-', '+', '<ms>[-<seq>]' or '(' for exclusive, as an inclusive (ms, seq)."""
    if s in ("-", "+"):
        return (0, 0) if s == "-" else (MAX, MAX)
    exclusive = s.startswith("(")
    ms, seq = _parse(s[1:] if exclusive else s, 0 if start else MAX)
    if not exclusive:
        return ms, seq
    if start:
        return (ms, seq + 1) if seq < MAX else (ms + 1, 0)
    return (ms, seq - 1) if seq > 0 else (ms - 1, MAX)


def fmt(ms, seq):
    return f"{ms}-{seq}"


def _entries(rows):
    return [[fmt(ms, seq), json.loads(fields)] for ms, seq, fields in rows]


def _top(db, key):
    row = db.execute("SELECT ms, seq FROM stream_tops WHERE key = ?", (key,)).fetchone()
    return tuple(row) if row else (0, 0)


def _new_id(spec, top, now):
    if spec == "*":
        ms = int(now * 1000)
        return (ms, 0) if ms > top[0] else (top[0], top[1] + 1)
    if spec.endswith("-*"):
        ms = _parse(spec[:-2])[0]
        new = (ms, 0) if ms > top[0] else (ms, top[1] + 1)
    else:
        if "-" not in spec:
            raise RedisError(BAD_ID)
        new = _parse(spec)
    if new == (0, 0):
        raise RedisError("ERR The ID specified in XADD must be greater than 0-0")
    if new <= top:
        raise RedisError("ERR The ID specified in XADD is equal or smaller than the target stream top item")
    return new


def xadd(db, now, args):
    key, rest, maxlen = args[0], args[1:], None
    if rest and rest[0].upper() == "MAXLEN":
        rest = rest[1:]
        if rest and rest[0] in ("~", "="):
            rest = rest[1:]
        if not rest:
            raise RedisError("ERR syntax error")
        maxlen, rest = to_int(rest[0]), rest[1:]
        if maxlen < 0:
            raise RedisError("ERR The MAXLEN argument must be >= 0.")
    if len(rest) < 3 or len(rest) % 2 == 0:
        raise RedisError("ERR wrong number of arguments for 'xadd' command")
    exists = check(db, key, now, "stream")
    ms, seq = _new_id(rest[0], _top(db, key), now)
    if not exists:
        create(db, key, "stream")
    db.execute("INSERT INTO streams (key, ms, seq, fields) VALUES (?, ?, ?, ?)",
               (key, ms, seq, json.dumps(rest[1:], ensure_ascii=False)))
    db.execute("INSERT INTO stream_tops (key, ms, seq) VALUES (?, ?, ?) "
               "ON CONFLICT (key) DO UPDATE SET ms = excluded.ms, seq = excluded.seq", (key, ms, seq))
    if maxlen is not None:
        extra = xlen(db, now, [key]) - maxlen
        if extra > 0:  # "~" allows keeping more; trimming exactly to MAXLEN is within that contract
            db.execute("DELETE FROM streams WHERE rowid IN "
                       "(SELECT rowid FROM streams WHERE key = ? ORDER BY ms, seq LIMIT ?)", (key, extra))
    return fmt(ms, seq)


def xlen(db, now, args):
    if not check(db, args[0], now, "stream"):
        return 0
    return db.execute("SELECT count(*) FROM streams WHERE key = ?", (args[0],)).fetchone()[0]


def _count(opts):
    if not opts:
        return -1
    if len(opts) != 2 or opts[0].upper() != "COUNT":
        raise RedisError("ERR syntax error")
    return to_int(opts[1])


def _range(db, now, key, lo, hi, count, order):
    if not check(db, key, now, "stream") or lo > hi or count == 0:
        return []
    rows = db.execute(
        "SELECT ms, seq, fields FROM streams WHERE key = ? AND (ms, seq) >= (?, ?) AND (ms, seq) <= (?, ?) "
        f"ORDER BY ms {order}, seq {order} LIMIT ?", (key, *lo, *hi, count if count > 0 else -1))
    return _entries(rows)


def xrange(db, now, args):
    lo, hi = _bound(args[1], True), _bound(args[2], False)
    return _range(db, now, args[0], lo, hi, _count(args[3:]), "ASC")


def xrevrange(db, now, args):
    hi, lo = _bound(args[1], False), _bound(args[2], True)
    return _range(db, now, args[0], lo, hi, _count(args[3:]), "DESC")


def parse_xread(args):
    """XREAD [COUNT n] [BLOCK ms] STREAMS k... id... -> (count, block_ms or None, [(key, (ms, seq))])."""
    count, block, i = -1, None, 0
    while i < len(args) and args[i].upper() != "STREAMS":
        name = args[i].upper()
        if name not in ("COUNT", "BLOCK") or i + 1 >= len(args):
            raise RedisError("ERR syntax error")
        value = to_int(args[i + 1], "ERR timeout is not an integer or out of range" if name == "BLOCK" else NOT_INT)
        if name == "BLOCK" and value < 0:
            raise RedisError("ERR timeout is negative")
        count, block = (value, block) if name == "COUNT" else (count, value)
        i += 2
    rest = args[i + 1:]
    if i >= len(args) or not rest or len(rest) % 2:
        raise RedisError("ERR Unbalanced 'xread' list of streams: for each stream key an ID or '$' must be "
                         "specified." if i < len(args) else "ERR syntax error")
    half = len(rest) // 2
    return count, block, [(k, _parse(s)) for k, s in zip(rest[:half], rest[half:])]


def read_once(db, now, count, streams):
    """One XREAD pass: [[key, entries], ...] for streams with entries after their id, or None."""
    out = []
    for key, after in streams:
        lo = (after[0], after[1] + 1) if after[1] < MAX else (after[0] + 1, 0)
        entries = _range(db, now, key, lo, (MAX, MAX), count if count > 0 else -1, "ASC")
        if entries:
            out.append([key, entries])
    return out or None
