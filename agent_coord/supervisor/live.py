"""Live event tail for the supervisor: XREAD BLOCK on ac:events, logged as they arrive (no decisions)."""
import time

from agent_coord import events, sessions
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.streams import parse_entries

BLOCK_MS = 1000  # short blocks: a stop signal is honoured within ~1s
PRUNE_EVERY = 3600


class Tail:
    def __init__(self, log):
        self.log = log
        self.last = None
        self.pruned = 0.0

    def wait(self, c, seconds, stop, clock=time.time):
        """Wait up to `seconds` (a stop signal ends it at once), logging every new event immediately."""
        deadline = clock() + seconds
        while not stop.is_set():
            left = deadline - clock()
            if left <= 0:
                return
            try:
                if self.last is None:
                    tail = c.call("XREVRANGE", events.EVENTS_STREAM, "+", "-", "COUNT", 1)
                    self.last = tail[0][0] if tail else "0-0"
                ms = max(1, int(min(left * 1000, BLOCK_MS)))
                reply = c.call("XREAD", "COUNT", 200, "BLOCK", ms, "STREAMS", events.EVENTS_STREAM,
                               self.last, timeout=ms / 1000 + 2)
                for _stream, raw in reply or []:
                    for e in parse_entries(raw):
                        self.last = e["id"]
                        self.log("event " + events.format_event(e))
            except (HubUnavailable, RedisError):
                c.close()
                stop.wait(min(max(left, 0), 5))

    def maybe_prune(self, c, now):
        """Once an hour drop unread cursors that no registered session owns."""
        if now - self.pruned < PRUNE_EVERY:
            return 0
        self.pruned = now
        dropped = sessions.prune_cursors(c)
        if dropped:
            self.log(f"pruned {dropped} orphan cursor(s)")
        return dropped
