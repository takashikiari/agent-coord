"""SSH checks for `init`: is there a key, does `ssh <peer> agent-coord --version` work the way the sync service
will run it (no ssh-agent: R20), and if not, what exactly is missing. Every subprocess goes through `runner`."""
import os
import re
import subprocess
from pathlib import Path

from agent_coord.sync_cli import command_for

KEY_NAMES = ("id_ed25519", "id_ecdsa", "id_rsa", "id_ed25519_sk", "id_ecdsa_sk")
DEDICATED = "agent_coord_ed25519"
PROBE_TIMEOUT = 30
VERSION_LINE = re.compile(r"agent-coord [^\s]+")
NOISE_SHOWN = 200


def ssh_dir(home=None):
    return (Path(home) if home else Path.home()) / ".ssh"


def find_key(home=None):
    """The first usual private key in ~/.ssh, or None."""
    return next((p for p in (ssh_dir(home) / n for n in KEY_NAMES) if p.is_file()), None)


def dedicated_key(home=None):
    return ssh_dir(home) / DEDICATED


def probe_argv(template, peer):
    """The sync command for `peer`, asking `--version` instead of `sync-serve`: same ssh options, same remote
    agent-coord. A custom template that does not end in sync-serve gets the plain default probe."""
    argv = command_for(template, peer)
    if argv and argv[-1] == "sync-serve":
        return argv[:-1] + ["--version"]
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", peer, "agent-coord", "--version"]


def service_env(env=None):
    """The environment the sync service has: no ssh-agent socket (systemd/launchd user services lack it)."""
    env = dict(os.environ if env is None else env)
    env.pop("SSH_AUTH_SOCK", None)
    env.pop("SSH_AGENT_PID", None)
    return env


def probe(runner, argv, env):
    """(ok, returncode, stdout, stderr); a missing ssh or a timeout is a failure, never an exception."""
    try:
        done = runner(argv, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                      timeout=PROBE_TIMEOUT, check=False)
    except FileNotFoundError as e:
        return False, 127, "", f"{e.filename or argv[0]}: not found (local)"
    except subprocess.TimeoutExpired:
        return False, 255, "", "Connection timed out"
    out = (done.stdout or "").removesuffix("\n").removesuffix("\r")  # only the line end: noise must show (R33f)
    return done.returncode == 0, done.returncode, out, (done.stderr or "").strip()


def noise(stdout):
    """What the peer printed, as one short line for the diagnosis."""
    text = stdout if len(stdout) <= NOISE_SHOWN else stdout[:NOISE_SHOWN] + "…"
    return "stdout was " + repr(text)


def version_only(stdout):
    """True when stdout is exactly one `agent-coord <version>` line. Sync speaks on that same stdout, so any other
    output (an echo in a non-interactive ~/.bashrc, a banner) would break every sync round (R33f)."""
    return VERSION_LINE.fullmatch(stdout) is not None


def diagnose(code, stderr):
    """The i18n key that says what is missing for a failed probe."""
    err = stderr.lower()
    if "(local)" in err:
        return "init.why_no_ssh"
    if "permission denied" in err or "too many authentication failures" in err:
        return "init.why_key"
    if "could not resolve hostname" in err or "name or service not known" in err:
        return "init.why_name"
    if "host key verification failed" in err:
        return "init.why_hostkey"
    if "sync-serve" in err:  # a forced command ran sync-serve, but that agent-coord does not answer --version
        return "init.why_forced_old"
    if code == 127 or "command not found" in err or "not found" in err:
        return "init.why_not_installed"
    if any(s in err for s in ("connection refused", "timed out", "no route to host", "network is unreachable",
                              "connection closed", "connection reset")):
        return "init.why_unreachable"
    return "init.why_other"


def authorized_keys_line(public_key):
    """The line for the peer's ~/.ssh/authorized_keys: this key may only run `agent-coord sync-serve`."""
    return f'restrict,command="agent-coord sync-serve" {public_key.strip()}'


def dedicated_sync_command(template, key):
    """`template` with `-i key -o IdentitiesOnly=yes` right after ssh, so the service uses only that key."""
    if not template or os.path.basename(template[0]) != "ssh":
        return None
    return [template[0], "-i", str(key), "-o", "IdentitiesOnly=yes", *template[1:]]


def uses_key(template, key):
    """True if the sync command authenticates with `key` (-i key)."""
    return any(a == "-i" and b == str(key) for a, b in zip(template, template[1:]))
