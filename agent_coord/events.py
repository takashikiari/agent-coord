"""Event stream (ac:events): register/status/task/tool/commit events for live tracking."""
import time

from agent_coord import clock
from agent_coord.chat import _safe
from agent_coord.streams import parse_entries

EVENTS_STREAM = "ac:events"
MAXLEN = 20000


def emit(c, type_, identity, old="", new="", reason="", now=None):
    ts = time.time() if now is None else now
    return c.call(
        "XADD", EVENTS_STREAM, "MAXLEN", "~", MAXLEN, "*",
        "type", type_, "identity", identity, "old", old, "new", new,
        "reason", reason, "ts", ts, "gid", clock.gid(), "lc", clock.tick(c),
    )


def read(c, after="0-0", count=100):
    return parse_entries(c.call("XRANGE", EVENTS_STREAM, "(" + after if after != "0-0" else "-", "+", "COUNT", count))


def recent(c, last=30, identity=None):
    """Newest `last` events (optionally for one identity), oldest first."""
    raw = parse_entries(c.call("XREVRANGE", EVENTS_STREAM, "+", "-", "COUNT", 2000 if identity else last))
    rows = [e for e in raw if not identity or e.get("identity") == identity][:last]
    return list(reversed(rows))


def format_event(e):
    try:
        when = time.strftime("%m-%d %H:%M:%S", time.localtime(float(e.get("ts"))))
    except (TypeError, ValueError, OverflowError, OSError):
        when = "?"
    kind, old, new = e.get("type", "?"), e.get("old") or "", e.get("new") or ""
    change = f"{old} → {new}" if kind == "status" else (f"{old} {new}".strip() if kind == "commit" else new)
    reason = e.get("reason") or ""
    line = f"[{when}] {e.get('identity', '?')} {kind}: {change}" + (f" ({reason})" if reason and kind != "commit" else "")
    return _safe(line)
