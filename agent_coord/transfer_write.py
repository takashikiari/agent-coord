"""Write a hub snapshot into the destination hub without duplicates and without moving anything back.

Streams keep their source ids when they can and are deduplicated by gid (legacy entries get a deterministic
one); stage, sessions, cursors and counters only move forward; legacy todos become add (+ done) ops (R6).
"""
import bisect
import json

from agent_coord import clock, journal, todo_log
from agent_coord.hubkeys import HUB_LOCAL
from agent_coord.resp import RedisError
from agent_coord.streams import id_key
from agent_coord.streams import id_gt, parse_entries

MARK = "ac:import-mark:"  # <source>:<stream>: the last source id imported (entries trimmed here stay gone)
LOCAL = HUB_LOCAL  # state of one hub only (hubkeys): never imported
STREAMS = {"ac:chat": "chat", "ac:events": "events", "ac:journal:": "journal", "ac:todo-ops:": "todo_ops"}
PAGE = 500
BACKUP_ONLY = ("list", "set")  # agent-coord never makes them: kept in the backup, not imported or counted


KEYED = {"ac:todos:": ("todos", "hash"), "ac:stage:": ("stages", "hash"), "ac:session:": ("sessions", "hash"),
         "ac:cursor:": ("cursors", "string")}


def category(key, kind):
    """What a key holds: local (never copied), a known family, a stream, or other (copied by its type)."""
    if key.startswith(LOCAL):
        return "local"
    if kind in BACKUP_ONLY:
        return "backup_only"
    if kind == "stream":
        for prefix, name in STREAMS.items():
            if key == prefix or (prefix.endswith(":") and key.startswith(prefix)):
                return name
        return "stream"
    for prefix, (name, want) in KEYED.items():
        if key.startswith(prefix) and kind == want:
            return name
    return "other"


def entry_gid(key, entry_id, flat):
    fields = dict(zip(flat[0::2], flat[1::2]))
    return fields.get("gid") or todo_log.legacy_gid(key, entry_id)


def todo_gid(project_key, tid, item):
    return item.get("gid") or todo_log.legacy_gid("ac:todos:" + project_key, tid)


def todo_items(value):
    out = {}
    for tid, raw in value.items():
        try:
            item = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(item, dict):
            out[tid] = item
    return out


def dest_stream(c, key):
    """{gid: dest id} of every entry the destination holds in `key`."""
    out, start = {}, "-"
    while True:
        page = c.call("XRANGE", key, start, "+", "COUNT", PAGE)
        for e in parse_entries(page):
            out.setdefault(e.get("gid") or todo_log.legacy_gid(key, e["id"]), e["id"])
        if len(page) < PAGE:
            return out
        start = "(" + page[-1][0]


def _xadd(c, key, entry_id, flat):
    try:
        return c.call("XADD", key, entry_id, *flat)  # the source id, so cursors and positions stay valid
    except RedisError:
        return c.call("XADD", key, "*", *flat)  # the destination is already past it: a new id here


def copy_stream(c, key, entries, source=""):
    """Copy entries missing here; returns [(source id, dest id)] for every source entry present here."""
    mark_key = f"{MARK}{source}:{key}"
    present, mark = dest_stream(c, key), c.call("GET", mark_key)
    pairs, lc = [], 0
    for n, (entry_id, flat) in enumerate(entries, 1):
        gid = entry_gid(key, entry_id, flat)
        lc = max(lc, clock.as_lc(dict(zip(flat[0::2], flat[1::2])).get("lc")))
        if gid not in present:
            if mark and not id_gt(entry_id, mark):
                continue  # imported by an earlier run, trimmed here since: do not bring it back
            extra = [] if "gid" in flat[0::2] else ["gid", gid] + ([] if "lc" in flat[0::2] else ["lc", 0])
            present[gid] = _xadd(c, key, entry_id, list(flat) + extra)
        pairs.append((entry_id, present[gid]))
        if n % PAGE == 0:
            c.call("SET", mark_key, entry_id)
    if entries and (not mark or id_gt(entries[-1][0], mark)):
        c.call("SET", mark_key, entries[-1][0])
    clock.observe(c, lc)
    return pairs


def translate(cursor, pairs):
    """A source chat cursor as an id of this hub: just after the last message it had already read."""
    if not pairs:
        return cursor
    try:
        at = bisect.bisect_right([id_key(s) for s, _d in pairs], id_key(cursor))
    except ValueError:
        return None
    if at:
        return pairs[at - 1][1]
    return cursor if id_gt(pairs[0][1], cursor) else None


def _forward_id(c, key, value):
    current = c.call("GET", key)
    if value is not None and (not current or id_gt(value, current)):
        c.call("SET", key, value)


def legacy_ops(project_key, items):
    """R6: add (+ done) ops for view entries from before the op log, with gid/lc derived from the source."""
    def s(v):
        return "" if v is None else v
    for tid, item in items.items():
        if item.get("gid"):
            continue
        add = {"gid": todo_gid(project_key, tid, item), "lc": 0, "host": "", "op": "add", "tid": tid, "ref": "",
               "text": s(item.get("text")), "by": s(item.get("by")), "ts": s(item.get("ts"))}
        yield add
        if item.get("status") == "done":
            yield dict(add, gid=add["gid"] + ":done", op="done", ref=add["gid"], by=s(item.get("done_by")),
                       ts=s(item.get("done_ts")))


def _todos(c, project_key, items):
    have = {op.get("gid") for op in todo_log.read(c, project_key)}
    for op in legacy_ops(project_key, items):
        if op["gid"] not in have:
            todo_log.append(c, project_key, op)


def merge_session(c, key, fields):
    """Store a session hash only if its last_seen is newer than the stored one. True if stored."""
    def seen(f):
        try:
            return float(f.get("last_seen"))
        except (TypeError, ValueError):
            return float("-inf")
    flat = c.call("HGETALL", key) or []
    here = dict(zip(flat[0::2], flat[1::2]))
    if here and seen(fields) <= seen(here):
        return False
    pairs = [x for kv in fields.items() for x in kv]
    if pairs:
        c.call("HSET", key, *pairs)
    return True


def _string(c, key, value, ttl_ms):
    if key == clock.CLOCK_KEY:
        clock.observe(c, value)
    elif key.startswith(("ac:todo-seq:", "ac:migrated:")):
        clock.raise_to(c, key, value)
    elif ttl_ms:
        c.call("SET", key, value, "NX", "EX", max(1, -(-int(ttl_ms) // 1000)))
    else:
        c.call("SET", key, value, "NX")


def _other(c, e, written):
    key, kind, value = e["key"], e["type"], e["value"]
    if kind == "string":
        _string(c, key, value, e.get("ttl_ms"))
    elif kind == "hash" and value and not c.call("EXISTS", key):
        c.call("HSET", key, *[x for kv in value.items() for x in kv])
    elif kind == "zset":
        here = set(c.call("ZRANGE", key, 0, -1) or [])
        for member, score in value:
            if member not in here or member in written:
                c.call("ZADD", key, score, member)


def apply(c, keys, source=""):
    """Write the snapshot's keys (from the hub named `source`) into hub `c`. Returns the backup-only keys."""
    by_cat = {}
    for e in keys:
        by_cat.setdefault(category(e["key"], e["type"]), []).append(e)
    streams = [e for name in (*STREAMS.values(), "stream") for e in by_cat.get(name, [])]
    pairs = {e["key"]: copy_stream(c, e["key"], e["value"], source) for e in streams}
    projects = {e["key"][len("ac:todo-ops:"):] for e in by_cat.get("todo_ops", [])}
    for e in by_cat.get("todos", []):
        project_key = e["key"][len("ac:todos:"):]
        projects.add(project_key)
        _todos(c, project_key, todo_items(e["value"]))
    for project_key in sorted(projects):
        journal.apply_todo_ops(c, project_key)
    for e in by_cat.get("stages", []):
        f = e["value"]
        journal.merge_stage(c, e["key"][len("ac:stage:"):], f.get("text", ""), f.get("by", ""), f.get("ts", ""),
                            f.get("lc"), f.get("host", ""))
    written = {e["key"][len("ac:session:"):] for e in by_cat.get("sessions", []) if merge_session(c, e["key"], e["value"])}
    for e in by_cat.get("cursors", []):
        _forward_id(c, e["key"], translate(e["value"], pairs.get("ac:chat", [])))
    for e in by_cat.get("other", []):
        _other(c, e, written)
    return [e["key"] for e in by_cat.get("backup_only", [])]
