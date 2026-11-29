"""Applying what a peer sent, one entry at a time: deduped by gid, the clock observed, never trusted as code.

Stream entries are appended under a per-stream hub lock so two rounds running at once (both machines syncing
each other) can't append the same gid twice. Per-peer watermarks (ac:sync:<peer>, field = stream) only move
forward and only past entries the peer is known to hold.
"""
import math

from agent_coord import clock, hublock, journal, sessions, todo_log
from agent_coord import sync_proto as proto
from agent_coord.streams import id_gt
from agent_coord.transfer_write import merge_session

LOCK_TTL = 30  # seconds; a batch of BATCH appends takes far less
BATCH = 200
WATERMARK = "ac:sync:"
MAX_LC_DIGITS = 15  # a peer can't push our Lamport clock towards an overflow


def valid_lc(value):
    return value is None or (isinstance(value, str) and (value == "" or (value.isdigit() and
                                                                          len(value) <= MAX_LC_DIGITS)))


def parse_entry(msg):
    """(stream, fields) of a valid "entry" message for a replicated stream, else None."""
    stream, fields = msg.get("s"), proto.clean_fields(msg.get("f"))
    if not proto.stream_maxlen(stream)[0] or fields is None:
        return None
    if not proto.valid_gid(fields.get("gid")) or not valid_lc(fields.get("lc")):
        return None
    return stream, fields


def apply_entries(c, stream, batch, index):
    """Append the entries of `batch` (field maps with a gid) this hub lacks, judged by `index` (a
    sync_index.Gids of `stream`); returns how many were appended."""
    maxlen, project, n = proto.stream_maxlen(stream)[1], proto.todo_project(stream), 0
    with hublock.held(c, "sync:" + stream, ttl=LOCK_TTL, wait=LOCK_TTL + 5):
        index.refresh()
        held = index.known(f["gid"] for f in batch)
        for fields in batch:
            if fields["gid"] in held:
                continue
            clock.observe(c, fields.get("lc"))
            if project is not None:
                new_id = todo_log.append(c, project, fields)  # only the op fields; the view is rebuilt later
            else:
                trim = ["MAXLEN", "~", maxlen] if maxlen else []
                new_id = c.call("XADD", stream, *trim, "*", *[x for kv in fields.items() for x in kv])
            held.add(fields["gid"])
            index.add(fields["gid"], new_id)
            n += 1
    return n


def apply_stage(c, msg):
    """Keep the peer's stage only if its (lc, host) is newer (journal.merge_stage). True if stored."""
    project, fields = msg.get("k"), proto.clean_fields(msg.get("f"), proto.STAGE_FIELDS)
    if not proto.project_key(project) or fields is None or not valid_lc(fields.get("lc")):
        return False
    lc, host = fields.get("lc"), fields.get("host", "")
    clock.observe(c, lc)
    cur = journal.get_stage(c, project)
    if cur and not clock.newer(lc, host, cur.get("lc"), cur.get("host")):
        return False  # the usual case (nothing new): no lock taken
    return journal.merge_stage(c, project, fields.get("text", ""), fields.get("by", ""), fields.get("ts", ""),
                               lc, host)


def apply_session(c, peer, msg):
    """Store a session only if it belongs to `peer` (the machine at the other end) and is newer. True if stored."""
    ident, fields = msg.get("id"), proto.clean_fields(msg.get("f"))
    if proto.owner(ident) != peer or not fields or fields.get("machine", peer) != peer:
        return False
    try:
        seen = float(fields.get("last_seen"))
    except (TypeError, ValueError):
        return False
    if not math.isfinite(seen) or not merge_session(c, proto.SESSION + ident, fields):
        return False
    c.call("ZADD", sessions.SESSIONS_ZSET, seen, ident)
    return True


def watermark(c, peer, stream):
    return c.call("HGET", WATERMARK + peer, stream)


def advance(c, peer, stream, old, known):
    """Move the watermark over the local entries after `old` whose gids the peer holds (`known`), stopping at the
    first it may lack. Never moves it back."""
    pos = old
    for entry_id, fields in proto.read_after(c, stream, old):
        if proto.entry_gid(stream, entry_id, fields) not in known:
            break
        pos = entry_id
    if pos and pos != old:
        current = watermark(c, peer, stream)
        if not current or id_gt(pos, current):
            c.call("HSET", WATERMARK + peer, stream, pos)
