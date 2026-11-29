"""Observe the hub: reachability, sessions with effective status, direct messages for the supervisor."""
from agent_coord import chat, sessions
from agent_coord.resp import HubUnavailable, RedisError


def observe(c, now):
    try:
        c.call("PING")
        return {"hub_ok": True, "error": "", "sessions": sessions.list_sessions(c, now=now)}
    except (HubUnavailable, RedisError) as e:
        c.close()
        return {"hub_ok": False, "error": f"{type(e).__name__}: {e}", "sessions": []}


def direct_messages(c, me, now):
    msgs, last = chat.unread(c, me, now=now)
    targets = (me, chat.stable_name(me))
    return [m for m in msgs if (m.get("to") or "").rstrip("/") in targets], last
