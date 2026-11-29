"""One handler per Claude Code hook event; each takes a Ctx and returns a HookResult."""
import os
import subprocess
import sys
from dataclasses import dataclass, field

from agent_coord import chat, events, identity, journal, localstate, project, sessions
from agent_coord.i18n import t
from agent_coord.plugin import commits, context, hookio
from agent_coord.plugin.summary import tool_summary
from agent_coord.plugin.hookio import HookResult
from agent_coord.resp import HubUnavailable

THROTTLE = 20
TASK_MAX = 100
TASK_MIN_WORDS = 3


@dataclass
class Ctx:
    payload: dict
    client: object
    now: float
    hub_down: bool
    plugin_root: str
    state: dict = field(default_factory=dict)


def cli_path(ctx):
    return os.path.join(ctx.plugin_root, "bin", "agent-coord")


def me(ctx):
    return localstate.identity_for_session(ctx.payload.get("session_id"))


def _model(payload):
    m = payload.get("model", "")
    return m.get("id", "") if isinstance(m, dict) else str(m or "")


def _journal_text(ctx, cwd):
    key = project.project_key(cwd)
    return context.journal_block(key, journal.get_stage(ctx.client, key),
                                 journal.open_todos(ctx.client, key), journal.recent(ctx.client, key, 5), ctx.now)


def _unread(ctx, who):
    """Page the oldest unread messages; ack only what was rendered (callback runs after emit)."""
    msgs, last = chat.unread(ctx.client, who, now=ctx.now)
    text, n = context.page_block(msgs)
    ack_id = chat.ack_after_page(msgs, n, last)

    def ack():
        chat.ack(ctx.client, who, ack_id)
    return text, (ack if ack_id else None)


def spawn_heartbeatd(ctx, who, pid, cwd):
    if os.environ.get("AGENT_COORD_NO_HEARTBEATD"):
        return False
    try:
        subprocess.run(
            [sys.executable, cli_path(ctx), "heartbeatd", "--identity", who, "--pid", str(pid),
             "--cwd", cwd, "--detach"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=3, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        hookio.log_error("SessionStart", e)
        return False
    return True


def session_start(ctx):
    sid = ctx.payload.get("session_id") or ""
    if localstate.identity_for_session(sid) is None and localstate.is_background():
        # A pre-warmed `bg-spare` runs SessionStart long before anyone uses it; registering it then
        # puts a phantom session on the channel. Join on the first real prompt instead (user_prompt).
        return HookResult()
    return _join(ctx)


def _join(ctx):
    p = ctx.payload
    sid = p.get("session_id") or ""
    cwd = p.get("cwd") or os.getcwd()
    pid = localstate.claude_pid()
    who = localstate.identity_for_session(sid)
    known = who is not None
    if not known:
        who = identity.make_identity(sid, cwd).full
    replaced = localstate.bind(sid, pid, who)
    hub = context.hub_from_state(ctx.state, ctx.now) if ctx.hub_down else "OK"
    rows, unread, after, jtext = [], "", None, ""
    if not ctx.hub_down:
        try:
            if not known or not sessions.heartbeat(ctx.client, who, now=ctx.now):
                sessions.register(ctx.client, identity.parse(who), cwd, pid=pid,
                                  model=_model(p), now=ctx.now)
                chat.seed_cursor(ctx.client, who, now=ctx.now)
            if replaced:
                sessions.set_status(ctx.client, replaced, "offline", reason="replaced", now=ctx.now)
            rows = sessions.list_sessions(ctx.client, now=ctx.now)
            unread, after = _unread(ctx, who)
            try:
                jtext = _journal_text(ctx, cwd)
            except HubUnavailable:
                raise
            except Exception as e:  # a bad journal must not wipe the rest of SessionStart
                hookio.log_error("SessionStart", e)
                jtext = ""
        except HubUnavailable as e:
            hub = context.hub_from_error(str(e))
    spawn_heartbeatd(ctx, who, pid, cwd)
    text = context.session_header(who, hub, cli_path(ctx), rows, unread, journal=jtext)
    return HookResult(context=text, after=after)


def _hub_warning(text):
    return HookResult(context=context.warning(t("hook.hub_warning", state=text)))


def task_from_prompt(prompt):
    """First line of a real prompt, whitespace collapsed and clipped; None for short or /slash prompts."""
    first = " ".join(str(prompt or "").strip().splitlines()[:1][0].split()) if str(prompt or "").strip() else ""
    if first.startswith("/") or len(first.split()) < TASK_MIN_WORDS:
        return None
    return first if len(first) <= TASK_MAX else first[:TASK_MAX - 1] + "…"


def _auto_task(ctx, who):
    task = task_from_prompt(ctx.payload.get("prompt"))
    if not task:
        return
    rec = sessions.get(ctx.client, who)
    if sessions.manual_task_active(rec, now=ctx.now):
        return  # a task set by hand (set-task) wins over prompts — for MANUAL_TASK_TTL, then auto resumes
    sessions.set_task(ctx.client, who, task, auto=True, now=ctx.now)


def user_prompt(ctx):
    who = me(ctx)
    if not who:
        if ctx.payload.get("session_id") and localstate.is_background():
            result = _join(ctx)  # deferred SessionStart of a background session (see session_start)
            joined = me(ctx)
            if joined and not ctx.hub_down:
                try:
                    _auto_task(ctx, joined)
                except HubUnavailable:
                    pass
            return result
        return HookResult()
    if ctx.hub_down:
        return _hub_warning(context.hub_from_state(ctx.state, ctx.now))
    try:
        sessions.activity(ctx.client, who, now=ctx.now)
        _auto_task(ctx, who)
        text, after = _unread(ctx, who)
        return HookResult(context=text, after=after)
    except HubUnavailable as e:
        return _hub_warning(context.hub_from_error(str(e)))


def post_tool(ctx):
    who = me(ctx)
    if not who or ctx.hub_down:
        return HookResult()
    try:
        try:
            commits.maybe_record(ctx.client, ctx.payload, who, ctx.now)
        except Exception as e:  # recording a commit must not stop activity/unread
            hookio.log_error("PostToolUse", e)
        if localstate.due("activity:" + who, THROTTLE, now=ctx.now):
            sessions.activity(ctx.client, who, now=ctx.now)
            action = tool_summary(ctx.payload)
            sessions.set_last_action(ctx.client, who, action, now=ctx.now)
            events.emit(ctx.client, "tool", who, new=action, reason="activity", now=ctx.now)
        if localstate.due("unread:" + who, THROTTLE, now=ctx.now):
            text, after = _unread(ctx, who)
            return HookResult(context=text, after=after)
    except HubUnavailable:
        pass
    return HookResult()


def _set(ctx, status, reason):
    who = me(ctx)
    if who and not ctx.hub_down:
        try:
            sessions.set_status(ctx.client, who, status, reason=reason, now=ctx.now)
        except HubUnavailable:
            pass
    return HookResult()


def _stale_stage(ctx, who):
    """Projects this session committed to since their stage was last written (cleared once read)."""
    stale = []
    for key, ts in sorted(localstate.take_commits(who).items()):
        try:
            stage_ts = float(journal.get_stage(ctx.client, key).get("ts") or 0)
        except ValueError:
            stage_ts = 0.0
        if stage_ts < float(ts):
            stale.append(key)
    return stale


def stop(ctx):
    result = _set(ctx, "standby", "turn-ended")
    who = me(ctx)
    if not who or ctx.hub_down or ctx.payload.get("stop_hook_active"):
        return result
    try:
        stale = _stale_stage(ctx, who)
    except HubUnavailable:
        return result
    if stale:
        result.block = context.stage_reminder(stale, cli_path(ctx))
    return result


def notification(ctx):
    kind = str(ctx.payload.get("notification_type") or "")
    if kind == "idle_prompt":
        return _set(ctx, "waiting-task", "idle-prompt")
    if kind.startswith("quota_auto_resume"):
        return _set(ctx, "usage-limit", kind)
    return HookResult()


def stop_failure(ctx):
    if ctx.payload.get("error") == "rate_limit":
        return _set(ctx, "usage-limit", "rate_limit")
    return HookResult()


def session_end(ctx):
    who = me(ctx)
    result = _set(ctx, "offline", "ended")
    localstate.forget(ctx.payload.get("session_id"), localstate.claude_pid(), identity=who)
    return result
