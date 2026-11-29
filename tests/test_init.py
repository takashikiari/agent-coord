"""`agent-coord init`: every subprocess (ssh, ssh-keygen, ssh-copy-id, systemctl) is faked; HOME is a tmp dir."""
import argparse
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from agent_coord import cli, config, init_cmd, init_ssh, service

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("AGENT_COORD_URL", raising=False)
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)  # each test that wants an agent sets one
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    monkeypatch.setattr(config, "DEFAULT_CONFIG", h / ".config" / "agent-coord" / "config.toml")
    return h


class Runner:
    """Fake subprocess.run: `ssh` answers from `ssh_result(env, argv)`; everything else succeeds (and can act)."""

    def __init__(self, ssh_result=None, on=None):
        self.calls = []
        self.ssh_result = ssh_result or (lambda env, argv: (0, "agent-coord 2.7.3", ""))
        self.on = on or {}

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw.get("env")))
        if argv[0] == "ssh":
            code, out, err = self.ssh_result(kw.get("env"), list(argv))
        else:
            code, out, err = 0, "", ""
            if argv[0] in self.on:
                self.on[argv[0]](argv)
        return subprocess.CompletedProcess(argv, code, out, err)

    def ran(self, name):
        return [a for a, _ in self.calls if a[0] == name]


def args(*argv):
    p = argparse.ArgumentParser()
    init_cmd.register(p.add_subparsers())
    return p.parse_args(["init", *argv])


def run(argv=(), runner=None, answers=None, home=None):
    out, asked = [], []

    def prompt(q):
        asked.append(q)
        for key, answer in (answers or {}).items():
            if key in q:
                return answer
        return ""
    code = init_cmd.run(args(*argv), runner=runner or Runner(), prompt=prompt, out=out.append, home=home)
    return code, "\n".join(out), asked


def _key(home):
    (home / ".ssh").mkdir(exist_ok=True)
    (home / ".ssh" / "id_ed25519").write_text("k")


def test_yes_on_empty_home_creates_hub_and_config_and_runs_doctor(home, capsys):
    runner = Runner()
    code, out, asked = run(["--yes"], runner)
    assert code == 0 and not asked and not runner.calls
    assert (home / ".local" / "share" / "agent-coord" / "hub.db").is_file()
    cfg = tomllib.loads(config.DEFAULT_CONFIG.read_text())
    assert cfg == {"url": "sqlite:///~/.local/share/agent-coord/hub.db"}
    assert "hub: sqlite" in capsys.readouterr().out  # doctor's report
    assert "peers: none" in out


def test_first_use_on_empty_home_cli_and_hook(tmp_path):
    """Task 1's deferred first-use test: a fresh HOME, real processes, no peers (so no ssh at all)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_COORD_", "CLAUDE"))}
    for name in ("fresh", "inited"):
        h = tmp_path / name
        h.mkdir()
        e = {**env, "HOME": str(h), "AGENT_COORD_NO_HEARTBEATD": "1"}
        if name == "inited":
            done = subprocess.run([sys.executable, str(ROOT / "bin" / "agent-coord"), "init", "--yes"], env=e,
                                  capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done.stderr
            assert "local state" in done.stdout and (h / ".config/agent-coord/config.toml").is_file()
        hook = subprocess.run([sys.executable, str(ROOT / "hooks" / "ac_hook.py"), "SessionStart"], env=e,
                              input='{"session_id": "s1", "cwd": "%s"}' % h, capture_output=True, text=True,
                              timeout=60)
        assert hook.returncode == 0 and "You are " in hook.stdout, (name, hook.stdout, hook.stderr)
        assert not (h / ".cache/agent-coord/hooks.log").exists()


def test_rerun_keeps_url_merges_peers_and_preserves_the_file(home, tmp_path):
    _key(home)
    url = f"sqlite://{tmp_path}/mine/hub.db"
    config.DEFAULT_CONFIG.parent.mkdir(parents=True)
    config.DEFAULT_CONFIG.write_text(f'# my notes\nurl = "{url}"\npeers = ["a"]\nlang = "en"\n')
    code, out, _ = run(["--yes", "--peer", "b", "--peer", "a"])
    text = config.DEFAULT_CONFIG.read_text()
    assert code == 0 and "# my notes" in text and "keeping it" in out
    assert tomllib.loads(text) == {"url": url, "peers": ["a", "b"], "lang": "en"}
    code, out, _ = run(["--yes", "--peer", "b"])
    assert code == 0 and config.DEFAULT_CONFIG.read_text() == text and "already up to date" in out
    assert not (home / ".local" / "share" / "agent-coord" / "hub.db").exists()  # never a second hub


def test_missing_key_leads_to_the_keygen_prompt(home):
    runner = Runner(on={"ssh-keygen": lambda a: _key(home)})
    code, out, asked = run(["--peer", "box"], runner, answers={"ssh-keygen": "y"})
    assert any("ssh-keygen -t ed25519" in q for q in asked)
    key = str(home / ".ssh" / "id_ed25519")
    assert runner.ran("ssh-keygen") == [["ssh-keygen", "-t", "ed25519", "-f", key]]  # it asks the passphrase
    assert "box: ok" in out


def test_yes_never_touches_ssh_without_its_flag(home):
    runner = Runner()
    code, out, asked = run(["--yes", "--peer", "box"], runner)
    assert not runner.ran("ssh-keygen") and "skipped" in out and "--keygen" in out and not asked
    runner = Runner(on={"ssh-keygen": lambda a: _key(home)})
    _, out, _ = run(["--yes", "--keygen", "--peer", "box"], runner)
    key = str(home / ".ssh" / "id_ed25519")
    assert runner.ran("ssh-keygen") == [["ssh-keygen", "-t", "ed25519", "-f", key, "-N", ""]]
    said = out.index("WITHOUT a passphrase")
    assert said < out.index("box: ok")


def test_keygen_never_overwrites_a_key(home):
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519.pub").write_text("half a key")  # no private key: find_key sees none
    runner = Runner()
    _, out, _ = run(["--yes", "--keygen", "--peer", "box"], runner)
    assert not runner.ran("ssh-keygen") and "never overwrites" in out


def test_probe_runs_like_the_service_without_agent(home, monkeypatch):
    _key(home)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    runner = Runner()
    run(["--yes", "--peer", "box"], runner)
    argv, env = runner.calls[0]
    assert argv == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
                    "-o", "ServerAliveCountMax=3", "box", "agent-coord", "--version"]
    assert "SSH_AUTH_SOCK" not in env


def _agent_only(env, argv):
    return (0, "agent-coord 2.7.3", "") if env and env.get("SSH_AUTH_SOCK") else (255, "", "Permission denied (publickey).")


def _dedicated_keygen(argv):
    key = Path(argv[argv.index("-f") + 1])
    key.write_text("private")
    key.with_name(key.name + ".pub").write_text("ssh-ed25519 AAAAC3Nz agent-coord\n")


LINE = 'restrict,command="agent-coord sync-serve" ssh-ed25519 AAAAC3Nz agent-coord'


def _peers_with(authorized):
    """Peer a works without the agent, b only through it; through the dedicated key only peers in `authorized`."""
    def answer(env, argv):
        peer = "a" if "a" in argv else "b"
        if "-i" in argv:
            return (0, "agent-coord 2.7.3", "") if peer in authorized else (255, "", "Permission denied (publickey).")
        if peer == "a" or (env and env.get("SSH_AUTH_SOCK")):
            return 0, "agent-coord 2.7.3", ""
        return 255, "", "Permission denied (publickey)."
    return answer


def _dedicated_probes(runner):
    return [(a, env) for a, env in runner.calls if a[0] == "ssh" and "-i" in a]


def test_works_only_through_agent_offers_the_documented_options(home, monkeypatch):
    _key(home)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    monkeypatch.setattr(service, "default_kind", lambda: "systemd")
    monkeypatch.setattr(service, "install", lambda **kw: pytest.fail("service installed with failing peers"))
    authorized = set()
    runner = Runner(_peers_with(authorized), on={"ssh-keygen": _dedicated_keygen})
    code, out, asked = run(["--peer", "a", "--peer", "b"], runner, answers={"dedicated key": "y", "sync service": "y"})
    assert "b: works only through your ssh-agent" in out
    assert "systemctl --user import-environment SSH_AUTH_SOCK" in out
    key = home / ".ssh" / "agent_coord_ed25519"
    assert runner.ran("ssh-keygen") == [["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "agent-coord", "-f", str(key)]]
    assert not runner.ran("ssh-copy-id")  # the key is on the peer already; only the agent is missing
    cmd = config.sync_command()
    assert cmd[:5] == ["ssh", "-i", str(key), "-o", "IdentitiesOnly=yes"] and cmd[-1] == "sync-serve"
    # (a) every peer, including a (which already worked), is told to add the line
    assert "EVERY peer (a, b), including those that already work" in out and LINE in out.splitlines()
    # (b) "fixed" means: each peer re-probed with the exact service command, without the agent
    probes = _dedicated_probes(runner)
    assert sorted(a for a, _ in probes) == [[*cmd[:-3], p, "agent-coord", "--version"] for p in ("a", "b")]
    assert all("SSH_AUTH_SOCK" not in env for _, env in probes)
    # (d) the service is neither installed nor started; the message names the failing peers and the line
    assert not any("sync service" in q for q in asked)
    assert "not installed or started" in out and "a, b" in out.split("not installed or started")[1].splitlines()[0]


def test_rerun_with_the_dedicated_key_probes_every_peer(home, monkeypatch):
    _key(home)
    (home / ".ssh" / "agent_coord_ed25519").write_text("private")
    (home / ".ssh" / "agent_coord_ed25519.pub").write_text("ssh-ed25519 AAAAC3Nz agent-coord\n")
    key = home / ".ssh" / "agent_coord_ed25519"
    command = ["ssh", "-i", str(key), "-o", "IdentitiesOnly=yes", *config.DEFAULT_SYNC_COMMAND[1:]]
    config.DEFAULT_CONFIG.parent.mkdir(parents=True)
    config.DEFAULT_CONFIG.write_text(f'peers = ["a", "b"]\nsync_command = {json.dumps(command)}\n')
    installs = []
    monkeypatch.setattr(service, "install", lambda **kw: installs.append(kw) or Path("/x/unit"))
    authorized = {"a"}
    runner = Runner(_peers_with(authorized))
    _, out, _ = run(["--yes", "--service"], runner)  # (c) b is probed, not assumed ok
    assert {a[-3] for a, _ in _dedicated_probes(runner)} == {"a", "b"} and len(runner.ran("ssh")) == 2
    assert "a: ok" in out and "b does not accept the dedicated agent-coord key" in out
    assert not installs and "not installed or started" in out and LINE in out  # (d) blocked by b alone
    authorized.add("b")
    runner = Runner(_peers_with(authorized))
    _, out, _ = run(["--yes", "--service"], runner)
    assert len(installs) == 1 and installs[0]["start"] is True and "b: ok" in out


def test_refused_key_offers_ssh_copy_id_then_retests(home):
    _key(home)
    copied = []
    runner = Runner(lambda env, argv: (0, "agent-coord 2.7.3", "") if copied else (255, "", "Permission denied"),
                    on={"ssh-copy-id": copied.append})
    code, out, asked = run(["--peer", "box"], runner, answers={"ssh-copy-id": "y"})
    assert copied == [["ssh-copy-id", "box"]] and "box: ok" in out


@pytest.mark.parametrize("code,err,expect", [
    (255, "ssh: Could not resolve hostname bxo: Name or service not known", "does not resolve"),
    (127, "bash: line 1: agent-coord: command not found", "not installed on box"),
    (255, "ssh: connect to host box port 22: Connection refused", "cannot be reached"),
    (255, "Host key verification failed.", "host key is not known"),
    (255, "box: Permission denied (publickey).", "ssh-copy-id box"),
])
def test_failure_says_exactly_what_is_missing(home, code, err, expect):
    _key(home)
    _, out, _ = run(["--yes", "--peer", "box"], Runner(lambda env, argv: (code, "", err)))
    assert expect in out and err in out


def test_no_ssh_binary_is_a_diagnosis_not_a_crash(home):
    _key(home)

    def runner(argv, **kw):
        raise FileNotFoundError(2, "No such file", argv[0])
    _, out, _ = run(["--yes", "--peer", "box"], runner)
    assert "ssh is not installed" in out


def test_service_only_with_peers_and_asked_first(home, monkeypatch):
    installs = []
    monkeypatch.setattr(service, "install", lambda **kw: installs.append(kw) or Path("/x/unit"))
    run(["--yes"])
    _key(home)
    _, out, _ = run(["--yes", "--peer", "box"])
    assert not installs and "--service" in out
    run(["--peer", "box"], answers={"sync service": "n"})
    assert not installs
    run(["--yes", "--service", "--peer", "box"], runner := Runner())
    assert len(installs) == 1 and installs[0]["start"] is True and installs[0]["runner"] is runner


@pytest.mark.parametrize("stdout", ["Welcome to box!\nagent-coord 2.7.3", "agent-coord 2.7.3\nbye",
                                    "\nagent-coord 2.7.3", "Python 3.12.1"])
def test_shell_noise_around_the_version_fails_the_probe_with_its_own_diagnosis(home, monkeypatch, stdout):
    """R33f: sync speaks on the same stdout, so anything beyond the one `agent-coord <version>` line breaks it."""
    installs = []
    monkeypatch.setattr(service, "install", lambda **kw: installs.append(kw) or Path("/x/unit"))
    _key(home)
    code, out, _ = run(["--yes", "--service", "--peer", "box"], Runner(lambda env, argv: (0, stdout + "\n", "")))
    assert "non-interactive" in out and ".bashrc" in out and "box: ok" not in out
    assert not installs


def test_the_noise_diagnosis_is_localized(home, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_LANG", "ro")
    _key(home)
    _, out, _ = run(["--yes", "--peer", "box"], Runner(lambda env, argv: (0, "hi\nagent-coord 2.7.3\n", "")))
    assert "neinteractive" in out and "'hi\\nagent-coord 2.7.3'" in out


def test_exactly_the_version_line_passes_the_probe(home, monkeypatch):
    installs = []
    monkeypatch.setattr(service, "install", lambda **kw: installs.append(kw) or Path("/x/unit"))
    _key(home)
    _, out, _ = run(["--yes", "--service", "--peer", "box"], Runner(lambda env, argv: (0, "agent-coord 3.0.0\n", "")))
    assert "box: ok (agent-coord 3.0.0)" in out and len(installs) == 1


def test_no_service_for_a_kept_redis_hub(home, monkeypatch, capsys, redis_server):
    """R33d: init keeps a Redis url it finds, but never installs a sync service for it."""
    installs = []
    monkeypatch.setattr(service, "install", lambda **kw: installs.append(kw) or Path("/x/unit"))
    monkeypatch.setattr(init_cmd.doctor, "cmd_doctor", lambda *a: 0)
    config.DEFAULT_CONFIG.parent.mkdir(parents=True)
    config.DEFAULT_CONFIG.write_text(f'url = "{redis_server}"\n')
    _key(home)
    run(["--yes", "--service", "--peer", "box"])
    assert not installs and "never syncs" in capsys.readouterr().err


def test_broken_config_is_never_overwritten(home, capsys):
    config.DEFAULT_CONFIG.parent.mkdir(parents=True)
    config.DEFAULT_CONFIG.write_text("url = [")
    assert cli.main(["init", "--yes"]) == 1
    assert config.DEFAULT_CONFIG.read_text() == "url = ["


def test_bad_peer_name_refused_before_anything(home, capsys):
    assert cli.main(["init", "--yes", "--peer=-oProxyCommand=x"]) == 1
    assert not config.DEFAULT_CONFIG.exists()


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and capsys.readouterr().out.startswith("agent-coord ")


def test_probe_for_a_custom_sync_command():
    assert init_ssh.probe_argv(["ssh", "-p", "2222", "{peer}", "/opt/ac", "sync-serve"], "b") == \
        ["ssh", "-p", "2222", "b", "/opt/ac", "--version"]
    assert init_ssh.probe_argv(["mosh", "{peer}"], "b")[-3:] == ["b", "agent-coord", "--version"]


def test_init_never_prints_a_hub_password(home, monkeypatch, capsys, free_port_fn):
    config.DEFAULT_CONFIG.parent.mkdir(parents=True)
    config.DEFAULT_CONFIG.write_text(f'url = "redis://:sekret1@127.0.0.1:{free_port_fn()}/0"\n')
    assert cli.main(["init", "--yes"]) == 3  # that hub is down: init stops, after saying which hub it kept
    got = capsys.readouterr()
    assert "keeping it" in got.out and "redis://127.0.0.1:" in got.out
    assert "sekret1" not in got.out + got.err
    config.DEFAULT_CONFIG.unlink()
    monkeypatch.setenv("AGENT_COORD_URL", f"redis://:sekret2@127.0.0.1:{free_port_fn()}/0")
    assert cli.main(["init", "--yes"]) == 0  # the env hub is only named (it overrides config.toml's)
    got = capsys.readouterr()
    assert "AGENT_COORD_URL is set" in got.out and "sekret2" not in got.out + got.err


def test_bad_peer_names_in_config_are_skipped_not_dropped(home):
    _key(home)
    config.DEFAULT_CONFIG.parent.mkdir(parents=True)
    config.DEFAULT_CONFIG.write_text('peers = ["-oProxyCommand=x", "a"]\n')
    runner = Runner()
    _, out, _ = run(["--yes"], runner)
    assert [a[-3] for a in runner.ran("ssh")] == ["a"] and "not a usable peer name; skipped" in out
    assert tomllib.loads(config.DEFAULT_CONFIG.read_text())["peers"] == ["-oProxyCommand=x", "a"]


def test_sync_serve_answers_version_through_a_forced_command(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("AGENT_COORD_URL", f"sqlite://{tmp_path}/hub.db")
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "agent-coord --version")
    assert cli.main(["sync-serve"]) == 0 and capsys.readouterr().out.startswith("agent-coord ")
    assert init_ssh.diagnose(3, "agent-coord: sync-serve: connection closed by the peer") == "init.why_forced_old"
