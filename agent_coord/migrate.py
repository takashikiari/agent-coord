"""One-shot, idempotent import of v1 chat (agent:chat:log list) into ac:chat."""
import calendar
import json
import time

from agent_coord import chat

V1_LOG = "agent:chat:log"
MIGRATED_KEY = "ac:migrated:v1"


def _epoch(ts):
    try:
        return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return ""


def migrate_v1(c, dry_run=False):
    done = int(c.call("GET", MIGRATED_KEY) or 0)
    raw = c.call("LRANGE", V1_LOG, done, -1) or []
    if dry_run:
        return len(raw)
    imported = 0
    for i, line in enumerate(raw):
        try:
            e = json.loads(line)
            frm, to, text = e["from"], e.get("to", "all"), e["text"]
        except (ValueError, KeyError, TypeError):
            c.call("SET", MIGRATED_KEY, done + i + 1)
            continue
        c.call("XADD", chat.CHAT_STREAM, "MAXLEN", "~", chat.MAXLEN, "*",
               "from", frm, "to", to, "text", text, "origin_host", "",
               "kind", "v1", "ts", _epoch(e.get("ts")))
        c.call("SET", MIGRATED_KEY, done + i + 1)
        imported += 1
    return imported
