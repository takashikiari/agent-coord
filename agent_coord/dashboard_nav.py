"""Navigation of the interactive dashboard: which page is shown, the selected row, the scroll position.

Keys arrive as names ("1".."4", "esc", "enter", "back", "up", "down", "pgup", "pgdn", "t", "r", "q"), so the
state machine is testable without a terminal; dashboard.py maps curses keys to them.
Pages: overview (home), sessions -> one session, todos -> one project's todos, alerts, messages.
Esc goes back to the overview from any page; "back" (← or Backspace) goes from a detail page to its list.
"""
from agent_coord import dashboard_pages as pages
from agent_coord.dashboard_view import _clip, header
from agent_coord.i18n import t

PAGES = {"1": "sessions", "2": "todos", "3": "alerts", "4": "messages"}
LISTS = ("sessions", "todos")


class Nav:
    def __init__(self):
        self.page, self.detail, self.offset, self.show_all = "overview", None, 0, False
        self.sel = {"sessions": 0, "todos": 0}

    def _items(self, snap):
        if self.page == "sessions":
            return [r.get("identity", "") for r in snap.get("sessions", [])]
        if self.page == "todos":
            return pages.projects(snap, self.show_all)
        return []

    def handle(self, key, snap, height=40):
        """Apply one key; returns "quit", "refresh" or None."""
        if key == "q":
            return "quit"
        if key == "r":
            return "refresh"
        if key == "esc":
            self.page, self.detail, self.offset = "overview", None, 0
        elif key in PAGES:
            self.page, self.detail, self.offset = PAGES[key], None, 0
        elif key == "back" and self.detail is not None:
            self.detail, self.offset = None, 0
        elif key == "t" and self.page == "todos" and self.detail is None:
            self.show_all, self.sel["todos"] = not self.show_all, 0
        elif self.page in LISTS and self.detail is None:
            self._move_in_list(key, snap, height)
        else:
            step = {"down": 1, "up": -1, "pgdn": max(1, height - 8), "pgup": -max(1, height - 8)}.get(key, 0)
            self.offset = max(0, self.offset + step)
        return None

    def _move_in_list(self, key, snap, height):
        items = self._items(snap)
        if not items:
            return
        sel = min(self.sel[self.page], len(items) - 1)
        if key == "enter":
            self.detail, self.offset = items[sel], 0
            return
        step = {"down": 1, "up": -1, "pgdn": max(1, height - 8), "pgup": -max(1, height - 8)}.get(key, 0)
        self.sel[self.page] = max(0, min(len(items) - 1, sel + step))

    def body(self, snap):
        if self.page == "sessions":
            if self.detail is not None:
                return pages.session_detail(snap, self.detail)
            return pages.sessions(snap, self._sel(snap))
        if self.page == "todos":
            if self.detail is not None:
                return pages.project_todos(snap, self.detail)
            return pages.todo_projects(snap, self._sel(snap), self.show_all)
        if self.page == "alerts":
            return pages.alerts(snap)
        if self.page == "messages":
            return pages.messages(snap)
        return pages.overview(snap)

    def _sel(self, snap):
        n = len(self._items(snap))
        self.sel[self.page] = max(0, min(self.sel[self.page], n - 1)) if n else 0
        return self.sel[self.page]

    def keys_hint(self):
        if self.page == "overview":
            return t("pg.keys_overview")
        if self.detail is not None:
            return t("pg.keys_detail")
        if self.page in LISTS:
            return t("pg.keys_todos" if self.page == "todos" else "pg.keys_list")
        return t("pg.keys_page")

    def view(self, snap, width=100, height=40):
        """The screen: hub header, the page (scrolled so a list's selected row stays visible), the key hints."""
        width = max(20, width)
        head = header(snap) + [""]
        body = self.body(snap)
        foot = ["", self.keys_hint()]
        room = max(1, height - len(head) - len(foot))
        if self.page in LISTS and self.detail is None:
            row = self._sel(snap) + 1  # the page's title is line 0
            self.offset = min(max(self.offset, row - room + 1), row)
        self.offset = max(0, min(self.offset, max(0, len(body) - room)))
        return [_clip(line, width) for line in head + body[self.offset:self.offset + room] + foot]
