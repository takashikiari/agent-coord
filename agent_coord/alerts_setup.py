"""Set up the supervisor's alerts without editing files: check a Telegram bot token, find the user's chat, write
the token file and supervisor.toml, send a test, switch to desktop notifications, stop the alerts.

Used by the dashboard's Settings page. Network calls go only to api.telegram.org, through an injectable opener
(tests never reach the network). The token is never printed, logged or put in supervisor.toml: it lives in
~/.config/agent-coord/telegram.env (mode 600), which supervisor.toml names through bot_dir + token_file."""
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from agent_coord import init_config, service
from agent_coord.supervisor import desktop, files, loop, settings, telegram

API = "https://api.telegram.org/bot{token}/{method}"
TOKEN = re.compile(r"\d{5,12}:[A-Za-z0-9_-]{30,}")
TOKEN_FILE = "telegram.env"


class SetupError(Exception):
    """Something the user can fix; the message is a text key of the locale files, kept in .key."""

    def __init__(self, key, **kw):
        super().__init__(key)
        self.key, self.kw = key, kw


def config_dir(home=None):
    return (Path(home) if home else Path.home()) / ".config" / "agent-coord"


def _call(token, method, opener, timeout=10):
    try:
        with opener(urllib.request.Request(API.format(token=token, method=method)), timeout=timeout) as resp:
            data = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 404):
            raise SetupError("set.err_token_rejected") from None
        raise SetupError("set.err_network") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise SetupError("set.err_network") from None
    if not isinstance(data, dict) or not data.get("ok"):
        raise SetupError("set.err_token_rejected")
    return data.get("result")


def check_token(token, opener=urllib.request.urlopen):
    """The bot's @username if Telegram accepts the token; SetupError otherwise."""
    token = token.strip()
    if not TOKEN.fullmatch(token):
        raise SetupError("set.err_token_shape")
    me = _call(token, "getMe", opener)
    return (me or {}).get("username") or "?"


def find_chat(token, opener=urllib.request.urlopen):
    """(chat id, a name to show) of the newest private chat that wrote to the bot; SetupError if none yet."""
    for update in reversed(_call(token, "getUpdates", opener) or []):
        msg = update.get("message") or update.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and chat.get("id") is not None:
            name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username")
            return str(chat["id"]), name or str(chat["id"])
    raise SetupError("set.err_no_chat")


def send_test(token, chat_id, text, opener=urllib.request.urlopen):
    return telegram.send(token, chat_id, text, opener=opener)


def _write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_telegram(token, chat_id, home=None, path=None):
    """Write the token file (600) and point supervisor.toml at it; other keys of the file are kept."""
    folder = config_dir(home)
    _write_private(folder / TOKEN_FILE, f"TELEGRAM_BOT_TOKEN={token.strip()}\n")
    init_config.write(Path(path) if path else settings.DEFAULT_PATH,
                      {"alerts_via": "telegram", "alert_chat_id": str(chat_id), "bot_dir": str(folder),
                       "token_file": TOKEN_FILE, "token_key": "TELEGRAM_BOT_TOKEN"})


def save_desktop(path=None):
    init_config.write(Path(path) if path else settings.DEFAULT_PATH, {"alerts_via": "desktop"})


def desktop_available():
    return desktop.available()


def desktop_test(text):
    return desktop.send(text)


def status(path=None, home=None):
    """{"configured", "via", "running", "service"}: what the Settings page shows; never raises."""
    out = {"configured": False, "via": "", "running": False, "service": bool(service.installed(home=home,
                                                                                               which="supervise"))}
    try:
        cfg = settings.load(path)
        out.update(configured=loop.can_alert(cfg), via=cfg.alerts_via)
    except (settings.NotConfigured, ValueError, OSError):
        pass
    try:
        lock = files.acquire_lock(loop.lock_path())
    except OSError:
        lock = None
    if lock is None:
        out["running"] = True
    else:
        files.release_lock(lock)
    return out


def start_service(home=None, runner=None):
    """Install and start the supervisor's user service; the reason text key if it can't."""
    from agent_coord import service_cli
    blocker = service_cli.supervisor_blocker()
    if blocker:
        return blocker
    kw = {"runner": runner} if runner else {}
    try:
        service.install(home=home, start=True, which="supervise", **kw)
    except (service.ServiceError, OSError) as e:
        return str(e)
    return None


def stop_service(home=None, runner=None):
    kw = {"runner": runner} if runner else {}
    return service.uninstall(home=home, which="supervise", **kw)
