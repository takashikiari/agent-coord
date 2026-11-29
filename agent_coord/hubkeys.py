"""Key prefixes that describe one hub only: never copied by import, never sent by sync (ruling R13).

One list for both, so a new piece of per-hub state can't be added to one and forgotten in the other.
"""

HUB_LOCAL = (
    "ac:lock:",          # short mutual-exclusion locks
    "ac:hub:",           # the shared hub's own heartbeat
    "ac:import-mark:",   # import progress per source and stream
    "ac:sync:",          # sync watermarks per peer
    "ac:sync-state:",    # last round per peer (doctor, pending)
    "ac:gidx",           # gid index per stream (ac:gidx:<stream>) and its position (ac:gidx-pos)
)
