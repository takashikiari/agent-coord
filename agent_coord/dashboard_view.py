"""Render one dashboard snapshot (dashboard_data.Watch.tick) as text lines for a terminal of a given width."""
import time

from agent_coord import chat
from agent_coord.commands import humanize_age
from agent_coord.i18n import t

STATUS_MARK = {"working": "●", "standby": "○", "waiting-task": "◐", "usage-limit": "⏸", "offline": "✕"}
LONG_PAGE_MESSAGES = 8  # the single long page (--once) keeps showing the newest 8
COND = {"lost": "cond.lost", "usage": "cond.usage", "waiting": "cond.waiting", "down": "cond.hub_down"}


class Heading(str):
    """A line drawn as a heading (bold and coloured in the live view, bold in a terminal with --once)."""


def _clip(line, width):
    if len(line) <= width:
        return line
    clipped = line[: max(0, width - 1)] + "…"
    return clipped if type(line) is str else type(line)(clipped)  # a Heading/Selected line keeps its kind


def _hhmm(epoch):
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(epoch)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "--:--:--"


def header(snap):
    state = t("dash.hub_ok") if snap.get("hub_ok") else t("dash.hub_down", error=chat._safe(snap.get("error", "")))
    lines = [t("dash.title", when=_hhmm(snap.get("now")), backend=snap.get("backend", ""),
               hub=snap.get("hub", ""), state=state)]
    now = snap.get("now") or 0
    for p in snap.get("peers", []):
        name = p["peer"] if not p["host"] or p["host"] == p["peer"] else f"{p['peer']} ({p['host']})"
        if p["last_ok"] is None:
            line = t("dash.peer_never", name=name)
        else:
            line = t("dash.peer", name=name, age=humanize_age(max(0.0, now - p["last_ok"])), skew=p["skew"] or 0)
        if p["error"] and (p["error_at"] or 0) > (p["last_ok"] or 0):
            line += "  " + t("dash.peer_error", error=chat._safe(p["error"]))
        lines.append(line)
    return lines


def _sessions(snap):
    rows = snap.get("sessions", [])
    lines = [t("dash.sessions", n=len(rows))]
    for r in rows:
        status = r.get("effective_status", "offline")
        task = chat._safe(r.get("task") or "-")
        action = chat._safe(r.get("last_action") or "")
        line = f"  {STATUS_MARK.get(status, '?')} {chat._safe(r.get('identity'))}  {status}"
        if r.get("effective_reason"):
            line += f" ({chat._safe(r['effective_reason'])})"
        line += f"  · {humanize_age(r.get('age') or 0)}  · {task}"
        if action:
            line += f"  · {action}"
        lines.append(line)
    return lines


def alerts_lines(snap):
    active = snap.get("active", [])
    lines = [t("dash.alerts", n=len(active))]
    lines += [f"  ⚠ {chat._safe(who)}: {t(COND.get(cond, 'cond.other'), cond=cond)}" for who, cond in active]
    lines += [f"  {_hhmm(when)} {chat._safe(text)}" for when, text in snap.get("log", [])]
    return lines


def _todos(snap, show_all):
    projects = snap.get("todos", {})
    shown = {k: v for k, v in projects.items() if (show_all or v["active"]) and v["todos"]}
    hidden = sum(len(v["todos"]) for k, v in projects.items() if k not in shown)
    lines = [t("dash.todos_all" if show_all else "dash.todos", n=sum(len(v["todos"]) for v in shown.values()))]
    now = snap.get("now") or 0
    for n, key in enumerate(sorted(shown, key=lambda k: (not shown[k]["active"], k))):
        entry = shown[key]
        if n:
            lines.append("")  # a blank line between projects
        lines += todo_lines(key, entry, now)
    if hidden and not show_all:
        lines.append("  " + t("dash.todos_hidden", n=hidden))
    return lines


def todo_lines(key, entry, now):
    """One project: its heading (name, count, sessions on it now), then each open todo."""
    who = ", ".join(chat._safe(s) for s in entry["sessions"]) or t("dash.todos_no_session")
    lines = [Heading(f"  {chat._safe(key)} ({len(entry['todos'])})  — {who}")]
    for item in entry["todos"]:
        age = humanize_age(max(0.0, now - float(item.get("ts") or now)))
        lines.append(f"    {chat._safe(item['id'])}  {chat._safe(item.get('text'))}  "
                     f"({chat._safe(item.get('by') or '?')}, {age})")
    return lines


def messages_lines(snap, last=None):
    """The newest messages (all in the snapshot, or the `last` ones)."""
    msgs = snap.get("messages", [])
    msgs = msgs[-last:] if last else msgs
    return [t("dash.messages", n=len(msgs))] + ["  " + chat.format_msg(m) for m in msgs]


def _messages(snap):
    return messages_lines(snap, last=LONG_PAGE_MESSAGES)


def render(snap, width=100, height=40, offset=0, show_all=False):
    """All lines of the view, clipped to `width`; the body scrolls by `offset` under a fixed header and footer.
    show_all: the todos of every project, not only those a session works on now."""
    width = max(20, width)
    head = header(snap) + [""]
    body = (_sessions(snap) + [""] + alerts_lines(snap) + [""] + _todos(snap, show_all) + [""]
            + _messages(snap))
    foot = ["", t("dash.keys")]
    room = max(1, height - len(head) - len(foot))
    offset = max(0, min(offset, max(0, len(body) - room)))
    lines = head + body[offset:offset + room] + foot
    return [_clip(line, width) for line in lines]
