"""User service files for `agent-coord sync`: written under a given home, started only through the runner."""
import os
import plistlib
import subprocess
import sys

import pytest

from agent_coord import service

PY = os.path.realpath(sys.executable)
SHIM = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin",
                                     "agent-coord"))


class Runner:
    def __init__(self, fail=()):
        self.argvs, self.fail = [], fail

    def __call__(self, argv, **kw):
        self.argvs.append(list(argv))
        code = 1 if any(word in argv for word in self.fail) else 0
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="boom" if code else "")


def test_systemd_unit_runs_agent_coord_sync(tmp_path):
    run = Runner()
    path = service.install("systemd", home=tmp_path, runner=run, start=True)
    assert path == tmp_path / ".config" / "systemd" / "user" / "agent-coord-sync.service"
    text = path.read_text()
    exec_start = [ln for ln in text.splitlines() if ln.startswith("ExecStart=")]
    assert exec_start == ["ExecStart=" + " ".join(map(service.systemd_quote, [PY, SHIM, "sync"]))]
    assert "Restart=on-failure" in text and "WantedBy=default.target" in text and "After=" not in text
    assert run.argvs == [["systemctl", "--user", "daemon-reload"],
                         ["systemctl", "--user", "enable", "agent-coord-sync.service"],
                         ["systemctl", "--user", "restart", "agent-coord-sync.service"]]


def test_systemd_quoting_escapes_specifiers():
    assert 'ExecStart="/opt/ac dir/python" /x/agent-coord sync\n' in service.systemd_unit(["/opt/ac dir/python",
                                                                                         "/x/agent-coord"])
    assert service.systemd_quote("/a/100%/$HOME") == '"/a/100%%/$$HOME"'
    assert service.systemd_quote('/a/"b"\\c') == '"/a/\\"b\\"\\\\c"'
    assert service.systemd_quote("/usr/bin/agent-coord") == "/usr/bin/agent-coord"


def test_launchd_plist(tmp_path):
    run = Runner(fail=("bootout",))  # not loaded yet: bootout fails, which is fine
    path = service.install("launchd", home=tmp_path, runner=run, start=True, uid=501)
    assert path == tmp_path / "Library" / "LaunchAgents" / "agent-coord.sync.plist"
    plist = plistlib.loads(path.read_bytes())
    assert plist["Label"] == "agent-coord.sync"
    assert plist["ProgramArguments"] == [PY, SHIM, "sync"]  # this Python, never launchd PATH's python3
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["StandardErrorPath"] == str(tmp_path / "Library" / "Logs" / "agent-coord-sync.log")
    assert run.argvs[-1] == ["launchctl", "bootstrap", "gui/501", str(path)]


def test_install_without_start_only_writes(tmp_path):
    run = Runner()
    service.install("systemd", home=tmp_path, runner=run, start=False)
    assert run.argvs == []


def test_a_failing_start_is_reported(tmp_path):
    with pytest.raises(service.ServiceError, match="boom"):
        service.install("systemd", home=tmp_path, runner=Runner(fail=("enable",)), start=True)


def test_uninstall_stops_and_removes(tmp_path):
    run = Runner()
    path = service.install("systemd", home=tmp_path, runner=run, start=True)
    run.argvs.clear()
    assert service.uninstall("systemd", home=tmp_path, runner=run) == path
    assert not path.exists()
    assert run.argvs == [["systemctl", "--user", "disable", "--now", "agent-coord-sync.service"],
                         ["systemctl", "--user", "daemon-reload"]]
    assert service.uninstall("systemd", home=tmp_path, runner=Runner(fail=("disable",))) is None  # nothing there


def test_unknown_kind_and_default_command(tmp_path):
    with pytest.raises(ValueError):
        service.install("cron", home=tmp_path, runner=Runner(), start=False)
    with pytest.raises(TypeError):
        service.install("systemd", home=tmp_path, runner=Runner())  # start must be chosen explicitly
    assert service.default_command() == [PY, SHIM]
    assert service.installed("systemd", home=tmp_path) is None
