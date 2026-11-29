"""Configuration: hub URL, local paths, timing thresholds."""
import os
import tomllib
from pathlib import Path

from agent_coord.resp import Client
from agent_coord.sqlite_hub import DEFAULT_URL, SqliteClient

OFFLINE_AFTER = 90
IDLE_AFTER = 120
HEARTBEAT_EVERY = 30
DEFAULT_CONFIG = Path.home() / ".config" / "agent-coord" / "config.toml"
DEFAULT_SYNC_COMMAND = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
                        "-o", "ServerAliveCountMax=3", "{peer}", "agent-coord", "sync-serve")  # R19


def _load(config_path=None):
    path = Path(config_path) if config_path else DEFAULT_CONFIG
    if not path.is_file():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def hub_url(env=None, config_path=None):
    env = os.environ if env is None else env
    if env.get("AGENT_COORD_URL"):
        return env["AGENT_COORD_URL"]
    return _load(config_path).get("url") or DEFAULT_URL


def _strings(value, name):
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"config.toml: {name} must be a list of non-empty strings")
    return list(value)


def peers(config_path=None):
    """The machines this hub syncs with (`peers = ["host", ...]`, SSH host names)."""
    return _strings(_load(config_path).get("peers", []), "peers")


def sync_command(config_path=None):
    """The argv that reaches a peer's sync-serve; "{peer}" is replaced by the peer's name."""
    return _strings(_load(config_path).get("sync_command", list(DEFAULT_SYNC_COMMAND)), "sync_command")


def cache_dir():
    d = Path(os.environ.get("AGENT_COORD_CACHE") or Path.home() / ".cache" / "agent-coord")
    d.mkdir(parents=True, exist_ok=True)
    return d


def hub_host():
    """The machine that runs a shared Redis hub (it writes the hub heartbeat); none unless named (R18)."""
    return os.environ.get("AGENT_COORD_HUB_HOST", "")


def connect(url, timeout=2.0):
    """A hub client for `url`: sqlite:///path -> local SQLite file, redis://... -> Redis."""
    if url.startswith("sqlite://"):
        return SqliteClient(url, timeout=timeout)
    if url.startswith("redis://"):
        return Client(url, timeout=timeout)
    raise ValueError(f"unsupported hub URL (use sqlite:///path or redis://host:port/db): {url!r}")


def client():
    return connect(hub_url())
