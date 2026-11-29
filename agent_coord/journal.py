"""Per-project journal on the hub: changelog stream, current stage, open todos."""
import json
import time

from agent_coord import clock, hublock, identity, todo_log
from agent_coord.streams import parse_entries

MAXLEN = 5000
TEXT_MAX = 500
SEEN_TTL = 30 * 86400
KINDS = ("commit", "decision", "note", "stage", "todo", "done")


def _k(prefix, key):
    return f"ac:{prefix}:{key}"


def _now(now):
    return time.time() if now is None else now


def clip(text):
    t = str(text if text is not None else "").strip()
    return t if len(t) <= TEXT_MAX else t[:TEXT_MAX - 1] + "…"


def _host(host):
    return identity.local_host() if host is None else host


def add(c, key, kind, text, by, ref="", now=None, host=None, gid=None):
    if kind not in KINDS:
        raise ValueError(f"unknown journal kind {kind!r}; expected one of {', '.join(KINDS)}")
    host = _host(host)
    return c.call("XADD", _k("journal", key), "MAXLEN", "~", MAXLEN, "*",
                  "kind", kind, "text", clip(text), "by", by, "ref", ref, "ts", _now(now),
                  "host", host, "gid", gid or clock.gid(host), "lc", clock.tick(c))


def merge_stage(c, key, text, by, ts, lc, host):
    """Store a stage version only if (lc, host) beats the stored one (missing lc = 0); never by wall time.
    Also feeds lc to the clock so the next local write is newer. True if stored."""
    clock.observe(c, lc)
    with hublock.held(c, "stage:" + key):
        cur = get_stage(c, key)
        if cur and not clock.newer(lc, host, cur.get("lc"), cur.get("host")):
            return False
        c.call("HSET", _k("stage", key), "text", clip(text), "by", by, "ts", ts, "host", host,
               "lc", clock.as_lc(lc))
    return True


def set_stage(c, key, text, by, now=None, host=None):
    now, host = _now(now), _host(host)
    merge_stage(c, key, text, by, now, clock.tick(c), host)
    add(c, key, "stage", text, by, now=now, host=host)


def get_stage(c, key):
    flat = c.call("HGETALL", _k("stage", key)) or []
    return dict(zip(flat[0::2], flat[1::2]))


def _norm_tid(tid):
    """'t41' -> 'T41', 't41-BOX' -> 'T41-box' (hosts are lowercase)."""
    head, sep, tail = str(tid).strip().partition("-")
    return head.upper() + sep + tail.lower()


def _load(raw):
    try:
        item = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return item if isinstance(item, dict) else None


class Ambiguous(tuple):
    """done_todo result when several todos answer to the id (R9): the candidates; falsy, nothing was changed."""

    def __bool__(self):
        return False


def _view(c, key):
    flat = c.call("HGETALL", _k("todos", key)) or []
    return {tid: item for tid, item in ((t, _load(r)) for t, r in zip(flat[0::2], flat[1::2])) if item is not None}


def _heal_old_done(c, key, stored, ops):
    """R29: a v2.7.3 client closes a todo by rewriting its view entry only. A stored done entry whose add is in the
    log but no done/reopen op names it gets a synthesized done op (logged, so sync carries it). Returns new ops."""
    adds = {op.get("gid") for op in ops if op.get("op") == "add"}
    decided = {op.get("ref") or op.get("tid") for op in ops if op.get("op") in ("done", "reopen")}
    new = []
    for tid, item in sorted(stored.items()):
        gid = item.get("gid")
        if item.get("status") != "done" or gid not in adds or gid in decided or tid in decided:
            continue
        op = _op(c, "done", tid, item.get("text", ""), item.get("done_by") or item.get("by", ""),
                 item.get("done_ts") or item.get("ts", ""), ref=gid)
        todo_log.append(c, key, op)
        new.append(op)
    return new


def _rebuild(c, key):
    """Write the view from the op log. Caller holds the todos lock."""
    stored = _view(c, key)
    legacy = {tid: item for tid, item in stored.items() if not item.get("gid")}
    ops = todo_log.read(c, key)
    clock.observe(c, max((clock.as_lc(op.get("lc")) for op in ops), default=0))  # later local ops win
    ops += _heal_old_done(c, key, stored, ops)
    adds = [op.get("tid") for op in ops if op.get("op") == "add"]
    clock.raise_to(c, _k("todo-seq", key), max(map(todo_log.seq_number, adds), default=0))  # R10
    view = todo_log.materialize(ops, legacy)
    pairs = []
    for tid, item in view.items():
        pairs += [tid, json.dumps(item, ensure_ascii=False)]
    if pairs:
        c.call("HSET", _k("todos", key), *pairs)
    stale = [tid for tid in stored if tid not in view]  # renamed by R9, or a legacy entry an import replaced
    if stale:
        c.call("HDEL", _k("todos", key), *stale)
    return view


def apply_todo_ops(c, key):
    """Rebuild ac:todos:<key> (the materialized view) from ac:todo-ops:<key>; returns {tid: item}."""
    with hublock.held(c, "todos:" + key):
        return _rebuild(c, key)


def _op(c, op, tid, text, by, now, ref=""):
    host = clock.host()
    return {"gid": clock.gid(host), "lc": clock.tick(c), "host": host, "op": op, "tid": tid, "ref": ref,
            "text": clip(text), "by": by, "ts": now}


def add_todo(c, key, text, by, now=None):
    now = _now(now)
    with hublock.held(c, "todos:" + key):
        op = _op(c, "add", f"T{c.call('INCR', _k('todo-seq', key))}", text, by, now)
        todo_log.append(c, key, op)
        view = _rebuild(c, key)
    tid = next(t for t, item in view.items() if item.get("gid") == op["gid"])
    add(c, key, "todo", text, by, ref=tid, now=now)
    return tid


def done_todo(c, key, tid, by, now=None):
    """True if closed; False if unknown or already done; Ambiguous(candidates) if several todos answer to tid."""
    tid, now = _norm_tid(tid), _now(now)
    with hublock.held(c, "todos:" + key):
        view = _view(c, key)
        # R33a: an id that names a todo itself wins; only an id naming none but prefixing several is ambiguous
        found = [tid] if tid in view else sorted(t for t in view if t.startswith(tid + "-"))
        if len(found) > 1:
            return Ambiguous(dict(view[t], id=t) for t in found)
        tid = found[0] if found else tid
        item = view.get(tid)
        if not item or item.get("status") == "done":
            return False
        todo_log.append(c, key, _op(c, "done", tid, item.get("text", ""), by, now, ref=item.get("gid", "")))
        _rebuild(c, key)
    add(c, key, "done", item.get("text", ""), by, ref=tid, now=now)
    return True


def _sort_key(tid):
    return todo_log.seq_number(tid), tid.partition("-")[2]


def todos(c, key, include_done=False):
    flat = c.call("HGETALL", _k("todos", key)) or []
    out = []
    for tid, raw in zip(flat[0::2], flat[1::2]):
        item = _load(raw)
        if item is None:
            continue
        if include_done or item.get("status") == "open":
            item["id"] = tid
            out.append(item)
    out.sort(key=lambda t: _sort_key(t["id"]), reverse=True)
    return out


def open_todos(c, key, limit=None):
    items = todos(c, key)
    return items[:limit] if limit else items


def recent(c, key, limit=5):
    return parse_entries(c.call("XREVRANGE", _k("journal", key), "+", "-", "COUNT", limit))


def record_commit(c, key, sha, subject, by, now=None):
    if c.call("SET", f"ac:journal-seen:{key}:{sha}", 1, "NX", "EX", SEEN_TTL) != "OK":
        return False
    add(c, key, "commit", subject, by, ref=sha, now=now, gid=commit_gid(key, sha))
    return True


def commit_gid(key, sha):
    """The same on every machine (R17): a commit recorded on two hubs is one entry after a sync."""
    return f"commit:{key}:{sha}"
