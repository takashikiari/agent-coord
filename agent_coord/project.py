"""Stable project key derived from the git remote, shared by every checkout of the same repo."""
import re
from pathlib import Path

from agent_coord import identity

HOSTED = ("github.com", "gitlab.com", "bitbucket.org")
_SECTION = re.compile(r'^\s*\[\s*([A-Za-z0-9.-]+)(?:\s+"([^"]*)")?\s*\]\s*$')
_KV = re.compile(r"^\s*([A-Za-z0-9-]+)\s*=\s*(.*?)\s*$")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.*)$", re.I)
_SCP = re.compile(r"^(?:[^@/]+@)?([^/:]+):(.*)$")


def repo_root(cwd):
    return identity._root(Path(cwd).resolve())


def git_config_path(root):
    dot = Path(root) / ".git"
    if dot.is_dir():
        gitdir = dot
    elif dot.is_file():
        text = dot.read_text(errors="replace").strip()
        if not text.startswith("gitdir:"):
            return None
        gitdir = Path(text[len("gitdir:"):].strip())
        if not gitdir.is_absolute():
            gitdir = (Path(root) / gitdir).resolve()
        common = gitdir / "commondir"
        if common.is_file():
            target = Path(common.read_text(errors="replace").strip())
            gitdir = target if target.is_absolute() else (gitdir / target).resolve()
    else:
        return None
    cfg = gitdir / "config"
    return cfg if cfg.is_file() else None


def remotes(config_text):
    section = None
    out = {}
    for line in config_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue
        m = _SECTION.match(line)
        if m:
            section = (m.group(1).lower(), m.group(2))
            continue
        kv = _KV.match(line)
        if kv and section and section[0] == "remote" and section[1] and kv.group(1).lower() == "url":
            out.setdefault(section[1], kv.group(2).strip('"'))
    return out


def normalize_url(url):
    u = url.strip()
    m = _URL.match(u)
    if m:
        host, path = m.group(1), m.group(2)
    else:
        m = None if u.startswith("/") else _SCP.match(u)
        host, path = (m.group(1), m.group(2)) if m else ("local", u.lstrip("/"))
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{host}/{path}".lower().rstrip("/")


def pick_remote(found):
    found = {name: url for name, url in found.items() if url and url.strip()}
    if "origin" in found:
        return found["origin"]
    for url in found.values():
        if any(h in url for h in HOSTED):
            return url
    return next(iter(found.values()), None)


def _remote_key(cwd):
    root = repo_root(cwd)
    if root is None:
        return None
    cfg = git_config_path(root)
    if cfg is None:
        return None
    url = pick_remote(remotes(cfg.read_text(errors="replace")))
    return normalize_url(url) if url else None


def _fallback_key(cwd):
    try:
        name = identity.project_name(cwd)
    except (OSError, ValueError):
        name = "unknown"
    try:
        host = identity.local_host()
    except (OSError, ValueError):
        host = "unknown"
    return f"local/{host}/{name}"


def project_key(cwd):
    try:
        key = _remote_key(cwd)
    except (OSError, ValueError):
        key = None
    return key or _fallback_key(cwd)
