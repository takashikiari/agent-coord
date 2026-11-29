"""Minimal RESP2 client over a plain socket (stdlib only)."""
import socket
from urllib.parse import urlparse


class HubUnavailable(Exception):
    """The Redis hub cannot be reached (connect/read/write failure)."""


class RedisError(Exception):
    """Redis answered with an error reply."""


def encode(args):
    out = [b"*%d\r\n" % len(args)]
    for a in args:
        b = a if isinstance(a, bytes) else str(a).encode("utf-8")
        out.append(b"$%d\r\n%s\r\n" % (len(b), b))
    return b"".join(out)


class Reader:
    def __init__(self, recv):
        self._recv = recv
        self._buf = b""

    def _fill(self):
        chunk = self._recv()
        if not chunk:
            raise HubUnavailable("connection closed by hub")
        self._buf += chunk

    def _line(self):
        while b"\r\n" not in self._buf:
            self._fill()
        line, _, self._buf = self._buf.partition(b"\r\n")
        return line

    def _exact(self, n):
        while len(self._buf) < n + 2:
            self._fill()
        data, self._buf = self._buf[:n], self._buf[n + 2:]
        return data

    def read(self):
        line = self._line()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode("utf-8")
        if kind == b"-":
            return RedisError(rest.decode("utf-8"))
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            return None if n < 0 else self._exact(n).decode("utf-8")
        if kind == b"*":
            n = int(rest)
            return None if n < 0 else [self.read() for _ in range(n)]
        raise RedisError(f"unexpected RESP reply {line!r}")


class Client:
    def __init__(self, url, timeout=2.0):
        u = urlparse(url)
        self.url = url
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 6379
        self.db = int((u.path or "/0").lstrip("/") or 0)
        self.password = u.password
        self.timeout = timeout
        self._sock = None
        self._reader = None

    def _connect(self):
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            self._sock = None
            raise HubUnavailable(f"hub {self.host}:{self.port} unreachable: {e}") from e
        self._reader = Reader(self._recv)
        if self.password:
            self.call("AUTH", self.password)
        if self.db:
            self.call("SELECT", self.db)

    def _recv(self):
        try:
            return self._sock.recv(65536)
        except OSError as e:
            raise HubUnavailable(f"hub read failed: {e}") from e

    def call(self, *args, timeout=None):
        if self._sock is None:
            self._connect()
        self._sock.settimeout(self.timeout if timeout is None else timeout)
        try:
            self._sock.sendall(encode(args))
            reply = self._reader.read()
        except OSError as e:
            self.close()
            raise HubUnavailable(f"hub write failed: {e}") from e
        except HubUnavailable:
            self.close()
            raise
        if isinstance(reply, RedisError):
            raise reply
        return reply

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None
                self._reader = None
