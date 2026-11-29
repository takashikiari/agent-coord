from agent_coord.streams import id_gt, parse_entries


def test_parse_entries():
    raw = [["1-0", ["a", "1", "b", "x"]], ["2-5", ["a", "2"]]]
    assert parse_entries(raw) == [{"id": "1-0", "a": "1", "b": "x"}, {"id": "2-5", "a": "2"}]


def test_parse_none():
    assert parse_entries(None) == []


def test_id_gt_numeric_not_lexical():
    assert id_gt("10-0", "9-0")
    assert id_gt("5-10", "5-9")
    assert not id_gt("5-1", "5-1")
    assert not id_gt("4-99", "5-0")
