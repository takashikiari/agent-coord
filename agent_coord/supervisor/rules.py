"""Pure alert rules: (previous state, observation, now) -> (alerts, new state). No I/O."""
import copy
from dataclasses import dataclass

from agent_coord import chat
from agent_coord.i18n import t



@dataclass
class Cfg:
    hub_down_after: int = 2
    waiting_minutes: int = 30
    alert_on_lost: bool = True


def _conds(status, reason, since, now, cfg, seen_lost=0):
    active = set()
    if status == "offline" and reason == "lost" and cfg.alert_on_lost and seen_lost >= 2:
        active.add("lost")
    if status == "usage-limit":
        active.add("usage")
    if status == "waiting-task" and now - since >= cfg.waiting_minutes * 60:
        active.add("waiting")
    return active


def _on_text(ident, cond, row, since, now):
    i = chat._safe(ident)
    if cond == "lost":
        return t("sup.lost", who=i, task=chat._safe(row.get("task") or "-"))
    if cond == "usage":
        return t("sup.usage", who=i, reason=chat._safe(row.get("effective_reason") or "-"))
    return t("sup.waiting", who=i, minutes=int((now - since) // 60))


def _off_text(ident, cond, status):
    i = chat._safe(ident)
    if status == "offline":
        return None
    if cond == "lost":
        return t("sup.back_online", who=i)
    if cond == "usage":
        return t("sup.usage_over", who=i)
    return None


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def evaluate(state, obs, now, cfg, me=""):
    st = copy.deepcopy(state) if state else {}
    first = not st
    hub = st.setdefault("hub", {})
    hub.setdefault("fails", 0)
    hub.setdefault("alerted", False)
    sess = st["sessions"] = {k: v for k, v in st.setdefault("sessions", {}).items() if isinstance(v, dict)}
    alerts = []
    if not obs.get("hub_ok"):
        hub["fails"] += 1
        if hub["fails"] >= cfg.hub_down_after and not hub["alerted"]:
            alerts.append({"key": ["hub_down"],
                           "text": t("sup.hub_down", error=chat._safe(obs.get("error", "")))})
        return alerts, st
    hub["fails"] = 0
    if hub["alerted"]:
        alerts.append({"key": ["hub_up"], "text": t("sup.hub_up")})
    seen = set()
    for row in obs.get("sessions", []):
        ident = row.get("identity")
        if not ident or ident == me:
            continue
        seen.add(ident)
        status, reason = row.get("effective_status"), row.get("effective_reason", "")
        prev = sess.get(ident)
        if prev is None or prev.get("status") != status:
            since = now
        else:
            since = prev.get("since", now)
        if isinstance(since, bool) or not isinstance(since, (int, float)):
            since = now
        is_lost = status == "offline" and reason == "lost"
        if prev is None or first:  # baseline: an already-lost session is not alerted
            seen_lost = 2 if is_lost else 0
        else:
            seen_lost = _count(prev.get("seen_lost")) + 1 if is_lost else 0
        active = _conds(status, reason, since, now, cfg, seen_lost)
        if prev is None or first:
            sess[ident] = {"status": status, "reason": reason, "since": since,
                           "alerted": sorted(active), "seen_lost": seen_lost}
            continue
        prev.update(status=status, reason=reason, since=since, seen_lost=seen_lost)
        alerted = set(prev.get("alerted", []))
        for cond in sorted(active - alerted):
            alerts.append({"key": [ident, cond, "on"], "text": _on_text(ident, cond, row, since, now)})
        for cond in sorted(alerted - active):
            text = _off_text(ident, cond, status)
            if text is None:
                prev["alerted"] = sorted(alerted - {cond})
            else:
                alerts.append({"key": [ident, cond, "off"], "text": text})
    for gone in [i for i in sess if i not in seen]:
        del sess[gone]
    return alerts, st


def mark_sent(state, key):
    if key == ["hub_down"]:
        state["hub"]["alerted"] = True
        return
    if key == ["hub_up"]:
        state["hub"]["alerted"] = False
        return
    ident, cond, kind = key
    entry = state.get("sessions", {}).get(ident)
    if entry is None:
        return
    alerted = set(entry.get("alerted", []))
    alerted = alerted | {cond} if kind == "on" else alerted - {cond}
    entry["alerted"] = sorted(alerted)
