"""CLI command handlers. Each takes (args, client) and returns an exit code."""
import json
import sys
import time

from agent_coord import chat, config, events, heartbeatd, identity, localstate, migrate, sessions, sync_status, watch
from agent_coord.i18n import t


def humanize_age(seconds):
    s = int(seconds)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return f"{s // size}{unit}"
    return f"{s}s"


def _result(ok, identity_str):
    if not ok:
        print(t("cli.unregistered", ident=identity_str), file=sys.stderr)
    return 0 if ok else 1


def cmd_register(args, c):
    ident = identity.make_identity(args.session_id, args.cwd)
    sessions.register(c, ident, args.cwd, pid=args.pid, model=args.model or "",
                      account=args.account or "")
    chat.seed_cursor(c, ident.full)
    if args.json:
        print(json.dumps({"identity": ident.full, "stable_name": ident.stable}))
    else:
        print(ident.full)
    return 0


def cmd_heartbeat(args, c):
    return _result(sessions.heartbeat(c, args.identity), args.identity)


def cmd_activity(args, c):
    return _result(sessions.activity(c, args.identity), args.identity)


def cmd_set_task(args, c):
    return _result(sessions.set_task(c, args.identity, args.task), args.identity)


def cmd_set_status(args, c):
    return _result(sessions.set_status(c, args.identity, args.status, reason=args.reason or ""),
                   args.identity)


def last_action(rec, now=None):
    """'last action: Bash git, 12s ago', or '' for sessions that never used a tool."""
    action, ts = rec.get("last_action"), rec.get("last_action_ts")
    if not action or not ts:
        return ""
    age = max(0.0, (now if now is not None else time.time()) - float(ts))
    return t("last_action", action=action, age=humanize_age(age))


def cmd_sessions(args, c):
    rows = sessions.list_sessions(c)
    shown = rows if args.all else [r for r in rows if r["effective_status"] != "offline"]
    if args.json:
        print(json.dumps(shown, ensure_ascii=False))
        return 0
    if not shown:
        print(t("cli.no_sessions"))
    for r in shown:
        last = last_action(r)
        print(f"{r['identity']:<42} {r['effective_status']:<13} {humanize_age(r['age']):>5}  "
              f"{r.get('task') or ''}" + (f"  · {last}" if last else ""))
    hidden = len(rows) - len(shown)
    if hidden:
        print(t("cli.hidden_offline", n=hidden))
    for host, n in sync_status.pending_counts(c, sync_status.chat_marks(c)).items():
        print(t("cli.pending_host", n=n, host=host))
    return 0


def cmd_send(args, c):
    rec = sessions.get(c, args.from_id)
    if not rec:
        print(t("cli.unregistered", ident=args.from_id), file=sys.stderr)
        return 1
    local = identity.local_host()
    if rec.get("machine") != local:
        print(t("cli.other_machine", ident=args.from_id, machine=rec.get("machine"), local=local), file=sys.stderr)
        return 1
    print(chat.send(c, args.from_id, args.to, args.text))
    return 0


def cmd_unread(args, c):
    msgs, last = chat.unread(c, args.identity)
    if args.json:
        print(json.dumps({"messages": msgs, "last_id": last}, ensure_ascii=False))
    else:
        for m in msgs:
            print(chat.format_msg(m))
    if args.ack and last:
        chat.ack(c, args.identity, last)
    return 0


def cmd_inbox(args, c):
    marks = sync_status.chat_marks(c)
    for m in chat.inbox(c, args.identity, last=args.last):
        waiting = sync_status.waiting_on(m, marks)
        print(chat.format_msg(m) + (t("cli.pending_tag", hosts=", ".join(waiting)) if waiting else ""))
    return 0


def cmd_ack(args, c):
    print("ok" if chat.ack(c, args.identity, args.id) else "unchanged")
    return 0


def cmd_events(args, c):
    rows = events.recent(c, last=max(1, min(args.last, 500)), identity=args.identity)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
    else:
        for e in rows:
            print(events.format_event(e))
    return 0


def cmd_watch(args, c):
    streams = [chat.CHAT_STREAM] + ([events.EVENTS_STREAM] if args.events else [])
    c.close()
    watch.watch_loop(lambda: config.connect(c.url), streams, out=lambda line: print(line, flush=True))
    return 0


def cmd_heartbeatd(args, c):
    c.close()
    lock = heartbeatd.acquire_lock(args.identity)
    if lock is None:
        return 0
    if args.detach:
        heartbeatd.detach(config.cache_dir() / "heartbeatd.log")
    heartbeatd.run(args.identity, args.pid, args.cwd, make_client=lambda: config.connect(c.url),
                   still_owner=lambda: localstate.identity_for_pid(args.pid) in (None, args.identity))
    lock.close()
    return 0


def cmd_whoami(args, c):
    c.close()
    me = localstate.current_identity()
    if not me:
        print(t("cli.no_identity_session"), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"identity": me, "stable_name": chat.stable_name(me)}))
    else:
        print(me)
    return 0


def cmd_migrate_v1(args, c):
    n = migrate.migrate_v1(c, dry_run=args.dry_run)
    print(t("cli.migrate_dry" if args.dry_run else "cli.migrate_done", n=n))
    return 0
