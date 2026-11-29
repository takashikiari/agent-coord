"""Navigation of the interactive dashboard: which page is shown, the selected row, the scroll position.

Keys arrive as names ("0".."4", "?", "tab", "btab", "esc", "enter", "back", "up", "down", "pgup", "pgdn", "t",
"r", "q"), so the state machine is testable without a terminal; dashboard.py maps curses keys to them.
Pages: overview (home, a menu of the other pages), sessions -> one session, todos -> one project's todos, alerts,
messages, and help. 0 or Esc goes to the overview from any page; ← from a detail page back to its list.
"""
from agent_coord import dashboard_chrome as chrome
from agent_coord import dashboard_pages as pages

ORDER = ("overview", "sessions", "todos", "alerts", "messages")
PAGES = {"0": "overview", "1": "sessions", "2": "todos", "3": "alerts", "4": "messages"}
LISTS = ("overview", "sessions", "todos")
EVERYWHERE = (("1-4", "key.pages"), ("?", "key.help"), ("r", "key.refresh"), ("q", "key.quit"))


class Nav:
    def __init__(self):
        self.page, self.detail, self.offset, self.show_all, self.back_to = "overview", None, 0, False, "overview"
        self.sel = {"overview": 0, "sessions": 0, "todos": 0}

    def _items(self, snap):
        if self.page == "overview":
            return list(ORDER[1:])
        if self.page == "sessions":
            return [r.get("identity", "") for r in snap.get("sessions", [])]
        if self.page == "todos":
            return pages.projects(snap, self.show_all)
        return []

    def _go(self, page):
        self.page, self.detail, self.offset = page, None, 0

    def handle(self, key, snap, height=40):
        """Apply one key; returns "quit", "refresh" or None."""
        if key == "q":
            return "quit"
        if key == "r":
            return "refresh"
        if key == "?":
            if self.page == "help":
                self._go(self.back_to)
            else:
                self.back_to = self.page
                self._go("help")
        elif key == "esc":
            self._go("overview")
        elif key in PAGES:
            self._go(PAGES[key])
        elif key in ("tab", "btab"):
            here = ORDER.index(self.page) if self.page in ORDER else 0
            self._go(ORDER[(here + (1 if key == "tab" else -1)) % len(ORDER)])
        elif key == "back" and self.detail is not None:
            self.detail, self.offset = None, 0
        elif key == "t" and self.page == "todos" and self.detail is None:
            self.show_all, self.sel["todos"] = not self.show_all, 0
        elif self.page in LISTS and self.detail is None:
            self._move_in_list(key, snap, height)
        else:
            step = {"down": 1, "up": -1, "pgdn": max(1, height - 10), "pgup": -max(1, height - 10)}.get(key, 0)
            self.offset = max(0, self.offset + step)
        return None

    def _move_in_list(self, key, snap, height):
        items = self._items(snap)
        if not items:
            return
        sel = min(self.sel[self.page], len(items) - 1)
        if key == "enter":
            if self.page == "overview":
                self._go(items[sel])
            else:
                self.detail, self.offset = items[sel], 0
            return
        step = {"down": 1, "up": -1, "pgdn": max(1, height - 10), "pgup": -max(1, height - 10)}.get(key, 0)
        self.sel[self.page] = max(0, min(len(items) - 1, sel + step))

    def _sel(self, snap):
        n = len(self._items(snap))
        self.sel[self.page] = max(0, min(self.sel[self.page], n - 1)) if n else 0
        return self.sel[self.page]

    def body(self, snap):
        if self.page == "help":
            return chrome.help_lines()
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
        return pages.overview(snap, self._sel(snap))

    def hints(self):
        """The keys usable on this page, most useful first; the global ones last."""
        if self.page == "help":
            return (("↑↓", "key.scroll"), ("?", "key.help_close"), ("Esc", "key.overview"), ("q", "key.quit"))
        if self.detail is not None:
            here = (("↑↓", "key.scroll"), ("←", "key.back"), ("Esc", "key.overview"))
        elif self.page == "overview":
            here = (("↑↓", "key.select"), ("Enter", "key.open"), ("Tab", "key.next"))
        elif self.page == "todos":
            here = (("↑↓", "key.select"), ("Enter", "key.open_todos"), ("t", "key.all_projects"),
                    ("Esc", "key.overview"))
        elif self.page == "sessions":
            here = (("↑↓", "key.select"), ("Enter", "key.open"), ("Esc", "key.overview"))
        else:
            here = (("↑↓", "key.scroll"), ("Esc", "key.overview"))
        return here + EVERYWHERE

    def view(self, snap, width=100, height=40):
        """The screen: status line, tabs, the page (scrolled so a list's selected row stays visible), the keys."""
        width = max(30, width)
        crumb = self.detail if self.detail is not None else ""
        tab_page = self.page if self.page in ORDER else ""
        tabs = chrome.tab_bar(tab_page, crumb)
        if len(tabs) > width:  # the › name only when it fits; the highlighted tab still says where you are
            tabs = chrome.tab_bar(tab_page)
        head = [chrome.top_line(snap, width), chrome.separator(width), tabs, chrome.separator(width)]
        foot = [chrome.separator(width)] + chrome.key_bar(self.hints(), width)
        body = self.body(snap)
        room = max(1, height - len(head) - len(foot))
        if self.page in LISTS and self.detail is None:
            row = self._sel(snap) + 1  # the page's title is line 0
            self.offset = min(max(self.offset, row - room + 1), row)
        self.offset = max(0, min(self.offset, max(0, len(body) - room)))
        shown = body[self.offset:self.offset + room]
        shown += [""] * (room - len(shown))  # the key bar stays at the bottom
        return [_fit(line, width) for line in head + shown + foot]


def _fit(line, width):
    from agent_coord.dashboard_view import _clip
    return chrome.clip(line, width) if isinstance(line, chrome.Styled) else _clip(line, width)
