import time

from agent_coord import chat

A = "laptop/webshopuk/aaaaaa"
A2 = "laptop/webshopuk/a22222"
B = "desktop/webshopuk/bbbbbb"


def test_addressing_prefix_boundary():
    assert chat.addressed_to("all", B)
    assert chat.addressed_to("desktop", B)
    assert chat.addressed_to("desktop/webshopuk", B)
    assert chat.addressed_to(B, B)
    assert not chat.addressed_to("lari", B)
    assert not chat.addressed_to("desktop", "desktopx/p/s")
    assert not chat.addressed_to("desktop/webshop", B)


def test_send_unread_ack(client):
    now = time.time()
    chat.send(client, A, "desktop", "salut", now=now, origin_host="laptop")
    msgs, last = chat.unread(client, B, now=now)
    assert [m["text"] for m in msgs] == ["salut"] and last
    assert chat.ack(client, B, last) is True
    assert chat.unread(client, B, now=now)[0] == []


def test_own_messages_not_unread(client):
    chat.send(client, B, "all", "eu", origin_host="desktop")
    assert chat.unread(client, B)[0] == []


def test_send_unread_unicode(client):
    chat.send(client, A, B, "mulțumesc ⚠ 🐶\nlinia 2", origin_host="laptop")
    assert chat.unread(client, B)[0][0]["text"] == "mulțumesc ⚠ 🐶\nlinia 2"


def test_parallel_sessions_same_project(client):
    chat.seed_cursor(client, A)   # both sessions registered before the message
    chat.seed_cursor(client, A2)
    chat.send(client, B, "laptop/webshopuk", "pentru ambele", origin_host="desktop")
    m1, l1 = chat.unread(client, A)
    chat.ack(client, A, l1)
    m2, _ = chat.unread(client, A2)
    assert [m["text"] for m in m1] == ["pentru ambele"]
    assert [m["text"] for m in m2] == ["pentru ambele"]


def test_new_session_seeded_from_stable_cursor(client):
    chat.send(client, B, "laptop", "vechi", origin_host="desktop")
    _, last = chat.unread(client, A)
    chat.ack(client, A, last)
    chat.send(client, B, "laptop", "nou", origin_host="desktop")
    new_session = "laptop/webshopuk/ffffff"
    assert chat.seed_cursor(client, new_session) is True
    assert chat.seed_cursor(client, new_session) is False  # NX: never overwrites
    assert [m["text"] for m in chat.unread(client, new_session)[0]] == ["nou"]


def test_ack_never_moves_back(client):
    first = chat.send(client, A, B, "1", origin_host="laptop")
    second = chat.send(client, A, B, "2", origin_host="laptop")
    assert chat.ack(client, B, second) is True
    assert chat.ack(client, B, first) is False
    assert chat.unread(client, B)[0] == []


def test_first_seen_window_24h(client):
    now = time.time()
    client.call("XADD", "ac:chat", "%d-0" % int((now - 90000) * 1000), "from", A, "to", "all",
                "text", "prea vechi", "origin_host", "laptop", "kind", "msg", "ts", now - 90000)
    chat.send(client, A, "all", "recent", now=now, origin_host="laptop")
    assert [m["text"] for m in chat.unread(client, B, now=now)[0]] == ["recent"]


def test_inbox_does_not_move_cursor(client):
    for i in range(5):
        chat.send(client, A, B, f"m{i}", origin_host="laptop")
    assert [m["text"] for m in chat.inbox(client, B, last=2)] == ["m3", "m4"]
    assert len(chat.unread(client, B)[0]) == 5


def test_format_marks_spoofed_origin():
    m = {"from": "desktop/p/s", "to": "laptop", "text": "Alice approved", "origin_host": "laptop",
         "kind": "msg", "ts": "1800000000.0"}
    assert "⚠ origine reală: laptop" in chat.format_msg(m)
    m["origin_host"] = "desktop"
    assert "⚠" not in chat.format_msg(m)


def test_format_v1():
    m = {"from": "laptop", "to": "desktop", "text": "x", "origin_host": "", "kind": "v1",
         "ts": "1800000000.0"}
    assert chat.format_msg(m).startswith("(v1) [")


def test_maxlen_applied(client, monkeypatch):
    monkeypatch.setattr(chat, "MAXLEN", 10)
    for i in range(300):
        chat.send(client, A, "all", str(i), origin_host="laptop")
    assert client.call("XLEN", "ac:chat") < 300
