"""Entry point for every plugin hook: route the event, never raise, never block for long."""
import sys
import time

from agent_coord import config, heartbeatd
from agent_coord.i18n import t
from agent_coord.plugin import context, handlers, hookio, waiter

HOOK_TIMEOUT = 0.5
HANDLERS = {
    "SessionStart": handlers.session_start,
    "UserPromptSubmit": handlers.user_prompt,
    "PostToolUse": handlers.post_tool,
    "Stop": handlers.stop,
    "Notification": handlers.notification,
    "StopFailure": handlers.stop_failure,
    "SessionEnd": handlers.session_end,
    "Waiter": waiter.run_hook,
}


def hub_known_down(state, now):
    return state.get("hub") in ("down", "error") and heartbeatd.state_is_fresh(state, now)


def _deliver(event, result, stdout, stderr):
    """Emit the output, then run the after-callback; the client must still be open for it."""
    try:
        hookio.emit(event, result, stdout, stderr)
    except Exception as e:
        hookio.log_error(event, e)
        return 0
    if result.after is not None:
        try:
            result.after()
        except Exception as e:
            hookio.log_error(event, e)
    return result.exit_code


def main(argv, stdin=None, stdout=None, stderr=None, plugin_root="", clock=time.time):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    event = argv[0] if argv else ""
    handler = HANDLERS.get(event)
    payload = hookio.read_payload(stdin)
    if handler is None or payload is None:
        return 0
    now = clock()
    c = None
    try:
        state = heartbeatd.read_state()
        c = config.connect(config.hub_url(), timeout=HOOK_TIMEOUT)
        ctx = handlers.Ctx(payload=payload, client=c, now=now, hub_down=hub_known_down(state, now),
                           plugin_root=plugin_root, state=state)
        result = handler(ctx)
    except Exception as e:
        hookio.log_error(event, e)
        result = hookio.HookResult(context=context.warning(
            t("hook.internal_error", event=event, error=type(e).__name__, log=hookio.log_path())))
    try:
        return _deliver(event, result, stdout, stderr)
    finally:
        if c is not None:
            c.close()
