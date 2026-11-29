"""Todos as an operation log (ac:todo-ops:<key>) and the pure function that turns it into the todo view.

Each op: {gid, lc, host, op: add|done|reopen, tid, ref, text, by, ts}. `ref` is the gid of the `add` a
done/reopen applies to ("" for a todo that predates the log, matched by tid). The view is a function of the
SET of ops: duplicates (same gid) count once and arrival order never matters.
"""
from agent_coord import clock
from agent_coord.streams import parse_entries

FIELDS = ("gid", "lc", "host", "op", "tid", "ref", "text", "by", "ts")
OPS = ("add", "done", "reopen")
LEGACY = "legacy:ac:"  # a real gid is "<host>:<12 hex>", so no real gid starts with this


def legacy_gid(key, item_id):
    """The gid an import gives an entry from before global ids: its source key and id, the same on every hub."""
    return f"legacy:{key}:{item_id}"


def is_imported(gid):
    return str(gid).startswith(LEGACY)


def stream(key):
    return f"ac:todo-ops:{key}"


def append(c, key, op):
    """XADD one op (no MAXLEN: the log is the source of truth and is never trimmed)."""
    flat = []
    for f in FIELDS:
        flat += [f, op.get(f, "")]
    return c.call("XADD", stream(key), "*", *flat)


def read(c, key):
    return parse_entries(c.call("XRANGE", stream(key), "-", "+"))


def seq_number(tid):
    """n of `T<n>` or `T<n>-<host>` (0 if it is not that shape)."""
    head = str(tid).partition("-")[0]
    return int(head[1:]) if head[:1] == "T" and head[1:].isdigit() else 0


def _as_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def _order(op):
    """The total order that decides every conflict: (lc, host), then gid so equal versions stay deterministic."""
    return clock.as_lc(op.get("lc")), op.get("host") or "", op.get("gid") or ""


def _unique(ops):
    seen = {}
    for op in ops:
        if op.get("op") not in OPS or not op.get("tid"):
            continue
        g = op.get("gid") or f"{op.get('host', '')}:{op.get('lc', '')}:{op.get('op')}:{op.get('tid')}"
        seen.setdefault(g, dict(op, gid=g))
    return sorted(seen.values(), key=_order)


def _names(adds, legacy):
    """tid for each add gid (ruling R9): a T<n> claimed by one add stays T<n>; when different adds claim it,
    EVERY one becomes T<n>-<host>, the same on every hub, so a plain id never silently moves to another todo.
    A todo from before the log (legacy view entry) has no host and keeps its id; the adds beside it get suffixes."""
    claims = {}
    for op in adds:
        claims.setdefault(op["tid"], []).append(op)
    taken, names = set(legacy) | set(claims), {}
    for tid in sorted(claims):
        if len(claims[tid]) == 1 and tid not in legacy:
            names[claims[tid][0]["gid"]] = tid
            continue
        for op in claims[tid]:
            name = f"{tid}-{'legacy' if is_imported(op['gid']) else op.get('host') or 'unknown'}"
            if name in taken:
                name = f"{name}-{op['gid'].rpartition(':')[2]}"
            taken.add(name)
            names[op["gid"]] = name
    return names


def _state(base, winner):
    item = {k: v for k, v in base.items() if k not in ("done_by", "done_ts")}
    if winner["op"] == "done":
        item.update(status="done", done_by=winner.get("by", ""), done_ts=_as_number(winner.get("ts")))
    elif winner["op"] in ("add", "reopen"):
        item["status"] = "open"
    return item


def materialize(ops, legacy=None):
    """{tid: item} from the ops; `legacy` = view entries that predate the log ({tid: item}, kept as their base).
    The state of a todo is its op with the greatest (lc, host)."""
    ops = _unique(ops)
    adds = [op for op in ops if op["op"] == "add"]
    imported = {op["tid"]: op["gid"] for op in adds if is_imported(op["gid"])}
    # R6: the import turned legacy view entries into adds; such an add replaces the entry it came from.
    legacy = {tid: item for tid, item in (legacy or {}).items() if tid not in imported}
    names = _names(adds, legacy)
    changes = {}
    for op in ops:
        if op["op"] == "add":
            continue
        target = op.get("ref") or ""
        if not target:  # written before the import, against a legacy entry: matched by its id
            target = "legacy:" + op["tid"] if op["tid"] in legacy else imported.get(op["tid"], "")
        changes.setdefault(target, []).append(op)
    view = {}
    for tid, item in legacy.items():
        winner = max(changes.get("legacy:" + tid, []), key=_order, default=None)
        view[tid] = _state(item, winner) if winner else dict(item)
    for op in adds:
        base = {"text": op.get("text", ""), "by": op.get("by", ""), "ts": _as_number(op.get("ts")), "status": "open",
                "gid": op["gid"]}
        winner = max([op, *changes.get(op["gid"], [])], key=_order)
        view[names[op["gid"]]] = _state(base, winner)
    return view
