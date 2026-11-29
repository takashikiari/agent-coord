"""Which gids a local stream already holds, kept on the hub so a sync round never re-reads the whole stream.

ac:gidx:<stream> maps gid -> local entry id; ac:gidx-pos (field = stream) is the last entry indexed. A refresh
indexes only the entries after that position, so a round costs what is new, not the stream's length. Gids of
entries the stream has since trimmed stay in the index (the KEEP x MAXLEN newest), so a peer that re-pushes an
entry this hub already held and trimmed (after a long outage) is still recognised instead of showing up again as
unread. The op log is never trimmed, so its index is never pruned. Local to one hub: never replicated.
"""
from agent_coord import sync_proto as proto

INDEX, POS = "ac:gidx:", "ac:gidx-pos"
KEEP = 2  # x the stream's MAXLEN: every entry still in the stream plus as many trimmed ones
CHUNK = 500  # fields per HSET / HMGET / HDEL
_AUTO = object()


def _order(entry_id):
    ms, _, seq = str(entry_id).partition("-")
    try:
        return int(ms), int(seq or 0)
    except ValueError:
        return 0, 0


def _chunks(items):
    return (items[at:at + CHUNK] for at in range(0, len(items), CHUNK))


class Gids:
    """The gids of one local stream, as the persistent index holds them."""

    def __init__(self, c, stream, maxlen=_AUTO):
        self.c, self.stream, self.key = c, stream, INDEX + stream
        self.maxlen = proto.stream_maxlen(stream)[1] if maxlen is _AUTO else maxlen

    def refresh(self):
        """Index the entries appended after the stored position (by anyone: local writers, other rounds)."""
        entries = proto.read_after(self.c, self.stream, self.c.call("HGET", POS, self.stream))
        if not entries:
            return
        pairs = [x for entry_id, fields in entries for x in (proto.entry_gid(self.stream, entry_id, fields), entry_id)]
        for part in _chunks(pairs):
            self.c.call("HSET", self.key, *part)
        self.c.call("HSET", POS, self.stream, entries[-1][0])  # concurrent refreshes may move it back: harmless
        if self.maxlen:
            self._prune(KEEP * self.maxlen)

    def known(self, gids):
        """The subset of `gids` this hub holds or held."""
        out = set()
        for part in _chunks(list(dict.fromkeys(gids))):
            out.update(g for g, v in zip(part, self.c.call("HMGET", self.key, *part)) if v is not None)
        return out

    def add(self, gid, entry_id):
        """Index an entry just appended, at once: it may be trimmed before the next refresh reaches it."""
        self.c.call("HSET", self.key, gid, entry_id)

    def _prune(self, keep):
        """Drop the oldest gids once the index is half a MAXLEN over `keep` (amortised: rarely a full read)."""
        if self.c.call("HLEN", self.key) <= keep + self.maxlen // 2:
            return
        flat = self.c.call("HGETALL", self.key) or []
        by_age = sorted(zip(flat[0::2], flat[1::2]), key=lambda p: _order(p[1]))
        for part in _chunks([gid for gid, _id in by_age[:len(by_age) - keep]]):
            self.c.call("HDEL", self.key, *part)
