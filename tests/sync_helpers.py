"""Two SQLite hubs for sync tests: A in this process (machine "a"), B reached as a child sync-serve ("b")."""
import json
import os
import sys
import time

from agent_coord import chat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
K = "github.com/a/b"


def serve_cmd(url, host, pre=""):
    """argv of a sync-serve child on hub `url` as machine `host`; `pre` is test-only Python run first."""
    env = ["env", f"AGENT_COORD_URL={url}", f"AGENT_COORD_HOST={host}", f"PYTHONPATH={ROOT}", sys.executable]
    if not pre:
        return env + ["-m", "agent_coord.cli", "sync-serve"]
    return env + ["-c", f"{pre}\nfrom agent_coord import cli\nraise SystemExit(cli.main(['sync-serve']))"]


def as_host(monkeypatch, host):
    monkeypatch.setenv("AGENT_COORD_HOST", host)


def chat_gids(c):
    return [e.get("gid") for e in chat.parse_entries(c.call("XRANGE", chat.CHAT_STREAM, "-", "+"))]


FAKE_PEER = """
import json, sys
plan = json.load(open(sys.argv[1]))
def until(kind):
    while True:
        line = sys.stdin.readline()
        if not line or json.loads(line)["t"] == kind:
            return
def out(lines):
    for item in lines:
        sys.stdout.write((item if isinstance(item, str) else json.dumps(item)) + "\\n")
    sys.stdout.flush()
until("hello"); out([plan["hello"]])
until("have-end"); out([{"t": "have-end"}])
until("done"); out(plan["pushes"])
until("bye")
"""


def fake_peer(tmp_path, pushes, host="b"):
    """A scripted peer: a well-formed hello, then exactly `pushes` (dicts, or raw strings sent as lines)."""
    (tmp_path / "fake_peer.py").write_text(FAKE_PEER)
    hello = {"t": "hello", "v": 1, "host": host, "time": time.time(), "lc": 1}
    (tmp_path / "plan.json").write_text(json.dumps({"hello": hello, "pushes": pushes}))
    return [sys.executable, "-I", str(tmp_path / "fake_peer.py"), str(tmp_path / "plan.json")]


def msg(text, gid):
    return {"t": "entry", "s": "ac:chat", "f": {"from": "b/q/s", "to": "all", "text": text, "origin_host": "b",
                                                "kind": "msg", "ts": str(time.time()), "gid": gid, "lc": "3"}}


def session(ident, machine):
    return {"t": "session", "id": ident, "f": {"machine": machine, "status": "working", "last_seen": str(time.time())}}
