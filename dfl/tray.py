"""A notification-area icon, built on Shell_NotifyIconW alone.

There is no tray in Tk and no bundled tray library, so this is the Windows API
directly: a hidden message window owns the icon, its own thread pumps the
messages, and the menu items are posted back to the caller as plain strings.

Deliberately minimal - Show, Start/Stop, Quit - because every extra menu item is
another thing that has to be kept true while the loop is running.
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Callable

WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0x0, 0x1, 0x2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x0002, 0x0100
IDI_APPLICATION = 32512

# The notification area draws the icon at the small-icon size, which is 16 px at
# 100% and 24 px at 150%: loading the file at that size is what keeps it sharp
# instead of letting Windows shrink a 256 px bitmap.

# ctypes.wintypes has no LRESULT on this interpreter, and it is the return type
# of the window procedure and of DefWindowProcW: without it the 64-bit result is
# truncated by the default 32-bit int restype.
LRESULT = ctypes.c_ssize_t

ID_SHOW, ID_TOGGLE, ID_QUIT = 1001, 1002, 1003


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD), ("guidItem", wintypes.BYTE * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


class TrayIcon:
    """One icon in the notification area with a three-item menu.

    ``on_action`` is called with "show", "toggle" or "quit", from the tray
    thread; the caller is expected to marshal that onto its own event loop.
    """

    TITLE = "Dynamic Frame Limiter"

    def __init__(self, on_action: Callable[[str], None],
                 toggle_label: str = "Start DFL") -> None:
        self._on_action = on_action
        self._toggle_label = toggle_label
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._hwnd: int | None = None
        self._error: str | None = None
        self._icon: int | None = None
        # "file" when the app's own icon was loaded, "default" when the
        # generic Windows one had to stand in - reported by --self-test, which is
        # where a build that shipped without its assets shows up.
        self.icon_source: str | None = None
        self._wproc = WNDPROC(self._wnd_proc)  # kept alive: Windows calls it
        self._user32 = ctypes.windll.user32
        self._shell32 = ctypes.windll.shell32
        self._kernel32 = ctypes.windll.kernel32
        self._bind()

    def _bind(self) -> None:
        """Declare the signatures, or every returned handle is a truncated int."""
        user32, shell32, kernel32 = self._user32, self._shell32, self._kernel32
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.DefWindowProcW.restype = LRESULT
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                          wintypes.WPARAM, wintypes.LPARAM]
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                       ctypes.c_size_t, wintypes.LPCWSTR]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.LoadIconW.restype = wintypes.HICON
        # The second parameter is a MAKEINTRESOURCE id, i.e. a small integer in a
        # pointer slot, so it must not be typed as a string.
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPVOID]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                      wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, wintypes.UINT]
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetMessageW.restype = ctypes.c_int
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),
                                       wintypes.HWND, wintypes.UINT, wintypes.UINT]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD,
                                              ctypes.POINTER(NOTIFYICONDATAW)]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> bool:
        """Create the icon on its own thread; True once it exists."""
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="dfl-tray")
        self._thread.start()
        self._ready.wait(3.0)
        return self._hwnd is not None

    @property
    def error(self) -> str | None:
        return self._error

    def stop(self) -> None:
        hwnd = self._hwnd
        if not hwnd:
            return
        data = self._data(hwnd)
        self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
        self._user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        if self._icon:
            self._user32.DestroyIcon(self._icon)
            self._icon = None
        self._hwnd = None

    def _load_icon(self) -> int:
        """The app's own icon at the small-icon size, or the generic one."""
        if self._icon:
            return self._icon
        try:
            from .icon import path

            found = path()
            if found is not None:
                cx = self._user32.GetSystemMetrics(49) or 16  # SM_CXSMICON
                cy = self._user32.GetSystemMetrics(50) or cx  # SM_CYSMICON
                handle = self._user32.LoadImageW(None, str(found), 1, cx, cy, 0x10)
                if handle:
                    self._icon = handle
                    self.icon_source = "file"
                    return handle
        except Exception:  # noqa: BLE001 - fall back to the generic icon
            pass
        self.icon_source = "default"
        return self._user32.LoadIconW(None, IDI_APPLICATION)

    def set_state(self, running: bool) -> None:
        """Relabel the middle menu item to match what the button says."""
        self._toggle_label = "Stop DFL" if running else "Start DFL"

    # -- internals ---------------------------------------------------------
    def _data(self, hwnd: int) -> NOTIFYICONDATAW:
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAY
        data.hIcon = self._load_icon()
        data.szTip = self.TITLE
        return data

    def _run(self) -> None:
        try:
            instance = self._kernel32.GetModuleHandleW(None)
            name = "AfcTrayWindow"
            klass = WNDCLASSW()
            klass.style = 0
            klass.lpfnWndProc = self._wproc
            klass.hInstance = instance
            klass.lpszClassName = name
            self._user32.RegisterClassW(ctypes.byref(klass))
            hwnd = self._user32.CreateWindowExW(
                0, name, self.TITLE, 0, 0, 0, 0, 0, None, None, instance, None)
            if not hwnd:
                self._error = "could not create the tray window"
                self._ready.set()
                return
            self._hwnd = hwnd
            data = self._data(hwnd)
            if not self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
                self._error = "Windows refused the notification-area icon"
                self._hwnd = None
                self._ready.set()
                return
            self._ready.set()
            message = wintypes.MSG()
            while self._user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                self._user32.TranslateMessage(ctypes.byref(message))
                self._user32.DispatchMessageW(ctypes.byref(message))
        except Exception as exc:  # noqa: BLE001 - a tray icon must never crash the app
            self._error = str(exc)
        finally:
            self._ready.set()

    def _menu(self, hwnd: int) -> None:
        user32 = self._user32
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, ID_SHOW, "Show window")
        user32.AppendMenuW(menu, MF_STRING, ID_TOGGLE, self._toggle_label)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit")
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        # Without stealing the foreground first, the menu does not close when
        # the user clicks elsewhere - a documented Shell_NotifyIcon quirk.
        user32.SetForegroundWindow(hwnd)
        chosen = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                                       point.x, point.y, 0, hwnd, None)
        user32.PostMessageW(hwnd, 0x0000, 0, 0)  # WM_NULL
        user32.DestroyMenu(menu)
        if chosen == ID_SHOW:
            self._on_action("show")
        elif chosen == ID_TOGGLE:
            self._on_action("toggle")
        elif chosen == ID_QUIT:
            self._on_action("quit")
            user32.PostMessageW(hwnd, 0x0010, 0, 0)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            event = int(lparam) & 0xFFFF
            if event in (WM_RBUTTONUP,):
                self._menu(hwnd)
                return 0
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._on_action("show")
                return 0
        elif msg == WM_COMMAND:
            return 0
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)
