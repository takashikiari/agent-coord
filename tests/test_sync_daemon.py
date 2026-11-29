"""The sync loop: a round per peer every few seconds, back-off while a peer is down, never a crash."""
import os
import signal
import subprocess
import sys
import time

from agent_coord import sync_status
from agent_coord.resp import HubUnavailable
from agent_coord.sync_daemon import Daemon
from agent_coord.sync_wire import PeerUnavailable, ProtocolError
from tests.sync_helpers import ROOT

OK = {"host": "b", "sent": 0, "received": 0, "skew_s": 0.1}


class Harness:
    """A fake clock and wait for the daemon, a scripted sync, and the log it wrote."""

    def __init__(self, client, outcomes, peers=("b",), rounds=None):
        self.now, self.waits, self.logs, self.calls, self.connects = 1000.0, [], [], [], 0
        self.outcomes, self.client = outcomes, client  # peer -> list of results/exceptions, consumed in order
        self.daemon = Daemon(self.connect, lambda: list(peers), lambda p: ["cmd", p], sync=self.sync,
                             log=self.logs.append, clock=lambda: self.now, wait=self.wait)
        self.rounds = rounds

    def connect(self):
        self.connects += 1
        return self.client

    def sync(self, c, peer, command):
        self.calls.append((peer, self.now))
        script = self.outcomes[peer]
        out = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(out, BaseException):
            raise out
        return dict(out)

    def wait(self, seconds):
        self.waits.append(round(seconds, 3))
        self.now += seconds
        if len(self.calls) >= self.rounds:
            self.daemon.stop()

    def run(self):
        assert self.daemon.run() == 0
        return self


def test_an_unreachable_peer_backs_off_to_60s_logs_once_and_recovers(client):
    down = PeerUnavailable("b: connection refused")
    h = Harness(client, {"b": [down] * 7 + [OK]}, rounds=9).run()
    gaps = [b - a for (_, a), (_, b) in zip(h.calls, h.calls[1:])]
    assert gaps == [5, 10, 20, 40, 60, 60, 60, 5]  # 5 -> 60 s, reset by the first success
    assert sum("unreachable" in line for line in h.logs) == 1
    assert sum("reachable again" in line for line in h.logs) == 1
    state = sync_status.read(client, "b")
    assert float(state["last_ok"]) > 0 and "connection refused" in state["last_error"]


def test_a_protocol_error_is_logged_backed_off_and_survived(client):
    h = Harness(client, {"b": [ProtocolError("b: bad line"), ProtocolError("b: bad line"), OK]}, rounds=4).run()
    assert [b - a for (_, a), (_, b) in zip(h.calls, h.calls[1:])] == [5, 10, 5]
    assert sum("bad line" in line for line in h.logs) == 1


def test_unexpected_errors_do_not_end_the_loop(client):
    h = Harness(client, {"b": [RuntimeError("a bug"), OK]}, rounds=3).run()
    assert len(h.calls) == 3 and any("RuntimeError" in line for line in h.logs)


def test_the_local_hub_going_away_backs_off_and_reconnects(client):
    h = Harness(client, {"b": [HubUnavailable("hub gone"), HubUnavailable("hub gone"), OK]}, rounds=4).run()
    assert [b - a for (_, a), (_, b) in zip(h.calls, h.calls[1:])] == [5, 10, 5]
    assert h.connects == 3  # a fresh client after each failure
    assert sum("local hub unavailable" in line for line in h.logs) == 1
    assert sum("local hub available again" in line for line in h.logs) == 1


def test_one_peer_down_does_not_slow_the_other(client):
    down = PeerUnavailable("c: no route")
    h = Harness(client, {"b": [OK], "c": [down]}, peers=("b", "c"), rounds=14).run()
    b_times = [t for p, t in h.calls if p == "b"]
    assert all(later - earlier == 5 for earlier, later in zip(b_times, b_times[1:]))
    assert len([p for p, _t in h.calls if p == "c"]) < len(b_times)


def test_a_clock_skew_over_5s_is_warned_once(client):
    skewed = dict(OK, skew_s=-42.0)
    h = Harness(client, {"b": [skewed, skewed, skewed, OK]}, rounds=5).run()
    assert sum("clock" in line and "-42.0" in line for line in h.logs) == 1
    assert any("clock is back within" in line for line in h.logs)


def test_a_failing_bookkeeping_write_does_not_stop_the_loop(client):
    class Down:
        def call(self, *a, **k):
            raise HubUnavailable("hub gone")

        def close(self):
            pass

    h = Harness(Down(), {"b": [OK]}, rounds=3).run()
    assert len(h.calls) == 3


def _start(tmp_path, command):
    home = tmp_path / "home"
    (home / ".config" / "agent-coord").mkdir(parents=True)
    (home / ".config" / "agent-coord" / "config.toml").write_text(
        'peers = ["b"]\nsync_command = [' + ", ".join(f'"{a}"' for a in command) + "]\n")
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": ROOT, "AGENT_COORD_HOST": "a",
           "AGENT_COORD_URL": f"sqlite://{tmp_path}/hub/hub.db"}
    return subprocess.Popen([sys.executable, "-m", "agent_coord.cli", "sync"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _until(check, limit=10.0):
    deadline = time.monotonic() + limit
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_sigterm_while_waiting_exits_0(tmp_path):
    proc = _start(tmp_path, ["/nonexistent/{peer}"])
    _until(lambda: (tmp_path / "hub" / "hub.db").exists())
    time.sleep(0.5)
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=5)
    assert proc.returncode == 0, err
    assert "unreachable" in err and "stopped" in err


HANG = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"


def test_sigterm_during_a_round_aborts_it_and_exits_0(tmp_path):
    marker = tmp_path / "peer.pid"
    proc = _start(tmp_path, [sys.executable, "-c", HANG, str(marker)])
    _until(lambda: marker.exists() and marker.read_text())
    t = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=8)
    assert proc.returncode == 0, err
    assert time.monotonic() - t < 5
    pid = int(marker.read_text())
    _until(lambda: not os.path.exists(f"/proc/{pid}") or "Z" in open(f"/proc/{pid}/stat").read().split()[2])


def test_the_service_carries_a_message_to_the_peer_without_any_command(tmp_path, monkeypatch):
    from agent_coord import chat, config
    from tests.sync_helpers import serve_cmd
    b_url = f"sqlite://{tmp_path}/b/hub.db"
    proc = _start(tmp_path, serve_cmd(b_url, "b"))
    try:
        a = config.connect(f"sqlite://{tmp_path}/hub/hub.db")
        b = config.connect(b_url)
        _until(lambda: (tmp_path / "b" / "hub.db").exists())
        monkeypatch.setenv("AGENT_COORD_HOST", "a")
        chat.send(a, "a/p/s1", "b/q/s2", "delivered by the loop")
        _until(lambda: [m["text"] for m in chat.unread(b, "b/q/s2")[0]] == ["delivered by the loop"], limit=15)
        _until(lambda: sync_status.read(a, "b").get("last_ok"), limit=15)
    finally:
        proc.send_signal(signal.SIGTERM)
        _out, err = proc.communicate(timeout=8)
    assert proc.returncode == 0 and "b: in sync" in err, err


def test_a_bookkeeping_bug_is_logged_once(client, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("cannot store")

    monkeypatch.setattr(sync_status, "record_ok", broken)
    h = Harness(client, {"b": [OK]}, rounds=4).run()
    assert sum("cannot record the sync state" in line for line in h.logs) == 1


def test_the_loop_refuses_an_unusable_peer_name_at_start(tmp_path, monkeypatch, capsys):
    from agent_coord import cli
    monkeypatch.setenv("AGENT_COORD_URL", f"sqlite://{tmp_path}/hub/hub.db")
    assert cli.main(["sync", "--peer=-oProxyCommand=x"]) == 1
    assert "not a usable peer name" in capsys.readouterr().err
