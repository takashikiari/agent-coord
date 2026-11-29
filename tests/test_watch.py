from agent_coord import chat, events, watch
from agent_coord.resp import Client
from tests.conftest import free_port


def test_watch_once_returns_new_chat_and_events(client):
    last = {"ac:chat": "0-0", "ac:events": "0-0"}
    chat.send(client, "desktop/p/s", "laptop", "hei", origin_host="desktop")
    events.emit(client, "status", "desktop/p/s", old="standby", new="working", reason="activity")
    lines, last = watch.watch_once(client, last, block_ms=100)
    assert any("hei" in l for l in lines)
    assert any("standby -> working" in l for l in lines)
    lines, last = watch.watch_once(client, last, block_ms=100)
    assert lines == []


def test_watch_loop_survives_hub_down():
    out = []
    dead = f"redis://127.0.0.1:{free_port()}/0"
    watch.watch_loop(lambda: Client(dead, timeout=0.2), ["ac:chat"], out=out.append,
                     sleep=lambda s: None, max_loops=2)
    assert out and all("hub" in l for l in out)


class _FakeHub:
    """Canned replies: tail id 5-0 for ac:chat, then one new entry 6-0, then idle."""

    def __init__(self):
        self.xread_args = []
        self.closed = False

    def call(self, *args, timeout=None):
        if args[0] == "XREVRANGE":
            return [["5-0", ["from", "x", "to", "all", "text", "old", "ts", "1", "kind", "msg"]]]
        if args[0] == "XREAD":
            self.xread_args.append(args)
            if len(self.xread_args) == 1:
                return [["ac:chat", [["6-0", ["from", "a", "to", "all", "text", "hi", "ts", "1",
                                              "kind", "msg", "origin_host", "a"]]]]]
            return None
        raise AssertionError(args)

    def close(self):
        self.closed = True


def test_watch_loop_resumes_from_stream_tail_not_dollar():
    hub, out = _FakeHub(), []
    watch.watch_loop(lambda: hub, ["ac:chat"], out=out.append, sleep=lambda s: None, max_loops=2)
    assert hub.xread_args[0][hub.xread_args[0].index("STREAMS") + 2] == "5-0"
    assert any(l.endswith("hi") for l in out)


def test_event_format_is_single_line_and_escaped():
    e = {"identity": "a/b/c\nforged", "old": "x\x1b[0m", "new": "y", "reason": "r\nz", "ts": "1"}
    out = watch._format("ac:events", e)
    assert "\n" not in out and "\x1b" not in out and "⏎" in out
