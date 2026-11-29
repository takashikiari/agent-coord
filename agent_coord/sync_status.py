"""What this hub knows about its sync with each peer: how the last rounds went, and what a peer still lacks.

ac:sync-state:<peer> (peer = the name in config.toml, e.g. an ssh alias) holds host (the name the peer announced,
which keys its watermark ac:sync:<host>), last_ok, skew_s, sent, received, last_error, last_error_at; times are
UTC epoch. Local to this hub, never replicated.

A message is "pending" for a peer while that peer has not acknowledged it: this machine sent it, it is addressed
to a session on the peer (or to all), and it lies after the peer's chat watermark (or the peer never synced).
"""
import time

from agent_coord import chat, config, identity
from agent_coord.streams import id_gt, parse_entries
from agent_coord.sync_apply import WATERMARK

STATE = "ac:sync-state:"
MAX_ERROR = 300  # characters of an error kept for doctor
PENDING_SCAN = 1000  # newest chat entries looked at per peer when counting pending messages


def _now(now):
    return time.time() if now is None else now


def record_ok(c, peer, res, now=None):
    """Remember a successful round with `peer` (one HSET: the only write of an idle round)."""
    c.call("HSET", STATE + peer, "host", res.get("host") or peer, "last_ok", _now(now),
           "skew_s", res.get("skew_s") or 0.0, "sent", res.get("sent", 0), "received", res.get("received", 0))


def record_error(c, peer, error, now=None):
    c.call("HSET", STATE + peer, "last_error", chat._safe(error)[:MAX_ERROR], "last_error_at", _now(now))


def read(c, peer):
    flat = c.call("HGETALL", STATE + peer) or []
    return dict(zip(flat[0::2], flat[1::2]))


def chat_marks(c, peers=None):
    """{peer host: its chat watermark or None} for the configured peers ({} when none or config is unreadable)."""
    if peers is None:
        try:
            peers = config.peers()
        except ValueError:
            return {}
    hosts = [read(c, peer).get("host") or peer for peer in peers]
    return {host: c.call("HGET", WATERMARK + host, chat.CHAT_STREAM) for host in dict.fromkeys(hosts)}


def waiting_on(m, marks, local=None):
    """The peer hosts that have not acknowledged chat entry `m` (a dict with its stream "id")."""
    if not marks or m.get("origin_host") != (local or identity.local_host()):
        return []
    to = m.get("to", "")
    targets = list(marks) if to == "all" else [h for h in (to.split("/")[0],) if h in marks]
    return [h for h in targets if not marks[h] or id_gt(m["id"], marks[h])]


def pending_counts(c, marks, local=None):
    """{peer host: how many of this machine's newest messages it has not acknowledged}, zero counts left out."""
    local = local or identity.local_host()
    out = {}
    for host, mark in marks.items():
        entries = parse_entries(c.call("XREVRANGE", chat.CHAT_STREAM, "+", "(" + mark if mark else "-",
                                       "COUNT", PENDING_SCAN))
        n = sum(host in waiting_on(m, {host: mark}, local) for m in entries)
        if n:
            out[host] = n
    return out
