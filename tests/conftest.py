import shutil
import socket
import subprocess
import time

import pytest

from agent_coord import config
from agent_coord.config import connect
from agent_coord.resp import Client


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def free_port_fn():
    return free_port


def pytest_generate_tests(metafunc):
    """Every test that touches the hub runs on both backends, except `redis_only` ones (ruling R1)."""
    if "hub_url" in metafunc.fixturenames:
        redis_only = metafunc.definition.get_closest_marker("redis_only") is not None
        metafunc.parametrize("hub_url", ["redis"] if redis_only else ["redis", "sqlite"], indirect=True)


@pytest.fixture(scope="session")
def redis_server(tmp_path_factory):
    """A throwaway redis-server for the Redis backend; its tests are skipped when redis-server isn't installed."""
    if shutil.which("redis-server") is None:
        pytest.skip("redis-server is not installed: the Redis-backend tests are skipped (SQLite ones still run)")
    port = free_port()
    workdir = tmp_path_factory.mktemp("redis")
    proc = subprocess.Popen(
        ["redis-server", "--port", str(port), "--save", "", "--appendonly", "no",
         "--dir", str(workdir)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"redis://127.0.0.1:{port}/0"
    deadline = time.monotonic() + 5
    while True:
        probe = Client(url, timeout=0.5)
        try:
            probe.call("PING")
            break
        except Exception:
            if time.monotonic() > deadline:
                proc.kill()
                raise
            time.sleep(0.05)
        finally:
            probe.close()
    yield url
    proc.terminate()
    proc.wait(timeout=5)


@pytest.fixture
def hub_url(request, tmp_path):
    """The hub under test: the shared Redis server, or a fresh SQLite file for this test."""
    if request.param == "redis":
        return request.getfixturevalue("redis_server")
    return f"sqlite://{tmp_path}/hub/hub.db"


@pytest.fixture
def redis_url(hub_url):
    """Old name, kept so existing tests run on both backends."""
    return hub_url


@pytest.fixture
def client(hub_url):
    c = connect(hub_url)
    if hub_url.startswith("redis://"):
        c.call("FLUSHALL")  # the Redis server is shared by the session; a SQLite file is fresh per test
    yield c
    c.close()


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    d = tmp_path / "cache"
    monkeypatch.setenv("AGENT_COORD_CACHE", str(d))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_KIND", raising=False)  # tests run from bg jobs too
    monkeypatch.delenv("AGENT_COORD_HOST", raising=False)  # each test picks its "machine" explicitly
    monkeypatch.setattr(config, "DEFAULT_CONFIG", tmp_path / "no-config.toml")  # never this machine's config.toml
    # The tests written before i18n pin today's Romanian texts: running them in `ro` proves those stay byte-identical
    # (R22). English (the default) is tested explicitly, by tests that set AGENT_COORD_LANG=en or remove it.
    monkeypatch.setenv("AGENT_COORD_LANG", "ro")
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):  # never this machine's system language
        monkeypatch.delenv(var, raising=False)
    return d


@pytest.fixture
def hubs(tmp_path, monkeypatch):
    """Sync tests: hub A (this process, machine "a") and hub B (machine "b", reached as a child process)."""
    urls = {h: f"sqlite://{tmp_path}/{h}/hub.db" for h in "ab"}
    clients = {h: connect(u) for h, u in urls.items()}
    monkeypatch.setenv("AGENT_COORD_HOST", "a")
    yield urls, clients
    for c in clients.values():
        c.close()
