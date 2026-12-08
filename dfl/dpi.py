"""DPI awareness, so the panel is drawn at the display's own resolution.

A Windows process that does not ask for awareness is treated as 96 DPI: the
whole window is drawn once and then bitmap-stretched by the compositor, so at
125% and 150% every letter is soft. Asking before Tk creates a window lets Tk
read the real DPI, and because every font here is point-sized it comes out at
the right physical size and sharp.

Per-monitor v2 first: a laptop screen and an external monitor at different
scales are the case that makes the older system-wide call look wrong. Each
fallback is older than the last, and none of them is worth refusing to start
over - an unaware window is blurry, not broken.
"""
from __future__ import annotations

import ctypes
import os
import sys

AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
SPI_GETWORKAREA = 0x0030


def state() -> str:
    """What Windows says this process's DPI awareness is, right now."""
    if sys.platform != "win32":
        return "not windows"
    try:
        value = ctypes.c_int()
        if ctypes.windll.shcore.GetProcessDpiAwareness(
                None, ctypes.byref(value)) != 0:
            return "unknown"
    except Exception:  # noqa: BLE001 - Windows 7 has no shcore
        return "unknown"
    return {0: "unaware", 1: "system", 2: "per-monitor"}.get(value.value,
                                                              "unknown")


def enable() -> str:
    """Ask Windows for per-monitor DPI awareness; says what is in force now.

    A process whose manifest already declares awareness cannot change it here,
    so every call below fails with access denied - which is a success, and the
    report says so. The exe ships with that declaration (build/app.manifest);
    a checkout has no manifest and needs the runtime call.
    """
    if sys.platform != "win32":
        return "not windows"
    already = state()
    if already not in ("unaware", "unknown"):
        return already
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
    except Exception:  # noqa: BLE001 - Windows 10 1703 and older
        pass
    if state() == "unaware":
        try:
            # 2 = PROCESS_PER_MONITOR_DPI_AWARE (Windows 8.1)
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001 - no shcore
            pass
    if state() == "unaware":
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001 - nothing left to try
            pass
    return state()


def window_dpi(hwnd: int) -> int | None:
    """The DPI of the monitor a window is on right now, or None if unknown.

    Read rather than remembered, because with per-monitor awareness it changes
    while the window is open: dragging it to a monitor at another scale sends
    WM_DPICHANGED, and this is the number that event carries.
    """
    if sys.platform != "win32":
        return None
    try:
        value = int(ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
    except Exception:  # noqa: BLE001 - Windows 10 1607 and older
        return None
    return value if value > 0 else None


def monitor_work_area(hwnd: int) -> tuple[int, int] | None:
    """The work area of the monitor a window is on, in physical pixels.

    ``work_area`` is the desktop's, which is the wrong room once the window has
    been dragged to a second monitor: that one can be smaller, and a panel sized
    to the first would open part of itself off the edge.
    """
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(MONITORINFO)]
        monitor = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 2)
        if not monitor:
            return None
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor),
                                      ctypes.byref(info)):
            return None
        width = info.rcWork.right - info.rcWork.left
        height = info.rcWork.bottom - info.rcWork.top
        if width > 0 and height > 0:
            return width, height
    except Exception:  # noqa: BLE001 - the caller falls back to the desktop
        pass
    return None


def work_area() -> tuple[int, int] | None:
    """The desktop minus the taskbar, in physical pixels; None if unknown.

    This is the room a window may use. ``winfo_screenheight`` is the whole
    screen, taskbar included, and sizing to it puts the bottom of the window
    under the taskbar.
    """
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width > 0 and height > 0:
                return width, height
    except Exception:  # noqa: BLE001 - the caller falls back to the screen
        pass
    return None


def frame_extra() -> int:
    """The pixels a window's title bar and border add to its client height.

    Sizing the client to the work area puts the bottom of the frame over the
    taskbar: the work area is the room for the whole window, frame included.
    """
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.windll.user32
        caption = user32.GetSystemMetrics(4)      # SM_CYCAPTION
        border = user32.GetSystemMetrics(33)      # SM_CYFRAME
        padded = user32.GetSystemMetrics(92)      # SM_CXPADDEDBORDER
        return int(caption + 2 * border + 2 * padded)
    except Exception:  # noqa: BLE001 - no frame measurement, no correction
        return 0


def frame_extra_for(hwnd: int) -> int:
    """The frame this window will have, at the scale its monitor is on.

    frame_extra() answers for the system's scale, which is the wrong answer for
    a window on a second monitor at another one - the title bar is drawn at the
    monitor's scale, and a room measured with a smaller frame clips the bottom.
    """
    if sys.platform != "win32" or not hwnd:
        return frame_extra()
    try:
        user32 = ctypes.windll.user32
        scaled = user32.GetSystemMetricsForDpi
        dpi_for_window = window_dpi(hwnd)
        caption = scaled(4, dpi_for_window)      # SM_CYCAPTION
        border = scaled(33, dpi_for_window)      # SM_CYFRAME
        padded = scaled(92, dpi_for_window)      # SM_CXPADDEDBORDER
        return int(caption + 2 * border + 2 * padded)
    except Exception:  # noqa: BLE001 - an older Windows, or no frame, no correction
        return frame_extra()


def scale() -> float:
    """Pixels per 96, as this process sees it."""
    if os.name != "nt":
        return 1.0
    try:
        return max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96.0)
    except Exception:  # noqa: BLE001 - Windows 7 has no per-monitor DPI
        return 1.0
