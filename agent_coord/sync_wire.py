"""JSON lines between two hubs over a pipe: one object per line, size-limited, with read and write deadlines.

Everything read here is data from another machine: it is parsed with json only, never evaluated or executed.
"""
import json
import os
import select
import time

from agent_coord.resp import HubUnavailable

VERSION = 1
MAX_LINE = 1 << 20  # bytes; a longer line is a protocol error
READ_TIMEOUT = 60.0  # seconds without progress (reading or writing) before the peer counts as gone
SEND_BUFFER = 1 << 16  # bytes queued before a send flushes on its own


class PeerUnavailable(HubUnavailable):
    """The peer cannot be reached, or the connection broke (closed, killed, timed out)."""


class ProtocolError(ValueError):
    """The peer sent something that is not a valid sync message."""


class Wire:
    """Both directions are raw fds driven by select, so a peer that stops reading or writing can't hang a round
    for longer than `timeout` per step. Writes go out in chunks of at most PIPE_BUF bytes, and only when select
    reports room, so a write to a blocking pipe never stalls."""

    def __init__(self, rfd, wfd, timeout=READ_TIMEOUT):
        self.rfd, self.wfd, self.timeout = rfd, wfd, timeout
        self._buf, self._out = b"", bytearray()

    def send(self, msg):
        self._out += json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(self._out) >= SEND_BUFFER:
            self.flush()

    def flush(self):
        deadline = time.monotonic() + self.timeout
        while self._out:
            left = deadline - time.monotonic()
            if left <= 0:
                raise PeerUnavailable(f"the peer stopped reading for {self.timeout:.0f} s")
            _, ready, _ = select.select([], [self.wfd], [], left)
            if not ready:
                continue
            try:
                n = os.write(self.wfd, self._out[:select.PIPE_BUF])
            except OSError as e:  # BrokenPipeError included
                raise PeerUnavailable(f"connection lost while sending: {e}") from None
            del self._out[:n]
            deadline = time.monotonic() + self.timeout  # progress: the deadline is per stall, not per flush

    def _line(self):
        deadline, scanned = time.monotonic() + self.timeout, 0
        while (at := self._buf.find(b"\n", scanned)) < 0:
            scanned = len(self._buf)
            if scanned > MAX_LINE:
                raise ProtocolError(f"line longer than {MAX_LINE} bytes")
            left = deadline - time.monotonic()
            if left <= 0:
                raise PeerUnavailable(f"no answer from the peer for {self.timeout:.0f} s")
            ready, _, _ = select.select([self.rfd], [], [], left)
            if not ready:
                continue
            try:
                chunk = os.read(self.rfd, 65536)
            except OSError as e:
                raise PeerUnavailable(f"connection lost while reading: {e}") from None
            if not chunk:
                raise PeerUnavailable("connection closed by the peer")
            self._buf += chunk
        line, self._buf = self._buf[:at], self._buf[at + 1:]
        if len(line) > MAX_LINE:
            raise ProtocolError(f"line longer than {MAX_LINE} bytes")
        return line

    def recv(self):
        """The next message: a dict with a string "t" (its type)."""
        line = self._line()
        try:
            msg = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise ProtocolError("malformed line from the peer") from None
        if not isinstance(msg, dict) or not isinstance(msg.get("t"), str):
            raise ProtocolError("message without a type from the peer")
        return msg

    def expect(self, *types):
        msg = self.recv()
        if msg["t"] not in types:
            raise ProtocolError(f"expected {' or '.join(types)}, got {msg['t'][:40]!r}")
        return msg
