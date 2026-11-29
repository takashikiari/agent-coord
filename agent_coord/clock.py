"""Lamport clock on the hub (ac:clock) and global ids: conflicts are ordered by (lc, host), never by wall time."""
import uuid

from agent_coord import identity

CLOCK_KEY = "ac:clock"


def host():
    """This machine's normalized name (AGENT_COORD_HOST, else the hostname)."""
    return identity.local_host()


def gid(origin=None):
    """A global id for a new write: `<host>:<12 hex>`, made before the XADD so it travels with the entry."""
    return f"{origin or host()}:{uuid.uuid4().hex[:12]}"


def as_lc(value):
    """A stored logical version as an int; missing or unreadable values count as 0 (entries older than clocks)."""
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def tick(c):
    """The next logical version: max(local, every version seen) + 1. Atomic on both hubs (INCR)."""
    return c.call("INCR", CLOCK_KEY)


def raise_to(c, key, n):
    """Make the integer counter at `key` at least n. Never moves it back."""
    n = as_lc(n)
    current = as_lc(c.call("GET", key))
    if n > current:
        # INCRBY, not SET: a concurrent INCR can only push the value higher, so the result is >= n either way.
        # Concurrent raisers can overshoot n (each adds its own difference): still monotonic and >= n, intended.
        c.call("INCRBY", key, n - current)


def observe(c, n):
    """Remember a version seen from a peer so the next tick is greater. Never moves the clock back."""
    raise_to(c, CLOCK_KEY, n)


def newer(a_lc, a_host, b_lc, b_host):
    """True if version (a_lc, a_host) wins over (b_lc, b_host): greater lc, ties broken by host name."""
    return (as_lc(a_lc), a_host or "") > (as_lc(b_lc), b_host or "")
