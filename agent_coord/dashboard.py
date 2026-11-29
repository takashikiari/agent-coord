"""`agent-coord dashboard`: a live view of the hub in the terminal (sessions, peers, alerts, messages).

--once prints one snapshot and exits; --window opens the view in a new terminal window (a tmux pane inside tmux,
else the desktop's terminal on Linux, Terminal.app on macOS) and returns at once.
"""
import os
import shlex
import shutil
import subprocess
import sys

from agent_coord import (config, dashboard_chrome, dashboard_data, dashboard_nav, dashboard_pages, dashboard_view,
                         service)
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


def once(out=print, show_all=False, tty=None):
    """One snapshot as text; headings are bold only when printing to a terminal (never in a file or a pipe)."""
    width = shutil.get_terminal_size((100, 40)).columns
    tty = sys.stdout.isatty() if tty is None else tty
    for line in dashboard_view.render(_watch().tick(), width=width, height=10**6, show_all=show_all):
        out(f"\x1b[1m{line}\x1b[0m" if tty and isinstance(line, dashboard_view.Heading) else line)
    return 0


def key_name(key, curses):
    """A curses key as the name dashboard_nav.Nav understands, or None."""
    names = {27: "esc", 10: "enter", 13: "enter", curses.KEY_ENTER: "enter", curses.KEY_UP: "up",
             curses.KEY_DOWN: "down", curses.KEY_PPAGE: "pgup", curses.KEY_NPAGE: "pgdn", curses.KEY_LEFT: "back",
             curses.KEY_BACKSPACE: "back", 127: "back", 8: "back", 9: "tab",
             getattr(curses, "KEY_BTAB", -2): "btab"}
    if key in names:
        return names[key]
    if 0 <= key < 256:
        ch = chr(key).lower()
        return {"j": "down", "k": "up"}.get(ch, ch if ch in "012345qrt?" else None)
    return None


def draw(scr, y, line, width, styles):
    """One line: a Styled one part by part, each in its style; any other in the style of its kind."""
    if isinstance(line, dashboard_chrome.Styled):
        x = 0
        for text, style in line.parts:
            if x >= width:
                break
            scr.addnstr(y, x, text, width - x, styles.get(style, 0))
            x += len(text)
        return
    scr.addnstr(y, 0, line, width, styles.get(type(line), 0))


def interactive(interval):
    os.environ.setdefault("ESCDELAY", "25")  # Esc without the default 1 s wait
    import curses

    watch, nav = _watch(), dashboard_nav.Nav()

    def run(scr):
        curses.curs_set(0)
        scr.timeout(200)
        heading, key = curses.A_BOLD, curses.A_REVERSE | curses.A_BOLD
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            heading |= curses.color_pair(1)
        styles = {dashboard_view.Heading: heading, dashboard_pages.Selected: curses.A_REVERSE,
                  "head": heading, "key": key, "tab_on": key, "tab": curses.A_DIM, "dim": curses.A_DIM, "plain": 0}
        sys.stdout.write("\x1b[?2004l")  # no bracketed paste: a pasted token arrives as plain characters
        sys.stdout.flush()
        snap, waited = watch.tick(), 0
        while True:
            h, w = scr.getmaxyx()
            scr.erase()
            for y, line in enumerate(nav.view(snap, w - 1, h)[:h]):
                draw(scr, y, line, w - 1, styles)
            scr.refresh()
            if nav.pending():  # it now says "checking…": do the slow work, then draw again
                nav.run_pending()
                continue
            key = scr.getch()
            raw = chr(key) if 32 <= key < 127 else ""
            action = nav.handle(key_name(key, curses), snap, h, raw) if key != -1 else None
            if action == "quit":
                return
            waited = waited + 200 if key == -1 else waited
            if action == "refresh" or waited >= interval * 1000:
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
