"""Run this app when Windows starts.

Two mechanisms, because the two ways of running it have different rights. The
frozen exe asks for administrator - Windows will not hand a hotkey to a process
running below the window in front, and some games run elevated - so it is
started by a logon task marked "highest": the Task Scheduler launches it
elevated with no consent prompt. The Run key, the only thing a normal process can
write, would make Windows ask for permission at every login. A checkout run
through pythonw has no exe to point a task at, and keeps the Run key.

The command line has to point at the frozen executable when there is one, and at
the checkout's `launcher.py` through pythonw otherwise - a console window opening
on every login would be worse than not starting at all.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .hotkey import is_elevated

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "DynamicFrameLimiter"
TASK_NAME = "DynamicFrameLimiter"
# The login entry of every earlier name. One of these can still be registered on
# a machine that ran the app before it was renamed, pointing at an exe that no
# longer exists there.
LEGACY_NAMES = ("AdaptiveFrameLimiter",)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def command_line() -> str:
    """The exact command Windows should run at login."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable)}"'
    root = Path(__file__).resolve().parent.parent
    launcher = root / "launcher.py"
    interpreter = Path(sys.executable)
    # pythonw keeps the console away; Tk needs no console at all.
    windowless = interpreter.with_name("pythonw.exe")
    exe = windowless if windowless.exists() else interpreter
    return f'"{exe}" "{launcher}"'


def _schtasks(*args: str) -> int:
    """Run schtasks without a console window; -1 when it cannot be run at all."""
    try:
        result = subprocess.run(["schtasks", *args], capture_output=True,
                                creationflags=NO_WINDOW)
        return result.returncode
    except OSError:
        return -1


def task_exists() -> bool:
    return _schtasks("/Query", "/TN", TASK_NAME) == 0


def create_task() -> bool:
    """A logon task at the highest level: an administrator app, no prompt."""
    if _schtasks("/Create", "/TN", TASK_NAME, "/TR", command_line(),
                 "/SC", "ONLOGON", "/RL", "HIGHEST", "/F") != 0:
        return False
    return task_exists()


def delete_task() -> bool:
    _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    return not task_exists()


def _run_value() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return str(value)
    except (ImportError, OSError):
        return ""


def _clear_run_value() -> None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
    except (ImportError, OSError):
        pass


def current_command() -> str:
    """The command Windows will run at login; "" when nothing is set up."""
    if task_exists():
        return command_line()
    return _run_value()


def is_enabled() -> bool:
    return bool(current_command())


def set_enabled(enabled: bool) -> bool:
    """Add or remove the login start; True when Windows now matches."""
    if not enabled:
        delete_task()
        _clear_run_value()
        return not is_enabled()
    # The task can only be written by an elevated process, and only points
    # somewhere sensible when there is a frozen exe to point at.
    if getattr(sys, "frozen", False) and is_elevated() and create_task():
        _clear_run_value()
        return True
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command_line())
    except (ImportError, OSError):
        return False
    return _run_value() == command_line()


def _legacy_enabled() -> bool:
    """Was the login start left behind under a name this app no longer uses?"""
    if any(_schtasks("/Query", "/TN", name) == 0 for name in LEGACY_NAMES):
        return True
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            for name in LEGACY_NAMES:
                try:
                    winreg.QueryValueEx(key, name)
                    return True
                except FileNotFoundError:
                    continue
    except (ImportError, OSError):
        pass
    return False


def _drop_legacy() -> None:
    """Remove an old name's task and Run value, so nothing starts twice."""
    for name in LEGACY_NAMES:
        _schtasks("/Delete", "/TN", name, "/F")
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            for name in LEGACY_NAMES:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
    except (ImportError, OSError):
        pass


def migrate() -> str:
    """Move a Run-key entry to a logon task, so an elevated start is silent.

    Called at startup by the frozen exe. Windows asks for permission when the
    Run key launches a program whose manifest requires administrator, so an
    existing entry has to become a task the moment the app can write one.
    Returns what happened, for the log; "" when there was nothing to do.
    """
    if not (getattr(sys, "frozen", False) and is_elevated()):
        return ""
    if _legacy_enabled():
        # The old entry points at the exe this rename replaced, so it is removed
        # and the choice it represented is written again under the new name.
        _drop_legacy()
        if not is_enabled():
            set_enabled(True)
        return "start with Windows carried over from the app's old name"
    if not _run_value():
        return ""
    if create_task():
        _clear_run_value()
        return "start with Windows moved to a logon task: no prompt at login"
    return ("could not move 'start with Windows' to a logon task; "
            "Windows will ask for permission at login")
