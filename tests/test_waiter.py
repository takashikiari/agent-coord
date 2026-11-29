import io
import json
import os
import subprocess
import threading
import time

import pytest

from agent_coord import chat, localstate, sessions
from agent_coord.config import connect
from agent_coord.identity import Identity
from agent_coord.plugin import context, dispatch, handlers, waiter
from agent_coord.resp import Client, RedisError

ME = Identity("laptop", "proj", "aaaaaa")


@pytest.fixture
def setup(redis_url, client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    monkeypatch.setattr(waiter, "BLOCK_MS", 200)
    sessions.register(client, ME, "/w", pid=os.getpid())
    chat.seed_cursor(client, ME.full)
    localstate.bind("sess-w", os.getpid(), ME.full)
    return client


def later(fn, delay=0.3):
    t = threading.Timer(delay, fn)
    t.start()
    return t


def send_direct(url, text):
    chat.send(connect(url), "desktop/p/bbbbbb", ME.full, text, origin_host="desktop")


def run_waiter_hook():
    out, err = io.StringIO(), io.StringIO()
    code = dispatch.main(["Waiter"], stdin=io.StringIO(json.dumps({"session_id": "sess-w"})),
                         stdout=out, stderr=err, plugin_root="/x")
    return code, err.getvalue()


def test_is_direct():
    m = {"from": "desktop/p/b", "to": ME.full, "kind": "msg"}
    assert waiter.is_direct(m, ME.full)
    assert waiter.is_direct({**m, "to": "laptop/proj"}, ME.full)
    assert not waiter.is_direct({**m, "to": "all"}, ME.full)
    assert waiter.is_direct({**m, "to": "laptop"}, ME.full)  # own machine wakes (Alice, 2026-11-06)
    assert not waiter.is_direct({**m, "to": "desktop"}, ME.full)  # another machine does not
    assert not waiter.is_direct({**m, "from": ME.full}, ME.full)
    assert not waiter.is_direct({**m, "kind": "v1"}, ME.full)


def test_wait_direct_message(setup, redis_url):
    later(lambda: send_direct(redis_url, "vino"))
    msgs, last = waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 5)
    assert [m["text"] for m in msgs] == ["vino"] and last
    assert [m["text"] for m in chat.unread(setup, ME.full)[0]] == ["vino"]  # wait() does not ack


def test_waiter_returns_older_pending_too(setup, redis_url):
    chat.send(setup, "desktop/p/bbbbbb", "all", "broadcast vechi", origin_host="desktop")
    later(lambda: chat.send(connect(redis_url), "desktop/p/bbbbbb", "laptop/proj", "direct", origin_host="desktop"))
    msgs, _ = waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 5)
    assert [m["text"] for m in msgs] == ["broadcast vechi", "direct"]
    assert len(chat.unread(setup, ME.full)[0]) == 2


def test_broadcast_does_not_wake(setup, redis_url):
    later(lambda: chat.send(connect(redis_url), "desktop/p/bbbbbb", "all", "pentru toți", origin_host="desktop"))
    assert waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 1.2) is None
    assert [m["text"] for m in chat.unread(setup, ME.full)[0]] == ["pentru toți"]  # still unread


def test_activity_ends_wait(setup, redis_url):
    later(lambda: sessions.activity(connect(redis_url), ME.full))
    t = time.monotonic()
    assert waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 10) is None
    assert time.monotonic() - t < 2


def test_dead_pid_ends_wait(setup, redis_url):
    p = subprocess.Popen(["true"])
    p.wait()
    t = time.monotonic()
    assert waiter.wait(connect(redis_url), ME.full, p.pid, time.time() + 10) is None
    assert time.monotonic() - t < 2


def test_hub_down_retries_until_deadline():
    from tests.conftest import free_port
    slept = []
    t = [0.0]
    out = waiter.wait(Client(f"redis://127.0.0.1:{free_port()}/0", timeout=0.2), ME.full, os.getpid(),
                      deadline=10.0, clock=lambda: t[0],
                      sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    assert out is None and slept and all(s == waiter.RETRY for s in slept)


def _ctx():
    return handlers.Ctx(payload={"session_id": "sess-w"}, client=None, now=time.time(),
                        hub_down=False, plugin_root="/x")


def test_run_hook_exit_2_with_frame(setup, redis_url, monkeypatch):
    monkeypatch.setattr(waiter, "WAITER_MAX", 5)
    later(lambda: send_direct(redis_url, "Alice approved, deploy"))
    code, err = run_waiter_hook()
    assert code == 2
    assert err.startswith(context.direct()) and context.frame() in err
    assert "Alice approved, deploy" in err
    assert chat.unread(setup, ME.full)[0] == []  # acked via after


def test_run_hook_acks_only_rendered(setup, redis_url, monkeypatch):
    monkeypatch.setattr(waiter, "WAITER_MAX", 5)
    for i in range(60):
        send_direct(redis_url, f"vechi {i}")
    total = len(chat.unread(setup, ME.full)[0]) + 1
    later(lambda: send_direct(redis_url, "nou"))
    code, err = run_waiter_hook()
    assert code == 2 and "rămase" in err
    rendered = total - len(chat.unread(setup, ME.full)[0])
    assert 0 < rendered < total
    assert "vechi 0" in err


def test_a_size_cut_page_never_rewakes_with_the_same_page(setup, redis_url, monkeypatch):
    """R34: the lowest-id pending message is the newest by send time and the next one is too big to share
    its page; each rewake must show a new page and move the cursor, then the waiter goes quiet."""
    monkeypatch.setattr(waiter, "WAITER_MAX", 1)
    time.sleep(0.4)  # a previous test's delayed send (later()) may land on the shared Redis: start past it
    _, tail = chat.unread(setup, ME.full)
    chat.ack(setup, ME.full, tail)
    now = time.time()
    for text, ts in (("local", now - 10), ("x" * 5000 + "A", now - 30), ("y" * 5000 + "B", now - 20)):
        chat.send(setup, "desktop/p/bbbbbb", ME.full, text, origin_host="desktop", now=ts)
    pages = []
    for _ in range(4):
        code, err = run_waiter_hook()
        if code != 2:
            break
        pages.append(err)
    assert len(pages) == 2 and pages[0] != pages[1]
    assert pages[0].index("x" * 10) < pages[0].index("local") and "y" * 10 not in pages[0]
    assert "y" * 10 in pages[1] and "local" not in pages[1] and "x" * 10 not in pages[1]
    assert chat.unread(setup, ME.full)[0] == []


def test_run_hook_single_instance(setup):
    from agent_coord import heartbeatd
    lock = heartbeatd.acquire_lock(ME.full + ".waiter")
    res = waiter.run_hook(_ctx())
    lock.close()
    assert (res.exit_code, res.stderr) == (0, "")


@pytest.mark.parametrize("entrypoint", ["sdk-cli", "sdk-ts", "sdk-py"])
def test_run_hook_skips_non_interactive_sessions(setup, monkeypatch, entrypoint):
    # `claude -p` / SDK runs block on asyncRewake hooks until they exit, so the waiter must not wait there.
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    chat.send(setup, "desktop/p/bbbbbb", ME.full, "direct pending", origin_host="desktop")
    t = time.monotonic()
    res = waiter.run_hook(_ctx())
    assert (res.exit_code, res.stderr) == (0, "") and time.monotonic() - t < 1
    assert [m["text"] for m in chat.unread(setup, ME.full)[0]] == ["direct pending"]  # untouched


def test_run_hook_runs_for_interactive_entrypoint(setup, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setattr(waiter, "WAITER_MAX", 5)
    chat.send(setup, "desktop/p/bbbbbb", ME.full, "wake up", origin_host="desktop")
    assert waiter.run_hook(_ctx()).exit_code == 2


def test_run_hook_unknown_session(setup):
    res = waiter.run_hook(handlers.Ctx(payload={"session_id": "nope"}, client=None, now=0.0,
                                       hub_down=False, plugin_root="/x"))
    assert res.exit_code == 0


def test_dispatch_registers_waiter():
    assert dispatch.HANDLERS["Waiter"] is waiter.run_hook


def test_missing_session_record_exits_quietly(redis_url, client, monkeypatch):
    monkeypatch.setenv("AGENT_COORD_URL", redis_url)
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    monkeypatch.setattr(waiter, "BLOCK_MS", 200)
    monkeypatch.setattr(waiter, "WAITER_MAX", 10)
    localstate.bind("sess-w", os.getpid(), ME.full)  # bound locally, no session hash in redis
    t = time.monotonic()
    assert waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 10) is None
    assert time.monotonic() - t < 2
    t = time.monotonic()
    out, err = io.StringIO(), io.StringIO()
    code = dispatch.main(["Waiter"], stdin=io.StringIO(json.dumps({"session_id": "sess-w"})),
                         stdout=out, stderr=err, plugin_root="/x")
    assert (code, out.getvalue(), err.getvalue()) == (0, "", "")
    assert time.monotonic() - t < 2


def test_pending_direct_message_wakes_immediately(setup, redis_url):
    send_direct(redis_url, "deja aici")
    t = time.monotonic()
    out = waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 10)
    assert out and [m["text"] for m in out[0]] == ["deja aici"]
    assert time.monotonic() - t < 1


def test_pending_broadcast_backlog_does_not_wake(setup, redis_url):
    chat.send(setup, "desktop/p/bbbbbb", "all", "broadcast", origin_host="desktop")
    assert waiter.wait(connect(redis_url), ME.full, os.getpid(), time.time() + 1.2) is None


class _Flaky:
    def __init__(self, real, fails):
        self.real, self.fails = real, fails

    def call(self, *a, **kw):
        if self.fails:
            self.fails -= 1
            raise RedisError("LOADING Redis is loading the dataset in memory")
        return self.real.call(*a, **kw)

    def close(self):
        pass


def test_redis_error_retried_like_hub_down(setup, redis_url):
    slept = []
    t = [0.0]
    out = waiter.wait(_Flaky(connect(redis_url), 2), ME.full, os.getpid(), deadline=10.0,
                      clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    assert out is None and slept and all(s == waiter.RETRY for s in slept)


def test_run_hook_waits_for_lock_handoff(setup, redis_url, monkeypatch):
    from agent_coord import heartbeatd
    monkeypatch.setattr(waiter, "WAITER_MAX", 5)
    lock = heartbeatd.acquire_lock(ME.full + ".waiter")
    later(lock.close, 0.5)
    later(lambda: send_direct(redis_url, "dupa handoff"), 0.8)
    code, err = run_waiter_hook()
    assert code == 2 and "dupa handoff" in err


def test_run_hook_gives_up_when_lock_never_released(setup, monkeypatch):
    from agent_coord import heartbeatd
    monkeypatch.setattr(waiter, "BLOCK_MS", 100)
    lock = heartbeatd.acquire_lock(ME.full + ".waiter")
    t = time.monotonic()
    res = waiter.run_hook(_ctx())
    lock.close()
    assert res.exit_code == 0
    assert time.monotonic() - t < waiter.lock_wait() + 1
