"""`agent-coord service install|uninstall --supervisor`: the supervisor's own service, installed only if it could
start. Every subprocess is faked."""
import plistlib
import subprocess

import pytest

from agent_coord import cli, service, service_cli
from agent_coord.supervisor import files, loop, settings


class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **_kw):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".config" / "agent-coord").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("AGENT_COORD_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    monkeypatch.delenv("AGENT_COORD_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_COORD_ALERT_CHAT_ID", raising=False)
    monkeypatch.setattr(settings, "DEFAULT_PATH", h / ".config" / "agent-coord" / "supervisor.toml")
    monkeypatch.setattr(service, "default_kind", lambda: "systemd")
    return h


def _sup_config(text):
    settings.DEFAULT_PATH.write_text(text)


def _unit(home, name="agent-coord-supervise.service"):
    return home / ".config" / "systemd" / "user" / name


def test_the_supervisor_unit_runs_supervise():
    unit = service.systemd_unit(["/usr/bin/python3", "/opt/ac/bin/agent-coord"], which="supervise")
    assert "ExecStart=/usr/bin/python3 /opt/ac/bin/agent-coord supervise\n" in unit
    assert "Description=agent-coord: supervisor" in unit
    plist = plistlib.loads(service.launchd_plist(["/py", "/ac"], "/h", which="supervise"))
    assert (plist["Label"], plist["ProgramArguments"]) == ("agent-coord.supervise", ["/py", "/ac", "supervise"])
    assert plist["StandardErrorPath"].endswith("agent-coord-supervise.log")
    with pytest.raises(ValueError):
        service.path_for(which="nope")


def test_install_needs_the_supervisor_config(home, capsys):
    runner = Runner()
    assert service_cli.install_supervisor(runner=runner, home=home) == 1
    assert "not configured" in capsys.readouterr().err
    assert runner.calls == [] and not _unit(home).exists()


def test_install_needs_a_way_to_alert(home, capsys):
    _sup_config("interval_seconds = 60\n")
    runner = Runner()
    assert service_cli.install_supervisor(runner=runner, home=home) == 1
    assert "Telegram token and chat id" in capsys.readouterr().err
    assert runner.calls == [] and not _unit(home).exists()


def test_install_refuses_while_a_supervisor_runs(home, capsys):
    _sup_config('alert_chat_id = "1"\n')
    home_env = {"AGENT_COORD_TELEGRAM_TOKEN": "t"}
    held = files.acquire_lock(loop.lock_path())
    try:
        runner = Runner()
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("AGENT_COORD_TELEGRAM_TOKEN", home_env["AGENT_COORD_TELEGRAM_TOKEN"])
            assert service_cli.install_supervisor(runner=runner, home=home) == 1
        assert "already runs" in capsys.readouterr().err
        assert runner.calls == [] and not _unit(home).exists()
    finally:
        files.release_lock(held)


def test_install_writes_and_starts_the_supervisor_service(home, monkeypatch):
    _sup_config('alert_chat_id = "1"\n')
    monkeypatch.setenv("AGENT_COORD_TELEGRAM_TOKEN", "t")
    runner, out = Runner(), []
    assert service_cli.install_supervisor(runner=runner, out=out.append, home=home) == 0
    assert _unit(home).exists() and not _unit(home, "agent-coord-sync.service").exists()
    assert ["systemctl", "--user", "enable", "agent-coord-supervise.service"] in runner.calls
    assert ["systemctl", "--user", "restart", "agent-coord-supervise.service"] in runner.calls
    assert "supervisor service: installed and started" in "\n".join(out)


def test_uninstall_supervisor_leaves_the_sync_service(home):
    runner = Runner()
    service.install(home=home, start=False, runner=runner)
    service.install(home=home, start=False, runner=runner, which="supervise")
    out = []
    assert service_cli.uninstall(runner=runner, out=out.append, home=home, which="supervise") == 0
    assert not _unit(home).exists() and _unit(home, "agent-coord-sync.service").exists()
    assert ["systemctl", "--user", "disable", "--now", "agent-coord-supervise.service"] in runner.calls


def test_cli_routes_the_supervisor_flag(home, monkeypatch):
    seen = []
    monkeypatch.setattr(service_cli, "install_supervisor", lambda: seen.append("install") or 0)
    monkeypatch.setattr(service_cli, "uninstall", lambda which="sync": seen.append(which) or 0)
    assert cli.main(["service", "install", "--supervisor"]) == 0
    assert cli.main(["service", "uninstall", "--supervisor"]) == 0
    assert cli.main(["service", "uninstall"]) == 0
    assert seen == ["install", "supervise", "sync"]
