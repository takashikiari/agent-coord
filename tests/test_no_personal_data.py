"""No personal data in what ships: code, hooks, skills, plugin metadata, README, LICENSE, docs and tests.

Two layers:
- generic patterns (home paths, chat ids, bot tokens, e-mail addresses) over everything that ships except tests/,
  whose fixtures use fake ones on purpose;
- the author's own private words (names of people, machines, projects) over everything that ships, tests/
  included. They are never written in the repo: they come from AGENT_COORD_PRIVATE_WORDS (comma-separated) or
  from ~/.config/agent-coord/private-words.txt (one per line), so a public checkout without them skips that part.

docs/superpowers/ holds the internal design docs, dropped from the public repo when it is published."""
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = ("agent_coord", "hooks", "skills", ".claude-plugin", "bin", "docs", "README.md", "LICENSE", "tests")
INTERNAL = ("docs", "superpowers")  # design docs, not published
FIXTURES = ("tests",)  # fake secrets on purpose: only the private words are checked here
GENERIC = re.compile(
    r"/home/\w|/Users/\w"                      # personal home paths
    r"|-100\d{6,}|(?<![\w.])\d{9,}(?![\w.])"   # Telegram chat ids (and other long numeric ids)
    r"|\b\d{8,10}:[\w-]{30,}"                 # Telegram bot tokens
    r"|(?<![\w.+-])(?!noreply@)[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}",  # e-mail addresses (noreply@ ones are generic)
    re.IGNORECASE)
WORDS_FILE = Path.home() / ".config" / "agent-coord" / "private-words.txt"


def private_words(env=None, path=None):
    env = os.environ if env is None else env
    raw = env.get("AGENT_COORD_PRIVATE_WORDS", "")
    words = [w for w in (x.strip() for x in raw.split(",")) if w]
    p = WORDS_FILE if path is None else path
    if not words and p.is_file():
        words = [w.strip() for w in p.read_text(encoding="utf-8").splitlines() if w.strip() and not w.startswith("#")]
    return words


def words_pattern(words):
    return re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE) if words else None


def _files():
    for top in SHIPPED:
        root = ROOT / top
        for path in [root] if root.is_file() else root.rglob("*"):
            rel = path.relative_to(ROOT).parts
            if path.is_file() and "__pycache__" not in rel and path.suffix != ".pyc" and rel[:2] != INTERNAL:
                yield path


def _scan(pattern, skip=()):
    hits = []
    for path in _files():
        rel = path.relative_to(ROOT)
        if rel.parts[0] in skip:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for m in pattern.finditer(line):
                hits.append(f"{rel.as_posix()}:{n}: {m.group(0)!r} in {line.strip()[:120]}")
    return hits


def test_shipped_files_carry_no_generic_personal_data():
    hits = _scan(GENERIC, skip=FIXTURES)
    assert not hits, "\n".join(hits)


def test_shipped_files_carry_none_of_the_private_words():
    pattern = words_pattern(private_words())
    if pattern is None:
        pytest.skip("no private words configured (AGENT_COORD_PRIVATE_WORDS or ~/.config/agent-coord/private-words.txt)")
    hits = _scan(pattern)
    assert not hits, "\n".join(hits)


def test_the_generic_patterns_catch_what_they_are_for():
    for bad in ("/home/someone/x", "chat -1001234567890", "ana.pop@example.com",
                "123456789:AAEhBP0av18lnBm4GhVqXQ8fJxL2k3j4kLm"):
        assert GENERIC.search(bad), bad
    for fine in ("noreply@anthropic.com", "user@host", "ssh-ed25519 AAAAC3Nz agent-coord", "1764000000.5"):
        assert not GENERIC.search(fine), fine


def test_private_words_come_from_env_or_file(tmp_path):
    f = tmp_path / "w.txt"
    f.write_text("# my names\nAlice\n\nmybox\n")
    assert private_words(env={}, path=f) == ["Alice", "mybox"]
    assert private_words(env={"AGENT_COORD_PRIVATE_WORDS": "x, y"}, path=f) == ["x", "y"]
    assert private_words(env={}, path=tmp_path / "none.txt") == []
    p = words_pattern(["Alice", "a.b"])
    assert p.search("by ALICE") and not p.search("axb") and words_pattern([]) is None


def test_the_scan_sees_the_shipped_dirs():
    names = {p.relative_to(ROOT).parts[0] for p in _files()}
    assert {"agent_coord", "hooks", "skills", ".claude-plugin", "README.md", "LICENSE", "tests"} <= names
    assert not any(p.relative_to(ROOT).parts[:2] == INTERNAL for p in _files())  # the internal docs are skipped


def test_files_under_docs_outside_the_internal_folder_are_scanned(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    (tmp_path / "docs" / "superpowers").mkdir(parents=True)
    (tmp_path / "docs" / "superpowers" / "spec.md").write_text("internal")
    (tmp_path / "docs" / "guide.md").write_text("public")
    (tmp_path / "README.md").write_text("readme")
    assert sorted(p.relative_to(tmp_path).as_posix() for p in _files()) == ["README.md", "docs/guide.md"]
