"""The display's own ceiling, so no cap pays for frames the panel never shows.

Every other limit in this project asks what the card can do. This one asks what
the display can show, because on a fast card the two differ by a lot: a scene
running at 250 FPS on a 144 Hz panel costs the GPU 250 frames of work a second
and gives the player 144 of them. The rest are not headroom and not slack -
they are work spent on pictures nobody sees, paid for in power, heat and fan
noise - so the highest useful cap is the lower of the band's rate and the
panel's.

The panel's figure is its current refresh rate less a few percent (4% by
default: 138 FPS on a 144 Hz panel). That margin is the one Reflex recommends,
and it exists because a cap exactly at the refresh rate lands every frame on
the panel's deadline: each one is either a little early (and waits, which is
latency in the queue the cap was supposed to empty) or a little late (and is
shown twice).

``refresh_hz`` reads the current display mode through GDI. That is the primary
display's mode, and it is the fallback: ``game_refresh_hz`` asks which display
the game's own window is on, so a game on a secondary panel at another rate is
capped by the rate it is actually shown at. ``--hz`` and the window's Display Hz
box stay for a driver that reports nothing usable.
"""
from __future__ import annotations

import math
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .controller import AdaptiveConfig

# GDI: the refresh rate of the display a device context belongs to, in Hz.
_VREFRESH = 116
# Below this a reading is not a refresh rate: some drivers report 0 or 1 for
# "hardware default", and no panel this loop is for runs slower than this.
_MIN_HZ = 20.0


def refresh_hz() -> float | None:
    """The primary display's current refresh rate in Hz, or None if unknown."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.GetDesktopWindow.restype = ctypes.c_void_p
        user32.GetDC.restype = ctypes.c_void_p
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]

        window = user32.GetDesktopWindow()
        context = user32.GetDC(window)
        if not context:
            return None
        try:
            value = int(gdi32.GetDeviceCaps(context, _VREFRESH))
        finally:
            user32.ReleaseDC(window, context)
    except Exception:  # noqa: BLE001 - a missing display is not a reason to fail
        return None
    return float(value) if value >= _MIN_HZ else None


# A window smaller than this on a side is a splash, a tooltip or a tray helper,
# not the game: asking which display it is on answers for the wrong screen.
_MIN_WINDOW = 200
MONITOR_DEFAULT_TO_NEAREST = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
# A minimized window is parked here by Windows, with a 237x39 stub rectangle.
# No desktop has a window there, so a rectangle starting this far left is one
# that is not on any screen at the moment.
_MINIMIZED_LEFT = -16000
SW_SHOWMINIMIZED = 2


def _restored_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Where a minimized window would be if it were restored.

    A minimized window reports -32000,-32000 and a stub size, in both its
    rectangle and its monitor: the nearest monitor to nothing is the primary.
    A game left minimized while a run starts therefore answered no display (it
    failed the splash-size test) and the cap kept the primary panel's rate,
    even after the player came back to a game shown on another screen. The
    placement holds the rectangle the window returns to, which is the one that
    answers both questions.
    """
    import ctypes
    from ctypes import wintypes

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT),
                    ("showCmd", wintypes.UINT),
                    ("ptMinPosition", wintypes.POINT),
                    ("ptMaxPosition", wintypes.POINT),
                    ("rcNormalPosition", wintypes.RECT)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowPlacement.argtypes = [wintypes.HWND,
                                          ctypes.POINTER(WINDOWPLACEMENT)]
    placement = WINDOWPLACEMENT()
    placement.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(wintypes.HWND(hwnd),
                                     ctypes.byref(placement)):
        return None
    if placement.showCmd != SW_SHOWMINIMIZED:
        return None
    rect = placement.rcNormalPosition
    return (rect.left, rect.top, rect.right, rect.bottom)


def _monitor_of(hwnd: int) -> int | None:
    """The monitor a window is on, by Windows' own mapping.

    A minimized window is not on any monitor as far as Windows is concerned, so
    it is asked where it *would* be instead - otherwise a game minimized on a
    60 Hz television answers the primary desktop panel, and vice versa.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    user32.GetWindowRect.argtypes = [wintypes.HWND,
                                     ctypes.POINTER(wintypes.RECT)]
    user32.MonitorFromRect.restype = ctypes.c_void_p
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT),
                                       ctypes.c_ulong]

    rect = wintypes.RECT()
    if (user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
            and rect.left <= _MINIMIZED_LEFT):
        restored = _restored_rect(hwnd)
        if restored is not None:
            wanted = wintypes.RECT(*restored)
            handle = user32.MonitorFromRect(ctypes.byref(wanted),
                                            MONITOR_DEFAULT_TO_NEAREST)
            if handle:
                return int(handle)
    handle = user32.MonitorFromWindow(ctypes.c_void_p(hwnd),
                                      MONITOR_DEFAULT_TO_NEAREST)
    return int(handle) if handle else None


def _monitor_hz(monitor: int | None) -> float | None:
    """The current refresh rate of one monitor, through its own device.

    ``GetDeviceCaps`` asks a device context; a context opened on the monitor's
    device name (DISPLAY1, DISPLAY2 and the like) reports that display's mode,
    which is how a secondary panel's rate is read without re-implementing one's
    own mode enumeration.
    """
    if not monitor:
        return None
    import ctypes
    from ctypes import wintypes

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    info = MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(MONITORINFOEXW)
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p,
                                       ctypes.POINTER(MONITORINFOEXW)]
    if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
        return None
    device = info.szDevice
    gdi32.CreateDCW.restype = ctypes.c_void_p
    gdi32.CreateDCW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p,
                                ctypes.c_wchar_p, ctypes.c_void_p]
    gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    context = gdi32.CreateDCW(device, device, None, None)
    if not context:
        return None
    try:
        value = int(gdi32.GetDeviceCaps(context, _VREFRESH))
    finally:
        gdi32.DeleteDC(context)
    return float(value) if value >= _MIN_HZ else None


def _window_image(pid: int, kernel32) -> str:
    """The exe name of a process, lowercased; "" when it cannot be read."""
    import ctypes
    from ctypes import wintypes

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(260)
        buffer = ctypes.create_unicode_buffer(260)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer,
                                                   ctypes.byref(size)):
            return ""
        return os.path.basename(buffer.value).lower()
    finally:
        kernel32.CloseHandle(handle)


def _game_window(process: str) -> int | None:
    """The largest top-level window of that process, or None.

    A minimized window counts, measured where it restores to: the run can be
    started while the game is in the background, and then the window that is
    the game is parked at -32000 with a stub rectangle.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                     wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    user32.GetWindowRect.argtypes = [wintypes.HWND,
                                     ctypes.POINTER(wintypes.RECT)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                               ctypes.POINTER(wintypes.DWORD)]

    wanted = process.strip().lower()
    best: tuple[int, int] = (0, 0)  # (area, hwnd)
    names: dict[int, str] = {}

    def visit(hwnd, _param):
        nonlocal best
        if not user32.IsWindowVisible(hwnd):
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        left, top, right, bottom = (rect.left, rect.top,
                                    rect.right, rect.bottom)
        if left <= _MINIMIZED_LEFT:
            # Minimized: its rectangle and its size are a stub, and the window
            # that is the game is the one it restores to.
            restored = _restored_rect(int(hwnd))
            if restored is None:
                return True
            left, top, right, bottom = restored
        width = right - left
        height = bottom - top
        if width < _MIN_WINDOW or height < _MIN_WINDOW:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name = names.get(pid.value)
        if name is None:
            name = _window_image(pid.value, kernel32)
            names[pid.value] = name
        if name == wanted and width * height > best[0]:
            best = (width * height, int(hwnd))
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                  wintypes.LPARAM)(visit)
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows(ctypes.cast(callback, ctypes.c_void_p), 0)
    return best[1] or None


def game_refresh_hz(process: str | None) -> float | None:
    """The refresh rate of the display the game is presenting on, or None.

    A game is a window - exclusive fullscreen included - and Windows knows which
    monitor hosts a window, so the game's own largest window answers a question
    the primary display's mode cannot. None whenever there is nothing to ask:
    the game is not up yet, its name is unknown, or the driver reports no
    usable rate. The caller keeps the rate it already had in every one of those
    cases.
    """
    if sys.platform != "win32" or not process:
        return None
    try:
        hwnd = _game_window(process)
        if not hwnd:
            return None
        return _monitor_hz(_monitor_of(hwnd))
    except Exception:  # noqa: BLE001 - a display query is never worth a refusal
        return None


def ceiling_fps(hz: float | None, share: float = 0.96) -> int | None:
    """The highest cap every frame of which the panel can show, or None.

    ``share`` is the fraction of the refresh rate a cap is allowed to reach.
    0.96 leaves 4%, which is four frames a second on a 144 Hz panel and five on
    a 165 Hz one - enough that the limiter and the panel never race for the same
    instant, small enough that the player cannot see the difference.

    This is the same figure ``AdaptiveConfig.display_cap`` works out, so it asks
    that rather than keeping a second copy: a 60 Hz screen is given its own
    rate, not 96% of it, and two copies of that rule would have disagreed.
    """
    if not hz or hz < _MIN_HZ:
        return None
    from .controller import AdaptiveConfig
    return AdaptiveConfig(display_hz=float(hz),
                          display_share=float(share)).display_cap()


def resolve_display(cfg: "AdaptiveConfig", hz: float | None = None) -> int | None:
    """Put the display's figure into ``cfg`` and keep its cap under the panel.

    Called before the first cap is written, so every entry point - the window,
    the command line, the comparison - reaches the same ceiling. The rate comes
    from ``hz`` when given, then from what ``cfg`` already carries, then from a
    fresh detection; a rate at or below ``_MIN_HZ`` turns the ceiling off
    instead of detecting again, which is how the override disables it.

    Returns the ceiling in FPS, or None when the rate is unknown and the cap is
    limited by the driver alone, exactly as it was before this existed.
    """
    if hz is None:
        hz = cfg.display_hz
    if hz is None:
        hz = refresh_hz()
    cfg.display_hz = float(hz) if hz and hz >= _MIN_HZ else None
    limit = cfg.display_cap()
    if limit is not None and limit > cfg.min_cap:
        cfg.max_cap = min(int(cfg.max_cap), limit)
    return limit
