"""`agent-coord service install|uninstall` (R27): the init gate (R25), then the service. Every subprocess is faked."""
import json
import subprocess

import pytest

from agent_coord import cli, config, init_ssh, service, service_cli
from tests.test_init import LINE, Runner, _dedicated_keygen, _peers_with


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".config" / "agent-coord").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    monkeypatch.setattr(config, "DEFAULT_CONFIG", h / ".config" / "agent-coord" / "config.toml")
    monkeypatch.setattr(service, "default_kind", lambda: "systemd")
    return h


def _config(peers, **extra):
    lines = [f"peers = {json.dumps(peers)}"] + [f"{k} = {json.dumps(v)}" for k, v in extra.items()]
    config.DEFAULT_CONFIG.write_text("\n".join(lines) + "\n")


def _install(runner):
    out = []
    return service_cli.install(runner=runner, out=out.append), "\n".join(out)


def _unit(home):
    return home / ".config" / "systemd" / "user" / "agent-coord-sync.service"


def test_install_after_every_peer_passes(home):
    _config(["laptop", "desktop"])
    runner = Runner()
    code, out = _install(runner)
    assert code == 0 and _unit(home).is_file()
    probes = runner.ran("ssh")
    assert [a[-3] for a in probes] == ["laptop", "desktop"] and all(a[-1] == "--version" for a in probes)
    assert all("SSH_AUTH_SOCK" not in env for a, env in runner.calls if a[0] == "ssh")  # as the service runs
    assert runner.ran("systemctl")[-1] == ["systemctl", "--user", "restart", "agent-coord-sync.service"]
    assert "laptop: ok" in out and "sync service: installed and started" in out


def test_install_refuses_while_a_peer_fails_and_asks_nothing(home, monkeypatch):
    _config(["a", "b"])
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    monkeypatch.setattr(service, "install", lambda **kw: pytest.fail("service installed with a failing peer"))
    runner = Runner(_peers_with(set()), on={"ssh-keygen": _dedicated_keygen})
    code, out = _install(runner)
    assert code == 1 and not _unit(home).exists()
    assert "b: works only through your ssh-agent" in out and "import-environment SSH_AUTH_SOCK" in out
    assert "not installed, because these peers do not pass" in out and ": b." in out
    assert not runner.ran("ssh-copy-id") and not runner.ran("ssh-keygen") and not runner.ran("systemctl")


def test_install_through_the_dedicated_key_names_its_line(home, monkeypatch):
    key = home / ".ssh" / "agent_coord_ed25519"
    key.parent.mkdir()
    _dedicated_keygen(["ssh-keygen", "-f", str(key)])
    _config(["a", "b"], sync_command=init_ssh.dedicated_sync_command(list(config.DEFAULT_SYNC_COMMAND), key))
    monkeypatch.setattr(service, "install", lambda **kw: pytest.fail("service installed with a failing peer"))
    code, out = _install(Runner(_peers_with({"a"})))
    assert code == 1 and LINE in out and "does not accept the dedicated agent-coord key" in out


def test_install_without_peers_is_a_usage_error(home, capsys):
    _config([])
    runner = Runner()
    assert _install(runner)[0] == 1 and not runner.calls
    assert "no peers in config.toml" in capsys.readouterr().err


class FailingSystemctl(Runner):
    def __call__(self, argv, **kw):
        done = super().__call__(argv, **kw)
        return subprocess.CompletedProcess(argv, 1, "", "boom") if argv[0] == "systemctl" else done


def test_install_reports_a_systemctl_failure(home):
    _config(["a"])
    code, out = _install(FailingSystemctl())
    assert code == 1 and "sync service: not installed: " in out and "boom" in out


def test_uninstall_removes_the_service_and_is_idempotent(home):
    _config(["a"])
    runner = Runner()
    assert _install(runner)[0] == 0 and _unit(home).is_file()
    out = []
    assert service_cli.uninstall(runner=runner, out=out.append) == 0
    assert not _unit(home).exists() and "stopped and removed" in out[0]
    assert ["systemctl", "--user", "disable", "--now", "agent-coord-sync.service"] in runner.ran("systemctl")
    assert service_cli.uninstall(runner=runner, out=out.append) == 0 and "not installed" in out[1]


def test_the_cli_routes_service_without_a_hub(home, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", "redis://127.0.0.1:1/0")  # never connected
    seen = []
    monkeypatch.setattr(service_cli, "uninstall", lambda which="sync": seen.append("uninstall") or 0)
    monkeypatch.setattr(service_cli, "install", lambda: seen.append("install") or 0)
    assert cli.main(["service", "uninstall"]) == 0 and cli.main(["service", "install"]) == 0
    assert seen == ["uninstall", "install"]
    with pytest.raises(SystemExit):
        cli.main(["service", "status"])
