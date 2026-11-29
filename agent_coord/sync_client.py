"""`sync_once`: start the peer's sync-serve as a child process and run one round over its stdin/stdout."""
import subprocess
import tempfile

from agent_coord.chat import _safe
from agent_coord.sync_round import Round
from agent_coord.sync_wire import READ_TIMEOUT, PeerUnavailable, ProtocolError, Wire

STDERR_TAIL = 400  # characters of the child's stderr quoted in an error
EXIT_WAIT = 10  # seconds the child gets to exit before it is killed
BROKEN_WAIT = 2  # the same after a failed round: a broken or stalled peer gets less
DATA_ERROR = 1  # sync-serve's exit code for a protocol error (ssh passes the remote code through; its own is 255)


def _tail(err):
    err.seek(0)
    text = err.read()[-STDERR_TAIL * 4:].decode("utf-8", errors="replace").strip()
    return f" ({_safe(text[-STDERR_TAIL:])})" if text else ""


def _close(proc, wait=EXIT_WAIT):
    for f in (proc.stdin, proc.stdout):
        try:
            f.close()
        except OSError:
            pass
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _round(r):
    r.hello(first=True)
    r.snapshot()
    r.send_haves()
    r.read_haves()
    sent = r.send_pushes()
    received = r.read_pushes()  # the peer's done also means it applied all of ours
    r.commit()
    try:
        r.wire.send({"t": "bye"})
        r.wire.flush()
    except PeerUnavailable:
        pass  # its watermarks stay put; its next round re-offers entries we dedupe by gid
    return sent, received


def sync_once(c, peer, command, timeout=READ_TIMEOUT):
    """One round with `peer` through `command` (an argv list, run without a shell). Returns
    {"peer", "host", "sent", "received", "skew_s", "stages", "sessions", "rejected"}; raises PeerUnavailable when
    the peer can't be reached or the connection breaks, ProtocolError when it sends something invalid or its sync-serve
    exits with the data-error code (it judged what we sent invalid)."""
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(list(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        except OSError as e:
            raise PeerUnavailable(f"{peer}: cannot start {_safe(command[0])!r}: {e.strerror or e}") from None
        r = Round(c, Wire(proc.stdout.fileno(), proc.stdin.fileno(), timeout))
        try:
            sent, received = _round(r)
        except (PeerUnavailable, ProtocolError) as e:
            _close(proc, BROKEN_WAIT)
            # sync-serve exits 1 when it judged OUR data invalid: a data error (exit 1), not an unreachable peer
            kind = ProtocolError if isinstance(e, ProtocolError) or proc.returncode == DATA_ERROR else PeerUnavailable
            named = kind(f"{peer}: {e}{_tail(err)}")
            for note in getattr(e, "__notes__", ()):
                named.add_note(note)
            raise named from None
        except BaseException:  # Ctrl-C, or SIGTERM stopping the sync service: the round is abandoned
            _close(proc, BROKEN_WAIT)
            raise
        _close(proc)
    return dict(r.result(sent, received), peer=peer, host=r.peer)
