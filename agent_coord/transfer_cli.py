"""CLI for export / import. Both name their hubs explicitly (R12) and never use the configured hub."""
import sys

from agent_coord import config, transfer, transfer_read
from agent_coord.i18n import t


def _print_counts(counts, dest=None):
    for name in sorted(counts):
        print(f"  {name}: {counts[name]}" + ("" if dest is None else f" -> {dest.get(name, 0)}"))


def cmd_export(args, _c):
    src = config.connect(args.src, timeout=transfer_read.TIMEOUT)
    try:
        path, counts = transfer.export_file(src, args.to)
    finally:
        src.close()
    print(t("transfer.backup", path=path))
    local, backup_only = counts.pop("local", 0), counts.pop("backup_only", 0)
    _print_counts(counts)
    print(t("transfer.local", n=local))
    if backup_only:
        print(t("transfer.backup_only", n=backup_only))
    return 0


def cmd_import(args, _c):
    if not args.to:
        print(t("transfer.needs_to"), file=sys.stderr)
        return 1
    dst = config.connect(args.to)
    try:
        res = transfer.import_(args.src, dst, args.backup_dir)
    except transfer.ImportRefused as e:
        print(f"agent-coord: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(t("transfer.interrupted"), file=sys.stderr)
        return 1
    finally:
        dst.close()
    print(t("transfer.backup", path=res["backup"]))
    if res["dest_backup"]:
        print(t("transfer.dest_backup", path=res["dest_backup"]))
    print(t("transfer.direction"))
    _print_counts(res["source"], res["dest"])
    if res["skipped"]:
        print(t("transfer.skipped", names=", ".join(res["skipped"])))
    print(t("transfer.equal", answer=t("yes") if res["equal"] else t("no")))
    return 0 if res["equal"] else 1


def register(sub):
    p = sub.add_parser("export", help="back up every ac:* key of a hub to a dated JSON file (reads only)")
    p.add_argument("--from", dest="src", required=True, help="hub URL, e.g. redis://127.0.0.1:6380/0")
    p.add_argument("--to", default=str(transfer.default_backup_dir()), help="backup directory")
    p.set_defaults(func=cmd_export, own_hubs=True)

    p = sub.add_parser("import", help="copy one hub into another: backup first, the source is only read")
    p.add_argument("--from", dest="src", required=True, help="source hub URL, e.g. redis://127.0.0.1:6380/0")
    p.add_argument("--to", help="destination hub URL, e.g. sqlite:///~/.local/share/agent-coord/hub.db")
    p.add_argument("--backup-dir", default=str(transfer.default_backup_dir()))
    p.set_defaults(func=cmd_import, own_hubs=True)
