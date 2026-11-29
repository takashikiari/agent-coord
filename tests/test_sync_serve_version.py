"""sync-serve under a forced command answers `--version` only for exactly `agent-coord --version` (R26)."""
import pytest

from agent_coord import cli, sync_cli
from agent_coord.sync_cli import forced_version


@pytest.mark.parametrize("original", ["agent-coord --version", "/opt/x/agent-coord --version",
                                      "  agent-coord \t --version  "])
def test_the_exact_version_probe_is_answered(original):
    assert forced_version({"SSH_ORIGINAL_COMMAND": original})


@pytest.mark.parametrize("original", ["x; rm -rf ~ --version", "agent-coord sync --version", "", "--version",
                                      "agent-coord --version extra", "not-agent-coord --version",
                                      "agent-coord --Version", "agent-coord sync-serve"])
def test_anything_else_runs_the_normal_sync_serve(original):
    assert not forced_version({"SSH_ORIGINAL_COMMAND": original})


def test_no_forced_command_is_the_normal_sync_serve():
    assert not forced_version({})


def test_the_version_path_needs_no_hub(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", "redis://127.0.0.1:1/0")  # nothing listens there
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "/usr/local/bin/agent-coord --version")
    assert cli.main(["sync-serve"]) == 0
    assert capsys.readouterr().out.startswith("agent-coord ")


def test_a_lookalike_command_runs_the_normal_sync_serve(monkeypatch, tmp_path):
    served = []
    monkeypatch.setattr(sync_cli, "serve", lambda c, _in, _out: served.append(c.url))
    url = f"sqlite://{tmp_path}/hub.db"
    monkeypatch.setenv("AGENT_COORD_URL", url)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "agent-coord sync --version")
    with open(tmp_path / "in", "w+") as fin, open(tmp_path / "out", "w+") as fout:
        monkeypatch.setattr(sync_cli.sys, "stdin", fin)  # sync-serve speaks on real file descriptors
        monkeypatch.setattr(sync_cli.sys, "stdout", fout)
        assert cli.main(["sync-serve"]) == 0
    assert served == [url] and (tmp_path / "out").read_text() == ""  # served, no version line
