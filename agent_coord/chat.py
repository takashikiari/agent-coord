"""Addressed chat on a Redis Stream with per-session unread cursors."""
import math
import time
import unicodedata

from agent_coord import clock, identity
from agent_coord.i18n import t
from agent_coord.streams import id_gt, id_key, parse_entries

CHAT_STREAM = "ac:chat"
MAXLEN = 10000
FIRST_SEEN_WINDOW = 86400


def stable_name(identity):
    return "/".join(identity.split("/")[:2])


def addressed_to(to, identity):
    to = to.rstrip("/")
    return to == "all" or to == identity or identity.startswith(to + "/")


def send(c, from_id, to, text, kind="msg", now=None, origin_host=None):
    ts = time.time() if now is None else now
    origin = origin_host if origin_host is not None else identity.local_host()
    return c.call(
        "XADD", CHAT_STREAM, "MAXLEN", "~", MAXLEN, "*",
        "from", from_id, "to", to, "text", text, "origin_host", origin,
        "kind", kind, "ts", ts, "gid", clock.gid(origin), "lc", clock.tick(c),
    )


def _cursor_keys(identity):
    return "ac:cursor:" + identity, "ac:cursor:" + stable_name(identity)


def seed_cursor(c, identity, now=None):
    now = time.time() if now is None else now
    own_key, stable_key = _cursor_keys(identity)
    start = c.call("GET", stable_key) or "%d-0" % int((now - FIRST_SEEN_WINDOW) * 1000)
    return c.call("SET", own_key, start, "NX") == "OK"


def _sent_at(m):
    try:
        ts = float(m.get("ts"))
    except (TypeError, ValueError):
        ts = None
    return ts if ts is not None and math.isfinite(ts) else id_key(m["id"])[0] / 1000  # else: when the hub stored it


def time_key(m):
    """Display order (R31): send time, stream id breaking ties. A sync appends a peer's older messages after
    newer local ones, so stream order is arrival order, not send order. Cursors stay on stream ids."""
    return _sent_at(m), id_key(m["id"])


def by_time(entries):
    return sorted(entries, key=time_key)


def by_id(entries):
    return sorted(entries, key=lambda m: id_key(m["id"]))


def ack_after_page(msgs, shown, last):
    """R34: a page is the first `shown` of by_id(msgs) (shown sorted by time_key), so the cursor moves to the
    page's newest stream id — the scan tail `last` when every message fitted. Each page moves it forward."""
    if shown >= len(msgs) and last:
        return last
    return by_id(msgs)[shown - 1]["id"] if shown else None


def unread(c, identity, now=None, count=1000):
    now = time.time() if now is None else now
    own_key, stable_key = _cursor_keys(identity)
    cursor = c.call("GET", own_key) or c.call("GET", stable_key)
    start = "(" + cursor if cursor else "%d" % int((now - FIRST_SEEN_WINDOW) * 1000)
    entries = parse_entries(c.call("XRANGE", CHAT_STREAM, start, "+", "COUNT", count))
    last = entries[-1]["id"] if entries else cursor
    mine = [m for m in entries if m.get("kind") != "v1" and m.get("from") != identity and addressed_to(m.get("to", ""), identity)]
    return by_time(mine), last


def _advance(c, key, last_id):
    current = c.call("GET", key)
    if current and not id_gt(last_id, current):
        return False
    c.call("SET", key, last_id)
    return True


def ack(c, identity, last_id):
    if not last_id:
        return False
    own_key, stable_key = _cursor_keys(identity)
    moved = _advance(c, own_key, last_id)
    _advance(c, stable_key, last_id)
    return moved


def inbox(c, identity, last=20):
    raw = parse_entries(c.call("XREVRANGE", CHAT_STREAM, "+", "-", "COUNT", 2000))
    mine = [m for m in raw if m.get("from") == identity or addressed_to(m.get("to", ""), identity)]
    return by_time(mine)[-last:] if last > 0 else []


def _safe(value):
    """Make a field single-line and free of control chars (anti-forgery, anti-ANSI)."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for ch in text:
        if ch == "\n":
            out.append(" ⏎ ")
        elif unicodedata.category(ch).startswith("C") or unicodedata.category(ch) in ("Zl", "Zp"):
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def format_msg(m):
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(m.get("ts", 0))))
    except (ValueError, OverflowError, OSError):
        stamp = _safe(m.get("ts"))
    line = f"[{stamp}] {_safe(m.get('from'))} -> {_safe(m.get('to'))}: {_safe(m.get('text'))}"
    origin = m.get("origin_host", "")
    if m.get("kind") == "v1" and origin == "":
        return "(v1) " + line
    claimed = (m.get("from") or "").split("/")[0]
    if origin and claimed != origin:
        line += "  " + t("origin", host=_safe(origin))
    return line
