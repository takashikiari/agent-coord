"""The frame around every dashboard page: a status line, the tab bar (where you are, how to go elsewhere), the key
bar (what you can press here, keys drawn as buttons), separators, and the help page.

A Styled line is a plain str (what tests and --once see) that also carries its parts and their styles, so the
live view can draw a key in reverse video next to its plain label."""
import time

from agent_coord import chat
from agent_coord.commands import humanize_age
from agent_coord.i18n import t

TABS = (("0", "overview"), ("1", "sessions"), ("2", "todos"), ("3", "alerts"), ("4", "messages"), ("5", "settings"))
TAB_TEXT = {"overview": "tab.overview", "sessions": "tab.sessions", "todos": "tab.todos", "alerts": "tab.alerts",
            "messages": "tab.messages", "settings": "tab.settings"}
STATUS_TEXT = {"working": "st.working", "standby": "st.standby", "waiting-task": "st.waiting-task",
               "usage-limit": "st.usage-limit", "offline": "st.offline"}
GAP = "   "


class Styled(str):
    """A line made of (text, style) parts; style is "plain", "key", "tab", "tab_on", "dim" or "head"."""

    parts = ()


def styled(parts):
    line = Styled("".join(text for text, _ in parts))
    line.parts = tuple(parts)
    return line


def clip(line, width):
    """A Styled line cut to `width`, its parts cut with it."""
    if len(line) <= width:
        return line
    out, left = [], max(0, width - 1)
    for text, style in line.parts:
        if left <= 0:
            break
        out.append((text[:left], style))
        left -= len(text[:left])
    return styled(out + [("…", "dim")])


def separator(width):
    return styled([("─" * width, "dim")])


def status_label(status):
    return t(STATUS_TEXT[status]) if status in STATUS_TEXT else status


def top_line(snap, width):
    """agent-coord · the hub · each peer's sync, with the time on the right."""
    if snap.get("hub_ok"):
        hub = t("ch.hub_local") if snap.get("backend") == "sqlite" else t("ch.hub_other", backend=snap.get("backend"))
    else:
        hub = t("ch.hub_down")
    bits = ["agent-coord", hub]
    now = snap.get("now") or 0
    for p in snap.get("peers", []):
        if p["last_ok"] is None:
            bits.append(t("ch.peer_never", peer=p["peer"]))
        else:
            bits.append(t("ch.peer_ok", peer=p["peer"], age=humanize_age(max(0.0, now - p["last_ok"]))))
    left = " · ".join(bits)
    clock = time.strftime("%H:%M", time.localtime(now)) if now else ""
    pad = max(2, width - len(left) - len(clock))
    return styled([(left, "head" if snap.get("hub_ok") else "key"), (" " * pad, "plain"), (clock, "dim")])


def tab_bar(page, crumb="", compact=False):
    """Every page with its key; the current one highlighted; a detail page adds › its name; compact: no "help"
    word after the ? button (narrow windows)."""
    parts = [(" ", "plain")]
    for key, name in TABS:
        label = f" {key} {t(TAB_TEXT[name])} "
        parts += [(label, "tab_on" if name == page else "tab"), (" ", "plain")]
    if crumb:
        parts.append((f" › {chat._safe(crumb)}", "head"))
    parts += [(" " if compact else GAP, "plain"), (" ? ", "key")] + ([] if compact else [(" " + t("key.help"), "plain")])
    return styled(parts)


def key_bar(hints, width):
    """The keys usable here as [key] label chips, wrapped onto as many lines as the width needs (never cut)."""
    lines, current, used = [], [(" ", "plain")], 1
    for key, label in hints:
        chip = [(f" {key} ", "key"), (" " + t(label), "plain"), (GAP, "plain")]
        size = sum(len(text) for text, _ in chip)
        if used + size > width and used > 1:
            lines.append(styled(current))
            current, used = [(" ", "plain")], 1
        current += chip
        used += size
    lines.append(styled(current))
    return lines


HELP = (
    ("help.everywhere", (("0 / Esc", "key.overview"), ("1-4", "key.pages"), ("Tab", "key.next"),
                         ("?", "key.help_toggle"), ("r", "key.refresh"), ("q", "key.quit"))),
    ("help.lists", (("↑ ↓", "key.select"), ("PgUp PgDn", "key.page_move"), ("Enter", "key.open"))),
    ("help.details", (("↑ ↓", "key.scroll"), ("← / Backspace", "key.back"))),
    ("help.todos", (("t", "key.all_projects"),)),
)


def help_lines():
    out = [styled([(t("help.title"), "head")]), ""]
    for section, rows in HELP:
        out.append(styled([("  " + t(section), "head")]))
        for key, label in rows:
            out.append(styled([("    ", "plain"), (f" {key} ".ljust(17), "key"), ("  " + t(label), "plain")]))
        out.append("")
    return out
