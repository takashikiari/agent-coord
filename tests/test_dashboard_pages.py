"""The paged dashboard: a tab bar and a key bar on every page, the overview as a menu, sessions (+ details), todos
per project (+ a project's todos), alerts, messages, help. 0/Esc overview, 1-4 pages, Tab next, ? help."""
import types

import pytest

from agent_coord import dashboard, dashboard_chrome, dashboard_nav, dashboard_pages
from agent_coord.dashboard_view import Heading, _clip


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AGENT_COORD_LANG", "en")


def _snap():
    rows = [
        {"identity": "laptop/a/aaaaaa", "effective_status": "working", "effective_reason": "activity", "age": 3,
         "task": "writing", "last_action": "Edit x", "last_activity": 90, "last_seen": 95, "cwd": "/w/a",
         "project_key": "github.com/me/a", "model": "m", "started": 10},
        {"identity": "desktop/b/bbbbbb", "effective_status": "waiting-task", "age": 30, "task": "idle",
         "last_activity": 50, "last_seen": 99, "project_key": ""},
    ]
    todos = {"github.com/me/a": {"active": True, "sessions": ["laptop/a/aaaaaa"],
                                 "todos": [{"id": "T40", "text": "what T40 is", "by": "laptop/a/aaaaaa", "ts": 0}]},
             "github.com/me/idle": {"active": False, "sessions": [],
                                    "todos": [{"id": "T1", "text": "idle one", "by": "x", "ts": 0}]}}
    return {"now": 100, "hub_ok": True, "backend": "sqlite", "hub": "sqlite:///h",
            "peers": [{"peer": "desktop", "host": "", "last_ok": 98, "skew": 0, "error": "", "error_at": None}],
            "sessions": rows, "todos": todos, "active": [("laptop/a/aaaaaa", "usage")], "log": [(99, "⏸ usage limit")],
            "messages": [{"id": f"{i}-0", "from": "laptop/a/aaaaaa", "to": "all", "text": f"m{i}", "ts": i}
                         for i in range(12)]}


def _screen(nav, snap, width=200, height=40):
    return nav.view(snap, width, height)


def _text(nav, snap, **kw):
    return "\n".join(_screen(nav, snap, **kw))


def test_every_page_shows_the_tabs_and_its_keys():
    snap = _snap()
    for keys in ([], ["1"], ["2"], ["3"], ["4"], ["1", "enter"], ["?"]):
        nav = dashboard_nav.Nav()
        for k in keys:
            nav.handle(k, snap)
        text = _text(nav, snap)
        for tab in ("0 Overview", "1 Sessions", "2 Todos", "3 Alerts", "4 Messages", "help"):
            assert tab in text, (keys, tab)
        assert " q " in text and "quit" in text and " r " in text   # quit and refresh are always listed


def test_the_current_tab_is_highlighted():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("2", snap)
    tabs = _screen(nav, snap)[2]
    on = [text for text, style in tabs.parts if style == "tab_on"]
    assert on == [" 2 Todos "]


def test_the_key_bar_wraps_instead_of_cutting():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("2", snap)
    lines = _screen(nav, snap, width=50, height=30)
    last_sep = max(i for i, line in enumerate(lines) if line.startswith("─"))
    keys_text = " ".join(lines[last_sep + 1:])
    assert len(lines) - last_sep - 1 > 1                              # it took more than one line here
    for label in ("select", "its todos", "all projects", "overview", "pages", "help", "refresh", "quit"):
        assert label in keys_text, label
    assert all(len(line) <= 50 for line in lines)


def test_the_overview_is_a_menu_of_the_pages():
    snap, nav = _snap(), dashboard_nav.Nav()
    text = _text(nav, snap)
    assert "▶ 1  Sessions" in text and "2  Todos" in text and "3  Alerts" in text and "4  Messages" in text
    assert "1 working" in text and "1 waiting for a task" in text     # status words, not raw names
    assert "Edit x" in text                                          # the latest real activity
    assert "what T40 is" not in text and "m11" not in text           # a summary, no long lists
    nav.handle("down", snap)
    nav.handle("enter", snap)
    assert nav.page == "todos"


def test_number_keys_tab_zero_and_esc():
    snap, nav = _snap(), dashboard_nav.Nav()
    for key, page in (("1", "sessions"), ("2", "todos"), ("3", "alerts"), ("4", "messages")):
        nav.handle(key, snap)
        assert nav.page == page
        nav.handle("esc", snap)
        assert nav.page == "overview" and nav.detail is None
    nav.handle("tab", snap)
    nav.handle("tab", snap)
    assert nav.page == "todos"
    nav.handle("btab", snap)
    assert nav.page == "sessions"
    nav.handle("0", snap)
    assert nav.page == "overview"


def test_help_opens_and_closes_back_where_you_were():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("3", snap)
    nav.handle("?", snap)
    text = _text(nav, snap)
    assert nav.page == "help" and "On every page" in text and "back to the list" in text
    nav.handle("?", snap)
    assert nav.page == "alerts"


def test_sessions_select_and_open_details():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("1", snap)
    assert "▶ ● laptop/a/aaaaaa  working" in _text(nav, snap)
    nav.handle("up", snap)                      # can't go above the first
    nav.handle("down", snap)
    nav.handle("down", snap)                    # nor below the last
    assert "▶ ◐ desktop/b/bbbbbb  waiting for a task" in _text(nav, snap)
    nav.handle("up", snap)
    nav.handle("enter", snap)
    text = _text(nav, snap)
    assert nav.detail == "laptop/a/aaaaaa" and "github.com/me/a" in text and "1 open todos" in text
    assert "› laptop/a/aaaaaa" in text and "back to the list" in text
    nav.handle("back", snap)
    assert nav.detail is None and nav.page == "sessions"
    nav.handle("enter", snap)
    nav.handle("esc", snap)
    assert nav.page == "overview" and nav.detail is None


def test_todos_list_projects_with_counts_then_one_project():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("2", snap)
    text = _text(nav, snap)
    assert "github.com/me/a (1)" in text and "github.com/me/idle" not in text and "what T40 is" not in text
    nav.handle("t", snap)
    assert "github.com/me/idle (1)" in _text(nav, snap)
    nav.handle("down", snap)
    nav.handle("enter", snap)
    assert nav.detail == "github.com/me/idle" and "idle one" in _text(nav, snap)
    nav.handle("back", snap)
    nav.handle("up", snap)
    nav.handle("enter", snap)
    assert "T40  what T40 is" in _text(nav, snap)


def test_alerts_and_messages_pages():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("3", snap)
    assert "⏸ usage limit" in _text(nav, snap)
    nav.handle("4", snap)
    text = _text(nav, snap)
    assert "m0" in text and "m11" in text


def test_quit_and_refresh_are_returned():
    snap, nav = _snap(), dashboard_nav.Nav()
    assert nav.handle("q", snap) == "quit" and nav.handle("r", snap) == "refresh"
    assert nav.handle(None, snap) is None


def test_the_selected_row_stays_visible_and_the_keys_stay_at_the_bottom():
    snap = _snap()
    snap["sessions"] = [dict(snap["sessions"][0], identity=f"laptop/a/{i:06d}") for i in range(40)]
    nav = dashboard_nav.Nav()
    nav.handle("1", snap, height=16)
    for _ in range(30):
        nav.handle("down", snap, height=16)
    lines = nav.view(snap, 200, 16)
    assert len(lines) == 16 and any(isinstance(ln, dashboard_pages.Selected) and "000030" in ln for ln in lines)
    assert "quit" in lines[-1] or "quit" in lines[-2]


def test_clipping_keeps_the_kind_and_the_styles():
    assert isinstance(_clip(dashboard_pages.Selected("x" * 50), 10), dashboard_pages.Selected)
    assert isinstance(_clip(Heading("x" * 50), 10), Heading)
    line = dashboard_chrome.styled([("abcdef", "key"), ("ghij", "plain")])
    cut = dashboard_chrome.clip(line, 8)
    assert cut == "abcdefg…" and cut.parts[0] == ("abcdef", "key")


def test_curses_keys_map_to_names():
    fake = types.SimpleNamespace(KEY_ENTER=343, KEY_UP=259, KEY_DOWN=258, KEY_PPAGE=339, KEY_NPAGE=338,
                                 KEY_LEFT=260, KEY_BACKSPACE=263, KEY_BTAB=353)
    keys = (27, 10, 259, 258, 260, 127, 9, 353, ord("0"), ord("?"), ord("1"), ord("Q"), ord("j"), ord("x"))
    assert [dashboard.key_name(k, fake) for k in keys] == [
        "esc", "enter", "up", "down", "back", "back", "tab", "btab", "0", "?", "1", "q", "down", None]
