"""i18n: language choice (R22), fallback to English, and the locale files agree with each other."""
import json
import re
import string
from pathlib import Path

import pytest

from agent_coord import cli, config, i18n

ROOT = Path(__file__).resolve().parent.parent
CODE = [p for d in ("agent_coord", "hooks") for p in (ROOT / d).rglob("*.py")]


def _fields(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def test_locales_are_valid_and_ro_keys_exist_in_en():
    en, ro = i18n.table("en"), i18n.table("ro")
    assert en and ro and set(i18n.available()) >= {"en", "ro"}
    assert set(ro) <= set(en), set(ro) - set(en)
    for key, text in ro.items():
        assert _fields(text) == _fields(en[key]), key


def test_every_key_used_in_code_resolves_in_en_and_ro(monkeypatch):
    used = set()
    for path in CODE:
        used |= set(re.findall(r"""\bt\(\s*["']([\w.]+)["']""", path.read_text(encoding="utf-8")))
    assert len(used) > 50
    en = i18n.table("en")
    assert used <= set(en), used - set(en)
    for lang in ("en", "ro"):
        monkeypatch.setenv("AGENT_COORD_LANG", lang)
        for key in used:
            dummy = {f: 1.0 for f in _fields(en[key])}
            assert i18n.t(key, **dummy)


def test_language_env_then_config_then_english(monkeypatch, tmp_path):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.delenv("AGENT_COORD_LANG")
    assert i18n.lang() == "en"
    cfg.write_text('lang = "ro"\n')
    assert i18n.lang() == "ro"
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    assert i18n.lang() == "en"
    monkeypatch.setenv("AGENT_COORD_LANG", "../../etc/passwd")
    assert i18n.lang() == "ro"  # unknown env value -> config's
    cfg.write_text("lang = [")
    assert i18n.lang() == "en"  # a broken config never breaks a text


def test_missing_key_falls_back_to_english(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_COORD_LANG", "ro")
    assert "pending" in i18n.t("cli.pending_tag", hosts="b")  # English today, so not in ro.json
    with pytest.raises(KeyError):
        i18n.t("no.such.key")


def test_english_is_the_default_for_the_cli(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("AGENT_COORD_LANG")
    monkeypatch.setenv("AGENT_COORD_URL", f"sqlite://{tmp_path}/hub.db")
    assert cli.main(["sessions"]) == 0
    assert capsys.readouterr().out.strip() == "(no active sessions)"


def test_locale_files_are_utf8_json():
    for name in i18n.available():
        json.loads((i18n.LOCALES / f"{name}.json").read_text(encoding="utf-8"))


def test_env_var_short_circuits_the_config(monkeypatch):
    monkeypatch.setenv("AGENT_COORD_LANG", "en")
    monkeypatch.setattr(i18n, "_config_lang", lambda: pytest.fail("config read although the env var is set"))
    assert i18n.lang() == "en"


def test_config_lang_parsed_once_per_file_version(monkeypatch, tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('lang = "ro"\n')
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.delenv("AGENT_COORD_LANG")
    loads = []
    real = config._load
    monkeypatch.setattr(config, "_load", lambda p=None: loads.append(p) or real(p))
    assert [i18n.lang() for _ in range(5)] == ["ro"] * 5 and len(loads) == 1
    cfg.write_text('lang = "en"   \n')  # a new version of the file is read again
    assert i18n.lang() == "en" and len(loads) == 2


def test_every_locale_key_literal_in_code_exists():
    """Keys passed through ui.say/ui.ask/ui.line or returned as values (diagnose) are covered too."""
    en = i18n.table("en")
    prefixes = {k.split(".", 1)[0] for k in en if "." in k}
    found = set()
    for path in CODE:
        for lit in re.findall(r"""["']([a-z]+\.[a-z_.]+)["']""", path.read_text(encoding="utf-8")):
            if lit.split(".", 1)[0] in prefixes:
                found.add(lit)
    assert {"init.ask_keygen", "init.why_key", "init.peer_ok"} <= found
    missing = {k for k in found if k not in en and not k.endswith("_")}
    assert not missing, missing
    for kind in ("systemd", "launchd"):  # built as "init.agent_option_b_" + kind
        assert f"init.agent_option_b_{kind}" in en and f"init.agent_option_b_{kind}" in i18n.table("ro")


@pytest.mark.parametrize("env, want", [
    ({"LANG": "ro_RO.UTF-8"}, "ro"),
    ({"LANG": "en_US.UTF-8"}, "en"),
    ({"LANG": "fr_FR.UTF-8"}, ""),                       # a language we don't have -> English
    ({"LANG": "C.UTF-8"}, ""), ({"LANG": "POSIX"}, ""),  # no language at all
    ({"LC_ALL": "ro_RO", "LANG": "en_US.UTF-8"}, "ro"),  # LC_ALL first, then LC_MESSAGES, then LANG
    ({"LC_MESSAGES": "ro_RO@euro", "LANG": "en_US"}, "ro"),
    ({"LC_ALL": "fr_FR", "LANG": "ro_RO"}, ""),          # the first one set decides, as in POSIX
    ({"LANGUAGE": "fr:ro:en", "LANG": "en_US"}, "ro"),   # GNU's preference list: the first we have
    ({"LANGUAGE": "fr", "LANG": "ro_RO.UTF-8"}, "ro"),   # none of LANGUAGE's -> the POSIX variables
    ({"LANGUAGE": "RO-ro"}, "ro"),
    ({}, ""),
])
def test_system_language(env, want):
    assert i18n.system_lang(env) == want


def test_system_language_comes_after_env_and_config(monkeypatch, tmp_path):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.delenv("AGENT_COORD_LANG")
    monkeypatch.setenv("LANG", "ro_RO.UTF-8")
    assert i18n.lang() == "ro"                 # nothing set: the system's language
    cfg.write_text('lang = "en"\n')
    assert i18n.lang() == "en"                 # config.toml wins over the system
    monkeypatch.setenv("AGENT_COORD_LANG", "ro")
    assert i18n.lang() == "ro"                 # the env var wins over both
    monkeypatch.delenv("AGENT_COORD_LANG")
    cfg.unlink()
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    assert i18n.lang() == "en"                 # a system language we don't have -> English
