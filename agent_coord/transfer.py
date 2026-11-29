"""Export / import between hubs (spec §6): backup first, the source is only read, paced, verified, re-runnable.

import_ reads the source once (the export), closes it, and imports from the backup file it just wrote, so
nothing is ever sent to the source except the reads in transfer_read.READ_COMMANDS.
"""
import json
import os
import sqlite3
import time
from pathlib import Path

from agent_coord import config, transfer_read, transfer_write
from agent_coord.resp import Client, HubUnavailable, RedisError
from agent_coord.sqlite_hub import DEFAULT_URL, SqliteClient, db_path
from agent_coord.urls import safe_url


class ImportRefused(ValueError):
    """The import did not start: no successful backup, or the destination is the source itself."""


def default_backup_dir():
    return db_path(DEFAULT_URL).parent / "backups"


NOT_COMPARED = ("local", "backup_only")  # never imported, so never counted on either side


def _stamp():
    return time.strftime("%Y-%m-%dT%H%M%SZ", time.gmtime())


def _new_file(directory, stem, suffix):
    """Create <directory>/<stem>[-n]<suffix> exclusively (0600): an earlier backup is never replaced."""
    directory = _private_dir(Path(directory))
    n = 0
    while True:
        path = directory / f"{stem}{f'-{n}' if n else ''}{suffix}"
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            return path
        except FileExistsError:
            n += 1


def counts(keys):
    """Items per family: stream entries, todos, else keys. Keys local to one hub are counted apart."""
    out = {}
    for e in keys:
        name = transfer_write.category(e["key"], e["type"])
        if name == "stream" or name in transfer_write.STREAMS.values():
            n = len(e["value"])
        elif name == "todos":
            n = len(transfer_write.todo_items(e["value"]))
        else:
            n = 1
        out[name] = out.get(name, 0) + n
    return out


def verify(c, keys):
    """The same counts, read back from hub `c`: how many of the source's items it holds (matched by gid)."""
    out = {}
    for e in keys:
        key, name = e["key"], transfer_write.category(e["key"], e["type"])
        if name in NOT_COMPARED:
            continue
        if name == "stream" or name in transfer_write.STREAMS.values():
            here = transfer_write.dest_stream(c, key)
            n = sum(transfer_write.entry_gid(key, i, flat) in here for i, flat in e["value"])
        elif name == "todos":
            project_key = key[len("ac:todos:"):]
            here = {item.get("gid") for item in transfer_write.todo_items(_hash(c, key)).values()}
            n = sum(transfer_write.todo_gid(project_key, tid, item) in here
                    for tid, item in transfer_write.todo_items(e["value"]).items())
        else:
            n = 1 if c.call("EXISTS", key) else 0
        out[name] = out.get(name, 0) + n
    return out


def _hash(c, key):
    flat = c.call("HGETALL", key) or []
    return dict(zip(flat[0::2], flat[1::2]))


def _private_dir(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _write_backup(data, directory):
    path = _new_file(directory, f"agent-coord-backup-{_stamp()}", ".json")
    tmp = path.with_name(path.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)  # the file is complete or absent, never half-written
    except BaseException:
        tmp.unlink(missing_ok=True)
        path.unlink(missing_ok=True)  # our own empty placeholder, created just above
        raise
    return path


def export_file(src, directory):
    """Write every ac:* key of hub `src` (reads only) to <directory>/agent-coord-backup-<UTC time>.json.
    Returns (path, counts)."""
    data = transfer_read.snapshot(src)
    return _write_backup(data, directory), counts(data["keys"])


def _backup_sqlite(dst, directory):
    """A copy of the destination's SQLite file made with sqlite3's backup API, checked; None if no file yet."""
    if not isinstance(dst, SqliteClient) or not dst.path.exists():
        return None
    target = _new_file(directory, f"{dst.path.name}.{_stamp()}", ".backup")
    try:
        source, copy = sqlite3.connect(dst.path, timeout=dst.timeout), sqlite3.connect(target)
        try:
            source.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError(f"backup {target} failed its integrity check")
        finally:
            source.close()
            copy.close()
    except BaseException:
        target.unlink(missing_ok=True)  # our own file, created just above: never leave a partial copy
        raise
    return target


def _run_id(c):
    info = c.call("INFO", "server") or ""
    return next((line.split(":", 1)[1].strip() for line in info.splitlines() if line.startswith("run_id:")), "")


def _same_hub(src, src_url, dst):
    """True when the destination is the source itself (e.g. through a tunnel or another host name)."""
    if isinstance(dst, SqliteClient):
        return src_url.startswith("sqlite://") and db_path(src_url).resolve() == dst.path.resolve()
    if isinstance(dst, Client):
        there, here = _run_id(transfer_read.Reader(src)), _run_id(dst)
        if not there or not here:  # cannot tell them apart: fail closed
            raise ImportRefused("cannot read the Redis run_id of the source or the destination; nothing imported")
        return here == there and getattr(src, "db", dst.db) == dst.db
    return False


def import_(src_url, dst, backup_dir):
    """Copy the hub at src_url into `dst`. Refuses (ImportRefused) unless the backup succeeded first.
    Returns {"source": counts, "dest": counts, "equal": bool, ...}."""
    try:
        src = config.connect(src_url, timeout=transfer_read.TIMEOUT)
        try:
            if _same_hub(src, src_url, dst):
                raise ImportRefused(f"{safe_url(src_url)} is the destination hub itself; nothing imported")
            path, _ = export_file(src, backup_dir)
        finally:
            src.close()
        data = json.loads(path.read_text(encoding="utf-8"))  # import what the backup holds
        dest_backup = _backup_sqlite(dst, backup_dir)
    except ImportRefused:
        raise
    except (OSError, ValueError, HubUnavailable, RedisError, sqlite3.Error) as e:
        raise ImportRefused(f"no successful backup, import refused: {e}") from e
    keys = data["keys"]
    skipped = transfer_write.apply(dst, keys, data.get("source", ""))
    source = counts(keys)
    local = source.pop("local", 0)
    source.pop("backup_only", None)
    dest = verify(dst, keys)
    return {"source": source, "dest": dest, "equal": source == dest, "backup": str(path),
            "dest_backup": str(dest_backup) if dest_backup else None, "local": local, "skipped": skipped}
