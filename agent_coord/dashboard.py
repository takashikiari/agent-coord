"""`agent-coord dashboard`: a live view of the hub in the terminal (sessions, peers, alerts, messages).

--once prints one snapshot and exits; --window opens the view in a new terminal window (a tmux pane inside tmux,
else the desktop's terminal on Linux, Terminal.app on macOS) and returns at once.
"""
import os
import shlex
import shutil
import subprocess
import sys

from agent_coord import config, dashboard_data, dashboard_view, service
from agent_coord.i18n import t

LINUX_TERMINALS = (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"),
                   ("xfce4-terminal", "-x"), ("kitty", None), ("alacritty", "-e"), ("xterm", "-e"))


def window_command(argv, env=None, platform=None, which=shutil.which):
    """The argv that opens `argv` in a new terminal window, or None if there is no way to open one here."""
    env = os.environ if env is None else env
    platform = platform or sys.platform
    if env.get("TMUX") and which("tmux"):
        return ["tmux", "split-window", "-h", shlex.join(argv)]
    if platform == "darwin":
        script = f'tell application "Terminal" to do script {_applescript_quote(shlex.join(argv))}'
        return ["osascript", "-e", script, "-e", 'tell application "Terminal" to activate']
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return None
    for name, flag in LINUX_TERMINALS:
        if which(name):
            return [name, *([flag] if flag else []), *argv]
    return None


def _applescript_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def open_window(interval, popen=subprocess.Popen, env=None, platform=None, which=shutil.which, out=print):
    argv = [*service.default_command(), "dashboard", "--interval", str(interval)]
    cmd = window_command(argv, env, platform, which)
    if cmd is None:
        out(t("dash.no_window", cmd=shlex.join(argv[1:])))
        return 1
    popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
          start_new_session=True)
    out(t("dash.window_opened"))
    return 0


def _watch():
    url = config.hub_url()
    return dashboard_data.Watch(config.connect, url, dashboard_data.peers_or_empty(), dashboard_data.rules_cfg())


def once(out=print, show_all=False):
    width = shutil.get_terminal_size((100, 40)).columns
    for line in dashboard_view.render(_watch().tick(), width=width, height=10**6, show_all=show_all):
        out(line)
    return 0


def interactive(interval):
    import curses

    watch = _watch()

    def run(scr):
        curses.curs_set(0)
        scr.timeout(200)
        offset, snap, waited, show_all = 0, watch.tick(), 0, False
        while True:
            h, w = scr.getmaxyx()
            scr.erase()
            for y, line in enumerate(dashboard_view.render(snap, w - 1, h, offset, show_all)[:h]):
                scr.addnstr(y, 0, line, w - 1)
            scr.refresh()
            key = scr.getch()
            if key in (ord("q"), ord("Q"), 27):
                return
            if key in (ord("t"), ord("T")):
                show_all = not show_all
            elif key in (curses.KEY_DOWN, ord("j")):
                offset += 1
            elif key in (curses.KEY_UP, ord("k")):
                offset = max(0, offset - 1)
            elif key == curses.KEY_NPAGE:
                offset += max(1, h - 6)
            elif key == curses.KEY_PPAGE:
                offset = max(0, offset - max(1, h - 6))
            waited = waited + 200 if key == -1 else waited
            if key in (ord("r"), ord("R")) or waited >= interval * 1000:
                snap, waited = watch.tick(), 0

    curses.wrapper(run)
    return 0


def cmd_dashboard(args, _c):
    if args.interval <= 0:
        raise ValueError("--interval must be > 0")
    if args.window:
        return open_window(args.interval)
    if args.once or not sys.stdout.isatty():
        return once(show_all=args.all_todos)
    return interactive(args.interval)


def register(sub):
    p = sub.add_parser("dashboard", help="live view of the hub: sessions, peers, alerts, messages")
    p.add_argument("--once", action="store_true", help="print one snapshot and exit")
    p.add_argument("--window", action="store_true", help="open the view in a new terminal window")
    p.add_argument("--all-todos", action="store_true", help="--once: the todos of every project, not only active ones")
    p.add_argument("--interval", type=float, default=3.0, help="seconds between refreshes (default 3)")
    p.set_defaults(func=cmd_dashboard, own_hubs=True)
