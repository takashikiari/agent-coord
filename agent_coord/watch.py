"""Live tail of ac:chat / ac:events with automatic reconnect."""
import time

from agent_coord import chat
from agent_coord.i18n import t
from agent_coord.resp import HubUnavailable
from agent_coord.streams import id_gt, parse_entries


def _format(stream, entry):
    if stream == chat.CHAT_STREAM:
        return chat.format_msg(entry)
    stamp = time.strftime("%H:%M:%S", time.localtime(float(entry.get("ts") or 0)))
    safe = chat._safe
    return (f"[{stamp}] {safe(entry.get('identity'))} {safe(entry.get('old') or '-')} -> "
            f"{safe(entry.get('new'))} ({safe(entry.get('reason') or entry.get('type'))})")


def watch_once(c, last_ids, block_ms=5000):
    names = list(last_ids)
    reply = c.call("XREAD", "COUNT", 100, "BLOCK", block_ms, "STREAMS", *names,
                   *[last_ids[n] for n in names], timeout=block_ms / 1000 + 2)
    batch = []
    new_ids = dict(last_ids)
    for stream, raw in reply or []:
        for entry in parse_entries(raw):
            batch.append((stream, entry))
            if id_gt(entry["id"], new_ids[stream]):
                new_ids[stream] = entry["id"]
    batch.sort(key=lambda se: chat.time_key(se[1]))  # R31: a batch in send-time order
    return [_format(s, e) for s, e in batch], new_ids


def _tail_id(c, stream):
    raw = parse_entries(c.call("XREVRANGE", stream, "+", "-", "COUNT", 1))
    return raw[0]["id"] if raw else "0-0"


def watch_loop(make_client, streams, out=print, sleep=time.sleep, max_loops=None):
    # Resolve each stream to its concrete tail id once, not "$": "$" re-resolves
    # on every XREAD and would silently skip entries written between two reads.
    last_ids = None
    c = make_client()
    loops = 0
    down = False
    while max_loops is None or loops < max_loops:
        loops += 1
        try:
            if last_ids is None:
                last_ids = {s: _tail_id(c, s) for s in streams}
            lines, last_ids = watch_once(c, last_ids)
            if down:
                out(t("watch.reconnected"))
                down = False
            for line in lines:
                out(line)
        except HubUnavailable as e:
            out(t("watch.unreachable", error=e))
            down = True
            c.close()
            sleep(3)
