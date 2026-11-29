"""alerts_via = "desktop": the supervisor's alerts as desktop notifications instead of Telegram."""
import subprocess
import types

import pytest

from agent_coord.supervisor import cli as sup_cli
from agent_coord.supervisor import desktop, loop, settings


def test_the_notification_command_per_platform():
    assert desktop.command("hi", "linux") == ["notify-send", "--app-name", "agent-coord", "agent-coord", "hi"]
    mac = desktop.command('say "x" \\ y', "darwin")
    assert mac[:2] == ["osascript", "-e"] and 'display notification "say \\"x\\" \\\\ y"' in mac[2]
    assert len(desktop.command("x" * 5000, "linux")[-1]) == desktop.MAX


def test_send_reports_success_and_never_raises():
    ok = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", "")  # noqa: E731
    bad = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no dbus")  # noqa: E731

    def boom(argv, **kw):
        raise FileNotFoundError("notify-send")

    assert desktop.send("a", runner=ok) is True
    assert desktop.send("a", runner=bad) is False
    assert desktop.send("a", runner=boom) is False


def test_available_looks_for_the_notifier():
    assert desktop.available("linux", which=lambda n: "/usr/bin/" + n if n == "notify-send" else None)
    assert not desktop.available("linux", which=lambda n: None)


def test_settings_accept_desktop(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_text('alerts_via = "desktop"\n')
    s = settings.load(cfg, env={})
    assert s.alerts_via == "desktop" and (s.token, s.chat_id) == ("", "")
    assert loop.can_alert(s, desktop_available=True)
    assert not loop.can_alert(s, desktop_available=False)
    assert not loop.can_alert(settings.Settings())  # telegram mode without a token


def _args(cfg):
    return types.SimpleNamespace(interval=None, config=str(cfg), dry_run=False, once=True)


def test_supervise_desktop_without_a_notifier_explains(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "s.toml"
    cfg.write_text('alerts_via = "desktop"\n')
    monkeypatch.setattr(desktop, "available", lambda *a, **k: False)
    assert sup_cli.cmd_supervise(_args(cfg), None) == 1
    assert "notify-send" in capsys.readouterr().err


def test_supervise_desktop_sends_through_the_notifier(tmp_path, monkeypatch):
    cfg = tmp_path / "s.toml"
    cfg.write_text('alerts_via = "desktop"\n')
    monkeypatch.setattr(desktop, "available", lambda *a, **k: True)
    sent = []
    monkeypatch.setattr(desktop, "send", lambda text: sent.append(text) or True)
    seen = {}

    def fake_run(c, notify, make_client, **kw):
        seen["ok"] = notify("⚠ test alert")
        return 0

    monkeypatch.setattr(loop, "run", fake_run)
    assert sup_cli.cmd_supervise(_args(cfg), None) == 0
    assert seen["ok"] is True and sent == ["⚠ test alert"]


def test_bad_alerts_via_names_desktop(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_text('alerts_via = "pigeon"\n')
    with pytest.raises(ValueError, match="desktop"):
        settings.load(cfg, env={})
