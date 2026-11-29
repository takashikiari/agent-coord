"""File helpers for the supervisor: atomic JSON writes, tolerant reads, and a non-blocking exclusive lock."""
import fcntl
import json
import os


def write_json(path, data):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def acquire_lock(path):
    """Return an open, exclusively locked file, or None if another process holds the lock."""
    f = open(path, "a+")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def release_lock(f):
    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    f.close()
