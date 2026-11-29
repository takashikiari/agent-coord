"""doctor: the hub backend (never a password), and for each peer the last sync, the last error and clock skew."""
import pytest

from agent_coord import cli, config, sync_status
from agent_coord.urls import safe_url


@pytest.fixture
def env(hub_url, client, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_COORD_URL", hub_url)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return hub_url


def _peers(tmp_path, monkeypatch, peers):
    cfg = tmp_path / "config.toml"
    cfg.write_text("peers = [" + ", ".join(f'"{p}"' for p in peers) + "]\n")
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)


def _doctor(capsys):
    assert cli.main(["doctor"]) == 0
    return capsys.readouterr().out


def test_backend_lines(env, capsys):
    out = _doctor(capsys)
    if env.startswith("sqlite://"):
        assert "hub: sqlite " in out and "hub.db" in out and "sqlite_version:" in out
        assert "redis_version" not in out and "appendonly" not in out and "hub heartbeat" not in out
    else:
        assert "hub: redis redis://127.0.0.1:" in out and "redis_version:" in out and "appendonly" in out
    assert "peers: none" in out


def test_peers_last_sync_error_and_skew(env, client, capsys, tmp_path, monkeypatch):
    _peers(tmp_path, monkeypatch, ["b", "c", "d"])
    sync_status.record_ok(client, "b", {"host": "b", "skew_s": 0.4, "sent": 1, "received": 2}, now=1764237600)
    sync_status.record_ok(client, "c", {"host": "c-box", "skew_s": -42.0}, now=1764237600)
    sync_status.record_error(client, "c", "c: unreachable: connection refused", now=1764241200)
    out = _doctor(capsys)
    assert "peer b: last sync 2025-11-27 10:00:00 UTC" in out and "clock skew +0.4 s" in out
    assert "peer c (machine c-box): last sync 2025-11-27 10:00:00 UTC" in out
    assert "last error 2025-11-27 11:00:00 UTC: c: unreachable: connection refused" in out
    assert "warning: c's clock differs from this machine's by -42.0 s" in out
    assert "peer d: never synced" in out
    assert out.count("warning:") == 1
    assert "sync service: not installed" in out


def test_a_password_never_shows():
    assert safe_url("redis://:s3cret@10.0.0.2:6380/0") == "redis://10.0.0.2:6380/0"
    assert safe_url("redis://user:s3cret@hub/1") == "redis://user@hub/1"
    assert safe_url("redis://127.0.0.1:6379/0") == "redis://127.0.0.1:6379/0"
    assert safe_url("redis://:pw@[::1]:6380/0") == "redis://[::1]:6380/0"
