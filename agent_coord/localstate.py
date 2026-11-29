"""Per-machine session cache: session_id/pid -> identity, throttle stamps, Claude pid lookup."""
import fcntl
import json
import os
import re
import time
from contextlib import contextmanager

from agent_coord import config

MAX_SESSIONS = 500
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, OverflowError):
        return False
    except PermissionError:
        return True
    return True


def _path():
    return config.cache_dir() / "sessions.json"


def _load():
    try:
        data = json.loads(_path().read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in ("by_session", "by_pid", "stamps", "pending"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


@contextmanager
def _locked():
    lock = open(config.cache_dir() / "sessions.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load()
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) == before:
            return
        tmp = _path().with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(_path())
    finally:
        lock.close()


def identity_for_session(session_id):
    if not session_id:
        return None
    return _load()["by_session"].get(session_id)


def identity_for_pid(pid):
    return _load()["by_pid"].get(str(pid))


def bind(session_id, pid, identity_str):
    with _locked() as data:
        by_pid = data["by_pid"]
        for stale in [p for p in by_pid if not pid_alive(p)]:
            del by_pid[stale]
        previous = by_pid.get(str(pid))
        by_pid[str(pid)] = identity_str
        if session_id:
            sessions = data["by_session"]
            sessions.pop(session_id, None)
            sessions[session_id] = identity_str
            while len(sessions) > MAX_SESSIONS:
                del sessions[next(iter(sessions))]
    return previous if previous and previous != identity_str else None


def forget(session_id, pid, identity=None):
    """Drop the session binding; drop the pid binding only if it still points at identity."""
    with _locked() as data:
        if session_id:
            data["by_session"].pop(session_id, None)
        if identity is None or data["by_pid"].get(str(pid)) == identity:
            data["by_pid"].pop(str(pid), None)
        if identity:
            data["stamps"].pop(f"activity:{identity}", None)
            data["stamps"].pop(f"unread:{identity}", None)
            data["pending"].pop(identity, None)


def note_commit(identity_str, project_key, ts):
    """Remember that this session committed in project_key (for the once-per-batch stage reminder)."""
    with _locked() as data:
        data["pending"].setdefault(identity_str, {})[project_key] = ts


def take_commits(identity_str):
    """Return and clear {project_key: last_commit_ts} noted for this session."""
    with _locked() as data:
        found = data["pending"].pop(identity_str, None)
    return found if isinstance(found, dict) else {}


def due(key, every, now=None):
    now = time.time() if now is None else now
    with _locked() as data:
        last = data["stamps"].get(key, 0)
        if now - last < every:
            return False
        data["stamps"][key] = now
        return True


def is_claude_argv0(argv0):
    base = os.path.basename(argv0)
    return base == "claude" or "/claude/versions/" in argv0 or bool(_VERSION_RE.fullmatch(base))


def is_claude_cmdline(argv):
    if not argv:
        return False
    if is_claude_argv0(argv[0]):
        return True
    return any(os.path.basename(a) == "claude" or "/@anthropic-ai/claude-code/" in a for a in argv[:3])


def _argv(pid):
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
    except OSError:
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def _parent(pid):
    try:
        stat = open(f"/proc/{pid}/stat").read()
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def claude_pid(env=None, start=None):
    env = os.environ if env is None else env
    value = env.get("CLAUDE_PID", "")
    if value.isdigit() and pid_alive(int(value)):
        return int(value)
    pid = os.getppid() if start is None else start
    for _ in range(25):
        if pid <= 1:
            break
        if is_claude_cmdline(_argv(pid)):
            return pid
        pid = _parent(pid)
    return os.getppid()


def is_background(env=None, pid=None):
    """Background/daemon sessions (incl. pre-warmed `claude bg-spare` processes nobody has claimed yet)."""
    env = os.environ if env is None else env
    if env.get("CLAUDE_CODE_SESSION_KIND") == "bg":
        return True
    pid = claude_pid(env) if pid is None else pid
    return "--bg-spare" in _argv(pid)


def current_identity(env=None):
    env = os.environ if env is None else env
    return identity_for_session(env.get("CLAUDE_CODE_SESSION_ID")) or identity_for_pid(claude_pid(env=env))
