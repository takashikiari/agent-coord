"""Supervisor configuration: Telegram token/chat (env, supervisor.toml, or the files of a bot named by bot_dir) and
thresholds.

The supervisor is optional and off unless configured: without its config file `supervise` does not start.
"""
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path.home() / ".config" / "agent-coord" / "supervisor.toml"


class NotConfigured(ValueError):
    """No supervisor config file: the supervisor is off."""

    def __init__(self, path):
        super().__init__(str(path))
        self.path = path


@dataclass
class Settings:
    token: str = field(default="", repr=False)
    chat_id: str = ""
    interval: int = 60
    hub_down_after: int = 2
    waiting_minutes: int = 30
    alert_on_lost: bool = True
    forward_messages: bool = True     # False: the bot's own poller reads the channel, the supervisor doesn't
    alerts_via: str = "telegram"      # "channel": to the bot on the channel (Telegram fallback); "desktop": notifications
    project: str = "supervisor"       # the project part of the supervisor's identity: <host>/<project>/superv
    bot_process: str = ""             # `python3 -m <bot_process>` = the bot is running (for alerts_via="channel")


def read_env_value(path, key):
    try:
        lines = Path(path).expanduser().read_text(errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        if s.startswith("export "):
            s = s[len("export "):].lstrip()
        k, _, v = s.partition("=")
        if k.strip() != key:
            continue
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        elif quoted := re.match(r"""(["'])(.*?)\1\s+#""", v):  # quoted value, then a comment
            v = quoted.group(2)
        elif v[:1] not in "\"'":  # unquoted: a whitespace-led # starts a comment
            v = re.split(r"\s#", v, maxsplit=1)[0].rstrip()
        return v
    return ""


def _table(data, key):
    value = data.get(key, {})
    return value if isinstance(value, dict) else {}


def read_toml_value(path, dotted):
    """The value at a dotted key ("a.b.c") of a TOML file, as text; "" when the file or the key is missing."""
    try:
        with open(Path(path).expanduser(), "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return ""
    *tables, key = dotted.split(".")
    for name in tables:
        data = _table(data, name)
    return str(data.get(key, "") or "")


def _bad(p, detail):
    return ValueError(f"invalid supervisor config {p}: {detail}")


_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


def _str(cfg, p, key, default):
    v = cfg.get(key, default)
    if not isinstance(v, str):
        raise _bad(p, f"{key} must be a string")
    return v


def _path(cfg, p, key, default):
    v = _str(cfg, p, key, default)
    return Path(v).expanduser() if v else None


def _int(cfg, key, default, p, minimum=1):
    v = cfg.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise _bad(p, f"{key} must be an integer >= {minimum}")
    return v


def _read_config(p):
    if not p.is_file():
        return {}
    try:
        with p.open("rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise _bad(p, str(e)) from e


def load(path=None, env=None):
    env = os.environ if env is None else env
    p = Path(path) if path else DEFAULT_PATH
    if not p.is_file():
        raise NotConfigured(p)
    cfg = _read_config(p)
    bot = _path(cfg, p, "bot_dir", "")  # no default: nobody's bot files are read unless named here
    token_file = _str(cfg, p, "token_file", ".env")
    token_key = _str(cfg, p, "token_key", "TELEGRAM_BOT_TOKEN")
    chat_file = _str(cfg, p, "chat_file", "")
    chat_key = _str(cfg, p, "chat_key", "admin_chat_id")
    project = _str(cfg, p, "project", "supervisor")
    if not _NAME.fullmatch(project):
        raise _bad(p, "project must be lowercase letters, digits, '.', '_' or '-'")
    lost = cfg.get("alert_on_lost", True)
    if not isinstance(lost, bool):
        raise _bad(p, "alert_on_lost must be true or false")
    forward = cfg.get("forward_messages", True)
    if not isinstance(forward, bool):
        raise _bad(p, "forward_messages must be true or false")
    via = cfg.get("alerts_via", "telegram")
    if via not in ("telegram", "channel", "desktop"):
        raise _bad(p, 'alerts_via must be "telegram", "channel" or "desktop"')
    token = env.get("AGENT_COORD_TELEGRAM_TOKEN") or (read_env_value(bot / token_file, token_key) if bot else "")
    chat_id = (env.get("AGENT_COORD_ALERT_CHAT_ID") or str(cfg.get("alert_chat_id", "") or "")
               or (read_toml_value(bot / chat_file, chat_key) if bot and chat_file else ""))
    return Settings(
        token=token,
        chat_id=chat_id,
        interval=_int(cfg, "interval_seconds", 60, p),
        hub_down_after=_int(cfg, "hub_down_after_checks", 2, p),
        waiting_minutes=_int(cfg, "waiting_alert_minutes", 30, p),
        alert_on_lost=lost,
        forward_messages=forward,
        alerts_via=via,
        project=project,
        bot_process=_str(cfg, p, "bot_process", ""),
    )
