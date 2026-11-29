import time

import pytest

from agent_coord.resp import Client, HubUnavailable, Reader, RedisError, encode
from tests.conftest import free_port


def feeder(chunks):
    it = iter(chunks)
    return lambda: next(it, b"")


def test_encode():
    assert encode(("SET", "k", 5)) == b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\n5\r\n"


def test_encode_utf8_length_is_bytes():
    assert encode(("ă",)) == b"*1\r\n$2\r\n\xc4\x83\r\n"


def test_fragmented_bulk():
    assert Reader(feeder([b"$5\r\nhe", b"llo\r", b"\n"])).read() == "hello"


def test_null_int_nested():
    r = Reader(feeder([b"*3\r\n$-1\r\n:7\r\n*-1\r\n"]))
    assert r.read() == [None, 7, None]


def test_simple_string():
    assert Reader(feeder([b"+OK\r\n"])).read() == "OK"


def test_error_reply_returned_as_object():
    v = Reader(feeder([b"-ERR boom\r\n"])).read()
    assert isinstance(v, RedisError) and "boom" in str(v)


def test_closed_mid_reply_raises():
    with pytest.raises(HubUnavailable):
        Reader(feeder([b"$5\r\nhe"])).read()


def test_roundtrip_unicode(client):
    text = "ăîșțâ ⚠ 🐶 multi\nline"
    client.call("SET", "k", text)
    assert client.call("GET", "k") == text


def test_server_error_raises(client):
    with pytest.raises(RedisError):
        client.call("NOPE_NOT_A_COMMAND")


def test_reconnects_after_close(client):
    client.close()
    assert client.call("PING") == "PONG"


def test_unreachable_is_fast():
    c = Client(f"redis://127.0.0.1:{free_port()}/0", timeout=1.0)
    t = time.monotonic()
    with pytest.raises(HubUnavailable):
        c.call("PING")
    assert time.monotonic() - t < 2.5


def test_url_parsing():
    c = Client("redis://:pw@10.0.0.5:6380/2")
    assert (c.host, c.port, c.db, c.password) == ("10.0.0.5", 6380, 2, "pw")
