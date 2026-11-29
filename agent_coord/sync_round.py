"""One sync round between two hubs: the same steps on both ends, half-duplex so pipes can't deadlock.

    initiator (sync --once)          server (sync-serve)
    hello                     ->
                              <-     hello
    have... have-end          ->
                              <-     have... have-end
    entry/stage/session... done ->   (applied as read)
                              <-     entry/stage/session... done
    bye                       ->     (the server's watermarks move only after this)

`have` lists the gids of a hub's entries after its watermark for that peer; each side pushes the entries the
other's `have` lacks. A round that breaks midway keeps every entry already applied, moves no watermark, and the
next round finishes it (duplicates are recognised by gid).
"""
import math
import time

from agent_coord import clock, identity, journal
from agent_coord import sync_apply as apply_
from agent_coord import sync_index
from agent_coord import sync_proto as proto
from agent_coord.sync_wire import VERSION, ProtocolError

MAX_HAVE = 2_000_000  # gids a peer may announce in one round


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class Round:
    def __init__(self, c, wire):
        self.c, self.wire, self.host = c, wire, identity.local_host()
        self.peer, self.skew_s = None, None
        self.marks, self.mine = {}, {}  # stream -> watermark / [(id, fields)] local entries after it
        self.peer_have, self.pushed, self.received = {}, {}, {}  # stream -> set of gids
        self.counts = {"stages": 0, "sessions": 0, "rejected": 0}
        self.indexes = {}  # stream -> sync_index.Gids

    def _index(self, stream):
        return self.indexes.setdefault(stream, sync_index.Gids(self.c, stream))

    def hello(self, first):
        mine = {"t": "hello", "v": VERSION, "host": self.host, "time": time.time(),
                "lc": clock.as_lc(self.c.call("GET", clock.CLOCK_KEY))}
        if first:
            self.wire.send(mine)
            self.wire.flush()
        peer = self.wire.expect("hello")
        if not first:
            self.wire.send(mine)
            self.wire.flush()
        if peer.get("v") != VERSION:
            raise ProtocolError(f"the peer speaks sync version {str(peer.get('v'))[:20]!r}, this hub {VERSION}")
        host = peer.get("host")
        if not isinstance(host, str) or not 0 < len(host) <= 100 or identity.normalize(host) != host:
            raise ProtocolError("the peer sent no valid machine name")
        if host == self.host:
            raise ProtocolError(f"the peer reports this machine's own name ({host}); each machine needs its own")
        if not _number(peer.get("time")):
            raise ProtocolError("the peer sent no valid time")
        if apply_.valid_lc(str(peer.get("lc"))) and isinstance(peer.get("lc"), int):
            clock.observe(self.c, peer["lc"])
        self.peer, self.skew_s = host, round(time.time() - peer["time"], 1)  # > 0: the peer's clock is behind

    def snapshot(self):
        for stream in proto.local_streams(self.c):
            mark = self.marks[stream] = apply_.watermark(self.c, self.peer, stream)
            entries = proto.read_after(self.c, stream, mark)
            if entries:
                self.mine[stream] = [(i, dict(f, gid=proto.entry_gid(stream, i, f))) for i, f in entries]
                self._index(stream).refresh()  # new local entries: indexed before trimming can drop them

    def send_haves(self):
        for stream, entries in self.mine.items():
            gids = [f["gid"] for _i, f in entries]
            for at in range(0, len(gids), proto.HAVE_CHUNK):
                self.wire.send({"t": "have", "s": stream, "g": gids[at:at + proto.HAVE_CHUNK]})
        self.wire.send({"t": "have-end"})
        self.wire.flush()

    def read_haves(self):
        total = 0
        while (msg := self.wire.expect("have", "have-end"))["t"] == "have":
            stream, gids = msg.get("s"), msg.get("g")
            if not proto.stream_maxlen(stream)[0] or not isinstance(gids, list):
                self.counts["rejected"] += 1
                continue
            total += len(gids)
            if total > MAX_HAVE:
                raise ProtocolError(f"the peer announced over {MAX_HAVE} entries")
            self.peer_have.setdefault(stream, set()).update(g for g in gids if proto.valid_gid(g))

    def send_pushes(self):
        """Every local entry the peer's `have` lacks, then all stages and this machine's sessions, then done."""
        n = 0
        for stream, entries in self.mine.items():
            have, sent = self.peer_have.get(stream, set()), self.pushed.setdefault(stream, set())
            for _i, fields in entries:
                if fields["gid"] not in have:
                    self.wire.send(proto.entry_msg(stream, fields))
                    sent.add(fields["gid"])
                    n += 1
        for project, fields in proto.local_stages(self.c):
            self.wire.send(proto.stage_msg(project, fields))
        for ident, fields in proto.local_sessions(self.c, self.host, time.time()):
            self.wire.send(proto.session_msg(ident, fields))
        self.wire.send({"t": "done", "n": n})
        self.wire.flush()
        return n

    def read_pushes(self):
        """Apply the peer's pushes until its done; returns how many entries were new here."""
        state = {"stream": None, "batch": [], "got": 0}
        # Projects whose op log grew since the last full round: rebuilt even if nothing arrives, which heals a
        # round that died between appending an op and rebuilding the view.
        dirty = {p for p in map(proto.todo_project, self.mine) if p is not None}

        def flush():
            stream, batch = state["stream"], state["batch"]
            if batch:
                state["got"] += apply_.apply_entries(self.c, stream, batch, self._index(stream))
                state["batch"] = []

        def settle():
            flush()
            for project in sorted(dirty):
                journal.apply_todo_ops(self.c, project)

        try:
            while (msg := self.wire.recv())["t"] != "done":
                if msg["t"] == "entry":
                    parsed = apply_.parse_entry(msg)
                    if parsed is None:
                        self.counts["rejected"] += 1
                        continue
                    stream, fields = parsed
                    if stream != state["stream"] or len(state["batch"]) >= apply_.BATCH:
                        flush()
                        state["stream"] = stream
                    state["batch"].append(fields)
                    self.received.setdefault(stream, set()).add(fields["gid"])
                    if proto.todo_project(stream) is not None:
                        dirty.add(proto.todo_project(stream))
                elif msg["t"] == "stage":
                    self.counts["stages"] += apply_.apply_stage(self.c, msg)
                elif msg["t"] == "session":
                    self.counts["sessions"] += apply_.apply_session(self.c, self.peer, msg)
                else:
                    self.counts["rejected"] += 1  # a type this version does not know: ignored
        except BaseException as e:  # what arrived intact is kept even if the round breaks; each entry stands alone
            try:
                settle()
            except Exception as cleanup:  # noqa: BLE001 - the round's own error is the one to report
                e.add_note(f"keeping what arrived before the break also failed: {cleanup!r}")
            raise
        settle()
        return state["got"]

    def commit(self):
        """Move each stream's watermark past the local entries the peer now holds."""
        for stream in set(self.marks) | set(self.received):
            known = self.peer_have.get(stream, set()) | self.pushed.get(stream, set()) | \
                self.received.get(stream, set())
            if known:
                old = self.marks[stream] if stream in self.marks else apply_.watermark(self.c, self.peer, stream)
                apply_.advance(self.c, self.peer, stream, old, known)

    def result(self, sent, received):
        return {"peer": self.peer, "sent": sent, "received": received, "skew_s": self.skew_s, **self.counts}
