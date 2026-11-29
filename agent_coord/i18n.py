"""User-facing texts in the user's language (R22): AGENT_COORD_LANG, else config.toml `lang`, else the system's
language (LANGUAGE, then the first of LC_ALL / LC_MESSAGES / LANG that is set), else English.

Each language is one JSON file in locales/ (key -> str.format template). A key missing from a language falls back
to English; a key missing from English is a bug (KeyError). Texts never fail on a broken config: they fall back to
English instead.
"""
import json
import os
from functools import lru_cache
from pathlib import Path

from agent_coord import config

LOCALES = Path(__file__).resolve().parent / "locales"
DEFAULT = "en"


@lru_cache(maxsize=1)
def available():
    return tuple(sorted(p.stem for p in LOCALES.glob("*.json")))


@lru_cache(maxsize=None)
def table(lang):
    if lang not in available():
        return {}
    return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def _lang_in(path, stamp):
    """config.toml's `lang`, parsed once per (file, version) in this process."""
    try:
        value = config._load(path).get("lang")
    except (OSError, ValueError, UnicodeDecodeError):
        return ""
    return value if isinstance(value, str) else ""


def _config_lang():
    path = config.DEFAULT_CONFIG
    try:
        st = path.stat()
    except OSError:
        return ""
    return _lang_in(str(path), (st.st_mtime_ns, st.st_size, st.st_ino))


def _base(locale):
    """"ro_RO.UTF-8@euro" -> "ro"; "" for C/POSIX or an empty value (no language)."""
    name = locale.split(".", 1)[0].split("@", 1)[0].strip()
    if name in ("", "C", "POSIX"):
        return ""
    return name.split("_", 1)[0].split("-", 1)[0].lower()


def system_lang(env=None):
    """The system's language if we have it, else "". LANGUAGE is GNU's list of preferences (the first we have
    wins); otherwise the first of LC_ALL, LC_MESSAGES, LANG that is set decides, as in POSIX."""
    env = os.environ if env is None else env
    for item in (env.get("LANGUAGE") or "").split(":"):
        if _base(item) in available():
            return _base(item)
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if env.get(var):
            base = _base(env[var])
            return base if base in available() else ""
    return ""


def lang(env=None):
    """The language in use: a known locale name, else English. The config is read only without the env var, the
    system's language only without either."""
    env = os.environ if env is None else env
    chosen = env.get("AGENT_COORD_LANG")
    if chosen in available():
        return chosen
    chosen = _config_lang()
    if chosen in available():
        return chosen
    return system_lang(env) or DEFAULT


def t(key, /, **kw):
    text = table(lang()).get(key)
    if text is None:
        text = table(DEFAULT)[key]
    return text.format(**kw)
