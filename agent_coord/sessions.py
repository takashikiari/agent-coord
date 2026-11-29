"""Session registry with heartbeat-derived effective status."""
import time

from agent_coord import chat, config, events, project

SESSIONS_ZSET = "ac:sessions"
STATUSES = ("working", "standby", "waiting-task", "usage-limit", "offline")
PURGE_AFTER = 86400  # lost (crashed / stopped heartbeating): kept a day so the alert stays meaningful
MANUAL_TASK_TTL = 3 * 3600  # a task set by hand wins over prompts for 3h, then auto tasks resume
PURGE_CLEAN = 600  # closed cleanly: kept 10 min so watchers see the transition, then dropped
CLEAN_EXITS = ("ended", "exited", "replaced")


def _key(identity):
    return "ac:session:" + identity


def _now(now):
    return time.time() if now is None else now


def _f(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def get(c, identity):
    flat = c.call("HGETALL", _key(identity)) or []
    return dict(zip(flat[0::2], flat[1::2]))


def _touch(c, identity, now, **fields):
    args = []
    for k, v in {"last_seen": now, **fields}.items():
        args += [k, v]
    c.call("HSET", _key(identity), *args)
    c.call("ZADD", SESSIONS_ZSET, now, identity)


def register(c, ident, cwd, pid=None, model="", account="", now=None, project_key=None):
    """project_key: the project's journal key (todos, stage); computed from cwd unless given."""
    now = _now(now)
    if project_key is None:
        project_key = project.project_key(cwd) if cwd else ""
    _touch(
        c, ident.full, now,
        machine=ident.machine, project=ident.project, sid=ident.sid, cwd=cwd, project_key=project_key,
        pid=pid or "", model=model, account=account, task="",
        status="standby", status_reason="registered", started=now, last_activity=now,
    )
    events.emit(c, "register", ident.full, new="standby", reason="registered", now=now)
    return ident.full


def heartbeat(c, identity, now=None):
    if not c.call("EXISTS", _key(identity)):
        return False
    _touch(c, identity, _now(now))
    return True


def set_status(c, identity, status, reason="", now=None):
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}; expected one of {', '.join(STATUSES)}")
    if not c.call("EXISTS", _key(identity)):
        return False
    now = _now(now)
    old = c.call("HGET", _key(identity), "status") or ""
    _touch(c, identity, now, status=status, status_reason=reason)
    if old != status:
        events.emit(c, "status", identity, old=old, new=status, reason=reason, now=now)
    return True


def activity(c, identity, now=None):
    if not c.call("EXISTS", _key(identity)):
        return False
    now = _now(now)
    c.call("HSET", _key(identity), "last_activity", now)
    set_status(c, identity, "working", reason="activity", now=now)
    return True


def set_last_action(c, identity, action, now=None):
    """Latest tool use, already reduced by tool_summary to 'Tool target' (no arguments)."""
    if not action or not c.call("EXISTS", _key(identity)):
        return False
    c.call("HSET", _key(identity), "last_action", action, "last_action_ts", _now(now))
    return True


def set_task(c, identity, task, auto=False, now=None):
    """Manual tasks (auto=False) win over the auto task from prompts for MANUAL_TASK_TTL (see manual_task_active)."""
    if not c.call("EXISTS", _key(identity)):
        return False
    old = c.call("HGET", _key(identity), "task") or ""
    c.call("HSET", _key(identity), "task", task, "task_auto", "1" if auto else "0", "task_ts", _now(now))
    if task != old:
        events.emit(c, "task", identity, old=old, new=task, reason="auto" if auto else "manual", now=now)
    return True


def manual_task_active(rec, now=None, ttl=MANUAL_TASK_TTL):
    """True while a hand-set task is fresh; old records without task_ts count as expired."""
    if not rec.get("task") or rec.get("task_auto") == "1":
        return False
    return _now(now) - _f(rec.get("task_ts")) < ttl


def decay_idle(c, identity, now=None, idle_after=config.IDLE_AFTER):
    now = _now(now)
    rec = get(c, identity)
    if rec.get("status") != "working":
        return False
    if now - _f(rec.get("last_activity")) <= idle_after:
        return False
    set_status(c, identity, "standby", reason="idle", now=now)
    return True


def effective_status(rec, now, offline_after=config.OFFLINE_AFTER):
    if not rec:
        return "offline", "unknown"
    status = rec.get("status", "offline")
    reason = rec.get("status_reason", "")
    if now - _f(rec.get("last_seen")) > offline_after:
        return "offline", reason if status == "offline" else "lost"
    return status, reason


def list_sessions(c, now=None, offline_after=config.OFFLINE_AFTER):
    now = _now(now)
    out = []
    for identity in c.call("ZRANGE", SESSIONS_ZSET, 0, -1) or []:
        rec = get(c, identity)
        if not rec:
            c.call("ZREM", SESSIONS_ZSET, identity)
            continue
        status, reason = effective_status(rec, now, offline_after)
        age = now - _f(rec.get("last_seen"))
        keep = PURGE_CLEAN if reason in CLEAN_EXITS else PURGE_AFTER
        if status == "offline" and age > keep:
            purge(c, identity)
            continue
        rec.update(identity=identity, effective_status=status, effective_reason=reason, age=age)
        out.append(rec)
    out.sort(key=lambda r: _f(r.get("last_seen")), reverse=True)
    return out


def purge(c, identity):
    """Drop a session with its unread cursor; the machine/project cursor goes with the last such session."""
    c.call("DEL", _key(identity))
    c.call("ZREM", SESSIONS_ZSET, identity)
    c.call("DEL", "ac:cursor:" + identity)
    stable = chat.stable_name(identity)
    if not any(chat.stable_name(i) == stable for i in c.call("ZRANGE", SESSIONS_ZSET, 0, -1) or []):
        c.call("DEL", "ac:cursor:" + stable)


def prune_cursors(c):
    """Delete unread cursors that belong to no registered session (left by older purges). Returns count."""
    live = set(c.call("ZRANGE", SESSIONS_ZSET, 0, -1) or [])
    keep = {"ac:cursor:" + i for i in live} | {"ac:cursor:" + chat.stable_name(i) for i in live}
    cursor, dropped = "0", 0
    while True:
        cursor, keys = c.call("SCAN", cursor, "MATCH", "ac:cursor:*", "COUNT", 500)
        for k in keys or []:
            if k not in keep:
                dropped += int(c.call("DEL", k) or 0)
        if cursor == "0":
            return dropped
