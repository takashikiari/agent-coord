"""Read-only snapshot of a hub's ac:* keys, in small paced batches, so the old hub keeps serving its sessions.

Only the commands in READ_COMMANDS ever reach the source: Reader refuses anything else before sending it.
"""
import hashlib
import time
from urllib.parse import urlparse

BATCH = 500
PAUSE = 0.02  # seconds between batches
TIMEOUT = 5.0  # seconds, for every single read
READ_COMMANDS = frozenset({"SCAN", "TYPE", "GET", "PTTL", "HGETALL", "ZRANGE", "XRANGE", "LRANGE", "SMEMBERS",
                           "INFO"})


class Reader:
    """The source hub, read-only: every call is a read command with its own timeout."""

    def __init__(self, client):
        self.client = client
        self._calls = 0

    def call(self, *args):
        name = str(args[0]).upper()
        if name not in READ_COMMANDS:
            raise PermissionError(f"refusing to send {name} to the source hub (read-only)")
        self._calls += 1
        if self._calls % BATCH == 0:
            rest()
        return self.client.call(*args, timeout=TIMEOUT)


def rest():
    if PAUSE:
        time.sleep(PAUSE)


def keys(r):
    found, cursor = set(), "0"
    while True:
        cursor, page = r.call("SCAN", cursor, "MATCH", "ac:*", "COUNT", BATCH)
        found.update(page)
        rest()
        if str(cursor) == "0":
            return sorted(found)


def _stream(r, key):
    out, start = [], "-"
    while True:
        page = r.call("XRANGE", key, start, "+", "COUNT", BATCH)
        out += [[entry_id, list(flat)] for entry_id, flat in page]
        rest()
        if len(page) < BATCH:
            return out
        start = "(" + page[-1][0]


def _ranged(r, cmd, key, *extra):
    out, start = [], 0
    while True:
        page = r.call(cmd, key, start, start + BATCH - 1, *extra) or []
        out += page
        rest()
        if len(page) < BATCH * (2 if extra else 1):
            return out
        start += BATCH


def _zset(r, key):
    flat = _ranged(r, "ZRANGE", key, "WITHSCORES")
    return [[m, float(s)] for m, s in zip(flat[0::2], flat[1::2])]


def _hash(r, key):
    flat = r.call("HGETALL", key) or []
    return dict(zip(flat[0::2], flat[1::2]))


READERS = {"string": lambda r, k: r.call("GET", k), "hash": _hash, "zset": _zset, "stream": _stream,
           "list": lambda r, k: _ranged(r, "LRANGE", k), "set": lambda r, k: sorted(r.call("SMEMBERS", k))}


def dump_key(r, key):
    """{key, type, value, ttl_ms} or None when the key vanished meanwhile (expired between SCAN and TYPE)."""
    kind = r.call("TYPE", key)
    if kind not in READERS:
        return None
    ttl = r.call("PTTL", key) if kind == "string" else -1
    return {"key": key, "type": kind, "value": READERS[kind](r, key), "ttl_ms": ttl if ttl > 0 else None}


def source_id(client):
    """A stable name for the source hub: a hash of scheme://host:port/db (no password), the same after a
    Redis restart (a run_id would change and lose the import watermarks)."""
    u = urlparse(getattr(client, "url", "") or "")
    where = f"{u.scheme}://{u.hostname or ''}:{u.port or ''}{u.path or ''}"
    return hashlib.sha256(where.encode("utf-8")).hexdigest()[:12]


def snapshot(client):
    """Every ac:* key of the hub, as plain JSON-ready data."""
    r = Reader(client)
    entries = [e for e in (dump_key(r, k) for k in keys(r)) if e is not None]
    return {"format": "agent-coord-backup", "version": 1, "exported_at": time.time(), "source": source_id(client),
            "keys": entries}
