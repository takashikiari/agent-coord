from agent_coord import events


def test_emit_and_read(client):
    events.emit(client, "status", "m/p/s", old="standby", new="working", reason="activity", now=100.0)
    got = events.read(client)
    assert len(got) == 1
    e = got[0]
    assert (e["type"], e["identity"], e["old"], e["new"], e["reason"], e["ts"]) == (
        "status", "m/p/s", "standby", "working", "activity", "100.0")


def test_read_after(client):
    first = events.emit(client, "register", "a/b/c", now=1.0)
    events.emit(client, "register", "a/b/d", now=2.0)
    assert [e["identity"] for e in events.read(client, after=first)] == ["a/b/d"]
