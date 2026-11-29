"""R31: chat is shown in send-time order (ts, stream id tie-break); cursors and acks stay on stream ids."""
import time

from agent_coord import chat, watch
from agent_coord.plugin import context, handlers
from agent_coord.sync_client import sync_once
from tests.sync_helpers import as_host, serve_cmd

ME = "c/p/s"
T0 = time.time() - 1000


def _interleaved(hubs, monkeypatch):
    """a writes ts 100 and 300; b writes ts 200 while apart; after a sync, a's stream holds 100, 300, 200."""
    urls, c = hubs
    chat.send(c["a"], "a/p/s", ME, "first", now=T0 + 100.0)
    chat.send(c["a"], "a/p/s", ME, "third", now=T0 + 300.0)
    as_host(monkeypatch, "b")
    chat.send(c["b"], "b/p/s", ME, "second", now=T0 + 200.0)
    as_host(monkeypatch, "a")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    stream = [m["text"] for m in chat.parse_entries(c["a"].call("XRANGE", chat.CHAT_STREAM, "-", "+"))]
    assert stream == ["first", "third", "second"]  # the arrival order the display must not follow
    return c["a"]


def test_unread_and_inbox_follow_send_time_after_a_sync(hubs, monkeypatch):
    hub = _interleaved(hubs, monkeypatch)
    msgs, last = chat.unread(hub, ME)
    assert [m["text"] for m in msgs] == ["first", "second", "third"]
    tail = chat.parse_entries(hub.call("XREVRANGE", chat.CHAT_STREAM, "+", "-", "COUNT", 1))[0]["id"]
    assert last == tail  # the cursor is still the scan tail (stream id)
    assert [m["text"] for m in chat.inbox(hub, ME)] == ["first", "second", "third"]
    assert [m["text"] for m in chat.inbox(hub, ME, last=2)] == ["second", "third"]  # newest two, by time


def test_page_block_renders_by_time_and_acks_the_tail_when_all_fit(hubs, monkeypatch):
    hub = _interleaved(hubs, monkeypatch)
    msgs, last = chat.unread(hub, ME)
    text, n = context.page_block(list(reversed(msgs)))
    assert text.index("first") < text.index("second") < text.index("third") and n == 3
    assert chat.ack_after_page(msgs, 3, last) == last


def _hook_pages(hub, rounds=10):
    """Run the session hook's unread paging until nothing is left: [(texts shown, acked id)] per hook."""
    pages = []
    for _ in range(rounds):
        text, ack = handlers._unread(handlers.Ctx({}, hub, time.time(), False, "/x"), ME)
        if not text:
            return pages
        assert ack is not None, f"a page was shown but the cursor cannot move: {text[-300:]}"
        before = hub.call("GET", "ac:cursor:" + ME)
        ack()
        after = hub.call("GET", "ac:cursor:" + ME)
        assert after != before  # R34: every page moves the cursor
        pages.append(([ln.rsplit(": ", 1)[1] for ln in text.split("\n") if ln.startswith("[20")], after))
    raise AssertionError(f"still paging after {rounds} hooks: {pages[-2:]}")


def _texts(pages):
    return [t for shown, _ in pages for t in shown]


def test_size_cut_where_the_lowest_id_is_newest_by_time(client):
    """R34 repro: local 1-0 ts=300; synced 2-0 ts=100 and 3-0 ts=200, 5000 chars each. With pages chosen in
    time order the lowest id never fitted, the ack stayed None and every hook showed the same page."""
    chat.seed_cursor(client, ME, now=T0)
    chat.send(client, "a/p/s", ME, "local", now=T0 + 300, origin_host="a")
    chat.send(client, "b/p/s", ME, "x" * 5000 + "A", now=T0 + 100, origin_host="b")
    chat.send(client, "b/p/s", ME, "y" * 5000 + "B", now=T0 + 200, origin_host="b")
    pages = _hook_pages(client)
    assert len(pages) == 2 and sorted(_texts(pages)) == sorted(["local", "x" * 5000 + "A", "y" * 5000 + "B"])
    assert _texts(pages)[0] == "x" * 5000 + "A"  # first page: ids 1-0 and 2-0, shown oldest send time first
    assert _texts(pages)[1] == "local"
    assert chat.unread(client, ME)[0] == []


def test_one_local_and_sixty_older_synced(client):
    chat.seed_cursor(client, ME, now=T0)
    chat.send(client, "a/p/s", ME, "local", now=T0 + 500, origin_host="a")
    for i in range(60):
        chat.send(client, "b/p/s", ME, f"old{i:02d}", now=T0 + i, origin_host="b")
    pages = _hook_pages(client)
    texts = _texts(pages)
    assert len(pages) == 2 and len(texts) == 61 and sorted(texts) == sorted(["local"] + [f"old{i:02d}" for i in range(60)])
    assert pages[0][0] == [f"old{i:02d}" for i in range(49)] + ["local"]  # ids 1..50, by send time
    assert pages[1][0] == [f"old{i:02d}" for i in range(49, 60)]
    assert chat.unread(client, ME)[0] == []


def test_watch_once_prints_a_batch_by_time(hubs, monkeypatch):
    hub = _interleaved(hubs, monkeypatch)
    lines, ids = watch.watch_once(hub, {chat.CHAT_STREAM: "0-0"}, block_ms=10)
    assert [ln.rsplit(": ", 1)[1] for ln in lines] == ["first", "second", "third"]
    tail = chat.parse_entries(hub.call("XREVRANGE", chat.CHAT_STREAM, "+", "-", "COUNT", 1))[0]["id"]
    assert ids[chat.CHAT_STREAM] == tail
