"""One-line, non-sensitive summary of a tool call for ac:events: tool name plus a target, never arguments."""
import os
import re
from urllib.parse import urlparse

FILE_TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit")
SKIP_SEGMENTS = {"set", "cd", "source", ".", "export", "unset", "shopt", "true", "echo"}
WRAPPERS = {"sudo", "env", "timeout", "nohup", "setsid", "time", "exec", "command", "nice"}
SEPARATORS = re.compile(r"&&|\|\||;|\||\n")


def _program(command):
    for seg in SEPARATORS.split(str(command or "")):
        words = [w for w in seg.split() if "=" not in w]
        while words and (words[0] in WRAPPERS or words[0].startswith("-") or words[0].isdigit()):
            words.pop(0)
        if words and words[0] not in SKIP_SEGMENTS:
            return os.path.basename(words[0])
    return ""


def tool_summary(payload):
    name = str(payload.get("tool_name") or "?")
    inp = payload.get("tool_input") or {}
    target = ""
    if name == "Bash":
        target = _program(inp.get("command"))
    elif name in FILE_TOOLS:
        target = os.path.basename(str(inp.get("file_path") or inp.get("notebook_path") or ""))
    elif name in ("Agent", "Task"):
        target = str(inp.get("subagent_type") or "")
    elif name == "WebFetch":
        target = urlparse(str(inp.get("url") or "")).hostname or ""
    return f"{name} {target[:60]}".strip()
