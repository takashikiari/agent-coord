"""User services that run `agent-coord sync` or `agent-coord supervise`: a systemd user unit (Linux) or a
launchd agent (macOS). Every function takes which="sync" (the default) or which="supervise".

Only `init` and `agent-coord service install` install them (never on import or as a side effect of another
command). install() writes the file and, unless start=False, enables and (re)starts it through `runner`
(subprocess.run by default; tests pass a fake).
Nothing here needs root: both live under the user's home.
"""
import os
import plistlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Spec:
    unit: str         # systemd user unit
    label: str        # launchd label
    command: str      # the agent-coord subcommand it runs
    description: str
    log: str          # launchd stderr log, under ~/Library/Logs


SPECS = {
    "sync": Spec("agent-coord-sync.service", "agent-coord.sync", "sync",
                 "agent-coord: keep the local hub in sync with its peers", "agent-coord-sync.log"),
    "supervise": Spec("agent-coord-supervise.service", "agent-coord.supervise", "supervise",
                      "agent-coord: supervisor (alerts about the sessions)", "agent-coord-supervise.log"),
}
UNIT = SPECS["sync"].unit
LABEL = SPECS["sync"].label
KINDS = ("systemd", "launchd")
_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-+:@=,")


class ServiceError(RuntimeError):
    """systemctl/launchctl refused; the message carries its stderr."""


def default_kind():
    return "launchd" if sys.platform == "darwin" else "systemd"


def _kind(kind):
    kind = kind or default_kind()
    if kind not in KINDS:
        raise ValueError(f"unknown service kind {kind!r} (use one of: {', '.join(KINDS)})")
    return kind


def _spec(which):
    if which not in SPECS:
        raise ValueError(f"unknown service {which!r} (use one of: {', '.join(SPECS)})")
    return SPECS[which]


def path_for(kind=None, home=None, which="sync"):
    home, spec = Path(home) if home else Path.home(), _spec(which)
    if _kind(kind) == "systemd":
        return home / ".config" / "systemd" / "user" / spec.unit
    return home / "Library" / "LaunchAgents" / f"{spec.label}.plist"


def installed(kind=None, home=None, which="sync"):
    """The service file's path if it exists, else None."""
    path = path_for(kind, home, which)
    return path if path.exists() else None


def default_command():
    """argv of this agent-coord: this very Python and this checkout's bin/ shim, both resolved. Never PATH's
    python3 (under launchd that is the system's old one) or whatever `agent-coord` PATH finds first."""
    shim = Path(__file__).resolve().parent.parent / "bin" / "agent-coord"
    return [os.path.realpath(sys.executable), os.path.realpath(shim)]


def systemd_quote(arg):
    """One ExecStart word: quoted when needed, with % and $ escaped (systemd expands both)."""
    escaped = arg.replace("%", "%%").replace("$", "$$")
    if arg and set(arg) <= _SAFE:
        return escaped  # nothing to quote (and so no % or $ either)
    return '"' + escaped.replace("\\", "\\\\").replace('"', '\\"') + '"'


def systemd_unit(argv, which="sync"):
    spec = _spec(which)
    return ("[Unit]\n"
            f"Description={spec.description}\n"
            "\n"
            "[Service]\n"
            "Type=simple\n"
            f"ExecStart={' '.join(systemd_quote(a) for a in [*argv, spec.command])}\n"
            "Restart=on-failure\n"
            "RestartSec=10\n\n"
            "[Install]\n"
            "WantedBy=default.target\n")


def launchd_plist(argv, home, which="sync"):
    spec = _spec(which)
    log = Path(home) / "Library" / "Logs" / spec.log
    return plistlib.dumps({"Label": spec.label, "ProgramArguments": [*argv, spec.command], "RunAtLoad": True,
                           "KeepAlive": {"SuccessfulExit": False}, "StandardErrorPath": str(log),
                           "ProcessType": "Background"})


def _run(runner, argv, check=True):
    done = runner(argv, capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        raise ServiceError(f"{' '.join(argv)} failed: {(done.stderr or '').strip() or done.returncode}")
    return done.returncode == 0


def install(kind=None, home=None, *, start, runner=subprocess.run, uid=None, which="sync"):
    """Write the service file for `agent-coord <which>` and, if `start`, enable and (re)start it. Returns its path."""
    kind, home, unit = _kind(kind), Path(home) if home else Path.home(), _spec(which).unit
    argv, path = default_command(), path_for(kind, home, which)
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "systemd":
        path.write_text(systemd_unit(argv, which))
        if start:
            _run(runner, ["systemctl", "--user", "daemon-reload"])
            _run(runner, ["systemctl", "--user", "enable", unit])
            _run(runner, ["systemctl", "--user", "restart", unit])
        return path
    (home / "Library" / "Logs").mkdir(parents=True, exist_ok=True)
    path.write_bytes(launchd_plist(argv, home, which))
    if start:
        domain = f"gui/{os.getuid() if uid is None else uid}"
        _run(runner, ["launchctl", "bootout", domain, str(path)], check=False)  # loaded from an earlier install
        _run(runner, ["launchctl", "bootstrap", domain, str(path)])
    return path


def uninstall(kind=None, home=None, runner=subprocess.run, uid=None, which="sync"):
    """Stop and remove the service. Returns the removed file's path, or None if there was none."""
    kind, path, unit = _kind(kind), installed(kind, home, which), _spec(which).unit
    if path is None:
        return None
    if kind == "systemd":
        _run(runner, ["systemctl", "--user", "disable", "--now", unit], check=False)  # may be stopped already
        path.unlink()
        _run(runner, ["systemctl", "--user", "daemon-reload"], check=False)
    else:
        domain = f"gui/{os.getuid() if uid is None else uid}"
        _run(runner, ["launchctl", "bootout", domain, str(path)], check=False)
        path.unlink()
    return path
