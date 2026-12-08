"""The app's icon, in the one place both the window and the tray can find it.

The exe's own icon is baked in by the build, but a window icon and a
notification-area icon are loaded at runtime, from a file that has to travel
with the program: PyInstaller unpacks the data files beside the modules in a
temporary folder, so the path is asked for rather than assumed.
"""
from __future__ import annotations

import sys
from pathlib import Path

NAME = "dfl.ico"


def directory() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "assets"
    return Path(__file__).resolve().parent.parent / "assets"


def path(name: str = NAME) -> Path | None:
    """The icon file, or None in a build that shipped without it."""
    candidate = directory() / name
    return candidate if candidate.is_file() else None


IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
WM_SETICON, WM_GETICON = 0x0080, 0x007F
ICON_SMALL, ICON_BIG = 0, 1
SM_CXSMICON, SM_CYSMICON = 49, 50


def apply(window) -> bool:
    """Give a Tk window the app icon; False when the file is not there.

    Tk's ``iconbitmap(default=...)`` sets a *class* icon at the title-bar size,
    which is what every window of this class inherits. The large handle is set
    here as well, from the 256 px image: the taskbar, Alt-Tab and the window
    switcher all read that one, and left to the 32 px class icon they would draw
    a stretched copy of it at any scaling above 100%.
    """
    found = path()
    if found is None:
        return False
    applied = False
    try:
        window.iconbitmap(default=str(found))
        applied = True
    except Exception:  # noqa: BLE001 - a missing icon must not stop the window
        pass
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                      wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, wintypes.UINT]
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, wintypes.LPARAM]
        # ``winfo_id`` is the window Tk actually owns here; ``wm_frame`` is the
        # wrapper around it, which ignores WM_SETICON on Windows.
        hwnd = wintypes.HWND(window.winfo_id())
        small = user32.GetSystemMetrics(SM_CXSMICON) or 16
        for kind, size in ((ICON_BIG, 256), (ICON_SMALL, small)):
            handle = user32.LoadImageW(None, str(found), IMAGE_ICON,
                                       size, size, LR_LOADFROMFILE)
            if not handle:
                continue
            user32.SendMessageW(hwnd, WM_SETICON, kind, handle)
            applied = True
    except Exception:  # noqa: BLE001 - the class icon is enough on its own
        pass
    return applied
