"""`init`'s peer checks: an SSH key, then every peer probed exactly the way the sync service will connect.

The probe is the configured sync_command with `--version` in place of `sync-serve`, run without SSH_AUTH_SOCK
(the service has no ssh-agent: R20). If a peer only works through the agent, init offers the dedicated key
(option A). That key changes the ONE global sync_command, so every peer then needs its authorized_keys line
and every peer is probed again through it (R25). The caller installs the service only if no peer fails.
"""
import os

from agent_coord import config, init_config, init_ssh, service


def ensure_key(ui, args, runner, home):
    key = init_ssh.find_key(home)
    if key:
        ui.say("init.key_found", key=key)
        return
    ui.say("init.no_key", dir=init_ssh.ssh_dir(home))
    if not ui.ask("init.ask_keygen", args.keygen, "--keygen"):
        return
    path = init_ssh.ssh_dir(home) / "id_ed25519"
    if path.exists() or path.with_name(path.name + ".pub").exists():
        ui.say("init.key_exists", key=path)  # never overwrite a key, even a half-made one
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    argv = ["ssh-keygen", "-t", "ed25519", "-f", str(path)]
    if ui.yes:  # nobody to type a passphrase: say so before making the key
        ui.say("init.key_no_passphrase", key=path)
        argv += ["-N", ""]
    runner(argv, check=False)  # interactive: ssh-keygen asks for the passphrase itself


def probe(runner, template, peer, agent=True):
    """(state, version, stderr): "ok", "agent_only" or the i18n key of what is missing. agent=False: never
    retry through ssh-agent (the dedicated key: IdentitiesOnly, the agent cannot help)."""
    argv = init_ssh.probe_argv(template, peer)
    ok, code, out, err = init_ssh.probe(runner, argv, init_ssh.service_env())
    if ok and not init_ssh.version_only(out):  # it connects, but extra output would break every sync round
        return "init.why_noise", "", init_ssh.noise(out)
    if ok:
        return "ok", out, ""
    if agent and os.environ.get("SSH_AUTH_SOCK") and init_ssh.probe(runner, argv, dict(os.environ))[0]:
        return "agent_only", "", err
    return init_ssh.diagnose(code, err), "", err


def check(ui, args, runner, template, peer, dedicated):
    state, out, err = probe(runner, template, peer, agent=not dedicated)
    if state == "init.why_key" and not dedicated and \
            ui.ask("init.ask_copy_id", args.copy_id, "--copy-id", peer=peer):
        runner(["ssh-copy-id", peer], check=False)  # the peer's password is asked by ssh, once
        state, out, err = probe(runner, template, peer)
    if state == "ok":
        ui.say("init.peer_ok", peer=peer, version=out or "agent-coord")
    elif state == "agent_only":
        ui.say("init.agent_only", peer=peer)
    else:
        ui.say("init.peer_failed", peer=peer, error=err or "?")
        ui.say("init.why_dedicated" if dedicated and state == "init.why_key" else state, peer=peer,
               error=err or "?")
    return state


def check_all(ui, args, runner, template, peers, home):
    dedicated = init_ssh.uses_key(template, init_ssh.dedicated_key(home))
    if dedicated:
        ui.say("init.probe_dedicated", key=init_ssh.dedicated_key(home))
    return {p: check(ui, args, runner, template, p, dedicated) for p in peers}


def dedicated_line(home):
    pub = init_ssh.dedicated_key(home).with_name(init_ssh.DEDICATED + ".pub")
    return init_ssh.authorized_keys_line(pub.read_text(encoding="utf-8")) if pub.is_file() else None


def offer_dedicated(ui, args, runner, cfg_path, existing, home):
    """Option A. Returns the new sync_command if it was set (now or before), else None."""
    key = init_ssh.dedicated_key(home)
    if not key.is_file():
        if not ui.ask("init.ask_dedicated", args.dedicated_key, "--dedicated-key", key=key):
            return None
        key.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        runner(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "agent-coord", "-f", str(key)], check=False)
    if dedicated_line(home) is None:
        ui.say("init.dedicated_missing", key=key)
        return None
    command = init_ssh.dedicated_sync_command(list(config.DEFAULT_SYNC_COMMAND), key)
    if existing.get("sync_command") not in (None, command):
        ui.say("init.sync_command_kept", command=init_config.toml_value(command))
        return None
    if existing.get("sync_command") != command:
        init_config.write(cfg_path, {"sync_command": command})
        ui.say("init.sync_command_set", path=cfg_path)
    return command


def setup(ui, args, runner, cfg_path, existing, peers, home):
    """Check every peer; returns (failing peers, the dedicated key's authorized_keys line or None)."""
    ensure_key(ui, args, runner, home)
    template = config.sync_command(cfg_path)
    states = check_all(ui, args, runner, template, peers, home)
    if "agent_only" in states.values() and not init_ssh.uses_key(template, init_ssh.dedicated_key(home)):
        ui.say("init.agent_options")
        ui.say("init.agent_option_b_" + service.default_kind())
        command = offer_dedicated(ui, args, runner, cfg_path, existing, home)
        if command:
            ui.say("init.dedicated_all_peers", peers=", ".join(peers), line=dedicated_line(home))
            states = check_all(ui, args, runner, command, peers, home)  # the exact command the service runs
            template = command
    line = dedicated_line(home) if init_ssh.uses_key(template, init_ssh.dedicated_key(home)) else None
    return [p for p, s in states.items() if s != "ok"], line
