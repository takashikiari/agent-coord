"""Desktop notifications for the supervisor (alerts_via = "desktop"): notify-send on Linux, the macOS notification
center through osascript. Never raises into the supervisor loop."""
import shutil
import subprocess
import sys

TITLE = "agent-coord"
MAX = 400


def command(text, platform=None):
    platform = platform or sys.platform
    text = str(text)[:MAX]
    if platform == "darwin":
        quoted = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return ["osascript", "-e", f'display notification {quoted} with title "{TITLE}"']
    return ["notify-send", "--app-name", TITLE, TITLE, text]


def available(platform=None, which=shutil.which):
    return bool(which(command("", platform)[0]))


def send(text, runner=subprocess.run, platform=None):
    try:
        done = runner(command(text, platform), capture_output=True, text=True, timeout=10, check=False)
        return done.returncode == 0
    except Exception as e:  # noqa: BLE001 - an alert sender must never raise into the supervisor loop
        print(f"agent-coord supervisor: desktop notification failed ({type(e).__name__})", file=sys.stderr)
        return False
