"""init's config.toml edits keep everything else in the file, or refuse."""
import os
import tomllib

import pytest

from agent_coord import init_config


def test_insert_before_first_table_and_keep_comments():
    text = '# hello\nlang = "ro"\n\n[extra]\nx = 1\n'
    out = init_config.set_keys(text, {"url": "sqlite:///~/h.db", "peers": ["a", "b"]})
    assert out.startswith('# hello\nlang = "ro"\n')
    assert tomllib.loads(out) == {"lang": "ro", "url": "sqlite:///~/h.db", "peers": ["a", "b"], "extra": {"x": 1}}


def test_replace_in_place():
    out = init_config.set_keys('peers = ["a"]  # mine\nurl = "x"\n', {"peers": ["a", "b"]})
    assert out == 'peers = ["a", "b"]\nurl = "x"\n'


def test_multi_line_value_is_refused():
    with pytest.raises(init_config.ConfigEditError):
        init_config.set_keys('peers = [\n  "a",\n]\n', {"peers": ["a", "b"]})


def test_invalid_toml_is_refused():
    with pytest.raises(init_config.ConfigEditError):
        init_config.set_keys("url = [", {"url": "x"})


def test_quotes_and_unicode_round_trip():
    value = 'sqlite:///~/dir "q" \\ ăș'
    assert tomllib.loads(init_config.set_keys("", {"url": value}))["url"] == value


def test_write_creates_then_reports_no_change(tmp_path):
    path = tmp_path / "a" / "config.toml"
    assert init_config.write(path, {"url": "x"}) is True
    assert init_config.write(path, {"url": "x"}) is False
    assert oct(os.stat(path).st_mode & 0o777) == "0o644"
    assert list(path.parent.iterdir()) == [path]  # no temp file left behind


def test_write_goes_through_a_symlink(tmp_path):
    target = tmp_path / "dotfiles" / "agent-coord.toml"
    target.parent.mkdir()
    target.write_text('lang = "en"\n')
    link = tmp_path / "config.toml"
    link.symlink_to(target)
    assert init_config.write(link, {"url": "x"}) is True
    assert link.is_symlink() and tomllib.loads(target.read_text()) == {"lang": "en", "url": "x"}
