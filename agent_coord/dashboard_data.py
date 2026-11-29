"""What `agent-coord dashboard` shows: one snapshot of the hub, plus the supervisor's alert rules kept across
snapshots (Watch), so the view raises the same alerts as the supervisor without Telegram or a supervisor."""
import time

from agent_coord import config, sessions, sync_status
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.streams import parse_entries
from agent_coord.supervisor import rules
from agent_coord.urls import safe_url

MESSAGES = 8      # newest chat messages shown
ALERT_LOG = 6     # newest alerts kept in the log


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


def snapshot(c, now, peers):
    """Everything on screen at `now`; raises HubUnavailable/RedisError when the hub can't be read."""
    c.call("PING")
    return {"hub_ok": True, "error": "", "sessions": sessions.list_sessions(c, now=now),
            "peers": peers_state(c, peers), "messages": recent_messages(c), "now": now}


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
                    "messages": [], "now": now}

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
