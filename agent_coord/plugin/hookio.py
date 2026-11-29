"""Hook I/O: parse the stdin payload, emit Claude Code hook output, log internal errors."""
import json
import time
import traceback
from dataclasses import dataclass

from agent_coord import config

CONTEXT_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse")
LIMIT = 9500


@dataclass
class HookResult:
    context: str = ""
    exit_code: int = 0
    stderr: str = ""
    after: object = None  # zero-arg callable, run only after the output was emitted
    block: str = ""  # Stop only: keep Claude going once with this reason


def read_payload(stream):
    try:
        data = json.loads(stream.read() or "")
    except (ValueError, OSError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def emit(event, result, out, err):
    if result.context and event in CONTEXT_EVENTS:
        out.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": event, "additionalContext": result.context[:LIMIT]}}, ensure_ascii=False))
    elif result.block and event == "Stop":
        out.write(json.dumps({"decision": "block", "reason": result.block[:LIMIT]}, ensure_ascii=False))
    if result.stderr:
        err.write(result.stderr)
    out.flush()
    err.flush()


def log_path():
    return config.cache_dir() / "hooks.log"


def log_error(event, exc):
    try:
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {event}: {type(exc).__name__}: {exc}\n")
            f.write("".join(traceback.format_exception(exc)))
    except OSError:
        pass
