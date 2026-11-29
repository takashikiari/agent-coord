"""`agent-coord sync-serve`: the far end of one sync round, speaking JSON lines on stdin/stdout (spec §5).

Reached through `ssh <peer> agent-coord sync-serve`, so it needs no port. Nothing else may write to stdout.
"""
from agent_coord.sync_round import Round
from agent_coord.sync_wire import Wire


def serve(c, rfd, wfd):
    """Answer one round from the initiator on (rfd, wfd) against hub `c`; returns the round's counts."""
    r = Round(c, Wire(rfd, wfd))
    r.hello(first=False)
    r.read_haves()
    r.snapshot()
    r.send_haves()
    received = r.read_pushes()
    sent = r.send_pushes()
    r.wire.expect("bye")  # the initiator applied our pushes: only now may our watermarks move
    r.commit()
    return r.result(sent, received)
