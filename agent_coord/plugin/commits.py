"""Detect `git commit` in Bash tool calls and record the new commit in the project journal."""
import os
import re
import subprocess

from agent_coord import events, journal, localstate, project
from agent_coord.plugin import hookio

COMMIT_RE = re.compile(r"(^|[;&|]\s*|\s)git(\s+-C\s+\S+|\s+-c\s+\S+)*\s+commit(?![\w-])")
DIR_RE = re.compile(r"\bgit\s+-C\s+(\"[^\"]+\"|'[^']+'|\S+)")
FRESH = 120


def is_commit(command):
    return bool(COMMIT_RE.search(command or ""))


def commit_dir(command, cwd):
    m = DIR_RE.search(command or "")
    if not m:
        return cwd
    d = m.group(1).strip("\"'")
    return d if os.path.isabs(d) else os.path.join(cwd, d)


def head_commit(repo_dir):
    r = subprocess.run(["git", "-C", repo_dir, "log", "-1", "--format=%H%x1f%s%x1f%ct"],
                       capture_output=True, text=True, timeout=2, check=False)
    if r.returncode != 0:
        return None
    parts = r.stdout.strip().split("\x1f")
    if len(parts) != 3:
        return None
    try:
        return parts[0], parts[1], float(parts[2])
    except ValueError:
        return None


def maybe_record(c, payload, who, now):
    if payload.get("tool_name") != "Bash":
        return False
    command = (payload.get("tool_input") or {}).get("command", "")
    if not is_commit(command):
        return False
    repo_dir = commit_dir(command, payload.get("cwd") or os.getcwd())
    try:
        head = head_commit(repo_dir)
    except (OSError, subprocess.SubprocessError) as e:
        hookio.log_error("PostToolUse", e)
        return False
    if head is None:
        return False
    sha, subject, ts = head
    if now - ts > FRESH:
        return False
    key = project.project_key(repo_dir)
    recorded = journal.record_commit(c, key, sha, subject, who, now=now)
    if recorded:
        localstate.note_commit(who, key, now)
        events.emit(c, "commit", who, old=sha[:7], new=subject, reason=key, now=now)
    return recorded
