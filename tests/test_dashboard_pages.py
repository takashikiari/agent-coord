"""The paged dashboard: overview, sessions (+ details), todos per project (+ a project's todos), alerts, messages;
1-4 pick a page, Enter opens the selected row, Esc goes back to the overview, ← back to the list."""
import types

import pytest

from agent_coord import dashboard, dashboard_nav, dashboard_pages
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
    return {"now": 100, "hub_ok": True, "backend": "sqlite", "hub": "sqlite:///h", "peers": [], "sessions": rows,
            "todos": todos, "active": [("laptop/a/aaaaaa", "usage")], "log": [(99, "⏸ usage limit")],
            "messages": [{"id": f"{i}-0", "from": "laptop/a/aaaaaa", "to": "all", "text": f"m{i}", "ts": i}
                         for i in range(12)]}


def _text(nav, snap, height=40):
    return "\n".join(nav.view(snap, 200, height))


def test_the_overview_is_a_summary_without_lists():
    snap, nav = _snap(), dashboard_nav.Nav()
    text = _text(nav, snap)
    assert "working 1" in text and "waiting-task 1" in text
    assert "Alerts: 1 active" in text and "Todos: 2 open in 2 projects (1 in use now)" in text
    assert "laptop/a/aaaaaa" in text and "Edit x" in text   # the latest real activity, not the latest heartbeat
    assert "what T40 is" not in text and "m11" not in text  # no long lists on the overview


def test_number_keys_pick_pages_and_esc_returns_to_the_overview():
    snap, nav = _snap(), dashboard_nav.Nav()
    for key, page in (("1", "sessions"), ("2", "todos"), ("3", "alerts"), ("4", "messages")):
        nav.handle(key, snap)
        assert nav.page == page
        nav.handle("esc", snap)
        assert nav.page == "overview" and nav.detail is None


def test_sessions_select_and_open_details():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("1", snap)
    assert "▶ ● laptop/a/aaaaaa" in _text(nav, snap)
    nav.handle("up", snap)                      # can't go above the first
    nav.handle("down", snap)
    nav.handle("down", snap)                    # nor below the last
    assert "▶ ◐ desktop/b/bbbbbb" in _text(nav, snap)
    nav.handle("up", snap)
    nav.handle("enter", snap)
    text = _text(nav, snap)
    assert nav.detail == "laptop/a/aaaaaa" and "github.com/me/a" in text and "1 open todos" in text
    nav.handle("back", snap)
    assert nav.detail is None and nav.page == "sessions"
    nav.handle("enter", snap)
    nav.handle("esc", snap)                     # Esc: straight to the overview, from a detail page too
    assert nav.page == "overview" and nav.detail is None


def test_todos_list_projects_with_counts_then_one_project():
    snap, nav = _snap(), dashboard_nav.Nav()
    nav.handle("2", snap)
    text = _text(nav, snap)
    assert "github.com/me/a (1)" in text and "github.com/me/idle" not in text and "what T40 is" not in text
    nav.handle("t", snap)                       # every project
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
    assert "m0" in text and "m11" in text       # the page shows all the messages in the snapshot


def test_quit_and_refresh_are_returned():
    snap, nav = _snap(), dashboard_nav.Nav()
    assert nav.handle("q", snap) == "quit" and nav.handle("r", snap) == "refresh"
    assert nav.handle(None, snap) is None


def test_the_selected_row_stays_visible_in_a_small_window():
    snap = _snap()
    snap["sessions"] = [dict(snap["sessions"][0], identity=f"laptop/a/{i:06d}") for i in range(40)]
    nav = dashboard_nav.Nav()
    nav.handle("1", snap, height=12)
    for _ in range(30):
        nav.handle("down", snap, height=12)
    lines = nav.view(snap, 200, 12)
    assert len(lines) == 12 and any(isinstance(ln, dashboard_pages.Selected) and "000030" in ln for ln in lines)


def test_a_clipped_selected_row_stays_selected():
    assert isinstance(_clip(dashboard_pages.Selected("x" * 50), 10), dashboard_pages.Selected)
    assert isinstance(_clip(Heading("x" * 50), 10), Heading)


def test_curses_keys_map_to_names():
    fake = types.SimpleNamespace(KEY_ENTER=343, KEY_UP=259, KEY_DOWN=258, KEY_PPAGE=339, KEY_NPAGE=338,
                                 KEY_LEFT=260, KEY_BACKSPACE=263)
    got = [dashboard.key_name(k, fake) for k in (27, 10, 259, 258, 260, 127, ord("1"), ord("Q"), ord("j"), ord("x"))]
    assert got == ["esc", "enter", "up", "down", "back", "back", "1", "q", "down", None]
