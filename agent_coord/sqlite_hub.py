"""Local hub on one SQLite file, with resp.Client's interface: call(*args) -> Redis-shaped replies.

Supports exactly the Redis commands agent-coord sends. WAL mode lets many processes share the
file; every call is one short transaction (writes take the lock up front, so they wait on the
busy timeout instead of failing). XREAD BLOCK re-checks the file every POLL seconds.
"""
import os
import sqlite3
import time
from pathlib import Path

from agent_coord import sqlite_commands as kv
from agent_coord import sqlite_hashes as hs
from agent_coord import sqlite_streams as xs
from agent_coord.resp import HubUnavailable, RedisError

POLL = 0.1
DEFAULT_URL = "sqlite:///~/.local/share/agent-coord/hub.db"  # the default hub (config.DEFAULT_URL)
SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, type TEXT NOT NULL,
                                 expires REAL);
CREATE INDEX IF NOT EXISTS keys_expires ON keys (expires) WHERE expires IS NOT NULL;
CREATE TABLE IF NOT EXISTS strings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hashes (key TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
                                   PRIMARY KEY (key, field));
CREATE TABLE IF NOT EXISTS zsets (key TEXT NOT NULL, member TEXT NOT NULL, score REAL NOT NULL,
                                  PRIMARY KEY (key, member));
CREATE INDEX IF NOT EXISTS zsets_order ON zsets (key, score, member);
CREATE TABLE IF NOT EXISTS streams (key TEXT NOT NULL, ms INTEGER NOT NULL, seq INTEGER NOT NULL,
                                    fields TEXT NOT NULL, PRIMARY KEY (key, ms, seq));
CREATE TABLE IF NOT EXISTS stream_tops (key TEXT PRIMARY KEY, ms INTEGER NOT NULL, seq INTEGER NOT NULL);
"""

# name -> (handler, min args, max args or None, writes)
COMMANDS = {
    "GET": (kv.get, 1, 1, False), "SET": (kv.set_, 2, None, True), "DEL": (kv.del_, 1, None, True),
    "EXISTS": (kv.exists, 1, None, False), "INCR": (kv.incr, 1, 1, True),
    "INCRBY": (kv.incrby, 2, 2, True),
    "HSET": (hs.hset, 3, None, True), "HGET": (hs.hget, 2, 2, False), "HGETALL": (hs.hgetall, 1, 1, False),
    "HDEL": (hs.hdel, 2, None, True), "HMGET": (hs.hmget, 2, None, False), "HLEN": (hs.hlen, 1, 1, False),
    "ZADD": (kv.zadd, 3, None, True), "ZRANGE": (kv.zrange, 3, None, False), "ZREM": (kv.zrem, 2, None, True),
    "ZCARD": (kv.zcard, 1, 1, False), "LRANGE": (kv.lrange, 3, 3, False), "SCAN": (kv.scan, 1, None, False),
    "PING": (kv.ping, 0, 0, False), "INFO": (kv.info, 0, 1, False),
    "XADD": (xs.xadd, 4, None, True), "XLEN": (xs.xlen, 1, 1, False), "XRANGE": (xs.xrange, 3, 5, False),
    "XREVRANGE": (xs.xrevrange, 3, 5, False),
}


def db_path(url):
    """sqlite:///abs/path or sqlite:///~/path -> Path."""
    if not url.startswith("sqlite:///"):
        raise ValueError(f"not a sqlite:/// hub URL: {url!r}")
    rest = url[len("sqlite://"):]
    return Path(os.path.expanduser(rest[1:] if rest.startswith("/~") else rest))


def _hub_failure(e):
    """Lock, I/O or corruption (OperationalError, or a bare DatabaseError such as "file is not a database")."""
    return isinstance(e, sqlite3.OperationalError) or type(e) is sqlite3.DatabaseError


def _arity(name, args, low, high):
    if len(args) < low or (high is not None and len(args) > high):
        raise RedisError(f"ERR wrong number of arguments for '{name.lower()}' command")


class SqliteClient:
    def __init__(self, url, timeout=2.0):
        self.url = url
        self.path = db_path(url)
        self.timeout = timeout
        self._db = None

    def _private_dir(self):
        """The hub holds chat content: its directory is 0700 (it also covers the moment SQLite
        creates the file with the default mode, before _private_files tightens it). Only a
        directory agent-coord owns gets that: one it creates now, or the default data dir. A
        custom URL such as sqlite:///~/hub.db never changes the mode of $HOME."""
        parent = self.path.parent
        created = not parent.exists()
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if created or parent == db_path(DEFAULT_URL).parent:
            parent.chmod(0o700)

    def _private_files(self):
        # chmod only: never open()/close() the file here, closing any descriptor of it drops the
        # POSIX locks SQLite holds for this process and loses writes.
        for path in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
            try:
                path.chmod(0o600)
            except FileNotFoundError:
                pass  # -wal/-shm come and go with connections

    def _connect(self):
        deadline = time.monotonic() + self.timeout
        while True:
            db = None
            try:
                self._private_dir()
                db = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None,
                                     check_same_thread=False)
                self._private_files()
                self._setup(db)
                self._private_files()  # the WAL switch created -wal/-shm
                self._db = db
                return
            except sqlite3.Error as e:
                if db is not None:
                    db.close()
                # Switching a new file to WAL answers "locked" at once instead of waiting on the
                # busy timeout while another process is creating the same file: retry until timeout.
                if not _hub_failure(e):
                    raise
                retry = isinstance(e, sqlite3.OperationalError) and "locked" in str(e)
                if not retry or time.monotonic() > deadline:
                    raise HubUnavailable(f"hub {self.path} unavailable: {e}") from e
                time.sleep(0.02)
            except OSError as e:
                if db is not None:
                    db.close()
                raise HubUnavailable(f"hub {self.path} unavailable: {e}") from e

    @staticmethod
    def _setup(db):
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            db.executescript(f"BEGIN IMMEDIATE;{SCHEMA}PRAGMA user_version={SCHEMA_VERSION};COMMIT;")

    def _tx(self, fn, write):
        """Run fn(db, now) as one transaction; database failures surface as HubUnavailable."""
        if self._db is None:
            self._connect()
        db = self._db
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                now = time.time()
                if write:
                    kv.purge_expired(db, now)
                result = fn(db, now)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result
        except sqlite3.Error as e:
            if not _hub_failure(e):
                raise  # a bug in this hub (IntegrityError, ProgrammingError, ...), not the hub being down
            self.close()
            raise HubUnavailable(f"hub {self.path} failed: {e}") from e

    def call(self, *args, timeout=None):
        """Same contract as resp.Client.call; `timeout` is accepted for compatibility (BLOCK bounds waits)."""
        if not args:
            raise RedisError("unknown command")
        name = str(args[0]).upper()
        rest = [a.decode("utf-8") if isinstance(a, bytes) else str(a) for a in args[1:]]
        if name == "XREAD":
            return self._xread(rest)
        if name not in COMMANDS:
            raise RedisError("unknown command")
        handler, low, high, write = COMMANDS[name]
        _arity(name, rest, low, high)
        return self._tx(lambda db, now: handler(db, now, rest), write)

    def _xread(self, args):
        _arity("XREAD", args, 3, None)
        count, block, streams = xs.parse_xread(args)
        deadline = None if not block else time.monotonic() + block / 1000
        while True:
            reply = self._tx(lambda db, now: xs.read_once(db, now, count, streams), False)
            if reply is not None or block is None:
                return reply
            left = POLL if deadline is None else deadline - time.monotonic()
            if left <= 0:
                return None
            time.sleep(min(POLL, left))

    def close(self):
        if self._db is not None:
            try:
                self._db.close()
            finally:
                self._db = None
