"""`agent-coord service install|uninstall [--supervisor]`: the sync service on its own, outside `init` (R27),
or with --supervisor the supervisor's service.

install runs the same gate as init (R25): every configured peer is probed exactly the way the service will
connect (the configured sync_command, no ssh-agent); the service is installed and started only if all pass,
else nothing is written and the failing peers are named. Nothing is asked: no ssh-copy-id, no keys made.
uninstall stops and removes the service file. The kind is this platform's (systemd on Linux, launchd on macOS).

--supervisor installs `agent-coord supervise` instead, only if it could start: supervisor.toml loads, it has a
way to alert, and no supervisor already runs on this machine (a second one would only restart in a loop).
"""
import argparse
import subprocess
import sys

from agent_coord import config, init_peers, init_ssh, service
from agent_coord.i18n import t
from agent_coord.init_ui import Ui
from agent_coord.supervisor import files as sup_files
from agent_coord.supervisor import loop as sup_loop
from agent_coord.supervisor import settings as sup_settings
from agent_coord.sync_cli import refused_redis_hub, valid_peer


def _never(_question):
    raise EOFError  # no questions here: Ui.ask() reads it as "no", without a hint


def install(runner=subprocess.run, out=print, home=None):
    if refused_redis_hub(config.hub_url()):
        return 1
    peers = [p for p in config.peers() if valid_peer(p)]
    if not peers:
        print(t("svc.no_peers"), file=sys.stderr)
        return 1
    ui = Ui(False, prompt=_never, out=out)
    template = config.sync_command()
    states = init_peers.check_all(ui, argparse.Namespace(copy_id=False), runner, template, peers, home)
    failing = [p for p, s in states.items() if s != "ok"]
    if failing:
        if "agent_only" in states.values() and not init_ssh.uses_key(template, init_ssh.dedicated_key(home)):
            ui.say("init.agent_options")
            ui.say("init.agent_option_b_" + service.default_kind())
        ui.say("svc.blocked", peers=", ".join(failing))
        line = init_peers.dedicated_line(home) if init_ssh.uses_key(template, init_ssh.dedicated_key(home)) else None
        if line:
            ui.say("init.service_blocked_line", line=line)
        return 1
    try:
        ui.say("init.service_installed", path=service.install(home=home, start=True, runner=runner))
    except (service.ServiceError, OSError) as e:
        ui.say("init.service_failed", error=e)
        return 1
    return 0


def supervisor_blocker(config_path=None):
    """Why `supervise` could not run as a service here (a translated text), or None if it can."""
    try:
        cfg = sup_settings.load(config_path)
    except sup_settings.NotConfigured as e:
        return t("sup.not_configured", path=e.path)
    except ValueError as e:
        return str(e)
    if not sup_loop.can_alert(cfg):
        return t("sup.no_desktop" if cfg.alerts_via == "desktop" else "sup.no_telegram")
    lock = sup_files.acquire_lock(sup_loop.lock_path())
    if lock is None:
        return t("svc.supervisor_running")
    sup_files.release_lock(lock)
    return None


def install_supervisor(runner=subprocess.run, out=print, home=None, config_path=None):
    blocker = supervisor_blocker(config_path)
    if blocker:
        print(blocker, file=sys.stderr)
        return 1
    try:
        out(t("svc.supervisor_installed",
              path=service.install(home=home, start=True, runner=runner, which="supervise")))
    except (service.ServiceError, OSError) as e:
        out(t("init.service_failed", error=e))
        return 1
    return 0


def uninstall(runner=subprocess.run, out=print, home=None, which="sync"):
    path = service.uninstall(home=home, runner=runner, which=which)
    out(t("svc.removed", path=path) if path else t("svc.not_installed"))
    return 0


def cmd_service(args, _c):
    if args.action == "uninstall":
        return uninstall(which="supervise" if args.supervisor else "sync")
    return install_supervisor() if args.supervisor else install()


def register(sub):
    p = sub.add_parser("service", help="install (after checking every peer) or uninstall the sync service; "
                                       "--supervisor: the supervisor's service")
    p.add_argument("action", choices=["install", "uninstall"])
    p.add_argument("--supervisor", action="store_true", help="the `agent-coord supervise` service instead")
    p.set_defaults(func=cmd_service, own_hubs=True)
