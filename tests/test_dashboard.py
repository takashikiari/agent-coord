"""`agent-coord dashboard`: snapshot, the supervisor's alert rules over time, rendering, the window launcher."""
import subprocess

import pytest

from agent_coord import chat, cli, config, dashboard, dashboard_data, dashboard_view, sessions
from agent_coord.identity import Identity
from agent_coord.resp import HubUnavailable


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def _watch(hub_url, clock, peers=()):
    return dashboard_data.Watch(config.connect, hub_url, list(peers), clock=clock)


def test_a_snapshot_shows_sessions_messages_and_peers(hub_url, client):
    clock = Clock()
    me = Identity("laptop", "myapp", "aaaaaa")
    sessions.register(client, me, "/w", now=clock.now)
    sessions.set_task(client, me.full, "writing the docs", now=clock.now)
    chat.send(client, me.full, "desktop/myapp", "hello desktop", now=clock.now)
    snap = _watch(hub_url, clock, ["desktop"]).tick()
    assert snap["hub_ok"] and [r["identity"] for r in snap["sessions"]] == [me.full]
    assert [m["text"] for m in snap["messages"]] == ["hello desktop"]
    assert snap["peers"] == [{"peer": "desktop", "host": "", "last_ok": None, "skew": None, "error": "",
                              "error_at": None}]
    text = "\n".join(dashboard_view.render(snap, width=200, height=100))
    assert me.full in text and "writing the docs" in text and "hello desktop" in text


def test_alerts_follow_the_supervisor_rules(hub_url, client):
    clock = Clock()
    me = Identity("laptop", "myapp", "bbbbbb")
    sessions.register(client, me, "/w", now=clock.now)
    watch = _watch(hub_url, clock)
    watch.tick()  # baseline
    sessions.set_status(client, me.full, "usage-limit", now=clock.now + 10)
    clock.now += 10
    snap = watch.tick()
    assert snap["active"] == [(me.full, "usage")] and len(snap["log"]) == 1
    sessions.set_status(client, me.full, "working", now=clock.now + 10)
    clock.now += 10
    snap = watch.tick()
    assert snap["active"] == [] and len(snap["log"]) == 2  # the recovery is logged too


def test_hub_down_then_back(hub_url):
    clock, up = Clock(), {"ok": False}

    def connect(url):
        if not up["ok"]:
            raise HubUnavailable("hub 127.0.0.1:1 unreachable")
        return config.connect(url)

    watch = dashboard_data.Watch(connect, hub_url, [], clock=clock)
    first, second = watch.tick(), watch.tick()
    assert not first["hub_ok"] and first["active"] == []      # one failed check is not an alert yet
    assert second["active"] == [("hub", "down")]
    assert "unreachable" in "\n".join(dashboard_view.render(second))
    up["ok"] = True
    third = watch.tick()
    assert third["hub_ok"] and third["active"] == [] and len(third["log"]) == 2


def test_render_clips_and_scrolls():
    snap = {"hub_ok": True, "now": 0, "backend": "sqlite", "hub": "sqlite:///h.db", "peers": [], "active": [],
            "log": [], "messages": [],
            "sessions": [{"identity": f"laptop/p/{i:06d}", "effective_status": "working", "age": 1,
                          "task": "x" * 300} for i in range(30)]}
    lines = dashboard_view.render(snap, width=40, height=12)
    assert len(lines) == 12 and all(len(line) <= 40 for line in lines)
    assert "q " in lines[-1]
    scrolled = dashboard_view.render(snap, width=40, height=12, offset=5)
    assert scrolled[2] != lines[2] and scrolled[0] == lines[0]  # header fixed, body moved
    end = dashboard_view.render(snap, width=40, height=12, offset=10**6)  # clamped: the last body line shows
    assert end[-3].startswith("Latest messages") or end[-3].startswith("Ultimele mesaje")


def test_window_command_per_platform():
    argv = ["/py", "/ac", "dashboard"]
    has = {"tmux", "gnome-terminal"}.__contains__
    which = lambda n: f"/usr/bin/{n}" if has(n) else None  # noqa: E731
    assert dashboard.window_command(argv, {"TMUX": "x"}, "linux", which)[:3] == ["tmux", "split-window", "-h"]
    assert dashboard.window_command(argv, {"DISPLAY": ":0"}, "linux", which) == ["gnome-terminal", "--", *argv]
    assert dashboard.window_command(argv, {}, "linux", which) is None  # no desktop, no tmux (e.g. over SSH)
    mac = dashboard.window_command(["/a b/py", 'q"x'], {}, "darwin", which)
    assert mac[0] == "osascript" and '\\"' in mac[2] and "do script" in mac[2]


def test_open_window_starts_it_detached(monkeypatch):
    seen = []
    monkeypatch.setattr(dashboard, "window_command", lambda argv, *a: ["term", "-e", *argv])
    out = []
    assert dashboard.open_window(2, popen=lambda cmd, **kw: seen.append((cmd, kw)), out=out.append) == 0
    cmd, kw = seen[0]
    assert cmd[-3:] == ["dashboard", "--interval", "2"] and kw["start_new_session"] is True
    assert "new terminal window" in out[0] or "fereastră nouă" in out[0]


def test_open_window_without_a_terminal_explains(monkeypatch):
    monkeypatch.setattr(dashboard, "window_command", lambda *a: None)
    out = []
    assert dashboard.open_window(3, popen=lambda *a, **k: pytest.fail("no window"), out=out.append) == 1
    assert "dashboard" in out[0]


def test_cli_once_prints_without_a_tty(hub_url, client, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", hub_url)
    chat.send(client, "laptop/p/cccccc", "all", "visible in the view")
    assert cli.main(["dashboard", "--once"]) == 0
    assert "visible in the view" in capsys.readouterr().out
    with pytest.raises(ValueError):
        dashboard.cmd_dashboard(type("A", (), {"interval": 0, "window": False, "once": True})(), None)


def test_the_plugin_command_opens_a_window():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "commands" / "coord-dashboard.md").read_text()
    assert text.startswith("---\ndescription:") and "dashboard --window" in text


def test_the_window_runs_this_agent_coord(monkeypatch):
    """The new window runs this very Python and checkout (service.default_command), not whatever is on PATH."""
    from agent_coord import service
    seen = []
    monkeypatch.setattr(dashboard, "window_command", lambda argv, *a: argv)
    dashboard.open_window(3, popen=lambda cmd, **kw: seen.append(cmd), out=lambda _t: None)
    assert seen[0][:2] == service.default_command() and isinstance(subprocess.DEVNULL, int)
