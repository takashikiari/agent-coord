"""Everything the plugin injects into Claude's context: framing, escaping, truncation."""
import time

from agent_coord import chat
from agent_coord.i18n import t
from agent_coord.commands import humanize_age, last_action
from agent_coord.plugin import hookio

PREFIX = "[agent-coord] "


def frame():
    return PREFIX + t("hook.frame")


def direct():
    return PREFIX + t("hook.direct")


def clipped():
    return t("hook.clipped")


MAX_CHARS = 8000
MAX_MSGS = 50
MAX_SESSIONS = 10
FIELD_MAX = 100


def _clip(value):
    text = chat._safe(value)
    return text if len(text) <= FIELD_MAX else text[:FIELD_MAX - 1] + "…"


def warning(text):
    return PREFIX + "⚠ " + chat._safe(text)


def hub_from_state(state, now):
    since = state.get("since")
    err = state.get("error", "")
    try:
        age = humanize_age(now - float(since)) if since else ""
    except (TypeError, ValueError):
        age = ""
    head = t("hook.unreachable_for", age=age) if age else t("hook.unreachable")
    return head + (f" ({chat._safe(err)})" if err else "")


def hub_from_error(err):
    return t("hook.unreachable") + f" ({chat._safe(err)})"


def _note(remaining):
    return t("hook.unread_left", n=remaining)


def _join(lead, lines, remaining):
    return "\n".join([lead] + lines + ([_note(remaining)] if remaining else []))


def page_block(msgs, lead=None):
    """Render one page of unread messages; returns (text, n). The page is the first n messages in stream-id
    order that fit (so the cursor can always move past it: chat.ack_after_page), shown in send-time order (R34)."""
    lead = frame() if lead is None else lead
    msgs = chat.by_id(msgs or [])
    if not msgs:
        return "", 0
    page, shown = [], []
    for i, m in enumerate(msgs[:MAX_MSGS]):
        line = chat.format_msg(m)
        if page and len(_join(lead, shown + [line], len(msgs) - i - 1)) > MAX_CHARS:
            break
        page.append(m)
        shown.append(line)
    lines = [chat.format_msg(m) for m in chat.by_time(page)]  # same lines, same length, send-time order
    rest = len(msgs) - len(lines)
    text = _join(lead, lines, rest)
    if len(text) > MAX_CHARS:  # only a lone first message can be this large: clip it
        room = MAX_CHARS - len(_join(lead, [""], rest)) - 1
        room -= len(clipped()) - 1
        lines = [lines[0][:room] + clipped()]
        text = _join(lead, lines, rest)
    return text, len(lines)


def _task(value):
    return t("hook.quote", text=_clip(value)) if value else "-"


def sessions_block(rows, me):
    active = [r for r in rows or [] if r.get("effective_status") != "offline" and r.get("identity") != me]
    if not active:
        return PREFIX + t("hook.no_sessions")
    lines = [PREFIX + t("hook.sessions_head")]
    for r in active[:MAX_SESSIONS]:
        last = last_action(r)
        lines.append(f"  {_clip(r.get('identity'))} — {_clip(r.get('effective_status'))}"
                     f" — {_task(r.get('task'))}" + (f" — {_clip(last)}" if last else ""))
    if len(active) > MAX_SESSIONS:
        lines.append(f"  (+{len(active) - MAX_SESSIONS} — agent-coord sessions)")
    return "\n".join(lines)


def _fit(text, room):
    """Drop trailing lines until text fits in room chars; "" if even the first line does not."""
    lines = text.split("\n")
    while len("\n".join(lines)) > room and len(lines) > 1:
        lines.pop()
    fitted = "\n".join(lines)
    return fitted if len(fitted) <= room else ""


JOURNAL_MAX = 2000
JOURNAL_FIELD = 160
QUOTES = "„“”\"«»"


def _jclip(value):
    text = chat._safe(value)
    for q in QUOTES:
        text = text.replace(q, "'")
    return text if len(text) <= JOURNAL_FIELD else text[:JOURNAL_FIELD - 1] + "…"


def _origin(by, host):
    """Warning suffix when the claimed author's machine is not the host that really wrote the entry."""
    host = str(host or "").strip()
    machine = str(by or "").split("/", 1)[0]
    return " " + t("origin", host=_jclip(host)) if host and machine != host else ""


def _age(now, ts):
    try:
        return t("ago", age=humanize_age(now - float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _jentry(e):
    try:
        when = time.strftime("%m-%d %H:%M", time.localtime(float(e.get("ts"))))
    except (TypeError, ValueError, OverflowError, OSError):
        when = "?"
    kind = _clip(e.get("kind"))
    ref = _clip(e.get("ref") or "")
    ref = f" {ref[:7]}" if kind == "commit" and ref else (f" {ref}" if ref else "")
    text = t("hook.quote", text=_jclip(e.get("text")))
    return f"[{when}] {kind}{ref} {text} ({_clip(e.get('by'))}){_origin(e.get('by'), e.get('host'))}"


def _fit_lines(lines, room):
    """Clip each line to room, then drop trailing lines until the block fits."""
    clipped = [ln if len(ln) <= room else ln[:room - 1] + "…" for ln in lines]
    return _fit("\n".join(clipped), room)


def journal_block(key, stage, todos, recent, now):
    name = chat._safe(key)
    if not stage and not todos and not recent:
        return PREFIX + t("hook.journal_empty", name=name)
    lines = [PREFIX + t("hook.journal_head", name=name)]
    if stage:
        lines.append(t("hook.journal_stage", text=t("hook.quote", text=_jclip(stage.get("text"))),
                       by=_clip(stage.get("by")), age=_age(now, stage.get("ts")),
                       origin=_origin(stage.get("by"), stage.get("host"))))
    if todos:
        shown = "; ".join(f"{_clip(td.get('id'))} {t('hook.quote', text=_jclip(td.get('text')))}" for td in todos[:10])
        lines.append(t("hook.journal_open", n=len(todos), items=shown))
    if recent:
        lines.append(t("hook.journal_recent", items="; ".join(_jentry(e) for e in recent[:5])))
    lines.append(t("hook.journal_full"))
    return _fit_lines(lines, JOURNAL_MAX)


def journal_rule(cli, me=None):
    return t("hook.journal_rule", cli=cli, me=t("hook.you") if me is None else me)


def stage_reminder(keys, cli):
    return PREFIX + t("hook.stage_reminder", names=", ".join(chat._safe(k) for k in keys), cli=cli)


def session_header(me, hub, cli, rows, unread, journal=""):
    """Budget priority: unread (never cut) → journal → sessions list."""
    lines = [PREFIX + t("hook.you_are", me=me, hub=hub),
             PREFIX + t("hook.cli", cli=cli),
             PREFIX + journal_rule(cli, me)]
    tail = [unread] if unread else []
    if hub == "OK":
        if journal:
            room = min(JOURNAL_MAX, hookio.LIMIT - len("\n".join(lines + tail)) - 1)
            fitted = _fit(journal, room) if room > 0 else ""
            if fitted:
                lines.append(fitted)
        room = hookio.LIMIT - len("\n".join(lines + tail)) - 1
        sessions = _fit(sessions_block(rows, me), room)
        if sessions:
            lines.append(sessions)
    return "\n".join(lines + tail)
