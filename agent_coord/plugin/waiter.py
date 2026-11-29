"""asyncRewake waiter: wakes an idle session when a message addressed directly to it arrives."""
import os
import time

from agent_coord import chat, config, heartbeatd, localstate, sessions
from agent_coord.plugin import context
from agent_coord.plugin.hookio import HookResult
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.streams import parse_entries

HOOK_TIMEOUT = 7 * 86400  # hooks.json Waiter timeout (s); JS setTimeout caps at ~24.8 days
WAITER_MAX = HOOK_TIMEOUT - 300  # listen for the whole idle stretch, exit before Claude kills the hook
BLOCK_MS = 5000
RETRY = 5


def lock_wait():
    """How long a new waiter waits for a previous one to release the lock (call time: tests patch BLOCK_MS)."""
    return BLOCK_MS / 1000 + 3


def is_direct(m, me):
    """Wakes for: this session, its machine/project, or its machine (e.g. 'desktop'). Never for 'all'."""
    to = (m.get("to") or "").rstrip("/")
    machine = me.split("/", 1)[0]
    return m.get("from") != me and m.get("kind") != "v1" and to in (me, chat.stable_name(me), machine)


def _tail(c):
    last = c.call("XREVRANGE", chat.CHAT_STREAM, "+", "-", "COUNT", 1)
    return last[0][0] if last else "0-0"


def _still_idle(c, me, start_activity):
    rec = sessions.get(c, me)
    return bool(rec) and rec.get("status") != "offline" and rec.get("last_activity") == start_activity


def wait(c, me, pid, deadline, clock=time.time, sleep=time.sleep):
    """Block until a direct message arrives. Returns (unread_msgs, scan_tail_cursor) or None.

    Never acks: the caller acks only what it actually emitted.
    """
    last = None
    start_activity = None
    while clock() < deadline:
        if not localstate.pid_alive(pid):
            return None
        try:
            if last is None:
                pending, cursor = chat.unread(c, me, now=clock())
                if any(is_direct(m, me) for m in pending):
                    return pending, cursor
                last = _tail(c)
                start_activity = sessions.get(c, me).get("last_activity")
            if not _still_idle(c, me, start_activity):
                return None
            reply = c.call("XREAD", "COUNT", 100, "BLOCK", BLOCK_MS, "STREAMS", chat.CHAT_STREAM, last,
                           timeout=BLOCK_MS / 1000 + 2)
            for _stream, raw in reply or []:
                entries = parse_entries(raw)
                if entries:
                    last = entries[-1]["id"]
                direct = [m for m in entries if is_direct(m, me)]
                if direct:
                    msgs, cursor = chat.unread(c, me, now=clock())
                    return (msgs, cursor) if msgs else (direct, None)
        except (HubUnavailable, RedisError):
            c.close()
            sleep(RETRY)
    return None


def interactive(env=None):
    """`claude -p` and SDK runs (CLAUDE_CODE_ENTRYPOINT=sdk-*) block on asyncRewake hooks until they exit."""
    env = os.environ if env is None else env
    return not env.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk")


def run_hook(ctx):
    if not interactive():
        return HookResult()
    me = localstate.identity_for_session(ctx.payload.get("session_id"))
    if not me:
        return HookResult()
    lock = heartbeatd.acquire_lock(me + ".waiter")
    give_up = time.time() + lock_wait()
    while lock is None and time.time() < give_up:
        time.sleep(0.2)
        lock = heartbeatd.acquire_lock(me + ".waiter")
    if lock is None:
        return HookResult()
    c = config.connect(config.hub_url(), timeout=2.0)
    try:
        found = wait(c, me, localstate.claude_pid(), time.time() + WAITER_MAX)
    finally:
        c.close()
        lock.close()
    if not found:
        return HookResult()
    msgs, last = found
    text, n = context.page_block(msgs, lead=context.direct() + "\n" + context.frame())
    ack_id = chat.ack_after_page(msgs, n, last)
    return HookResult(exit_code=2, stderr=text, after=lambda: chat.ack(ctx.client, me, ack_id))
