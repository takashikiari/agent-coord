"""`agent-coord sync`: keep this hub in sync with every peer, one round per peer every few seconds (spec §5).

A peer that can't be reached, or sends something invalid, is retried with a back-off (5 s doubling to 60 s, reset
by the first success); the other peers keep their pace. The local hub going away is waited out the same way.
Each change of state is logged once (stderr: journald or the launchd log), never once per round. SIGTERM ends
the loop with exit 0: while waiting at once, during a round by aborting it, which rounds are built to survive
(what arrived is kept, no watermark moves, the next round finishes the work).
"""
import os
import select
import signal
import sys
import time

from agent_coord import sync_status
from agent_coord.resp import HubUnavailable
from agent_coord.sync_client import sync_once
from agent_coord.sync_wire import PeerUnavailable, ProtocolError

INTERVAL = 5.0  # seconds between rounds with a peer that answers
MAX_BACKOFF = 60.0
SKEW_WARN = 5.0  # seconds (spec §5.1): reported, never used to resolve a conflict


class Stop(BaseException):
    """SIGTERM arrived during a round: unwinds it (BaseException, so no handler mistakes it for an error)."""


def log_line(text):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{stamp} agent-coord sync: {text}", file=sys.stderr, flush=True)


class Peer:
    def __init__(self, name):
        self.name, self.due, self.backoff, self.state, self.skewed = name, 0.0, 0.0, None, False


class Daemon:
    """`connect()` gives a hub client, `peers()` the peer names (re-read every pass, so config edits apply without
    a restart), `command(peer)` the argv reaching that peer's sync-serve; the rest is injectable for tests."""

    def __init__(self, connect, peers, command, sync=sync_once, log=log_line, clock=time.monotonic, wait=None):
        self.connect, self.peers_fn, self.command, self.sync, self.log, self.clock = \
            connect, peers, command, sync, log, clock
        self._stopped, self.wake_fd = False, None  # a plain flag: safe to set from a signal handler
        self.wait = wait or self._sleep
        self.peers, self.c, self.hub_ok, self.in_round, self.config_error = {}, None, True, False, None
        self.started, self.record_error = False, None

    def stop(self):
        self._stopped = True

    def stopping(self):
        return self._stopped

    def on_signal(self, _signum, _frame):
        first = not self._stopped
        self._stopped = True
        if first and self.in_round:
            raise Stop()

    def _sleep(self, seconds):
        """Wait up to `seconds`, ending early on a signal: its byte arrives on wake_fd (signal.set_wakeup_fd)."""
        if self._stopped:
            return
        if self.wake_fd is None:
            time.sleep(seconds)  # a signal interrupts nothing here; the flag is checked right after
            return
        ready, _, _ = select.select([self.wake_fd], [], [], seconds)
        if ready:
            try:
                os.read(self.wake_fd, 512)
            except BlockingIOError:
                pass

    def run(self):
        self.log("started")
        try:
            while not self.stopping():
                self._refresh_peers()
                for peer in list(self.peers.values()):
                    if self.stopping():
                        break
                    if peer.due <= self.clock():
                        self.attempt(peer)
                if not self.stopping():
                    self.wait(self._next_wait())
        except Stop:
            pass
        finally:
            self._drop_client()
        self.log("stopped")
        return 0

    def _refresh_peers(self):
        try:
            names = list(dict.fromkeys(self.peers_fn()))
        except Exception as e:  # noqa: BLE001 - a broken config.toml keeps the last good peer list
            if str(e) != self.config_error:
                self.log(f"cannot read the peer list, keeping the previous one: {e}")
            self.config_error = str(e)
            return
        if self.config_error is not None:
            self.log("peer list readable again")
        self.config_error = None
        if names != list(self.peers) or not self.started:
            self.log(f"peers: {', '.join(names) or 'none configured (nothing to sync)'}")
        self.started = True
        self.peers = {n: self.peers.get(n) or Peer(n) for n in names}

    def _next_wait(self):
        now = self.clock()
        due = min((p.due for p in self.peers.values()), default=now + INTERVAL)
        return max(0.0, min(due - now, INTERVAL))  # wake at least every INTERVAL to re-read the peer list

    def _hub(self):
        if self.c is None:
            self.c = self.connect()
        return self.c

    def _drop_client(self):
        if self.c is not None:
            try:
                self.c.close()
            except Exception:  # noqa: BLE001 - closing a broken client must not stop anything
                pass
            self.c = None

    def attempt(self, peer):
        try:
            c = self._hub()
            self.in_round = True
            try:
                res = self.sync(c, peer.name, self.command(peer.name))
            finally:
                self.in_round = False
        except PeerUnavailable as e:  # before HubUnavailable: it is a subclass
            self._failed(peer, "unreachable", f"{peer.name}: unreachable, retrying with back-off: {e}", e)
        except ProtocolError as e:
            self._failed(peer, f"error:{e}", f"{peer.name}: sync failed, retrying with back-off: {e}", e)
        except HubUnavailable as e:
            self._hub_down(peer, e)
        except Exception as e:  # noqa: BLE001 - a daemon outlives a bug in one round; it is logged, not hidden
            self._failed(peer, f"bug:{e!r}", f"{peer.name}: unexpected error, retrying with back-off: {e!r}", e)
        else:
            self._succeeded(peer, res)

    def _backoff(self, peer):
        peer.backoff = min(MAX_BACKOFF, peer.backoff * 2) if peer.backoff else INTERVAL
        peer.due = self.clock() + peer.backoff

    def _failed(self, peer, state, message, error):
        self._backoff(peer)
        if peer.state != state:
            self.log(message)
        peer.state = state
        self._bookkeep(sync_status.record_error, peer.name, str(error))

    def _hub_down(self, peer, error):
        self._drop_client()
        self._backoff(peer)
        if self.hub_ok:
            self.log(f"local hub unavailable, retrying with back-off: {error}")
        self.hub_ok = False

    def _succeeded(self, peer, res):
        peer.backoff, peer.due = 0.0, self.clock() + INTERVAL
        if peer.state != "ok":
            counts = f"sent {res.get('sent', 0)}, received {res.get('received', 0)}"
            self.log(f"{peer.name}: {'in sync' if peer.state is None else 'reachable again'} "
                     f"(machine {res.get('host')}; {counts})")
        peer.state = "ok"
        skew = res.get("skew_s") or 0.0
        if (abs(skew) > SKEW_WARN) != peer.skewed:
            peer.skewed = not peer.skewed
            self.log(f"warning: {peer.name}'s clock differs from this machine's by {skew:+.1f} s (conflicts never "
                     "depend on it; check the time sync on both)" if peer.skewed else
                     f"{peer.name}'s clock is back within {SKEW_WARN:.0f} s of this machine's")
        self._bookkeep(sync_status.record_ok, peer.name, res)

    def _bookkeep(self, record, *args):
        try:
            record(self._hub(), *args)
        except HubUnavailable as e:
            self._drop_client()
            if self.hub_ok:
                self.log(f"local hub unavailable, retrying with back-off: {e}")
            self.hub_ok = False
        except Exception as e:  # noqa: BLE001 - bookkeeping is for doctor; the sync itself already happened
            if repr(e) != self.record_error:
                self.log(f"cannot record the sync state: {e!r}")
            self.record_error = repr(e)
        else:
            self.record_error = None
            if not self.hub_ok:
                self.log("local hub available again")
            self.hub_ok = True


def serve_forever(daemon):
    """Run `daemon` in the foreground until SIGTERM/SIGINT; returns its exit code (0)."""
    r, w = os.pipe()
    os.set_blocking(r, False)
    os.set_blocking(w, False)
    daemon.wake_fd = r
    old = signal.set_wakeup_fd(w)
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, daemon.on_signal)
        return daemon.run()
    finally:
        signal.set_wakeup_fd(old)
        os.close(r)
        os.close(w)
