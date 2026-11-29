"""`agent-coord doctor`: the hub (backend, size), this machine's heartbeat state, and the sync with each peer."""
import time

from agent_coord import chat, config, heartbeatd, service, sessions, sync_status
from agent_coord.commands import humanize_age
from agent_coord.i18n import t
from agent_coord.sync_daemon import SKEW_WARN
from agent_coord.urls import safe_url


def _utc(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(epoch))


def _info(c, name):
    info = c.call("INFO", "server") or ""
    line = next((ln for ln in info.splitlines() if ln.startswith(name + ":")), f"{name}:?")
    return line.strip()


def _hub(c):
    start = time.monotonic()
    c.call("PING")
    ping = f"ping {1000 * (time.monotonic() - start):.1f} ms"
    sqlite = c.url.startswith("sqlite://")
    print(f"hub: sqlite {c.path}  {ping}" if sqlite else f"hub: redis {safe_url(c.url)}  {ping}")
    if sqlite:
        print(_info(c, "sqlite_version"))
    else:
        print(_info(c, "redis_version"))
        aof = c.call("CONFIG", "GET", "appendonly")
        print(f"appendonly: {aof[1] if aof else '?'}")
    print(t("doctor.counts", sessions=c.call("ZCARD", sessions.SESSIONS_ZSET), messages=c.call("XLEN", chat.CHAT_STREAM)))
    if not sqlite:  # one shared Redis hub has a heartbeat from its own machine; a local SQLite hub has none
        hb = c.call("GET", heartbeatd.HUB_HEARTBEAT_KEY)
        age = t("ago", age=humanize_age(time.time() - float(hb))) if hb else t("doctor.missing")
        print(t("doctor.hub_heartbeat", age=age))


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _peer(c, peer, now):
    st = sync_status.read(c, peer)
    host = st.get("host")
    name = t("doctor.peer_machine", peer=peer, host=host) if host and host != peer else t("doctor.peer", peer=peer)
    ok, skew, err_at = _num(st.get("last_ok")), _num(st.get("skew_s")), _num(st.get("last_error_at"))
    if ok is None:
        print(t("doctor.never_synced", name=name))
    else:
        print(t("doctor.last_sync", name=name, when=_utc(ok), age=humanize_age(max(0.0, now - ok)), skew=skew or 0))
    if err_at is not None and st.get("last_error"):
        print(t("doctor.last_error", when=_utc(err_at), error=chat._safe(st["last_error"])))
    if skew is not None and abs(skew) > SKEW_WARN:
        print(t("doctor.skew_warn", peer=peer, skew=skew, limit=SKEW_WARN))


def _peers(c):
    try:
        peers = config.peers()
    except ValueError as e:
        print(t("doctor.peers_unreadable", error=e))
        return
    if not peers:
        print(t("doctor.no_peers"))
        return
    now = time.time()
    for peer in peers:
        _peer(c, peer, now)
    unit = service.installed()
    print(t("doctor.service_installed", unit=unit) if unit else t("doctor.service_missing"))


def cmd_doctor(args, c):
    _hub(c)
    print(t("doctor.local_state", state=heartbeatd.read_state() or t("doctor.unknown")))
    _peers(c)
    return 0
