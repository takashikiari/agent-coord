"""The dashboard's todos: open todos per project, the projects sessions work on now first, `t` for all."""
from agent_coord import cli, config, dashboard_data, dashboard_view, identity, journal, sessions
from agent_coord.identity import Identity


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def test_a_session_remembers_its_project_key(client, tmp_path):
    me = Identity("laptop", "myapp", "aaaaaa")
    sessions.register(client, me, str(tmp_path), project_key="github.com/me/myapp")
    assert sessions.get(client, me.full)["project_key"] == "github.com/me/myapp"
    other = Identity("laptop", "solo", "bbbbbb")
    sessions.register(client, other, str(tmp_path))  # computed from the folder when not given
    assert sessions.get(client, other.full)["project_key"].startswith("local/")


def test_open_todos_per_project_with_their_sessions(hub_url, client):
    clock = Clock()
    me = Identity("laptop", "myapp", "cccccc")
    sessions.register(client, me, "/nowhere", project_key="github.com/me/myapp", now=clock.now)
    journal.add_todo(client, "github.com/me/myapp", "write the docs", me.full, now=clock.now - 3600)
    journal.add_todo(client, "github.com/me/other", "an idle project's todo", me.full, now=clock.now)
    done = journal.add_todo(client, "github.com/me/myapp", "already done", me.full, now=clock.now)
    journal.done_todo(client, "github.com/me/myapp", done, me.full)
    snap = dashboard_data.Watch(config.connect, hub_url, [], clock=clock).tick()
    mine, idle = snap["todos"]["github.com/me/myapp"], snap["todos"]["github.com/me/other"]
    assert mine["active"] and mine["sessions"] == [me.full] and [t["text"] for t in mine["todos"]] == ["write the docs"]
    assert not idle["active"] and idle["sessions"] == []

    text = "\n".join(dashboard_view.render(snap, width=200, height=200))
    assert "T1  write the docs" in text and "github.com/me/myapp" in text
    assert "an idle project's todo" not in text and "+1 " in text      # hidden until `t`
    everything = "\n".join(dashboard_view.render(snap, width=200, height=200, show_all=True))
    assert "an idle project's todo" in everything and "already done" not in everything


def test_a_session_without_a_key_gets_one_from_its_local_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_COORD_HOST", "laptop")
    row = {"machine": identity.local_host(), "cwd": str(tmp_path)}
    assert dashboard_data._local_key(row).startswith("local/")
    assert dashboard_data._local_key({"machine": "desktop", "cwd": str(tmp_path)}) == ""  # another machine's
    assert dashboard_data._local_key({"machine": identity.local_host(), "cwd": str(tmp_path / "gone")}) == ""


def test_offline_sessions_do_not_make_a_project_active(hub_url, client):
    clock = Clock()
    me = Identity("laptop", "myapp", "dddddd")
    sessions.register(client, me, "/nowhere", project_key="github.com/me/myapp", now=clock.now)
    sessions.set_status(client, me.full, "offline", reason="ended", now=clock.now)
    journal.add_todo(client, "github.com/me/myapp", "later", me.full, now=clock.now)
    snap = dashboard_data.Watch(config.connect, hub_url, [], clock=clock).tick()
    assert not snap["todos"]["github.com/me/myapp"]["active"]


def test_cli_once_all_todos(hub_url, client, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", hub_url)
    journal.add_todo(client, "github.com/me/idle", "find me with --all-todos", "laptop/p/eeeeee")
    assert cli.main(["dashboard", "--once"]) == 0
    assert "find me with --all-todos" not in capsys.readouterr().out
    assert cli.main(["dashboard", "--once", "--all-todos"]) == 0
    assert "find me with --all-todos" in capsys.readouterr().out


def _two_projects():
    return {"now": 0, "hub_ok": True, "todos": {
        "github.com/me/a": {"active": True, "sessions": ["laptop/a/aaaaaa"],
                            "todos": [{"id": "T2", "text": "two", "ts": 0}, {"id": "T1", "text": "one", "ts": 0}]},
        "github.com/me/b": {"active": True, "sessions": [], "todos": [{"id": "T9", "text": "nine", "ts": 0}]}}}


def test_projects_are_headings_with_a_count_and_a_blank_line_between():
    lines = dashboard_view._todos(_two_projects(), show_all=False)
    heads = [ln for ln in lines if isinstance(ln, dashboard_view.Heading)]
    assert [h.split(" — ")[0].strip() for h in heads] == ["github.com/me/a (2)", "github.com/me/b (1)"]
    second = lines.index(heads[1])
    assert lines[second - 1] == "" and lines[1] is heads[0]  # a blank line between projects, none before the first


def test_a_clipped_heading_stays_a_heading():
    assert isinstance(dashboard_view._clip(dashboard_view.Heading("x" * 50), 10), dashboard_view.Heading)
    assert not isinstance(dashboard_view._clip("x" * 50, 10), dashboard_view.Heading)


def test_once_makes_headings_bold_only_in_a_terminal(monkeypatch):
    from agent_coord import dashboard
    snap = _two_projects()
    snap.update(sessions=[], peers=[], messages=[], active=[], log=[], backend="sqlite", hub="h")
    monkeypatch.setattr(dashboard, "_watch", lambda: type("W", (), {"tick": lambda self: snap})())
    for tty, bold in ((True, True), (False, False)):
        out = []
        dashboard.once(out=out.append, tty=tty)
        assert any(line.startswith("\x1b[1m") for line in out) is bold
