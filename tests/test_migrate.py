import json

import pytest

from agent_coord import migrate
from agent_coord.streams import parse_entries

pytestmark = pytest.mark.redis_only  # v1 data is a Redis list (RPUSH/LLEN): Redis-only (R1)


def _v1(client, frm, to, text, ts):
    client.call("RPUSH", "agent:chat:log", json.dumps({"from": frm, "to": to, "text": text, "ts": ts}))


def test_migrate_idempotent(client):
    _v1(client, "laptop", "desktop", "salut ă", "2026-09-13T08:28:46Z")
    _v1(client, "desktop", "all", "test", "2026-09-13T09:08:50Z")
    assert migrate.migrate_v1(client, dry_run=True) == 2
    assert client.call("XLEN", "ac:chat") == 0
    assert migrate.migrate_v1(client) == 2
    assert migrate.migrate_v1(client) == 0
    _v1(client, "laptop", "desktop", "nou", "2026-09-28T13:46:43Z")
    assert migrate.migrate_v1(client) == 1
    got = parse_entries(client.call("XRANGE", "ac:chat", "-", "+"))
    assert [g["text"] for g in got] == ["salut ă", "test", "nou"]
    assert got[0]["kind"] == "v1" and got[0]["ts"] == "1789288126"
    assert client.call("LLEN", "agent:chat:log") == 3  # v1 data untouched


def test_migrate_skips_corrupt(client):
    client.call("RPUSH", "agent:chat:log", "not json")
    _v1(client, "a", "b", "ok", "2026-09-13T08:28:46Z")
    assert migrate.migrate_v1(client) == 1


def test_migrated_messages_not_unread_but_in_inbox(client):
    from agent_coord import chat
    for t in ("a", "b", "c"):
        _v1(client, "laptop", "all", t, "2026-09-13T08:28:46Z")
    assert migrate.migrate_v1(client) == 3
    assert chat.unread(client, "desktop/p/bbbbbb")[0] == []
    assert [m["text"] for m in chat.inbox(client, "desktop/p/bbbbbb")] == ["a", "b", "c"]


def test_offset_saved_per_entry(client):
    _v1(client, "a", "b", "one", "2026-09-13T08:28:46Z")
    _v1(client, "a", "b", "two", "2026-09-13T08:28:46Z")
    real = client.call
    calls = {"x": 0}

    class Flaky:
        def call(self, *a, **k):
            if a[0] == "XADD":
                calls["x"] += 1
                if calls["x"] == 2:
                    raise RuntimeError("hub dropped")
            return real(*a, **k)

    try:
        migrate.migrate_v1(Flaky())
    except RuntimeError:
        pass
    assert client.call("GET", "ac:migrated:v1") == "1"
    assert migrate.migrate_v1(client) == 1
    assert client.call("XLEN", "ac:chat") == 2
