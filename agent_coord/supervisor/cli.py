"""CLI wiring for `agent-coord supervise`."""
import sys

from agent_coord import config
from agent_coord.config import connect
from agent_coord.i18n import t
from agent_coord.supervisor import desktop, loop, settings, telegram


def cmd_supervise(args, _c):
    """Settings first: an unconfigured supervisor stops here, before any hub connection (own_hubs)."""
    if args.interval is not None and args.interval <= 0:
        raise ValueError("--interval must be > 0")
    try:
        cfg = settings.load(args.config)
    except settings.NotConfigured as e:
        print(t("sup.not_configured", path=e.path), file=sys.stderr)
        return 1
    if args.interval is not None:
        cfg.interval = args.interval
    if args.dry_run:
        def notify(text):
            print(text, flush=True)
            return True
    else:
        if not loop.can_alert(cfg):
            print(t("sup.no_desktop" if cfg.alerts_via == "desktop" else "sup.no_telegram"), file=sys.stderr)
            return 1

        def notify(text):
            if cfg.alerts_via == "desktop":
                return desktop.send(text)
            return telegram.send(cfg.token, cfg.chat_id, text)
    url = config.hub_url()
    return loop.run(cfg, notify, lambda: connect(url), max_cycles=1 if args.once else None,
                    dry_run=args.dry_run)


def register(sub):
    p = sub.add_parser("supervise")
    p.add_argument("--once", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--interval", type=int)
    p.add_argument("--config")
    p.set_defaults(func=cmd_supervise, own_hubs=True)
