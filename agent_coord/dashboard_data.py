"""What `agent-coord dashboard` shows: one snapshot of the hub, plus the supervisor's alert rules kept across
snapshots (Watch), so the view raises the same alerts as the supervisor without Telegram or a supervisor."""
import os
import time

from agent_coord import config, identity, journal, project, sessions, sync_status
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.streams import parse_entries
from agent_coord.supervisor import rules
from agent_coord.urls import safe_url

MESSAGES = 30     # newest chat messages kept (the messages page; the long page shows 8)
ALERT_LOG = 6     # newest alerts kept in the log
TODO_PREFIX = "ac:todos:"


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def peers_state(c, peers):
    out = []
    for peer in peers:
        st = sync_status.read(c, peer)
        out.append({"peer": peer, "host": st.get("host") or "", "last_ok": _num(st.get("last_ok")),
                    "skew": _num(st.get("skew_s")), "error": st.get("last_error") or "",
                    "error_at": _num(st.get("last_error_at"))})
    return out


def recent_messages(c, count=MESSAGES):
    return list(reversed(parse_entries(c.call("XREVRANGE", "ac:chat", "+", "-", "COUNT", count) or [])))


def todo_projects(c):
    """Every project key that has a todo list on this hub."""
    keys, cursor = set(), "0"
    while True:
        cursor, batch = c.call("SCAN", cursor, "MATCH", TODO_PREFIX + "*", "COUNT", 500)
        keys.update(k[len(TODO_PREFIX):] for k in batch or [])
        if str(cursor) == "0":
            return sorted(keys)


def _local_key(row):
    """A session registered before sessions kept their project key: its key from its folder, when the session
    runs on this machine (another machine's folder means nothing here)."""
    cwd = row.get("cwd") or ""
    if not cwd or row.get("machine") != identity.local_host() or not os.path.isdir(cwd):
        return ""
    return project.project_key(cwd)


def open_todos(c, rows):
    """{project key: {"sessions": [identities working on it now], "todos": [open items, newest first]}} for every
    project with open todos; "active" marks the projects one of the listed sessions works on."""
    out = {}
    for key in todo_projects(c):
        items = journal.open_todos(c, key)
        if items:
            out[key] = {"sessions": [], "todos": items, "active": False}
    for r in rows:
        key = r.get("project_key") or _local_key(r)
        r["project_key"] = key  # in this snapshot only: the session's details show the same project
        if key and r.get("effective_status") != "offline":
            entry = out.setdefault(key, {"sessions": [], "todos": [], "active": False})
            entry["sessions"].append(r.get("identity", ""))
            entry["active"] = True
    return out


def snapshot(c, now, peers):
    """Everything on screen at `now`; raises HubUnavailable/RedisError when the hub can't be read."""
    c.call("PING")
    rows = sessions.list_sessions(c, now=now)
    return {"hub_ok": True, "error": "", "sessions": rows, "peers": peers_state(c, peers),
            "messages": recent_messages(c), "todos": open_todos(c, rows), "now": now}


class Watch:
    """Hub snapshots over time, with the supervisor's rules: `active` = alerts that hold now, `log` = the newest
    alerts and recoveries, as the supervisor would have sent them."""

    def __init__(self, connect, url, peers, cfg=None, clock=time.time):
        self.connect, self.url, self.peers, self.clock = connect, url, peers, clock
        self.cfg = cfg or rules.Cfg()
        self.state, self.log, self.c = {}, [], None

    def _read(self, now):
        try:
            if self.c is None:
                self.c = self.connect(self.url)
            return snapshot(self.c, now, self.peers)
        except (HubUnavailable, RedisError, OSError) as e:
            if self.c is not None:
                self.c.close()
            self.c = None
            return {"hub_ok": False, "error": f"{type(e).__name__}: {e}", "sessions": [], "peers": [],
                    "messages": [], "todos": {}, "now": now}

    def tick(self):
        now = self.clock()
        snap = self._read(now)
        alerts, self.state = rules.evaluate(self.state, snap, now, self.cfg)
        for a in alerts:
            rules.mark_sent(self.state, a["key"])
            self.log.append((now, a["text"]))
        self.log = self.log[-ALERT_LOG:]
        snap.update(hub=safe_url(self.url), backend=self.url.split(":", 1)[0], active=self.active(),
                    log=list(self.log))
        return snap

    def active(self):
        """(identity, condition) pairs alerted and not yet recovered; ("hub", "down") while the hub is down."""
        out = [("hub", "down")] if self.state.get("hub", {}).get("alerted") else []
        for ident, row in sorted(self.state.get("sessions", {}).items()):
            out.extend((ident, cond) for cond in row.get("alerted", []))
        return out


def rules_cfg():
    """The supervisor's thresholds if it is configured, else the defaults (the view needs no supervisor)."""
    from agent_coord.supervisor import settings
    try:
        s = settings.load()
    except (settings.NotConfigured, ValueError):
        return rules.Cfg()
    return rules.Cfg(hub_down_after=s.hub_down_after, waiting_minutes=s.waiting_minutes,
                     alert_on_lost=s.alert_on_lost)


def peers_or_empty():
    try:
        return config.peers()
    except ValueError:
        return []
