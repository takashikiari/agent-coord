"""Supervisor loop: own identity, observe -> rules -> notify, persisted state, one live instance."""
import os
import signal
import sys
import threading
import time
from datetime import datetime

from agent_coord import chat, config, identity, sessions
from agent_coord.i18n import t
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.supervisor import files, live, observe, route, rules

SID = "superv"
FORWARD_MAX = 3500


def task():
    """The supervisor's own task text on the channel, in the user's language."""
    return t("sup.task")


def my_identity(project="supervisor"):
    """<host>/<project>/superv; the project comes from supervisor.toml (Settings.project)."""
    return identity.Identity(identity.local_host(), project, SID)


def state_path(dry_run=False):
    name = "supervisor_state.dryrun.json" if dry_run else "supervisor_state.json"
    return config.cache_dir() / name


def info_path():
    return config.cache_dir() / "supervisor.json"


def can_alert(cfg, desktop_available=None):
    """True if the supervisor has somewhere to send alerts: desktop notifications (alerts_via = "desktop") need a
    notifier on this machine; every other mode needs a Telegram token and chat id."""
    if cfg.alerts_via == "desktop":
        from agent_coord.supervisor import desktop
        return desktop.available() if desktop_available is None else desktop_available
    return bool(cfg.token and cfg.chat_id)


def lock_path():
    return config.cache_dir() / "supervisor.lock"


def _valid_state(data):
    return isinstance(data, dict) and all(isinstance(data.get(k, {}), dict) for k in ("hub", "sessions"))


def load_state(dry_run=False):
    data = files.read_json(state_path(dry_run))
    return data if _valid_state(data) else {}


def save_state(st, dry_run=False):
    files.write_json(state_path(dry_run), st)


def _log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} agent-coord supervisor: {msg}", file=sys.stderr, flush=True)


def _safe_notify(notify, text):
    """A notifier failure counts as 'not sent' so the alert or message is retried later."""
    try:
        return bool(notify(text))
    except Exception as e:  # noqa: BLE001 - the loop must survive any notifier failure
        _log(f"notify failed ({type(e).__name__})")
        return False


def _ensure_registered(c, ident, now):
    if not sessions.heartbeat(c, ident.full, now=now):
        sessions.register(c, ident, os.getcwd(), pid=os.getpid(), now=now)
        sessions.set_task(c, ident.full, task())
        chat.seed_cursor(c, ident.full, now=now)
        return
    rec = sessions.get(c, ident.full) or {}  # restart: the old hash survives with status offline/ended
    if rec.get("status") != "standby" or rec.get("task") != task():
        sessions.set_status(c, ident.full, "standby", reason="running", now=now)
        sessions.set_task(c, ident.full, task())


def forward(c, me, notify, now, ack=True):
    msgs, last = observe.direct_messages(c, me, now)
    sent = 0
    for m in chat.by_id(msgs):  # R34: one message per notify, in stream order, so a failure acks only what was sent
        text = t("sup.forward", sender=chat._safe(m.get("from")), text=chat._safe(m.get("text")))[:FORWARD_MAX]
        if not _safe_notify(notify, text):
            break
        sent += 1
    upto = chat.ack_after_page(msgs, sent, last)
    if ack and upto:
        chat.ack(c, me, upto)
    return sent


def cycle(c, cfg, notify, state, now, dry_run=False):
    ident = my_identity(cfg.project)
    obs = observe.observe(c, now)
    if obs["hub_ok"]:
        try:
            if not dry_run:
                _ensure_registered(c, ident, now)
            if cfg.forward_messages:
                forward(c, ident.full, notify, now, ack=not dry_run)
        except (HubUnavailable, RedisError) as e:
            c.close()
            obs = {"hub_ok": False, "error": f"{type(e).__name__}: {e}", "sessions": []}
    alerts, st = rules.evaluate(state, obs, now, cfg, me=ident.full)
    for a in alerts:
        if route.deliver(c, cfg, lambda t: _safe_notify(notify, t), ident.full, a, obs["hub_ok"],
                         dry_run=dry_run):
            rules.mark_sent(st, a["key"])
    try:
        save_state(st, dry_run)
    except OSError as e:
        _log(f"state not saved ({type(e).__name__})")
    return st


def make_stopper():
    """Return (event, handler); the handler sets the event so a signal ends any wait at once."""
    stop = threading.Event()

    def _stop(*_):
        stop.set()

    return stop, _stop


def _install(handler):
    previous = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[sig] = signal.signal(sig, handler)
        except ValueError:  # not in main thread
            pass
    return previous


def _restore(previous):
    for sig, handler in previous.items():
        if handler is not None:  # None: handler was not set from Python, cannot be restored
            signal.signal(sig, handler)


def _write_info(ident):
    try:
        files.write_json(info_path(), {"identity": ident.full, "pid": os.getpid()})
    except OSError as e:
        _log(f"info file not written ({type(e).__name__})")


def _remove_info():
    try:
        info_path().unlink()
    except OSError:
        pass


def _mark_offline(c, ident, clock):
    try:
        sessions.set_status(c, ident.full, "offline", reason="ended", now=clock())
    except (HubUnavailable, RedisError):
        pass


RESET_AFTER = 3


def _reset_state(notify, e, dry_run):
    _safe_notify(notify, t("sup.reset", error=type(e).__name__))
    try:
        save_state({}, dry_run)
    except OSError as err:
        _log(f"state not saved ({type(err).__name__})")
    return {}


def _loop(c, cfg, notify, state, sleep, clock, max_cycles, dry_run, stop):
    cycles = fails = 0
    tail = live.Tail(_log)
    while not stop.is_set():
        try:
            state = cycle(c, cfg, notify, state, clock(), dry_run)
            if not dry_run:
                tail.maybe_prune(c, clock())
            fails = 0
        except Exception as e:  # noqa: BLE001 - one bad cycle must not kill the supervisor
            _log(f"cycle failed ({type(e).__name__}: {str(e)[:200]})")
            fails += 1
            if fails >= RESET_AFTER:
                state, fails = _reset_state(notify, e, dry_run), 0
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        if sleep is None:
            tail.wait(c, cfg.interval, stop)  # live: logs ac:events as they arrive, then the next cycle
        else:
            sleep(cfg.interval)
    return state


def _serve(cfg, notify, make_client, sleep, clock, max_cycles, dry_run):
    stop, handler = make_stopper()
    previous = _install(handler)
    ident = my_identity(cfg.project)
    c = None
    try:
        if not dry_run:
            _write_info(ident)
        direct = cfg.alerts_via == "telegram"  # channel mode: the bot on the channel talks to the user
        if direct:
            _safe_notify(notify, t("sup.started", machine=ident.machine, ident=ident.full))
        c = make_client()
        _loop(c, cfg, notify, load_state(dry_run), sleep, clock, max_cycles, dry_run, stop)
        if direct and not dry_run:
            _safe_notify(notify, t("sup.stopped", machine=ident.machine))
    finally:
        if c is not None:
            if not dry_run:
                _mark_offline(c, ident, clock)
            c.close()
        if not dry_run:
            _remove_info()
        _restore(previous)
    return 0


def run(cfg, notify, make_client, sleep=None, clock=time.time, max_cycles=None, dry_run=False):
    lock = None
    if not dry_run:
        lock = files.acquire_lock(lock_path())
        if lock is None:
            print(t("sup.running"), file=sys.stderr)
            return 1
    try:
        return _serve(cfg, notify, make_client, sleep, clock, max_cycles, dry_run)
    finally:
        if lock is not None:
            files.release_lock(lock)
