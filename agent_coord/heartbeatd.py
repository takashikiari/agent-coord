"""Per-session background heartbeat that lives as long as the Claude process."""
import fcntl
import json
import os
import sys
import traceback
import time
from urllib.parse import urlparse

from agent_coord import config, identity, sessions
from agent_coord.resp import HubUnavailable

HUB_HEARTBEAT_KEY = "ac:hub:heartbeat"


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def acquire_lock(identity_str):
    path = config.cache_dir() / (identity_str.replace("/", "__") + ".lock")
    fh = open(path, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def _state_path():
    return config.cache_dir() / "state.json"


def read_state():
    try:
        return json.loads(_state_path().read_text())
    except (OSError, ValueError):
        return {}


def write_state(hub, error="", now=None):
    """Always record a liveness stamp; return True only when the hub state changed."""
    now = time.time() if now is None else now
    old = read_state()
    changed = old.get("hub") != hub
    data = {"hub": hub, "since": now if changed else old.get("since", now), "checked": now}
    if error:
        data["error"] = error
    tmp = _state_path().with_name(f"state.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(_state_path())
    return changed


def state_is_fresh(state, now, max_age=2 * config.HEARTBEAT_EVERY):
    try:
        return now - float(state.get("checked")) <= max_age
    except (TypeError, ValueError):
        return False


def is_hub_host(url, hostname=None):
    host = hostname or identity.local_host()
    u = urlparse(url)
    return host == config.hub_host() and u.hostname in ("127.0.0.1", "localhost") and (u.port or 6379) == 6379


def tick(c, identity_str, cwd, pid, now, on_hub):
    if not sessions.heartbeat(c, identity_str, now=now):
        sessions.register(c, identity.parse(identity_str), cwd, pid=pid, now=now)
    sessions.decay_idle(c, identity_str, now=now)
    if on_hub:
        c.call("SET", HUB_HEARTBEAT_KEY, now)


def _record(hub, error, now):
    try:
        write_state(hub, error, now=now)
    except Exception as e:  # state file is best-effort; never end the loop
        print(f"heartbeatd: cannot write state: {e}", file=sys.stderr)


def run(identity_str, pid, cwd, make_client=config.client, every=config.HEARTBEAT_EVERY,
        sleep=time.sleep, clock=time.time, max_ticks=None, still_owner=None):
    c = make_client()
    on_hub = is_hub_host(c.url)
    ticks = 0
    while pid_alive(pid):
        if still_owner is not None and not still_owner():
            try:
                sessions.set_status(c, identity_str, "offline", reason="replaced", now=clock())
            except Exception:
                pass
            return "replaced"
        try:
            tick(c, identity_str, cwd, pid, clock(), on_hub)
            write_state("up", now=clock())
        except HubUnavailable as e:
            _record("down", str(e), clock())
            c.close()
        except Exception as e:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] heartbeatd error: {type(e).__name__}: {e}",
                  file=sys.stderr)
            traceback.print_exc()
            _record("error", f"{type(e).__name__}: {e}", clock())
            c.close()
        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            return "max"
        sleep(every)
    try:
        sessions.set_status(c, identity_str, "offline", reason="exited", now=clock())
    except Exception:
        pass
    return "exited"


def detach(log_path):
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    sys.stdout.flush()
    sys.stderr.flush()
    with open(os.devnull, "rb") as devnull:
        os.dup2(devnull.fileno(), 0)
    log = open(log_path, "ab", buffering=0)
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
