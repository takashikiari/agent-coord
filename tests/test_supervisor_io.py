import io
import json

import pytest

from agent_coord.supervisor import settings, telegram


def test_read_env_value(tmp_path):
    p = tmp_path / ".env"
    p.write_text('# c\nOTHER=1\nexport TELEGRAM_BOT_TOKEN="12:ab"\nX=y\n')
    assert settings.read_env_value(p, "TELEGRAM_BOT_TOKEN") == "12:ab"
    assert settings.read_env_value(p, "MISSING") == ""
    assert settings.read_env_value(tmp_path / "nope", "X") == ""


def test_read_env_value_inline_comment(tmp_path):
    p = tmp_path / ".env"
    p.write_text('A=abc # note\nB="x # y"\nC=ab#cd\nD=\'q #1\' # c\n')
    assert settings.read_env_value(p, "A") == "abc"
    assert settings.read_env_value(p, "B") == "x # y"
    assert settings.read_env_value(p, "C") == "ab#cd"
    assert settings.read_env_value(p, "D") == "q #1"


def test_read_toml_value(tmp_path):
    p = tmp_path / "bot.toml"
    p.write_text("[interface.telegram]\nadmin_chat_id = 12345\n")
    assert settings.read_toml_value(p, "interface.telegram.admin_chat_id") == "12345"
    assert settings.read_toml_value(p, "interface.telegram.missing") == ""
    (tmp_path / "bad.toml").write_text("[[[")
    assert settings.read_toml_value(tmp_path / "bad.toml", "a") == ""


BOT_KEYS = 'chat_file = "bot.toml"\nchat_key = "interface.telegram.admin_chat_id"\n'


def _bot(tmp_path):
    g = tmp_path / "mybot"
    g.mkdir()
    (g / ".env").write_text("TELEGRAM_BOT_TOKEN=tok-from-env-file\n")
    (g / "bot.toml").write_text("[interface.telegram]\nadmin_chat_id = 777\n")
    return g


def test_load_from_bot_dir_and_thresholds(tmp_path):
    g = _bot(tmp_path)
    cfg = tmp_path / "s.toml"
    cfg.write_text(f'bot_dir = "{g}"\n{BOT_KEYS}interval_seconds = 15\nwaiting_alert_minutes = 5\n'
                   'alert_on_lost = false\n')
    s = settings.load(cfg, env={})
    assert (s.token, s.chat_id, s.interval, s.waiting_minutes, s.alert_on_lost, s.hub_down_after) == (
        "tok-from-env-file", "777", 15, 5, False, 2)


def test_bot_files_and_keys_are_configurable(tmp_path):
    g = tmp_path / "other"
    g.mkdir()
    (g / "secrets.env").write_text("BOT=tok2\n")
    (g / "c.toml").write_text("chat = 42\n")
    cfg = tmp_path / "s.toml"
    cfg.write_text(f'bot_dir = "{g}"\ntoken_file = "secrets.env"\ntoken_key = "BOT"\n'
                   'chat_file = "c.toml"\nchat_key = "chat"\n')
    s = settings.load(cfg, env={})
    assert (s.token, s.chat_id) == ("tok2", "42")


def test_alert_chat_id_in_the_config(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_text('alert_chat_id = "-100"\n')
    assert settings.load(cfg, env={}).chat_id == "-100"
    assert settings.load(cfg, env={"AGENT_COORD_ALERT_CHAT_ID": "5"}).chat_id == "5"


def test_project_and_bot_process(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_text("interval_seconds = 5\n")
    s = settings.load(cfg, env={})
    assert (s.project, s.bot_process) == ("supervisor", "")
    cfg.write_text('project = "mybot"\nbot_process = "mybot.main"\n')
    s = settings.load(cfg, env={})
    assert (s.project, s.bot_process) == ("mybot", "mybot.main")


@pytest.mark.parametrize("value", ['"My Bot"', '"a/b"', '""', "5"])
def test_bad_project_raises(tmp_path, value):
    cfg = tmp_path / "s.toml"
    cfg.write_text(f"project = {value}\n")
    with pytest.raises(ValueError, match="invalid supervisor config"):
        settings.load(cfg, env={})


def test_env_overrides(tmp_path):
    g = _bot(tmp_path)
    cfg = tmp_path / "s.toml"
    cfg.write_text(f'bot_dir = "{g}"\n{BOT_KEYS}')
    s = settings.load(cfg, env={"AGENT_COORD_TELEGRAM_TOKEN": "T2", "AGENT_COORD_ALERT_CHAT_ID": "9"})
    assert (s.token, s.chat_id) == ("T2", "9")


def test_missing_everything_gives_empty(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_text(f'bot_dir = "{tmp_path / "none"}"\n{BOT_KEYS}')
    s = settings.load(cfg, env={})
    assert (s.token, s.chat_id) == ("", "")


def test_malformed_config_raises(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_text("interval_seconds = [")
    with pytest.raises(ValueError):
        settings.load(cfg, env={})


def test_settings_repr_hides_token():
    assert "secret-token" not in repr(settings.Settings(token="secret-token", chat_id="1"))


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_send_posts_json():
    seen = {}

    def opener(req, timeout):
        seen.update(url=req.full_url, body=json.loads(req.data), timeout=timeout)
        return FakeResp(b'{"ok": true}')

    assert telegram.send("12:ab", "777", "salut ă", opener=opener) is True
    assert seen["url"] == "https://api.telegram.org/bot12:ab/sendMessage"
    assert seen["body"] == {"chat_id": "777", "text": "salut ă", "disable_web_page_preview": True}
    assert seen["timeout"] == 10


def test_send_truncates_and_handles_not_ok():
    def opener(req, timeout):
        assert len(json.loads(req.data)["text"]) == telegram.MAX
        return FakeResp(b'{"ok": false}')

    assert telegram.send("t", "1", "x" * 9000, opener=opener) is False


def test_send_missing_credentials():
    assert telegram.send("", "1", "x") is False
    assert telegram.send("t", "", "x") is False


def test_send_failure_does_not_leak_token(capsys):
    import urllib.error

    def opener(req, timeout):
        raise urllib.error.URLError(f"cannot reach {req.full_url}")

    assert telegram.send("SECRET123:tok", "1", "x", opener=opener) is False
    assert "SECRET123" not in capsys.readouterr().err


def test_send_non_object_json_is_false():
    assert telegram.send("t", "1", "x", opener=lambda req, timeout: FakeResp(b"[]")) is False


def test_send_incomplete_read_is_false_and_silent(capsys):
    import http.client

    def opener(req, timeout):
        raise http.client.IncompleteRead(b"")

    assert telegram.send("SECRET123:tok", "1", "x", opener=opener) is False
    assert "SECRET123" not in capsys.readouterr().err


def _sup(tmp_path, body):
    p = tmp_path / "s.toml"
    p.write_text(body)
    return p


@pytest.mark.parametrize("line", [
    "interval_seconds = [1]",
    "interval_seconds = {}",
    'interval_seconds = "15"',
    "interval_seconds = true",
    "interval_seconds = 0",
    "interval_seconds = -5",
    "hub_down_after_checks = 0",
    "hub_down_after_checks = [2]",
    "waiting_alert_minutes = -1",
    "waiting_alert_minutes = 1.5",
    'alert_on_lost = "false"',
    "alert_on_lost = 0",
    "bot_dir = 5",
    "token_file = 5",
    "chat_key = [1]",
    "bot_process = 1",
])
def test_wrong_typed_or_out_of_range_config_raises_valueerror(tmp_path, line):
    cfg = _sup(tmp_path, line + "\n")
    with pytest.raises(ValueError, match="invalid supervisor config"):
        settings.load(cfg, env={})


@pytest.mark.skipif(hasattr(__import__("os"), "geteuid") and __import__("os").geteuid() == 0,
                    reason="root can read unreadable files")
def test_unreadable_config_raises_valueerror(tmp_path):
    cfg = _sup(tmp_path, 'interval_seconds = 5\n')
    cfg.chmod(0)
    try:
        with pytest.raises(ValueError, match="invalid supervisor config"):
            settings.load(cfg, env={})
    finally:
        cfg.chmod(0o600)


def test_non_utf8_config_raises_valueerror(tmp_path):
    cfg = tmp_path / "s.toml"
    cfg.write_bytes(b"\xff\xfe interval_seconds = 5\n")
    with pytest.raises(ValueError, match="invalid supervisor config"):
        settings.load(cfg, env={})


def test_valid_bool_and_int_types_accepted(tmp_path):
    cfg = _sup(tmp_path, "interval_seconds = 1\nhub_down_after_checks = 1\n"
                         "waiting_alert_minutes = 1\nalert_on_lost = false\n")
    s = settings.load(cfg, env={})
    assert (s.interval, s.hub_down_after, s.waiting_minutes, s.alert_on_lost) == (1, 1, 1, False)


def test_read_toml_value_non_utf8_is_empty(tmp_path):
    p = tmp_path / "bot.toml"
    p.write_bytes(b"\xff\xfe[interface]\n")
    assert settings.read_toml_value(p, "interface.telegram.admin_chat_id") == ""


@pytest.mark.parametrize("body", [
    "interface = 5\n",
    'interface = "x"\n',
    "[interface]\ntelegram = 5\n",
    '[interface]\ntelegram = "x"\n',
])
def test_read_toml_value_non_table_is_empty(tmp_path, body):
    p = tmp_path / "bot.toml"
    p.write_text(body)
    assert settings.read_toml_value(p, "interface.telegram.admin_chat_id") == ""


def test_not_configured_without_its_file(tmp_path):
    with pytest.raises(settings.NotConfigured):
        settings.load(tmp_path / "missing.toml", env={"AGENT_COORD_TELEGRAM_TOKEN": "T", "AGENT_COORD_ALERT_CHAT_ID": "1"})


def test_no_bot_dir_default(tmp_path, monkeypatch):
    """Without bot_dir the supervisor reads nobody's bot files (no personal default path)."""
    home = tmp_path / "home"
    g = home / "workspace" / "mybot"
    g.mkdir(parents=True)
    (g / ".env").write_text("TELEGRAM_BOT_TOKEN=leaked\n")
    monkeypatch.setenv("HOME", str(home))
    cfg = tmp_path / "s.toml"
    cfg.write_text("interval_seconds = 5\n")
    s = settings.load(cfg, env={})
    assert (s.token, s.chat_id) == ("", "")
