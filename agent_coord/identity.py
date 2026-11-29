"""Session identity: machine/project/sid, plus the stable machine/project name."""
import os
import re
import secrets
import socket
from pathlib import Path
from typing import NamedTuple


class Identity(NamedTuple):
    machine: str
    project: str
    sid: str

    @property
    def full(self):
        return f"{self.machine}/{self.project}/{self.sid}"

    @property
    def stable(self):
        return f"{self.machine}/{self.project}"


def normalize(name):
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-.")
    return cleaned or "unknown"


def local_host():
    """This machine's name: AGENT_COORD_HOST if set (several "machines" on one box), else the hostname."""
    return normalize(os.environ.get("AGENT_COORD_HOST") or socket.gethostname())


def _root(path):
    parts = path.parts
    for i in range(len(parts) - 1):
        if parts[i] == ".claude" and parts[i + 1] == "worktrees":
            return Path(*parts[:i])
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def project_name(cwd, home=None):
    path = Path(cwd).resolve()
    home_path = Path(home).resolve() if home else Path.home().resolve()
    root = _root(path)
    if root is not None and root != home_path:
        return normalize(root.name)
    if path == home_path:
        return "home"
    return normalize(path.name)


def make_identity(session_id, cwd, machine=None, home=None):
    host = normalize(machine) if machine else local_host()
    sid = normalize(session_id)[:6] if session_id else secrets.token_hex(3)
    return Identity(host, project_name(cwd, home=home), sid)


def parse(full):
    parts = full.split("/")
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"not a session identity: {full!r}")
    return Identity(*parts)
