"""CLI for hub sync: `sync-serve` (the far end, on stdin/stdout) and `sync --once` (one round per peer)."""
import os
import sys

from agent_coord import __version__, config, sync_daemon, sync_status
from agent_coord.i18n import t
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.sync_client import sync_once
from agent_coord.sync_serve import serve
from agent_coord.sync_wire import PeerUnavailable, ProtocolError
from agent_coord.urls import safe_url

SKEW_WARN = sync_daemon.SKEW_WARN


def _err(text):
    print(f"agent-coord: {text}", file=sys.stderr)


def refused_redis_hub(url):
    """True (and says why on stderr) when `url` is a Redis hub: the old shared hub is never a sync peer (R33d)."""
    if not str(url).startswith("redis://"):
        return False
    print(t("sync.redis_hub", url=safe_url(url)), file=sys.stderr)
    return True


def forced_version(env=None):
    """True when sshd forced `sync-serve` (authorized_keys command=) and the client asked for exactly
    `agent-coord --version` (any path to agent-coord). Anything else runs the normal sync-serve (R26)."""
    env = os.environ if env is None else env
    tokens = env.get("SSH_ORIGINAL_COMMAND", "").split()
    return len(tokens) == 2 and os.path.basename(tokens[0]) == "agent-coord" and tokens[1] == "--version"


def cmd_sync_serve(_args, _c):
    """Connects to the hub itself (own_hubs): init's version probe must be answered without one."""
    if forced_version():  # init's probe through the dedicated key: answer it, touch nothing
        print(f"agent-coord {__version__}")
        return 0
    if refused_redis_hub(config.hub_url()):
        return 1
    c = config.client()
    try:
        sys.stdout.flush()
        serve(c, sys.stdin.fileno(), sys.stdout.fileno())
    except PeerUnavailable as e:
        _err(f"sync-serve: {e}")
        return 3
    except ProtocolError as e:
        _err(f"sync-serve: {e}")
        return 1
    finally:
        c.close()
    return 0


def valid_peer(name):
    """A peer name that can't turn into an ssh option or a second argument."""
    return bool(name) and not name.startswith("-") and name.isprintable() and not any(ch.isspace() for ch in name)


def command_for(template, peer):
    return [arg.replace("{peer}", peer) for arg in template]


def _loop_peers(args):
    names = args.peer or config.peers()
    bad = [p for p in names if not valid_peer(p)]
    if bad:
        raise ValueError(f"not a usable peer name: {bad[0]!r}")
    return names


def cmd_sync_loop(args, c):
    """`sync` without --once: the service that keeps this hub in sync (sync_daemon)."""
    bad = [p for p in args.peer or () if not valid_peer(p)]
    if bad:
        print(t("sync.bad_peer", peer=bad[0]), file=sys.stderr)
        return 1
    url = c.url
    c.close()
    daemon = sync_daemon.Daemon(lambda: config.connect(url), lambda: _loop_peers(args),
                                lambda peer: command_for(config.sync_command(), peer))
    return sync_daemon.serve_forever(daemon)


def _record(c, record, *args):
    try:
        record(c, *args)
    except (HubUnavailable, RedisError):
        pass  # bookkeeping for doctor; the round's own outcome is what this command reports


def cmd_sync(args, c):
    if refused_redis_hub(c.url):
        return 1
    if not args.once:
        return cmd_sync_loop(args, c)
    names = args.peer or config.peers()
    if not names:
        print(t("sync.no_peers"), file=sys.stderr)
        return 1
    template, code = config.sync_command(), 0
    for peer in names:
        if not valid_peer(peer):
            print(t("sync.bad_peer", peer=peer), file=sys.stderr)
            code = max(code, 1)
            continue
        try:
            res = sync_once(c, peer, command_for(template, peer))
        except PeerUnavailable as e:
            print(t("sync.unreachable", error=e), file=sys.stderr)
            _record(c, sync_status.record_error, peer, str(e))
            code = 3
            continue
        except (ProtocolError, RedisError) as e:
            _err(f"sync: {e}")
            _record(c, sync_status.record_error, peer, str(e))
            code = max(code, 1)
            continue
        _record(c, sync_status.record_ok, peer, res)
        print(t("sync.result", peer=peer, sent=res["sent"], received=res["received"], stages=res["stages"],
                sessions=res["sessions"], skew=res["skew_s"]))
        if abs(res["skew_s"]) > SKEW_WARN:
            print(t("sync.skew_warn", peer=peer, skew=res["skew_s"]), file=sys.stderr)
    return code


def register(sub):
    p = sub.add_parser("sync-serve", help="answer one sync round on stdin/stdout (run by a peer over ssh)")
    p.set_defaults(func=cmd_sync_serve, own_hubs=True)
    p = sub.add_parser("sync", help="keep this hub in sync with its peers (a round every 5 s; one round with --once)")
    p.add_argument("--once", action="store_true", help="run one round with each peer and exit")
    p.add_argument("--peer", action="append", help="sync with this peer instead of config.toml's peers")
    p.set_defaults(func=cmd_sync)
