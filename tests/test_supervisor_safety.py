"""Supervisor safety: prompt shutdown, never-die-silently, dry-run isolation, single live instance."""
import json
import signal
import threading
import time

from agent_coord import chat, cli, sessions
from agent_coord.config import connect
from agent_coord.identity import Identity
from agent_coord.supervisor import files, loop, observe, settings

A = Identity("desktop", "pv", "aaaaaa")


class Notify:
    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


class Flaky(Notify):
    """Raises on the first call, then behaves like Notify."""

    def __call__(self, text):
        if not self.sent:
            self.sent.append(text)
            raise RuntimeError("telegram down")
        return super().__call__(text)


CFG = settings.Settings(token="t", chat_id="1")


def _count_observe(monkeypatch, fail_first=False):
    calls = []
    real = observe.observe

    def wrapper(c, now):
        calls.append(now)
        if fail_first and len(calls) == 1:
            raise RuntimeError("boom")
        return real(c, now)

    monkeypatch.setattr(observe, "observe", wrapper)
    return calls


def test_run_sends_shutdown_notice_on_clean_exit(redis_url):
    n = Notify()
    loop.run(CFG, n, lambda: connect(redis_url), sleep=lambda s: None, max_cycles=1)
    assert n.sent[-1] == f"[agent-coord] supraveghetor oprit pe {loop.my_identity().machine}"


def test_make_stopper_handler_sets_event():
    ev, handler = loop.make_stopper()
    assert not ev.is_set()
    handler(signal.SIGTERM, None)
    assert ev.is_set()


def test_run_default_wait_ends_on_signal(redis_url):
    n = Notify()
    # Signal the main thread specifically: raise_signal() from a Timer thread targets that thread,
    # which leaves the main thread's blocking wait un-interrupted. Guard so a missing handler
    # can never let SIGTERM kill the test process.
    timer = threading.Timer(
        0.2, lambda: signal.getsignal(signal.SIGTERM) not in (signal.SIG_DFL, None)
        and signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM))
    cfg = settings.Settings(token="t", chat_id="1", interval=30)
    start = time.monotonic()
    timer.start()
    try:
        code = loop.run(cfg, n, lambda: connect(redis_url))  # sleep=None: real event wait
    finally:
        timer.cancel()
    assert code == 0 and time.monotonic() - start < 3


def test_save_state_oserror_does_not_stop_run(redis_url, monkeypatch):
    def boom(st, dry_run=False):
        raise OSError("disk full")

    monkeypatch.setattr(loop, "save_state", boom)
    calls = _count_observe(monkeypatch)
    code = loop.run(CFG, Notify(), lambda: connect(redis_url), sleep=lambda s: None, max_cycles=2)
    assert code == 0 and len(calls) == 2


def test_info_write_oserror_does_not_stop_run(redis_url, monkeypatch):
    def boom(path, data):
        raise OSError("read-only")

    monkeypatch.setattr(files, "write_json", boom)
    calls = _count_observe(monkeypatch)
    code = loop.run(CFG, Notify(), lambda: connect(redis_url), sleep=lambda s: None, max_cycles=2)
    assert code == 0 and len(calls) == 2


def test_cycle_exception_does_not_stop_run(redis_url, monkeypatch, capsys):
    calls = _count_observe(monkeypatch, fail_first=True)
    code = loop.run(CFG, Notify(), lambda: connect(redis_url), sleep=lambda s: None, max_cycles=2)
    assert code == 0 and len(calls) == 2
    assert "cycle failed (RuntimeError" in capsys.readouterr().err


def test_notify_exception_is_retried_next_cycle(client):
    now = 3_000_000.0
    sessions.register(client, A, "/w", now=now)
    sessions.activity(client, A.full, now=now)
    n = Flaky()
    st = loop.cycle(client, CFG, n, {}, now)
    client.call("HSET", f"ac:session:{A.full}", "last_seen", now - 1000)
    st = loop.cycle(client, CFG, n, st, now + 60)  # first lost observation
    st = loop.cycle(client, CFG, n, st, now + 90)  # alert raises -> not marked as sent
    st = loop.cycle(client, CFG, n, st, now + 120)  # retried and delivered
    assert len(n.sent) == 2 and n.sent[1] == "⚠ [agent-coord] desktop/pv/aaaaaa a pierdut legătura (task: -)"


def test_forward_notify_exception_not_acked(client):
    me = loop.my_identity()
    sessions.register(client, me, "/g")
    chat.seed_cursor(client, me.full)
    chat.send(client, A.full, me.full, "important", origin_host="desktop")
    assert loop.forward(client, me.full, Flaky(), time.time()) == 0
    assert [m["text"] for m in chat.unread(client, me.full)[0]] == ["important"]


def test_load_state_rejects_bad_shape():
    loop.state_path().write_text(json.dumps({"hub": 5}))
    assert loop.load_state() == {}
    loop.state_path().write_text(json.dumps({"sessions": []}))
    assert loop.load_state() == {}
    loop.state_path().write_text(json.dumps({"hub": {"fails": 1}, "sessions": {}}))
    assert loop.load_state() == {"hub": {"fails": 1}, "sessions": {}}


def test_dry_run_is_side_effect_free(client, redis_url):
    me = loop.my_identity()
    chat.send(client, A.full, me.full, "important", origin_host="desktop")
    n = Notify()
    code = loop.run(CFG, n, lambda: connect(redis_url), sleep=lambda s: None, max_cycles=1, dry_run=True)
    assert code == 0
    assert any("important" in t for t in n.sent)
    assert [m["text"] for m in chat.unread(client, me.full)[0]] == ["important"]
    assert sessions.get(client, me.full) == {}
    assert not loop.state_path().exists() and not loop.info_path().exists()
    assert not loop.lock_path().exists()


def test_second_live_run_refused_while_locked(client, redis_url, capsys):
    me = loop.my_identity()
    sessions.register(client, me, "/w")
    sessions.set_status(client, me.full, "working", reason="first")
    held = files.acquire_lock(loop.lock_path())
    try:
        n = Notify()
        code = loop.run(CFG, n, lambda: connect(redis_url), sleep=lambda s: None, max_cycles=1)
    finally:
        files.release_lock(held)
    assert code == 1 and "rulează deja" in capsys.readouterr().err
    assert n.sent == [] and sessions.get(client, me.full)["status"] == "working"


def test_cli_rejects_non_positive_interval(monkeypatch, capsys, tmp_path, redis_url):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    cfgp = tmp_path / "s.toml"
    cfgp.write_text(f'bot_dir = "{tmp_path / "none"}"\n')
    for bad in ("0", "-5"):
        code = cli.main(["supervise", "--once", "--dry-run", "--interval", bad, "--config", str(cfgp)])
        assert code == 1 and "interval" in capsys.readouterr().err


def test_repeated_cycle_failures_reset_state_and_warn(redis_url, monkeypatch, capsys):
    loop.save_state({"hub": {}, "sessions": {"x": 5}})

    def boom(*a, **k):
        raise ValueError("bad state")

    monkeypatch.setattr(loop, "cycle", boom)
    n = Notify()
    loop.run(CFG, n, lambda: connect(redis_url), sleep=lambda s: None, max_cycles=3)
    warn = [t for t in n.sent if "și-a resetat starea" in t]
    assert warn == ["⚠ [agent-coord] supraveghetorul și-a resetat starea după erori repetate (ValueError)"]
    assert loop.load_state() == {}
    assert capsys.readouterr().err.count("cycle failed") == 3
