from agent_coord import config


def test_default_url(tmp_path):
    assert config.hub_url(env={}, config_path=tmp_path / "none.toml") == "sqlite:///~/.local/share/agent-coord/hub.db"


def test_file_url(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('url = "redis://127.0.0.1:6380/0"\n')
    assert config.hub_url(env={}, config_path=p) == "redis://127.0.0.1:6380/0"


def test_env_wins(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('url = "redis://127.0.0.1:6380/0"\n')
    env = {"AGENT_COORD_URL": "redis://127.0.0.1:7000/0"}
    assert config.hub_url(env=env, config_path=p) == "redis://127.0.0.1:7000/0"


def test_cache_dir_created(cache):
    assert config.cache_dir() == cache and cache.is_dir()


def test_hub_host(monkeypatch):
    monkeypatch.delenv("AGENT_COORD_HUB_HOST", raising=False)
    assert config.hub_host() == ""  # R18: no personal default
    monkeypatch.setenv("AGENT_COORD_HUB_HOST", "box")
    assert config.hub_host() == "box"
