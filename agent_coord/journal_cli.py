"""CLI for the per-project journal: journal, stage, todo, project-key."""
import argparse
import json
import os
import sys
import time

from agent_coord import identity, journal, localstate, project, sessions
from agent_coord.commands import humanize_age
from agent_coord.i18n import t


def _key(args):
    return getattr(args, "project", None) or project.project_key(os.getcwd())


def _who(args, c):
    who = args.identity or localstate.current_identity()
    if not who:
        print(t("journal.no_identity"), file=sys.stderr)
        return None
    rec = sessions.get(c, who)
    if not rec:
        print(t("journal.unregistered", who=who), file=sys.stderr)
        return None
    local = identity.local_host()
    if rec.get("machine") != local:
        print(t("journal.other_machine", who=who, machine=rec.get("machine"), local=local), file=sys.stderr)
        return None
    return who


def _when(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _entry(e):
    ref = e.get("ref") or ""
    if e.get("kind") == "commit":
        ref = ref[:7]
    ref = f" {ref}" if ref else ""
    return f"[{_when(e.get('ts'))}] {e.get('kind')}{ref}: {e.get('text')} ({e.get('by')})"


def cmd_journal(args, c):
    key = _key(args)
    stage = journal.get_stage(c, key)
    open_items = journal.open_todos(c, key)
    recent = journal.recent(c, key, args.last)
    if args.json:
        print(json.dumps({"project": key, "stage": stage, "todos": open_items, "recent": recent},
                         ensure_ascii=False))
        return 0
    print(t("journal.project", key=key))
    if stage:
        try:
            age = humanize_age(time.time() - float(stage.get("ts")))
        except (TypeError, ValueError, OverflowError, OSError):
            age = "?"
        print(t("journal.stage", text=stage.get("text"), by=stage.get("by"), age=t("ago", age=age)))
    else:
        print(t("journal.stage_unset"))
    print(t("journal.open", n=len(open_items)))
    for td in open_items:
        print(f"  {td['id']} {td.get('text')} ({td.get('by')})")
    print(t("journal.recent"))
    for e in recent:
        print("  " + _entry(e))
    return 0


def cmd_journal_add(args, c):
    who = _who(args, c)
    if not who:
        return 1
    journal.add(c, _key(args), args.type, args.text, who)
    print("ok")
    return 0


def cmd_stage(args, c):
    who = _who(args, c)
    if not who:
        return 1
    journal.set_stage(c, _key(args), args.text, who)
    print("ok")
    return 0


def cmd_todo(args, c):
    key = _key(args)
    if args.action == "list":
        items = journal.todos(c, key, include_done=args.all)
        for td in items:
            print(f"{td['id']} [{td.get('status')}] {td.get('text')}")
        if not items:
            print(t("journal.no_todos"))
        return 0
    who = _who(args, c)
    if not who:
        return 1
    if args.action == "add":
        text = " ".join(args.rest).strip()
        if not text:
            print(t("journal.todo_needs_text"), file=sys.stderr)
            return 1
        print(journal.add_todo(c, key, text, who))
        return 0
    tid = args.rest[0] if args.rest else ""
    result = journal.done_todo(c, key, tid, who)
    if isinstance(result, journal.Ambiguous):
        options = "; ".join(f"{td['id']} [{td.get('status')}] {td.get('text')}" for td in result)
        print(t("journal.ambiguous", tid=tid, options=options), file=sys.stderr)
        return 1
    if not result:
        print(t("journal.no_such_todo", tid=tid), file=sys.stderr)
        return 1
    print("ok")
    return 0


def cmd_project_key(args, c):
    c.close()
    print(project.project_key(args.cwd or os.getcwd()))
    return 0


def _common(p):
    p.add_argument("--identity")
    # SUPPRESS keeps a --project given before the subaction (on the parent) from being overwritten.
    p.add_argument("--project", default=argparse.SUPPRESS)


def register(sub):
    p = sub.add_parser("journal")
    p.add_argument("--last", type=int, default=10)
    p.add_argument("--project")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_journal)
    jsub = p.add_subparsers(dest="jaction")
    padd = jsub.add_parser("add")
    padd.add_argument("--type", choices=["decision", "note"], required=True)
    padd.add_argument("text")
    _common(padd)
    padd.set_defaults(func=cmd_journal_add)

    p = sub.add_parser("stage")
    p.add_argument("text")
    _common(p)
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("todo")
    p.add_argument("action", choices=["add", "done", "list"])
    p.add_argument("rest", nargs="*")
    p.add_argument("--all", action="store_true")
    _common(p)
    p.set_defaults(func=cmd_todo)

    p = sub.add_parser("project-key")
    p.add_argument("--cwd")
    p.set_defaults(func=cmd_project_key)
