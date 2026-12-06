"""One system-wide key that starts and stops the adaptive cap.

The player is inside the game when they want the cap off, so the key has to be
read by Windows rather than by this program's own window: ``RegisterHotKey``
delivers it whatever has the focus, which a Tk binding cannot. A key Windows
refuses - another program holds it, or it is not a key this app knows - is
refused here too, so the preference is only written for a key that works.

The listener runs on its own thread and does nothing but call back; the callback
posts to the window's queue, because the window is the only thing allowed to
touch widgets or the driver.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
TOKEN_QUERY = 0x0008
# GetTokenInformation's TokenElevation, which is what "run as administrator"
# means for everything below it: hooks, hotkeys and even the async key state.
TOKEN_ELEVATION_CLASS = 20
# A held key must not toggle the cap over and over: one press, one change.
MOD_NOREPEAT = 0x4000

# Tk keysyms, lowercased - which is what the window's key capture produces -
# against the virtual-key codes RegisterHotKey wants. Anything absent from here
# cannot be bound, and the player is told so at the moment they try it.
KEYS = {
    "home": 0x24, "end": 0x23, "insert": 0x2D, "delete": 0x2E,
    "prior": 0x21, "pageup": 0x21, "next": 0x22, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "space": 0x20, "escape": 0x1B, "return": 0x0D, "tab": 0x09,
    "pause": 0x13, "print": 0x2C, "scroll_lock": 0x91,
}
KEYS.update({f"f{number}": 0x70 + number - 1 for number in range(1, 25)})
KEYS.update({character: ord(character.upper())
             for character in "abcdefghijklmnopqrstuvwxyz0123456789"})


def is_elevated() -> bool:
    """Whether this process runs at administrator level.

    Windows does not deliver a hotkey, a low-level keyboard hook, or the async
    key state to a process at a lower integrity level than the window in front.
    A game started as administrator is out of reach without this, which looks
    exactly like a key that does nothing.
    """
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                              ctypes.POINTER(wintypes.HANDLE)]
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(),
                                         TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            elevated = wintypes.DWORD(0)
            size = wintypes.DWORD(ctypes.sizeof(elevated))
            ok = advapi32.GetTokenInformation(
                token, TOKEN_ELEVATION_CLASS, ctypes.byref(elevated),
                size, ctypes.byref(size))
            return bool(ok) and bool(elevated.value)
        finally:
            kernel32.CloseHandle(token)
    except Exception:  # noqa: BLE001 - the answer is worth more than a traceback
        return False


def normalise(name: str) -> str:
    """The name a key is stored under, so "Home" and "home" are one key."""
    return (name or "").strip().lower()


class Hotkey:
    """One key, one callback, registered for as long as the app runs."""

    _ID = 0xAFC1

    def __init__(self, on_press) -> None:
        self._on_press = on_press
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._registered = False
        self._vk = 0
        # The key in force, normalised; "" when nothing is bound.
        self.name = ""

    def set(self, name: str) -> bool:
        """Bind this key instead of the current one; "" unbinds. False if refused."""
        self.close()
        wanted = normalise(name)
        if not wanted:
            return True
        code = KEYS.get(wanted)
        if code is None:
            return False
        self._vk = code
        self._stop.clear()
        self._ready.clear()
        self._registered = False
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="afc-hotkey")
        self._thread.start()
        # Registration happens on the listener's thread, so wait for its answer:
        # a key another program holds has to be reported, not silently dropped.
        self._ready.wait(2.0)
        if not self._registered:
            self.close()
            return False
        self.name = wanted
        return True

    def close(self) -> None:
        """Unregister and stop the listener."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(1.0)
        self._thread = None
        self._registered = False
        self.name = ""

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),
                                        ctypes.c_void_p, wintypes.UINT,
                                        wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                          wintypes.UINT, wintypes.UINT]
        user32.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
        if not user32.RegisterHotKey(None, self._ID, MOD_NOREPEAT, self._vk):
            # Taken by something else, or not a key the system will give away.
            self._ready.set()
            return
        self._registered = True
        self._ready.set()
        message = wintypes.MSG()
        try:
            # Polling rather than blocking in GetMessage: a close has to be
            # noticed even when no key is ever pressed, and 30 ms is nothing on
            # the way to a toggle the player pressed.
            while not self._stop.is_set():
                if user32.PeekMessageW(ctypes.byref(message), None, 0, 0,
                                       PM_REMOVE):
                    if (message.message == WM_HOTKEY
                            and int(message.wParam) == self._ID):
                        try:
                            self._on_press()
                        except Exception:  # noqa: BLE001 - never kill the listener
                            pass
                    user32.TranslateMessage(ctypes.byref(message))
                    user32.DispatchMessageW(ctypes.byref(message))
                else:
                    time.sleep(0.03)
        finally:
            user32.UnregisterHotKey(None, self._ID)
