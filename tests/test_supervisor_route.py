import os

from agent_coord import chat, cli, sessions
from agent_coord.identity import Identity
from agent_coord.supervisor import loop, route, settings
from agent_coord.streams import parse_entries

ME = "laptop/mybot/superv"


class Notify:
    def __init__(self):
        self.sent = []

    def __call__(self, text):
        self.sent.append(text)
        return True


def _proc(tmp_path, cmdlines):
    for pid, argv in cmdlines.items():
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (tmp_path / "self").mkdir()
    return str(tmp_path)


def test_bot_running(tmp_path):
    assert route.bot_running("mybot.main", _proc(tmp_path, {12: ["python3", "-m", "mybot.main"]}))


def test_bot_not_running(tmp_path):
    assert not route.bot_running("mybot.main", _proc(tmp_path, {12: ["python3", "mybot/main.py"], 13: ["bash"]}))


def test_no_bot_process_means_not_running(tmp_path):
    """Without bot_process the supervisor can't tell the bot is up, so alerts go straight to Telegram."""
    assert not route.bot_running("", _proc(tmp_path, {12: ["python3", "-m", "mybot.main"]}))


CHAN = settings.Settings(alerts_via="channel", bot_process="mybot.main")
ALERT = {"key": ["desktop/p/s", "lost", "on"], "text": "⚠ [agent-coord] desktop/p/s a pierdut legătura (task: -)"}


def test_channel_alert_goes_to_the_bot_not_telegram(client):
    n = Notify()
    assert route.deliver(client, CHAN, n, ME, ALERT, hub_ok=True, bot_up=True) is True
    [m] = parse_entries(client.call("XRANGE", "ac:chat", "-", "+"))
    assert (m["from"], m["to"], m["kind"], m["text"]) == ("laptop/mybot/watchdog", ME, "system", ALERT["text"])
    assert n.sent == []


def test_hub_alerts_and_bot_down_fall_back_to_telegram(client):
    n = Notify()
    route.deliver(client, CHAN, n, ME, {"key": ["hub_up"], "text": "✅ hub"}, hub_ok=True, bot_up=True)
    route.deliver(client, CHAN, n, ME, ALERT, hub_ok=True, bot_up=False)
    route.deliver(client, CHAN, n, ME, ALERT, hub_ok=False, bot_up=True)
    assert n.sent == ["✅ hub", ALERT["text"], ALERT["text"]]
    assert client.call("XLEN", "ac:chat") == 0


def test_telegram_mode_and_dry_run_never_write_channel(client):
    n = Notify()
    route.deliver(client, settings.Settings(), n, ME, ALERT, hub_ok=True, bot_up=True)
    route.deliver(client, CHAN, n, ME, ALERT, hub_ok=True, bot_up=True, dry_run=True)
    assert len(n.sent) == 2 and client.call("XLEN", "ac:chat") == 0


def test_settings_new_keys(tmp_path):
    p = tmp_path / "s.toml"
    p.write_text(f'bot_dir = "{tmp_path}"\nforward_messages = false\nalerts_via = "channel"\n')
    s = settings.load(p, env={})
    assert (s.forward_messages, s.alerts_via) == (False, "channel")
    for bad in ('forward_messages = "no"', 'alerts_via = "pigeon"'):
        p.write_text(f'bot_dir = "{tmp_path}"\n{bad}\n')
        try:
            settings.load(p, env={})
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "invalid supervisor config" in str(e)


def test_cycle_without_forwarding_leaves_message_unread(client):
    me = loop.my_identity()
    sessions.register(client, me, "/g")
    chat.seed_cursor(client, me.full)
    chat.send(client, "desktop/p/aaaaaa", me.stable, "pentru Bot", origin_host="desktop")
    cfg = settings.Settings(token="t", chat_id="1", forward_messages=False, alerts_via="channel")
    n = Notify()
    loop.cycle(client, cfg, n, {}, __import__("time").time())
    assert n.sent == [] and [m["text"] for m in chat.unread(client, me.full)[0]] == ["pentru Bot"]


def test_no_start_stop_notice_in_channel_mode(redis_url):
    from agent_coord.config import connect
    n = Notify()
    cfg = settings.Settings(token="t", chat_id="1", forward_messages=False, alerts_via="channel")
    loop.run(cfg, n, lambda: connect(redis_url), sleep=lambda s: None, max_cycles=1)
    assert not any("pornit" in t or "oprit" in t for t in n.sent)


def test_cli_ack(redis_url, client, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    me = Identity("laptop", "mybot", "superv")
    sessions.register(client, me, "/g")
    chat.seed_cursor(client, me.full)
    mid = chat.send(client, "desktop/p/aaaaaa", me.full, "x", origin_host="desktop")
    assert cli.main(["ack", "--identity", me.full, mid]) == 0
    assert chat.unread(client, me.full)[0] == []
    assert cli.main(["ack", "--identity", me.full, "1-0"]) == 0  # never moves back
    assert "unchanged" in capsys.readouterr().out
    assert os.environ["AGENT_COORD_URL"] == redis_url


def test_the_configured_project_names_the_supervisor(client):
    cfg = settings.Settings(token="t", chat_id="1", forward_messages=False, alerts_via="channel", project="mybot")
    loop.cycle(client, cfg, Notify(), {}, __import__("time").time())
    assert sessions.get(client, loop.my_identity("mybot").full) is not None
    assert route.watchdog_id(loop.my_identity("mybot").full).endswith("/mybot/watchdog")
