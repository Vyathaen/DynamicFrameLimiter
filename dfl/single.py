"""One DFL at a time, and a second launch that brings the open one back.

Two copies would write the same driver setting and the same settings snapshot
from two panels that cannot see each other, and stopping one would hand back
settings the other had already changed. So the first copy holds a named mutex
for as long as it lives. A second copy asks the running copy to show itself, and
exits without opening anything.

The asking is an event, not ``ShowWindow``. A window hidden in the tray is
withdrawn and a minimised one is iconic, and raising either from outside leaves
the app believing it is still hidden: the panel appears but the tray menu and
the window's own idea of what is on screen disagree. So the second copy sets a
named event, the running copy answers it on its own thread - the same path a
tray click takes - and only a build too old to answer is raised directly.
"""
from __future__ import annotations

import os

# Per user session (Local\): two people logged in can each run their own copy,
# and one of them cannot take the other's window away.
MUTEX_NAME = "Local\\DynamicFrameLimiter-single-instance"
SHOW_EVENT = "Local\\DynamicFrameLimiter-show-window"

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
EVENT_MODIFY_STATE = 0x0002
SW_SHOW = 5
SW_RESTORE = 9

_handle = None


def _kernel32():
    import ctypes

    return ctypes.WinDLL("kernel32", use_last_error=True)


def acquire() -> bool:
    """Take the one-copy mutex, or report that another copy already holds it.

    The handle is kept in this module for the life of the process. Windows frees
    the name when the last handle closes, which includes the process dying, so a
    crash never leaves a lock the next launch cannot take.
    """
    global _handle
    if _handle is not None:
        return True
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = _kernel32()
        create = kernel32.CreateMutexW
        create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        handle = create(None, False, MUTEX_NAME)
        if not handle:
            # No mutex at all: a second copy cannot be told apart, so let this
            # one run rather than leave the player with no window.
            return True
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)  # this copy's reference only
            return False
        _handle = handle
        return True
    except Exception:  # noqa: BLE001 - a lock must never be what stops the app
        return True


class ShowRequest:
    """The event a second launch sets, watched by the copy that is running.

    The handle is opened once and kept: it is waited on 25 times a second by the
    window's own fast check, and opening it there every time would be a system
    call for nothing. The event is auto-reset, so one ask is answered once.
    """

    def __init__(self) -> None:
        self._handle = None
        self._wait = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        try:
            kernel32 = _kernel32()
            create = kernel32.CreateEventW
            create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL,
                               wintypes.LPCWSTR)
            create.restype = wintypes.HANDLE
            handle = create(None, False, False, SHOW_EVENT)
            if not handle:
                return
            self._wait = kernel32.WaitForSingleObject
            self._wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            self._wait.restype = wintypes.DWORD
            self._handle = handle
        except Exception:  # noqa: BLE001 - a launch that cannot ask is no worse
            self._handle = None

    def waiting(self) -> bool:
        """Whether a second launch has asked for this window, once per ask."""
        if self._handle is None:
            return False
        try:
            return self._wait(self._handle, 0) == WAIT_OBJECT_0
        except Exception:  # noqa: BLE001 - a failed ask is only a missed ask
            return False


def request_show() -> bool:
    """Ask the copy that is already open to bring its window back."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = _kernel32()
        create = kernel32.CreateEventW
        create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL,
                           wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        handle = create(None, False, False, SHOW_EVENT)
        if not handle:
            return False
        try:
            return bool(kernel32.SetEvent(handle))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - the direct raise below still has a go
        return False


def _user32():
    import ctypes

    return ctypes.WinDLL("user32", use_last_error=True)


def _find(user32, title: str):
    from ctypes import wintypes

    find = user32.FindWindowW
    find.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    find.restype = wintypes.HWND
    return find(None, title)


def _on_screen(user32, hwnd) -> bool:
    """Whether this window is up and not minimised, as Windows sees it."""
    from ctypes import wintypes

    try:
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.IsIconic.restype = wintypes.BOOL
        return bool(user32.IsWindowVisible(hwnd)) and not bool(
            user32.IsIconic(hwnd))
    except Exception:  # noqa: BLE001 - an unreadable window is not on screen
        return False


def focus(title: str) -> bool:
    """Bring the window that is already open back, and say if it came back.

    The running copy is asked first, so a window in the tray or minimised is
    restored by the app itself. It may still be opening, so it is given a moment
    before the direct raise is used instead.
    """
    if os.name != "nt":
        return False
    import time

    try:
        user32 = _user32()
    except Exception:  # noqa: BLE001 - no window to raise is not a failure
        return False
    asked = request_show()
    if asked:
        for _ in range(20):
            hwnd = _find(user32, title)
            if hwnd and _on_screen(user32, hwnd):
                return True
            time.sleep(0.1)
    # Either nothing answered (a build that predates the event) or the window
    # never came up: raise it from here, which at least shows it.
    hwnd = None
    for _ in range(40):
        hwnd = _find(user32, title)
        if hwnd:
            break
        time.sleep(0.1)
    if not hwnd:
        return False
    try:
        # Restore first: a minimised window is not shown by SW_SHOW, and a
        # window hidden to the tray is not restored by SW_RESTORE.
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001 - the window is open; focus is best effort
        return True
    return True
