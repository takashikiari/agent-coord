"""Helpers for Redis Streams replies."""


def parse_entries(raw):
    out = []
    for entry_id, flat in raw or []:
        item = {"id": entry_id}
        item.update((k, v) for k, v in zip(flat[0::2], flat[1::2]) if k != "id")  # a field never hides the id
        out.append(item)
    return out


def id_key(stream_id):
    ms, _, seq = stream_id.partition("-")
    return int(ms), int(seq or 0)


def id_gt(a, b):
    return id_key(a) > id_key(b)
