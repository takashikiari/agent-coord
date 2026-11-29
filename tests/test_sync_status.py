"""Sync bookkeeping and "pending": a message stays pending for a peer until that peer acknowledges it."""
from agent_coord import chat, cli, sync_status
from agent_coord.sync_client import sync_once
from tests.sync_helpers import serve_cmd


def _cfg(tmp_path, monkeypatch, url, peers):
    from agent_coord import config
    cfg = tmp_path / "config.toml"
    cfg.write_text(f"peers = {peers!r}\n".replace("'", '"'))
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.setenv("AGENT_COORD_URL", url)


def test_messages_to_a_peer_stay_pending_until_it_syncs(hubs, tmp_path, monkeypatch, capsys):
    urls, c = hubs
    _cfg(tmp_path, monkeypatch, urls["a"], ["b"])
    for to, text in (("b/q/s2", "to b"), ("all", "to all"), ("a/p/other", "stays here")):
        chat.send(c["a"], "a/p/s1", to, text)
    # A peer's message carries its own send time (a raw XADD without ts would sort by the ms-truncated stream
    # id and could land before the messages above sent in the same millisecond).
    chat.send(c["a"], "b/q/s2", "a/p/s1", "from b", origin_host="b")

    assert cli.main(["inbox", "--identity", "a/p/s1"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [ln.endswith("[pending: b]") for ln in lines] == [True, True, False, False]
    assert cli.main(["sessions"]) == 0
    assert "2 message(s) from this machine not yet on b" in capsys.readouterr().out

    res = sync_once(c["a"], "b", serve_cmd(urls["b"], "b"))
    sync_status.record_ok(c["a"], "b", res)
    assert cli.main(["inbox", "--identity", "a/p/s1"]) == 0
    assert "pending" not in capsys.readouterr().out
    assert cli.main(["sessions"]) == 0
    assert "not yet on" not in capsys.readouterr().out


def test_pending_uses_the_host_the_peer_announced(client):
    sync_status.record_ok(client, "alias", {"host": "realbox", "skew_s": 0.2, "sent": 1, "received": 0}, now=100)
    client.call("HSET", "ac:sync:realbox", "ac:chat", "5-0")
    assert sync_status.chat_marks(client, ["alias"]) == {"realbox": "5-0"}
    mine = {"origin_host": "a", "to": "realbox/p/s"}
    assert sync_status.waiting_on(dict(mine, id="4-0"), {"realbox": "5-0"}, local="a") == []
    assert sync_status.waiting_on(dict(mine, id="6-0"), {"realbox": "5-0"}, local="a") == ["realbox"]
    assert sync_status.waiting_on(dict(mine, id="6-0", origin_host="z"), {"realbox": "5-0"}, local="a") == []
    assert sync_status.waiting_on(dict(mine, id="6-0", to="other/p"), {"realbox": None}, local="a") == []
    state = sync_status.read(client, "alias")
    assert (state["host"], float(state["last_ok"]), float(state["skew_s"])) == ("realbox", 100.0, 0.2)


def test_no_peers_means_nothing_pending(client):
    assert sync_status.chat_marks(client) == {}
    assert sync_status.pending_counts(client, {}) == {}
