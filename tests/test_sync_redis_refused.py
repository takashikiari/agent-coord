"""R33d: the old Redis hub is never a sync peer: sync, sync-serve and service install refuse on a redis:// hub."""
import json

import pytest

from agent_coord import cli, config, service, service_cli, sync_cli

URL = "redis://:s3cret@127.0.0.1:1/0"  # nothing listens there: the refusal comes before any connection


@pytest.fixture
def redis_hub(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_COORD_URL", URL)
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    monkeypatch.delenv("SSH_ORIGINAL_COMMAND", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config.DEFAULT_CONFIG.write_text(f"peers = {json.dumps(['laptop'])}\n")


@pytest.mark.parametrize("argv", [["sync", "--once"], ["sync"], ["sync-serve"]])
def test_sync_commands_refuse_a_redis_hub(redis_hub, monkeypatch, capsys, argv):
    monkeypatch.setattr(sync_cli, "serve", lambda *a: pytest.fail("served from a Redis hub"))
    monkeypatch.setattr(sync_cli, "sync_once", lambda *a: pytest.fail("synced a Redis hub"))
    monkeypatch.setattr(sync_cli.sync_daemon, "serve_forever", lambda *a: pytest.fail("looped on a Redis hub"))
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert "redis://127.0.0.1:1/0" in err and "never syncs" in err and "s3cret" not in err


def test_service_install_refuses_a_redis_hub(redis_hub, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(service, "install", lambda **k: pytest.fail("installed a service for a Redis hub"))
    ran = []
    out = []
    assert service_cli.install(runner=lambda *a, **k: ran.append(a), out=out.append) == 1
    assert ran == [] and "never syncs" in capsys.readouterr().err


def test_the_refusal_is_localized(redis_hub, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_LANG", "ro")
    assert cli.main(["sync", "--once"]) == 1
    assert "never syncs" not in capsys.readouterr().err
