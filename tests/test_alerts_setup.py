"""alerts_setup: the Telegram token check, finding the chat, the files written, the state. Telegram is faked."""
import io
import json
import stat
import tomllib
import urllib.error

import pytest

from agent_coord import alerts_setup
from agent_coord.supervisor import settings

TOKEN = "123456789:" + "A" * 35


class Opener:
    """A fake urlopen: {method: result} answers, or an exception; records the methods called."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, req, timeout=None):
        method = req.full_url.rsplit("/", 1)[-1]
        self.calls.append(method)
        answer = self.answers[method]
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())


def test_a_good_token_gives_the_bots_name():
    opener = Opener({"getMe": {"ok": True, "result": {"username": "my_alerts_bot"}}})
    assert alerts_setup.check_token("  " + TOKEN + " ", opener) == "my_alerts_bot"


@pytest.mark.parametrize("token", ["", "hello", "123:short", "abc:" + "A" * 35])
def test_a_token_that_is_not_shaped_like_one_never_reaches_telegram(token):
    opener = Opener({})
    with pytest.raises(alerts_setup.SetupError) as e:
        alerts_setup.check_token(token, opener)
    assert e.value.key == "set.err_token_shape" and opener.calls == []


def test_a_rejected_token_and_no_network_are_explained():
    rejected = urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)
    with pytest.raises(alerts_setup.SetupError) as e:
        alerts_setup.check_token(TOKEN, Opener({"getMe": rejected}))
    assert e.value.key == "set.err_token_rejected"
    with pytest.raises(alerts_setup.SetupError) as e:
        alerts_setup.check_token(TOKEN, Opener({"getMe": urllib.error.URLError("no route")}))
    assert e.value.key == "set.err_network"


def test_the_newest_private_chat_is_found():
    updates = [{"message": {"chat": {"id": 1, "type": "private", "first_name": "Old"}}},
               {"message": {"chat": {"id": -100, "type": "group", "title": "G"}}},
               {"message": {"chat": {"id": 42, "type": "private", "first_name": "Alice", "last_name": "B"}}}]
    assert alerts_setup.find_chat(TOKEN, Opener({"getUpdates": {"ok": True, "result": updates}})) == ("42", "Alice B")


def test_no_chat_yet_says_press_start():
    with pytest.raises(alerts_setup.SetupError) as e:
        alerts_setup.find_chat(TOKEN, Opener({"getUpdates": {"ok": True, "result": []}}))
    assert e.value.key == "set.err_no_chat"


def test_saving_writes_a_private_token_file_and_keeps_other_settings(tmp_path):
    cfg = tmp_path / "supervisor.toml"
    cfg.write_text("# mine\ninterval_seconds = 15\nalerts_via = \"channel\"\n")
    alerts_setup.save_telegram(TOKEN, "42", home=tmp_path, path=cfg)
    token_file = tmp_path / ".config" / "agent-coord" / "telegram.env"
    assert token_file.read_text() == f"TELEGRAM_BOT_TOKEN={TOKEN}\n"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    data = tomllib.loads(cfg.read_text())
    assert data["interval_seconds"] == 15 and data["alerts_via"] == "telegram" and data["alert_chat_id"] == "42"
    assert TOKEN not in cfg.read_text()                     # the token never lands in supervisor.toml
    s = settings.load(cfg, env={})
    assert (s.token, s.chat_id, s.alerts_via) == (TOKEN, "42", "telegram")


def test_desktop_mode_is_saved(tmp_path):
    cfg = tmp_path / "supervisor.toml"
    alerts_setup.save_desktop(cfg)
    assert tomllib.loads(cfg.read_text())["alerts_via"] == "desktop"


def test_the_state_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_CACHE", str(tmp_path / "cache"))
    state = alerts_setup.status(path=tmp_path / "missing.toml", home=tmp_path)
    assert state == {"configured": False, "via": "", "running": False, "service": False}
