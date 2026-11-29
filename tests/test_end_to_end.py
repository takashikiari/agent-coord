"""End to end on one machine: two hub files and a local sync command standing in for ssh (spec §5, Task 7).

A sends to B while B's machine is "off" (its command fails like ssh to a powered-off host); A shows the message
pending; once B is back, one round delivers it and B has it exactly once, however many rounds follow."""
import json

from agent_coord import chat, cli, config, sessions
from agent_coord.identity import Identity
from tests.sync_helpers import as_host, serve_cmd

GATE = 'test ! -e "$0" || { echo "ssh: connect to host b: No route to host" >&2; exit 255; }; exec "$@"'


def _setup(hubs, tmp_path, monkeypatch):
    urls, c = hubs
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    off = tmp_path / "b-is-off"
    off.touch()
    command = ["sh", "-c", GATE, str(off)] + serve_cmd(urls["b"], "b")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'peers = ["b"]\nsync_command = {json.dumps(command)}\n')
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.setenv("AGENT_COORD_URL", urls["a"])
    sessions.register(c["a"], Identity("a", "p", "s1"), "/w")
    as_host(monkeypatch, "b")
    sessions.register(c["b"], Identity("b", "q", "s2"), "/w")
    as_host(monkeypatch, "a")
    return c, off


def _out(capsys, argv, code=0):
    assert cli.main(argv) == code
    return capsys.readouterr()


def test_a_message_sent_while_the_peer_is_off_arrives_once_when_it_is_back(hubs, tmp_path, monkeypatch, capsys):
    c, off = _setup(hubs, tmp_path, monkeypatch)

    _out(capsys, ["send", "--from", "a/p/s1", "--to", "b/q/s2", "hello b"])
    assert "No route to host" in _out(capsys, ["sync", "--once"], 3).err  # b is off
    assert "1 message(s) from this machine not yet on b" in _out(capsys, ["sessions"]).out
    inbox = _out(capsys, ["inbox", "--identity", "a/p/s1"]).out
    assert "hello b" in inbox and "[pending: b]" in inbox
    assert chat.unread(c["b"], "b/q/s2")[0] == []

    off.unlink()  # b is back
    assert "b: sent " in _out(capsys, ["sync", "--once"]).out  # the message (and session events)
    for _ in range(2):  # later rounds deliver nothing again
        assert "b: sent 0, received 0" in _out(capsys, ["sync", "--once"]).out
    assert [m["text"] for m in chat.unread(c["b"], "b/q/s2")[0]] == ["hello b"]
    on_b = chat.parse_entries(c["b"].call("XRANGE", chat.CHAT_STREAM, "-", "+"))
    assert [m["text"] for m in on_b] == ["hello b"]
    assert "not yet on" not in _out(capsys, ["sessions"]).out
    inbox = _out(capsys, ["inbox", "--identity", "a/p/s1"]).out
    assert "hello b" in inbox and "[pending" not in inbox
