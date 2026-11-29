"""What a peer sends is data: ownership, validation, malformed lines, unreachable peers; the sync CLI."""
import json
import sys
import time

import pytest

from agent_coord import chat, cli, config, journal, sync_apply, sync_proto, sync_round
from agent_coord.streams import id_gt
from agent_coord.sync_client import sync_once
from agent_coord.sync_wire import PeerUnavailable, ProtocolError
from tests.sync_helpers import K, chat_gids, fake_peer, msg, serve_cmd, session


def test_a_peer_cannot_send_sessions_of_another_machine(hubs, tmp_path):
    _urls, c = hubs
    pushes = [session("c/p/x", "c"), session("c/p/w", "b"), session("a/p/y", "a"), session("b/q/z", "c"),
              session("b/q/ok", "b"), {"t": "session", "id": "not-an-identity", "f": {"last_seen": "1"}},
              {"t": "session", "id": "b/q/bad", "f": {"last_seen": ["not", "a", "string"]}},
              {"t": "done", "n": 0}]
    res = sync_once(c["a"], "b", fake_peer(tmp_path, pushes))
    assert res["sessions"] == 1
    assert c["a"].call("ZRANGE", "ac:sessions", 0, -1) == ["b/q/ok"]
    assert c["a"].call("EXISTS", *(f"ac:session:{i}" for i in ("c/p/x", "c/p/w", "a/p/y", "b/q/z"))) == 0


def test_an_entry_offered_again_is_not_appended_twice(hubs, tmp_path):
    _urls, c = hubs
    pushes = [msg("once", "b:00000000000a"), msg("once", "b:00000000000a"), {"t": "done", "n": 2}]
    assert sync_once(c["a"], "b", fake_peer(tmp_path, pushes))["received"] == 1
    assert sync_once(c["a"], "b", fake_peer(tmp_path, pushes))["received"] == 0  # a later round offers it again
    assert chat_gids(c["a"]) == ["b:00000000000a"]


def test_a_malformed_line_midway_corrupts_nothing(hubs, tmp_path):
    urls, c = hubs
    chat.send(c["a"], "a/p/s", "all", "mine")
    pushes = [msg("good", "b:000000000001"), "{not json", msg("never read", "b:000000000002"),
              {"t": "done", "n": 2}]
    with pytest.raises(ProtocolError, match="malformed"):
        sync_once(c["a"], "b", fake_peer(tmp_path, pushes))
    assert [m["text"] for m in chat.parse_entries(c["a"].call("XRANGE", "ac:chat", "-", "+"))] == ["mine", "good"]
    assert c["a"].call("HGETALL", "ac:sync:b") == []

    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))  # the real b: a sends both, nothing is doubled
    for hub in c.values():
        assert sorted(chat_gids(hub)) == sorted(chat_gids(c["a"])) and len(chat_gids(hub)) == 2


def test_peer_data_outside_the_replicated_set_is_ignored(hubs, tmp_path):
    _urls, c = hubs
    pushes = [{"t": "entry", "s": s, "f": {"gid": "b:00000000000" + str(i), "v": "x"}}
              for i, s in enumerate(["ac:cursor:a/p/s", "ac:sync:a", "ac:lock:x", "ac:todos:" + K, "ac:other"])]
    pushes += [{"t": "entry", "s": "ac:chat", "f": {"gid": "b:big", "lc": "9" * 30}},  # would overflow our clock
               {"t": "entry", "s": "ac:chat", "f": {"text": "no gid"}},
               {"t": "stage", "k": "bad key", "f": {"text": "x", "lc": "5", "host": "b"}},
               {"t": "exec", "cmd": "rm -rf /"}, {"t": "done", "n": 0}]
    res = sync_once(c["a"], "b", fake_peer(tmp_path, pushes))
    assert res["received"] == 0 and res["rejected"] == 8
    assert c["a"].call("SCAN", "0", "MATCH", "ac:*", "COUNT", 1000)[1] == ["ac:clock"]


def test_unreachable_peer_raises_peer_unavailable(hubs):
    _urls, c = hubs
    with pytest.raises(PeerUnavailable, match="cannot start"):
        sync_once(c["a"], "b", ["/nonexistent/agent-coord-peer"])
    with pytest.raises(PeerUnavailable, match="ssh: no route"):  # closed or broken pipe: either way
        sync_once(c["a"], "b", [sys.executable, "-c", "import sys; sys.stderr.write('ssh: no route'); sys.exit(255)"])


def test_a_peer_claiming_this_machines_name_is_refused(hubs, tmp_path):
    _urls, c = hubs
    with pytest.raises(ProtocolError, match="own name"):
        sync_once(c["a"], "b", fake_peer(tmp_path, [{"t": "done"}], host="a"))


def _config(tmp_path, monkeypatch, urls, peers, command):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f"peers = {json.dumps(peers)}\nsync_command = {json.dumps(command)}\n")
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.setenv("AGENT_COORD_URL", urls["a"])


def test_cli_sync_once(hubs, tmp_path, monkeypatch, capsys):
    urls, c = hubs
    chat.send(c["a"], "a/p/s", "all", "hi")
    command = [a.replace("AGENT_COORD_HOST=b", "AGENT_COORD_HOST={peer}") for a in serve_cmd(urls["b"], "b")]
    _config(tmp_path, monkeypatch, urls, ["b"], command)
    assert cli.main(["sync", "--once"]) == 0
    assert "b: sent 1, received 0" in capsys.readouterr().out
    assert len(chat_gids(c["b"])) == 1
    assert cli.main(["sync", "--once", "--peer=-oProxyCommand=x"]) == 1


def test_cli_sync_unreachable_exits_3_and_skew_warns(hubs, tmp_path, monkeypatch, capsys):
    urls, _c = hubs
    _config(tmp_path, monkeypatch, urls, ["b"], ["/nonexistent/{peer}"])
    assert cli.main(["sync", "--once"]) == 3
    assert "peer unreachable" in capsys.readouterr().err
    behind = "import time\n_t = time.time\ntime.time = lambda: _t() - 300"
    _config(tmp_path, monkeypatch, urls, ["b"], serve_cmd(urls["b"], "b", pre=behind))
    assert cli.main(["sync", "--once"]) == 0
    assert "clock differs" in capsys.readouterr().err


def test_config_peers_and_default_sync_command(tmp_path):
    cfg = tmp_path / "config.toml"
    assert config.peers(cfg) == [] and config.sync_command(cfg) == [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3", "{peer}", "agent-coord", "sync-serve"]  # R19
    cfg.write_text('peers = ["peer-box"]\n')
    assert config.peers(cfg) == ["peer-box"]
    cfg.write_text('peers = "x"\n')
    with pytest.raises(ValueError):
        config.peers(cfg)


def test_stream_names_and_fields_are_validated():
    assert sync_proto.stream_maxlen("ac:chat") == (True, chat.MAXLEN)
    assert sync_proto.stream_maxlen("ac:todo-ops:" + K) == (True, None)
    for bad in ("ac:journal-seen:x", "ac:todos:x", "ac:journal:", "ac:journal:has space", "ac:cursor:x", 5):
        assert sync_proto.stream_maxlen(bad)[0] is False
    assert sync_proto.clean_fields({"a": 1}) is None and sync_proto.clean_fields({"a b": "1"}) is None
    assert sync_apply.parse_entry({"s": "ac:chat", "f": {"gid": "x:1", "lc": "-1"}}) is None


def test_a_field_named_id_can_not_move_a_watermark(hubs, tmp_path):
    urls, c = hubs
    pushes = [{"t": "entry", "s": "ac:chat", "f": {"gid": "b:0000000000f1", "id": "9999999999999-0", "text": "x"}},
              {"t": "entry", "s": "ac:chat", "f": {"gid": "b:0000000000f2", "id": "junk", "text": "y"}},
              {"t": "done", "n": 2}]
    assert sync_once(c["a"], "b", fake_peer(tmp_path, pushes))["rejected"] == 2
    assert chat_gids(c["a"]) == []
    # an entry that already carries such a field (written by an older version, say) still reads as its real id
    c["a"].call("XADD", "ac:chat", "*", "gid", "a:0000000000f3", "id", "9999999999999-0", "text", "old")
    c["a"].call("XADD", "ac:chat", "*", "gid", "a:0000000000f4", "id", "junk", "text", "older")
    sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    mark = c["a"].call("HGET", "ac:sync:b", "ac:chat")
    top = c["a"].call("XREVRANGE", "ac:chat", "+", "-", "COUNT", 1)[0][0]
    assert mark == top and not id_gt(mark, top)
    chat.send(c["a"], "a/p/s", "all", "later")  # still offered: the watermark did not jump ahead
    assert sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))["sent"] == 1
    assert sorted(chat_gids(c["b"])) == sorted(chat_gids(c["a"])) and len(chat_gids(c["b"])) == 3


DEAF_PEER = """
import json, sys, time
sys.stdin.readline()
sys.stdout.write(json.dumps({"t": "hello", "v": 1, "host": "b", "time": time.time(), "lc": 0}) + "\\n")
sys.stdout.flush()
time.sleep(30)  # never reads again
"""


def test_a_peer_that_stops_reading_can_not_hang_the_round(hubs, tmp_path):
    _urls, c = hubs
    for i in range(3000):  # haves far beyond a pipe buffer
        c["a"].call("XADD", "ac:chat", "*", "gid", f"a:{i:012x}" + "x" * 100, "text", "t")
    (tmp_path / "deaf.py").write_text(DEAF_PEER)
    started = time.monotonic()
    with pytest.raises(PeerUnavailable, match="stopped reading"):
        sync_once(c["a"], "b", [sys.executable, "-I", str(tmp_path / "deaf.py")], timeout=1)
    assert time.monotonic() - started < 15


def test_a_peer_that_rejects_our_data_is_a_data_error(hubs):
    _urls, c = hubs
    bad = "import sys; sys.stderr.write('agent-coord: sync-serve: malformed line from the peer'); sys.exit(1)"
    with pytest.raises(ProtocolError, match="malformed line"):
        sync_once(c["a"], "b", [sys.executable, "-c", bad])


def test_a_cleanup_failure_does_not_hide_why_the_round_broke(hubs, tmp_path, monkeypatch):
    _urls, c = hubs
    journal.add_todo(c["a"], K, "t", "a/p/s")  # its op log is rebuilt when the round settles

    def broken(*_a):
        raise RuntimeError("rebuild failed")
    monkeypatch.setattr(sync_round.journal, "apply_todo_ops", broken)
    with pytest.raises(ProtocolError, match="malformed") as info:
        sync_once(c["a"], "b", fake_peer(tmp_path, ["{not json"]))
    assert any("rebuild failed" in n for n in getattr(info.value, "__notes__", []))
