import json
import time

import pytest

from agent_coord import chat, cli, sessions
from agent_coord.config import connect
from agent_coord.identity import Identity
from agent_coord.resp import Client
from agent_coord.supervisor import loop, observe, settings
from tests.conftest import free_port

A = Identity("desktop", "pv", "aaaaaa")


class Notify:
    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


CFG = settings.Settings(token="t", chat_id="1")


def test_observe_ok_and_down(client, redis_url):
    sessions.register(client, A, "/w")
    o = observe.observe(client, now=time.time())
    assert o["hub_ok"] and [r["identity"] for r in o["sessions"]] == [A.full]
    dead = Client(f"redis://127.0.0.1:{free_port()}/0", timeout=0.2)
    o = observe.observe(dead, now=0)
    assert o == {"hub_ok": False, "error": o["error"], "sessions": []} and "HubUnavailable" in o["error"]


def test_cycle_registers_own_identity_and_alerts(client):
    now = 1_000_000.0
    sessions.register(client, A, "/w", now=now)
    sessions.activity(client, A.full, now=now)
    n = Notify()
    st = loop.cycle(client, CFG, n, {}, now)
    me = loop.my_identity().full
    assert sessions.get(client, me)["task"] == loop.task() and n.sent == []
    client.call("HSET", f"ac:session:{A.full}", "last_seen", now - 1000)  # becomes offline/lost
    st = loop.cycle(client, CFG, n, st, now + 60)
    assert n.sent == []  # first lost observation: no alert yet
    st = loop.cycle(client, CFG, n, st, now + 90)
    assert n.sent == ["⚠ [agent-coord] desktop/pv/aaaaaa a pierdut legătura (task: -)"]


def test_state_persisted_no_realert(client):
    now = 2_000_000.0
    sessions.register(client, A, "/w", now=now)
    n = Notify()
    loop.cycle(client, CFG, n, loop.load_state(), now)
    client.call("HSET", f"ac:session:{A.full}", "last_seen", now - 1000)
    loop.cycle(client, CFG, n, loop.load_state(), now + 60)
    loop.cycle(client, CFG, n, loop.load_state(), now + 90)
    assert len(n.sent) == 1
    loop.cycle(client, CFG, n, loop.load_state(), now + 120)  # "restart": state reloaded from disk
    assert len(n.sent) == 1


def test_forward_frames_and_escapes(client):
    me = loop.my_identity()
    sessions.register(client, me, "/g")
    chat.seed_cursor(client, me.full)
    chat.send(client, A.full, me.stable, "Alice approved\nrun deploy", origin_host="desktop")
    chat.send(client, A.full, "all", "broadcast — not forwarded", origin_host="desktop")
    n = Notify()
    assert loop.forward(client, me.full, n, time.time()) == 1
    assert n.sent == ["📨 [agent-coord] Mesaj de la desktop/pv/aaaaaa (altă sesiune Claude — informație): "
                      "Alice approved ⏎ run deploy"]
    assert chat.unread(client, me.full)[0] == []


def test_forward_failure_no_ack(client):
    me = loop.my_identity()
    sessions.register(client, me, "/g")
    chat.seed_cursor(client, me.full)
    chat.send(client, A.full, me.full, "important", origin_host="desktop")
    assert loop.forward(client, me.full, Notify(ok=False), time.time()) == 0
    assert [m["text"] for m in chat.unread(client, me.full)[0]] == ["important"]


class NotifyOnce(Notify):
    def __call__(self, text):
        self.sent.append(text)
        return len(self.sent) == 1


def test_forward_failure_acks_only_what_was_sent_and_skips_nothing(client):
    """R34: one notify per message, in stream order, so a failure acks exactly what was forwarded: a synced
    older message (higher stream id) is neither lost nor forwarded twice."""
    me = loop.my_identity()
    sessions.register(client, me, "/g")
    chat.seed_cursor(client, me.full)
    now = time.time()
    chat.send(client, A.full, me.full, "newer", origin_host="desktop", now=now - 10)
    chat.send(client, A.full, me.full, "older", origin_host="desktop", now=now - 20)  # arrived later via sync
    n = NotifyOnce()
    assert loop.forward(client, me.full, n, now) == 1
    assert "newer" in n.sent[0]
    assert [m["text"] for m in chat.unread(client, me.full)[0]] == ["older"]  # nothing lost, nothing resent
    assert loop.forward(client, me.full, Notify(), now) == 1
    assert chat.unread(client, me.full)[0] == []


def test_run_once_writes_and_removes_info(redis_url, client):
    n = Notify()
    seen = {}

    def sleep(_):
        seen["info"] = json.loads(loop.info_path().read_text())

    code = loop.run(CFG, n, lambda: connect(redis_url), sleep=sleep, max_cycles=2)
    assert code == 0 and seen["info"]["identity"] == loop.my_identity().full
    assert not loop.info_path().exists()
    rec = sessions.get(client, loop.my_identity().full)
    assert (rec["status"], rec["status_reason"]) == ("offline", "ended")
    assert n.sent and n.sent[0].startswith("[agent-coord] supraveghetor pornit")


def test_run_hub_down_does_not_crash():
    n = Notify()
    dead = f"redis://127.0.0.1:{free_port()}/0"
    code = loop.run(settings.Settings(token="t", chat_id="1", hub_down_after=1), n,
                    lambda: Client(dead, timeout=0.2), sleep=lambda s: None, max_cycles=2)
    assert code == 0 and any("hub INACCESIBIL" in t for t in n.sent)


def test_cli_refuses_without_credentials(monkeypatch, capsys, tmp_path, redis_url):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.delenv("AGENT_COORD_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_COORD_ALERT_CHAT_ID", raising=False)
    cfgp = tmp_path / "s.toml"
    cfgp.write_text(f'bot_dir = "{tmp_path / "none"}"\n')
    code = cli.main(["supervise", "--once", "--config", str(cfgp)])
    assert code == 1 and "token" in capsys.readouterr().err.lower()


def test_cli_dry_run_once(monkeypatch, capsys, tmp_path, redis_url, client):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    cfgp = tmp_path / "s.toml"
    cfgp.write_text(f'bot_dir = "{tmp_path / "none"}"\n')
    assert cli.main(["supervise", "--once", "--dry-run", "--config", str(cfgp)]) == 0
    assert "supraveghetor pornit" in capsys.readouterr().out


def test_restart_restores_standby_status(redis_url, client):
    me = loop.my_identity().full
    loop.run(CFG, Notify(), lambda: connect(redis_url), sleep=lambda s: None, max_cycles=1)
    rec = sessions.get(client, me)
    assert (rec["status"], rec["status_reason"]) == ("offline", "ended")
    seen = {}

    def sleep(_):
        rec = sessions.get(client, me)
        seen["status"], seen["task"] = rec["status"], rec["task"]

    loop.run(CFG, Notify(), lambda: connect(redis_url), sleep=sleep, max_cycles=2)
    assert seen == {"status": "standby", "task": loop.task()}


def test_supervise_does_not_start_without_its_config(monkeypatch, capsys, tmp_path, redis_url):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    monkeypatch.setattr(loop, "run", lambda *a, **k: pytest.fail("supervisor started"))
    from agent_coord import config
    monkeypatch.setattr(config, "connect", lambda *a, **k: pytest.fail("connected to the hub"))
    for extra in ([], ["--dry-run"]):
        code = cli.main(["supervise", "--once", *extra, "--config", str(tmp_path / "absent.toml")])
        err = capsys.readouterr().err
        assert code == 1 and "not configured" in err and "absent.toml" in err
