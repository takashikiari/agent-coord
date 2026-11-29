"""A short mutual-exclusion lock on the hub (SET NX EX) for read-compare-write sequences."""
import time
import uuid
from contextlib import contextmanager

from agent_coord.resp import HubUnavailable

TTL = 5
POLL = 0.005


@contextmanager
def held(c, name, ttl=TTL, wait=TTL + 1):
    """Hold `ac:lock:<name>` while the block runs. A crashed holder's lock expires after `ttl` seconds."""
    key, token = f"ac:lock:{name}", uuid.uuid4().hex
    deadline = time.monotonic() + wait
    while c.call("SET", key, token, "NX", "EX", ttl) != "OK":
        if time.monotonic() > deadline:
            raise HubUnavailable(f"hub lock {key} busy for over {wait}s")
        time.sleep(POLL)
    try:
        yield
    finally:
        if c.call("GET", key) == token:
            c.call("DEL", key)
