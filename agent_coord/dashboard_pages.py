"""The pages of the interactive dashboard: overview, sessions (+ one session's details), todos per project (+ one
project's todos), alerts, messages. Pure functions of a snapshot (dashboard_data.Watch.tick) -> lines."""
import time

from agent_coord import chat
from agent_coord.commands import humanize_age
from agent_coord.dashboard_chrome import TAB_TEXT, status_label
from agent_coord.dashboard_view import STATUS_MARK, Heading, alerts_lines, messages_lines, todo_lines
from agent_coord.i18n import t

class Selected(str):
    """The selected row of a list (drawn in reverse video, and marked with ▶)."""


def _when(epoch):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(epoch)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "-"


def _activity(row):
    try:
        return float(row.get("last_activity") or row.get("last_seen") or 0)
    except (TypeError, ValueError):
        return 0.0


def projects(snap, show_all):
    """The projects of the todos page, in display order: those a session works on now first."""
    todos = snap.get("todos", {})
    keys = [k for k, v in todos.items() if v["todos"] and (show_all or v["active"])]
    return sorted(keys, key=lambda k: (not todos[k]["active"], k))


def _row(i, sel, key, title, summary):
    line = f"{'▶' if i == sel else ' '} {key}  {title:<10} {summary}"
    return Selected(line) if i == sel else line


def overview(snap, sel=0):
    """A menu of the pages, each with its key and a one-line summary; then the latest activity."""
    rows = snap.get("sessions", [])
    counts = {}
    for r in rows:
        status = r.get("effective_status", "offline")
        counts[status] = counts.get(status, 0) + 1
    by_status = "  ".join(f"{STATUS_MARK.get(st, '?')} {n} {status_label(st)}" for st, n in counts.items() if n)
    todos = snap.get("todos", {})
    with_todos = [k for k, v in todos.items() if v["todos"]]
    in_use = sum(len(todos[k]["todos"]) for k in with_todos if todos[k]["active"])
    active, log = len(snap.get("active", [])), len(snap.get("log", []))
    msgs = snap.get("messages", [])
    summaries = [
        t("ov.sessions", n=len(rows)) + (f" · {by_status}" if by_status else ""),
        t("ov.todos", n=sum(len(todos[k]["todos"]) for k in with_todos), projects=len(with_todos), in_use=in_use),
        t("ov.alerts", n=active, log=log) if active or log else t("ov.no_alerts"),
        t("ov.messages", n=len(msgs)),
    ]
    lines = [Heading(t("pg.overview")), ""]
    for i, (key, name) in enumerate((("1", "sessions"), ("2", "todos"), ("3", "alerts"), ("4", "messages"))):
        lines.append(_row(i, sel, key, t(TAB_TEXT[name]), summaries[i]))
    latest = max(rows, key=_activity, default=None)  # real activity, not heartbeats
    if latest:
        age = humanize_age(max(0.0, (snap.get("now") or 0) - _activity(latest)))
        action = chat._safe(latest.get("last_action") or latest.get("task") or "-")
        lines += ["", "  " + t("pg.ov_latest", who=chat._safe(latest.get("identity")), age=age, action=action)]
    return lines


def sessions(snap, sel):
    rows = snap.get("sessions", [])
    lines = [Heading(t("dash.sessions", n=len(rows)))]
    if not rows:
        return lines + ["  " + t("pg.empty")]
    for i, r in enumerate(rows):
        status = r.get("effective_status", "offline")
        line = (f"{'▶' if i == sel else ' '} {STATUS_MARK.get(status, '?')} {chat._safe(r.get('identity'))}"
                f"  {status_label(status)}  · {humanize_age(r.get('age') or 0)}  · {chat._safe(r.get('task') or '-')}")
        lines.append(Selected(line) if i == sel else line)
    return lines


def session_detail(snap, ident):
    row = next((r for r in snap.get("sessions", []) if r.get("identity") == ident), None)
    if row is None:
        return [Heading(chat._safe(ident)), "  " + t("pg.gone")]
    key = row.get("project_key") or ""
    n = len(snap.get("todos", {}).get(key, {}).get("todos", [])) if key else 0
    fields = [
        ("pg.f_status", f"{status_label(row.get('effective_status'))} ({row.get('effective_reason') or '-'})"),
        ("pg.f_seen", f"{humanize_age(row.get('age') or 0)}"),
        ("pg.f_task", row.get("task") or "-"),
        ("pg.f_action", row.get("last_action") or "-"),
        ("pg.f_project", f"{key or '-'}  ({t('pg.f_todos', n=n)})"),
        ("pg.f_cwd", row.get("cwd") or "-"),
        ("pg.f_model", row.get("model") or "-"),
        ("pg.f_started", _when(row.get("started"))),
    ]
    return [Heading(chat._safe(ident))] + [f"  {t(k):<14} {chat._safe(v)}" for k, v in fields]


def todo_projects(snap, sel, show_all):
    keys = projects(snap, show_all)
    todos = snap.get("todos", {})
    hidden = sum(len(v["todos"]) for k, v in todos.items() if k not in keys)
    lines = [Heading(t("dash.todos_all" if show_all else "dash.todos", n=sum(len(todos[k]["todos"]) for k in keys)))]
    if not keys:
        lines.append("  " + t("pg.empty"))
    for i, key in enumerate(keys):
        who = ", ".join(chat._safe(s) for s in todos[key]["sessions"]) or t("dash.todos_no_session")
        line = f"{'▶' if i == sel else ' '} {chat._safe(key)} ({len(todos[key]['todos'])})  — {who}"
        lines.append(Selected(line) if i == sel else line)
    if hidden and not show_all:
        lines.append("  " + t("dash.todos_hidden", n=hidden))
    return lines


def project_todos(snap, key):
    entry = snap.get("todos", {}).get(key)
    if not entry:
        return [Heading(chat._safe(key)), "  " + t("pg.gone")]
    return todo_lines(key, entry, snap.get("now") or 0)


def alerts(snap):
    return alerts_lines(snap)


def messages(snap):
    return messages_lines(snap)
