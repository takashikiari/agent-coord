"""Where supervisor alerts go: onto the agent-coord channel for the bot (it reports them to the user in its own
conversation) or, when that path cannot work, straight to Telegram."""
import os

from agent_coord import chat

HUB_KEYS = (["hub_down"], ["hub_up"])  # the hub itself is the problem: the channel cannot carry these


def bot_running(module, proc="/proc"):
    """True if a `python3 -m <module>` process (the bot) exists; False when no module is configured."""
    if not module:
        return False
    want = module.encode()
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, "cmdline"), "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        if b"-m" in argv and want in argv:
            return True
    return False


def watchdog_id(me):
    """<host>/<project>/watchdog, next to the supervisor's own identity <host>/<project>/superv."""
    host, project = me.split("/")[:2]
    return f"{host}/{project}/watchdog"


def deliver(c, cfg, notify, me, alert, hub_ok, bot_up=None, dry_run=False):
    """Deliver one alert; True only if it was handed off successfully (so it can be marked sent)."""
    if (cfg.alerts_via == "channel" and not dry_run and hub_ok
            and alert["key"] not in HUB_KEYS):
        if bot_running(cfg.bot_process) if bot_up is None else bot_up:
            try:
                chat.send(c, watchdog_id(me), me, alert["text"], kind="system")
                return True
            except Exception:  # noqa: BLE001 - fall back to Telegram rather than lose the alert
                pass
    return bool(notify(alert["text"]))
