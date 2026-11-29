"""`agent-coord init`: the local hub, the peers and their SSH link, config.toml, the sync service, then doctor.

Idempotent: an existing config keeps its url (never replaced silently) and gains new peers; a hub is opened,
never deleted. Every action outside agent-coord's own files (ssh-keygen, ssh-copy-id, the user service) is
asked first; with --yes it only runs if its own flag was given, else it is skipped with a hint. URLs are only
ever printed without their password (safe_url).
"""
import subprocess
import sys

from agent_coord import config, doctor, init_config, init_peers, service
from agent_coord.i18n import t
from agent_coord.init_ui import Ui
from agent_coord.sqlite_hub import DEFAULT_URL
from agent_coord.sync_cli import refused_redis_hub, valid_peer
from agent_coord.urls import safe_url


def _peers(ui, args, known):
    """(peers for config.toml, peers to check): config's own (bad names kept in the file but skipped) + new."""
    usable = [p for p in known if valid_peer(p)]
    for bad in (p for p in known if not valid_peer(p)):
        ui.say("init.bad_known_peer", peer=bad)
    asked = list(args.peer or [])
    if not asked and usable:
        ui.say("init.peers_known", peers=", ".join(usable))
    if not asked and not known:
        asked = ui.line("init.ask_peers").split()
    bad = [p for p in asked if not valid_peer(p)]
    if bad:
        raise ValueError(t("init.bad_peer", peer=bad[0]))
    new = [p for p in dict.fromkeys(asked) if p not in known]
    return known + new, usable + new


def _service(ui, args, runner, home, failing, line, url):
    if refused_redis_hub(url):  # R33d: a kept Redis url gets no sync service
        return
    path = service.installed(home=home)
    if failing:  # R25: never start a service that cannot sync with some peer
        ui.say("init.service_blocked", peers=", ".join(failing))
        if line:
            ui.say("init.service_blocked_line", line=line)
        if path:
            ui.say("init.service_present", path=path)
        return
    if path:
        ui.say("init.service_present", path=path)
        return
    if not ui.ask("init.ask_service", args.service, "--service", kind=service.default_kind()):
        return
    try:
        ui.say("init.service_installed", path=service.install(home=home, start=True, runner=runner))
    except (service.ServiceError, OSError) as e:
        ui.say("init.service_failed", error=e)


def _hub(ui, url):
    c = config.connect(url)
    try:
        c.call("PING")
    finally:
        c.close()
    ui.say("init.hub_ready", url=safe_url(url))


def _config(ui, cfg_path, existing, url, peers):
    changes = {k: v for k, v in (("url", url), ("peers", peers)) if v != existing.get(k, [] if k == "peers" else None)}
    if changes and init_config.write(cfg_path, changes):
        ui.say("init.config_written", path=cfg_path)
    else:
        ui.say("init.config_same", path=cfg_path)
    if config.hub_url() != url:
        ui.say("init.env_overrides", url=safe_url(config.hub_url()))


def run(args, runner=subprocess.run, prompt=input, out=print, home=None):
    ui = Ui(args.yes, prompt, out)
    cfg_path = config.DEFAULT_CONFIG
    existing = config._load(cfg_path)  # a broken config.toml stops init here, before anything is written
    known = config.peers(cfg_path)
    url = existing.get("url")
    if url:
        ui.say("init.url_kept", url=safe_url(url), path=cfg_path)
    url = url or DEFAULT_URL
    _hub(ui, url)
    peers, checked = _peers(ui, args, known)
    _config(ui, cfg_path, existing, url, peers)
    if not checked:
        ui.say("init.no_peers")
    else:
        failing, line = init_peers.setup(ui, args, runner, cfg_path, existing, checked, home)
        _service(ui, args, runner, home, failing, line, url)
    ui.say("init.doctor")
    c = config.connect(url)
    try:
        return doctor.cmd_doctor(args, c)
    finally:
        c.close()


def cmd_init(args, _c):
    try:
        return run(args)
    except init_config.ConfigEditError as e:
        print(t("init.config_edit", error=e, path=config.DEFAULT_CONFIG), file=sys.stderr)
        return 1


def register(sub):
    p = sub.add_parser("init", help="set up this machine: local hub, peers and their SSH link, sync service")
    p.add_argument("--yes", action="store_true", help="accept the defaults for agent-coord's own files")
    p.add_argument("--peer", action="append", help="another machine to sync with (SSH host name); repeatable")
    p.add_argument("--keygen", action="store_true", help="create ~/.ssh/id_ed25519 if there is no key")
    p.add_argument("--copy-id", action="store_true", help="run ssh-copy-id for a peer that refuses the key")
    p.add_argument("--dedicated-key", action="store_true", help="create the agent-coord key (no ssh-agent needed)")
    p.add_argument("--service", action="store_true", help="install and start the sync service")
    p.set_defaults(func=cmd_init, own_hubs=True)
