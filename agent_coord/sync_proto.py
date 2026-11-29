"""What two hubs exchange (spec §5): the replicated set, message shapes, validation, and reading the local side.

Replicated: ac:chat, ac:events, ac:journal:<key>, ac:todo-ops:<key> (streams, deduped by gid), ac:stage:<key>
(the newer (lc, host) wins), ac:session:<identity> + ac:sessions only from the machine the identity names.
Everything else is local to one hub and never leaves it: cursors, heartbeat, clock, locks, watermarks, import
marks, migration marks, journal-seen marks, gid indexes, sync state, and the derived todo view/sequence (rebuilt from the op log).
"""
import re

from agent_coord import chat, events, identity, journal, sessions, todo_log
from agent_coord.hubkeys import HUB_LOCAL
from agent_coord.resp import RedisError
from agent_coord.streams import parse_entries

PAGE = 500
HAVE_CHUNK = 1000  # gids per "have" message
MAX_FIELDS = 64
MAX_VALUE = 200_000  # characters per field value
FIELD_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
RESERVED = frozenset({"id"})  # readers put the stream id under "id": a field of that name could fake it
STAGE_FIELDS = ("text", "by", "ts", "host", "lc")
FIXED_STREAMS = {chat.CHAT_STREAM: chat.MAXLEN, events.EVENTS_STREAM: events.MAXLEN}
JOURNAL, TODO_OPS, STAGE, SESSION = "ac:journal:", "ac:todo-ops:", "ac:stage:", "ac:session:"
NEVER = HUB_LOCAL + ("ac:cursor:", "ac:clock", "ac:migrated:", "ac:journal-seen:", "ac:todos:",
                     "ac:todo-seq:")  # documented above; checked again in stream_maxlen


def project_key(key):
    """True for a key that can name a project (printable, no whitespace, bounded)."""
    return isinstance(key, str) and 0 < len(key) <= 300 and key.isprintable() and not any(ch.isspace() for ch in key)


def stream_maxlen(name):
    """(True, MAXLEN or None) for a replicated stream name, (False, None) for anything else."""
    if not isinstance(name, str) or name.startswith(NEVER):
        return False, None
    if name in FIXED_STREAMS:
        return True, FIXED_STREAMS[name]
    if name.startswith(JOURNAL) and project_key(name[len(JOURNAL):]):
        return True, journal.MAXLEN
    if name.startswith(TODO_OPS) and project_key(name[len(TODO_OPS):]):
        return True, None  # the op log is never trimmed
    return False, None


def todo_project(stream):
    return stream[len(TODO_OPS):] if stream.startswith(TODO_OPS) else None


def clean_fields(fields, allowed=None):
    """A peer's field map as {str: str}, or None if it is not one (wrong types, too many, too long)."""
    if not isinstance(fields, dict) or len(fields) > MAX_FIELDS:
        return None
    out = {}
    for k, v in fields.items():
        if not (isinstance(k, str) and FIELD_NAME.fullmatch(k) and isinstance(v, str) and len(v) <= MAX_VALUE):
            return None
        if k in RESERVED:
            return None
        if allowed is None or k in allowed:
            out[k] = v
    return out


def valid_gid(gid):
    return isinstance(gid, str) and 0 < len(gid) <= 400 and gid.isprintable()  # commit:<key ≤300>:<sha>


def entry_gid(stream, entry_id, fields):
    """The entry's global id; one written before gids existed gets the same legacy gid an import gives it."""
    return fields.get("gid") or todo_log.legacy_gid(stream, entry_id)


def owner(ident):
    """The machine a session identity belongs to, or None if it is not an identity."""
    if not isinstance(ident, str) or len(ident) > 300:
        return None
    try:
        return identity.parse(ident).machine
    except ValueError:
        return None


def _scan(c, pattern):
    found, cursor = set(), "0"
    while True:
        cursor, page = c.call("SCAN", cursor, "MATCH", pattern, "COUNT", PAGE)
        found.update(page or [])
        if str(cursor) == "0":
            return sorted(found)


def local_streams(c):
    names = [*FIXED_STREAMS, *_scan(c, JOURNAL + "*"), *_scan(c, TODO_OPS + "*")]
    return [n for n in names if stream_maxlen(n)[0]]


def read_after(c, stream, after):
    """[(id, {field: value})] of the entries after id `after` (all of them when None). [] if not a stream."""
    out, start = [], "(" + after if after else "-"
    try:
        while True:
            page = c.call("XRANGE", stream, start, "+", "COUNT", PAGE) or []
            out += [(e.pop("id"), e) for e in parse_entries(page)]
            if len(page) < PAGE:
                return out
            start = "(" + page[-1][0]
    except RedisError:  # WRONGTYPE: a key of that name that is not a stream
        return []


def _hash(c, key):
    try:
        flat = c.call("HGETALL", key) or []
    except RedisError:
        return {}
    return dict(zip(flat[0::2], flat[1::2]))


def local_stages(c):
    """[(project key, stage fields)] of every stage on this hub."""
    out = []
    for key in _scan(c, STAGE + "*"):
        project, fields = key[len(STAGE):], _hash(c, key)
        if project_key(project) and fields:
            out.append((project, {f: fields[f] for f in STAGE_FIELDS if f in fields}))
    return out


def local_sessions(c, host, now):
    """[(identity, fields)] of this machine's own sessions still worth keeping (not past the purge age)."""
    out = []
    for ident in c.call("ZRANGE", sessions.SESSIONS_ZSET, 0, -1) or []:
        if owner(ident) != host:
            continue
        fields = _hash(c, SESSION + ident)
        try:
            age = now - float(fields.get("last_seen"))
        except (TypeError, ValueError):
            continue
        if age <= sessions.PURGE_AFTER:
            out.append((ident, fields))
    return out


def entry_msg(stream, fields):
    return {"t": "entry", "s": stream, "f": fields}


def stage_msg(project, fields):
    return {"t": "stage", "k": project, "f": fields}


def session_msg(ident, fields):
    return {"t": "session", "id": ident, "f": fields}
