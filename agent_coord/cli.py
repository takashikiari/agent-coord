"""agent-coord command line: argparse wiring and exit-code mapping."""
import argparse
import sys

from agent_coord import (__version__, commands, config, dashboard, doctor, init_cmd, journal_cli, service_cli,
                         sync_cli, transfer_cli)
from agent_coord.i18n import t
from agent_coord.resp import HubUnavailable, RedisError
from agent_coord.supervisor import cli as supervisor_cli


def _ident(p):
    p.add_argument("--identity", required=True)


def build_parser():
    parser = argparse.ArgumentParser(prog="agent-coord", description="Coordination hub for Claude Code sessions")
    parser.add_argument("--version", action="version", version=f"agent-coord {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("register")
    p.add_argument("--session-id")
    p.add_argument("--cwd", required=True)
    p.add_argument("--pid", type=int)
    p.add_argument("--model")
    p.add_argument("--account")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=commands.cmd_register)

    for name, func in (("heartbeat", commands.cmd_heartbeat), ("activity", commands.cmd_activity)):
        p = sub.add_parser(name)
        _ident(p)
        p.set_defaults(func=func)

    p = sub.add_parser("set-task")
    _ident(p)
    p.add_argument("task")
    p.set_defaults(func=commands.cmd_set_task)

    p = sub.add_parser("set-status")
    _ident(p)
    p.add_argument("status")
    p.add_argument("--reason")
    p.set_defaults(func=commands.cmd_set_status)

    p = sub.add_parser("sessions")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="include offline sessions")
    p.set_defaults(func=commands.cmd_sessions)

    p = sub.add_parser("send")
    p.add_argument("--from", dest="from_id", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("text")
    p.set_defaults(func=commands.cmd_send)

    p = sub.add_parser("unread")
    _ident(p)
    p.add_argument("--ack", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=commands.cmd_unread)

    p = sub.add_parser("inbox")
    _ident(p)
    p.add_argument("--last", type=int, default=20)
    p.set_defaults(func=commands.cmd_inbox)

    p = sub.add_parser("ack")
    _ident(p)
    p.add_argument("id")
    p.set_defaults(func=commands.cmd_ack)

    p = sub.add_parser("events")
    p.add_argument("--last", type=int, default=30)
    p.add_argument("--identity", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=commands.cmd_events)

    p = sub.add_parser("watch")
    p.add_argument("--events", action="store_true")
    p.set_defaults(func=commands.cmd_watch)

    p = sub.add_parser("heartbeatd")
    _ident(p)
    p.add_argument("--pid", type=int, required=True)
    p.add_argument("--cwd", required=True)
    p.add_argument("--detach", action="store_true")
    p.set_defaults(func=commands.cmd_heartbeatd)

    p = sub.add_parser("whoami")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=commands.cmd_whoami)

    p = sub.add_parser("doctor")
    p.set_defaults(func=doctor.cmd_doctor)

    p = sub.add_parser("migrate-v1")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=commands.cmd_migrate_v1)
    init_cmd.register(sub)
    transfer_cli.register(sub)
    journal_cli.register(sub)
    sync_cli.register(sub)
    service_cli.register(sub)
    dashboard.register(sub)
    supervisor_cli.register(sub)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    c = None
    try:
        if not getattr(args, "own_hubs", False):  # export/import connect to the hubs they name
            c = config.client()
        return args.func(args, c)
    except HubUnavailable as e:
        print(t("cli.hub_unreachable", error=e), file=sys.stderr)
        return 3
    except (ValueError, RedisError) as e:  # ValueError covers TOMLDecodeError and bad URL ports
        print(f"agent-coord: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if c is not None:
            c.close()


if __name__ == "__main__":
    sys.exit(main())
