"""The frame-driven adaptive loop, shared by the window and the command line.

Start used to mean two different things. The window stepped the cap from the
driver's once-a-second utilisation counter, while ``dfl watch --signal frames``
steered on per-frame GPU busy with a tripwire and trend prediction. Both now run
this loop, so what is left running overnight is the code path that was measured.

Nothing here touches a user interface: the command line prints the windows it
gets, the window logs them. The loop runs the same way in both.
"""
from __future__ import annotations

import os
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import adlx_chill, display, frametimes, learning
from .controller import WHOLE_RATE_HZ, opening_cap

def _self_names() -> set[str]:
    """This program's own process names, which are never the game."""
    # Every name it has shipped under: an installed 0.1 build may still be
    # running under one of the old ones, and the current one was missing here,
    # so the app's own window could be adopted as the game to follow.
    names = {"python.exe", "pythonw.exe", "adaptiveframecap.exe",
             "adaptiveframelimiter.exe", "dynamicframelimiter.exe"}
    if sys.executable:
        names.add(os.path.basename(sys.executable).lower())
    return names


def _pid_name(pid: int) -> str:
    """The executable name behind a process id, or "" when it cannot be read."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        # A HANDLE is pointer-sized: left at the default int return it can come
        # back truncated, and every query on it then fails.
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        process = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not process:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(process, 0, buffer,
                                                   ctypes.byref(size)):
                return os.path.basename(buffer.value)
        finally:
            kernel32.CloseHandle(process)
    except Exception:  # noqa: BLE001 - diagnostics must never break a measurement
        pass
        return ""


# A retarget candidate has to have produced frames worth measuring. One frame on
# the way past is a launcher or an overlay, and following it wastes minutes.
RETARGET_MIN_FRAMES = 15

# A window that does not fill the screen can still be a game - plenty of people
# play windowed - but then its frames are the only evidence, and they have to
# keep coming window after window. Steam's own window renders for a couple of
# seconds while a game closes and then goes idle, which is how it was adopted and
# then never let go of on 2026-12-06 at 01:29.
RETARGET_STEADY_WINDOWS = 3

# Windows in a row that have to name the same other application before the
# background cap drops. One read is not evidence: on 2026-12-06
# GetForegroundWindow named brave.exe on one window and the game on the next, so
# the cap was written to 30 and back every two seconds for four minutes. Only
# the drop needs confirming: naming the game gives the cap back at once, and the
# hold below is what keeps the 30 from being re-armed a window later.
BACKGROUND_CONFIRM = 2
# How long a handed-back cap stays handed back. Without it the same flapped read
# that made the app restore the cap could re-arm the background cap a window
# later, which is what the 30 <-> 138 alternation was.
BACKGROUND_HOLD_S = 10.0
# Background episodes that ended with the driver never applying the cap. Three
# is a driver that is not going to hold it, and writing it again every few
# seconds is a write storm rather than a fix: after this the background cap is
# left off until the run follows a different title.
BACKGROUND_GIVE_UP = 3
# Windows the cap in force may fail to hold before it is handed back. One window
# is not evidence: on 2026-12-07 two alt-tabs read 68 and 78 FPS against a 30 FPS
# background cap for a single window each, and each was taken as a driver fault -
# the cap went to the foreground number, the game spent two seconds of background
# play uncapped, and the next window read the foreground correctly anyway. A
# driver that really refuses the cap still says so on the window after, which
# costs a second of background play instead of a wrong hand-back.
BACKGROUND_TRUST_WINDOWS = 2
# A stale cap is re-seeded from the measured rate once. A second re-seed inside
# this long, to within a few percent, means the write is not being honoured, and
# repeating it only makes the storm (2026-12-06: 209 writes of 136 and 138 in
# ten minutes while the game ran at 279).
RESEED_QUIET_S = 10.0
# Windows above the cap after which "the driver accepted it and is not applying
# it" stops reading as a menu and gets one rewrite. Eight seconds of a game at
# twice its cap is not a loading screen.
OVER_CAP_SUSTAINED = 8
# The same escalation, reached sooner when the frames themselves say nothing is
# being held: a window whose Present() calls return at once while the game runs
# at twice its cap is a limiter that never reached the driver, and four seconds
# of that is enough to say so (2026-12-06: ten minutes at 279 FPS, with 0.05 ms
# spent in Present against 5.25 ms when the cap was biting).
OVER_CAP_QUICK = 4
# How long a cap that is still not holding may go before the rewrite is tried
# again. One rewrite per episode was the rule, and it assumed the driver had
# simply dropped the cap once: a game that loses it again twenty seconds later
# then runs free for the rest of the session, which is what "the cap stopped
# working mid-gameplay" looked like with nothing in the log but the first
# sentence (2026-12-07). Long enough that a driver which refuses the write is
# still one line every half minute rather than a write every window.
ESCALATE_AGAIN_S = 30.0

# How close to its own number a window's frames have to sit for that window to
# say anything about where this title settled. A cap that holds delivers at most
# the cap itself, so a window above it by more than this is not a window the
# title was held at (2026-12-08: a cap the driver never applied left wwm.exe
# running free and the loop remembered 138 from windows nothing had held).
HELD_MARGIN = 1.03
# How long a closed game is waited for before the loop stops. It used to wait
# for the rest of the session: 7,192 empty windows over three hours on
# 2026-12-06, into a log that is capped and rotated away.
GONE_WAIT_S = 180.0

# Windows in a row that brought not one frame from the followed game while that
# game is alive and in front. Nothing legitimate looks like that: a game in the
# background stops presenting, and a closed one fails the process check - but a
# capture session that has stopped capturing looks exactly like a game that has
# stopped presenting. 2026-12-07 (wwm) 118 windows over 187 s came back empty and
# the run went on to declare the game closed while the player was in it, because
# the session was never asked again. Replacing it costs a second and answers the
# question; believing it costs the run.
BLIND_RESTART_WINDOWS = 8

# Windows in a row in which the display changed twice for every frame the game
# presented: frame generation (or a driver's own interpolation) is on, so the
# rate the cap has to stay under is half the panel's. Three windows because a
# false positive halves the frame rate, and the reading has to be that clear to
# begin with (see frametimes.GENERATED_RATIO).
FG_CONFIRM_WINDOWS = 3
# Windows without the doubling before the panel's own rate comes back: a game
# that turns frame generation off in its menu must not be left capped at half
# the rate it can now present.
FG_CLEAR_WINDOWS = 5
# How far above its own number a window may sit before the cap is read as not in
# force at all. A driver cap holds frames inside Present(), so a window at 1.08x
# the cap for three windows in a row is a cap something has taken away - Radeon
# Anti-Lag from a game profile is the one that does it, and it takes the whole
# slot: the driver still reads back "enabled" at the number that was written
# while the game runs free (2026-12-08: wwm.exe at 81 FPS under a 73 cap for a
# whole run, written every two seconds, never once acted on). The louder
# sentence below waits for 1.3x, which a cap that is merely ignored never
# reaches: 11% over is what an ignored cap looks like, not 30%.
UNHELD_MARGIN = 1.08
# Windows above the cap before the cap is written again, and the gap between two
# such writes: long enough that a driver which keeps refusing is a line every
# twenty seconds rather than a write every window.
UNHELD_WINDOWS = 3
UNHELD_AGAIN_S = 20.0
# Episodes of it before the sentence stops repeating: a game whose own profile
# takes the cap back after every write is not a fault this loop can fix, and
# saying so once is the honest answer.
UNHELD_EPISODES = 3
# Steps down in a row that changed neither the rate nor the load: while the cap
# is above the rate the game reaches, the card is the limit and the walk does
# nothing but leave it pinned at 100% (2026-12-09: wwm.exe at 103 FPS on screen
# and 100% busy while the cap walked 138 -> 89). Two is enough to tell a step
# that bought nothing from a scene that is simply noisy: a rate that moves with
# the cap is a cap doing its job, and the walk goes on.
NO_GRIP_STEPS = 2
# Seconds, and the gap in rate, before the same landing is written again: a
# game sitting on the same figure does not need the write every window.
LAND_QUIET_S = 15.0

# Windows in a row in which the game held a rate of its own, well under the cap,
# with the GPU idle. Only ever a sentence: a cutscene is one of those too, and a
# cap lowered to it would still be there when the cutscene ended.
SELF_LIMITED_WINDOWS = 5

# Window classes that are never a game, whatever the executable is called: one
# entry covers every Chromium UI (browsers, Electron apps, Discord, the old Steam
# shell), one covers Firefox, and the rest are Windows' own shell furniture and a
# console. Games do not come in these classes; a browser or an Electron app does
# not come in any other.
# The shell's own windows: the desktop, its taskbar, its thumbnails, its folder
# windows and a console. A size test says nothing about these - the desktop fills
# the monitor by definition - so anything looking for a game refuses them at any
# size, full screen included.
_SHELL_CLASSES = (
    "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd",
    "dv2controlhost", "tasklistthumbnailwnd", "consolewindowclass",
    "cascadia_hosting_window_class", "cabinetwclass",
)

# Applications that are never the game *while they are a window*. A browser, an
# editor or the UWP host fills the monitor when it is presenting something, which
# is the loop's own exception, so these are refused only when they do not.
_NOT_GAME_CLASSES = ("chrome_widgetwin", "mozilla", "applicationframe",
                     "windows.ui.core", "notepad") + _SHELL_CLASSES

# Executables that are never the game, whatever window they put up. Steam's UI
# renders through SDL, as games do, so neither its class nor its frame rate says
# "not a game" on its own; it is here because it is the one that keeps winning.
# Browsers need no entry: they share a rejected window class. Launchers that draw
# only while loading fail the steady-frames test instead.
_NOT_GAME_APPS = ("steamwebhelper.exe", "steam.exe")


def process_running(name: str) -> bool:
    """Whether a process with this executable name still exists.

    A game that has closed leaves its cap behind, and a driver cap is not per
    application: it throttles whatever the player started next (2026-12-05,
    Wardogs closed, WWM launched, and WWM sat at the 30 FPS background cap until
    the loop was restarted). Asking whether the followed game is still there is
    what separates "my game is behind a window" from "my game is gone".

    True when the answer cannot be read: releasing a cap because a snapshot
    failed would be the worse mistake.
    """
    wanted = (name or "").strip().lower()
    if not wanted:
        return True
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD,
                                                      wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p,
                                            ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p,
                                           ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        TH32CS_SNAPPROCESS = 0x00000002
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return True
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        try:
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return True
            while True:
                if entry.szExeFile.lower() == wanted:
                    return True
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    return False
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:  # noqa: BLE001 - diagnostics must never break a measurement
        return True


def window_processes(limit: int = 6) -> list[str]:
    """Process names of the top-level windows, the one in front first.

    The window in front is the game by definition, so it is the first thing to
    ask. This program's own window is in front at launch and whenever the
    player looks at it, and a browser or launcher can sit between the two, so
    the whole stack is read: the caller has the frames to tell which of them is
    actually rendering. No application is excluded by name - a browser that is
    really playing something on screen is as much a candidate as a game.
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        own = _self_names()
        names: list[str] = []
        seen: set[str] = set()
        hwnd = user32.GetForegroundWindow()
        while hwnd and len(names) < limit:
            if (user32.IsWindowVisible(hwnd)
                    and not user32.GetWindow(hwnd, 4)  # GW_OWNER: tool windows
                    and user32.GetWindowTextLengthW(hwnd) > 0):
                rect = wintypes.RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    name = _pid_name(pid.value)
                    key = name.lower()
                    if (rect.right - rect.left > 320
                            and rect.bottom - rect.top > 200
                            and key and key not in own and key not in seen):
                        seen.add(key)
                        names.append(name)
            hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT: down the z-order
        return names
    except Exception:  # noqa: BLE001 - diagnostics must never break a measurement
        return []


def foreground_app() -> str:
    """Process name of the foreground window, so focus loss is visible.

    Alt-tabbing a game can change what it renders (many engines apply their own
    background frame cap), which would silently corrupt a measurement.
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        handle = user32.GetForegroundWindow()
        if not handle:
            return "unknown"
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        process = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if not process:
            return f"pid {pid.value}"
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                return os.path.basename(buffer.value)
        finally:
            kernel32.CloseHandle(process)
        return f"pid {pid.value}"
    except Exception:  # noqa: BLE001 - diagnostics must never break a measurement
        return "unknown"


def game_in_front() -> str:
    """The application in front, when starting a run for it makes sense.

    Nothing is being captured yet when this is asked - the app is idle between
    games, or waiting for the first one after launch - so there are no frames to
    judge by. This is the cheap half of the loop's own retarget test: a real
    top-level window of another process, not this program, not Steam's UI, and
    not one of the shell's, a browser's or Notepad's classes. Whatever it lets
    through is confirmed by the run itself, which follows frames and drops a
    window that turns out not to be playing.

    A browser is refused here even when it fills the screen, though a video in
    one is the case the loop does handle: starting a run for it would end as
    soon as its frames said no, and this would offer it again two seconds later.
    """
    front = foreground_app().lower()
    if not front or front == "unknown" or front.startswith("pid "):
        return ""
    if front in _self_names() or front in _NOT_GAME_APPS:
        return ""
    window_class, fills_screen = foreground_window_info()
    # The callers above hand back a lowercased class, but this is the one place
    # the answer decides whether the driver is written to, so it does not rely
    # on that.
    window_class = window_class.lower()
    if window_class.startswith(_SHELL_CLASSES):
        return ""
    # Filling the monitor is enough on its own, which is the exception the loop's
    # retarget test makes: a Game Pass or UWP title runs behind a window class
    # that is never a game as a window, and refusing it here meant it could never
    # start a run. Windowed - no frames to speak for it, which is what the loop
    # waits for before following a window - a browser is still not started for.
    if not fills_screen and window_class.startswith(_NOT_GAME_CLASSES):
        return ""
    stack = window_processes(limit=12)
    return next((name for name in stack if name.lower() == front), "")


def foreground_window_info() -> tuple[str, bool]:
    """The window in front: its class, and whether it fills its whole monitor.

    Being in front and presenting frames is not enough to be a game: quit a game
    and the launcher it returns to is in front, and Steam's window really does
    render. Steam was adopted anyway at 01:29 on 2026-12-06, and because a helper
    never exits, the loop followed it for the rest of the run while the next game
    ran under the old game's 30 FPS background cap. Filling the monitor is one
    safe answer to "is this a game"; a smaller window needs its class and its
    frame history to say so, which is the caller's job.

    ("", False) when the answer cannot be read: following nothing is the safer
    mistake.
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        handle = user32.GetForegroundWindow()
        if not handle:
            return "", False
        window_class = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                         ctypes.c_int]
        user32.GetClassNameW(ctypes.c_void_p(handle), window_class, 256)
        name = window_class.value.lower()
        rect = wintypes.RECT()
        user32.GetWindowRect.argtypes = [ctypes.c_void_p,
                                         ctypes.POINTER(wintypes.RECT)]
        if not user32.GetWindowRect(ctypes.c_void_p(handle), ctypes.byref(rect)):
            return name, False

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        monitor = user32.MonitorFromWindow(ctypes.c_void_p(handle), 2)  # NEAREST
        if not monitor:
            return name, False
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p,
                                           ctypes.POINTER(MONITORINFO)]
        if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
            return name, False
        screen = info.rcMonitor
        # A borderless window can sit a pixel or two off the edges, and an
        # exclusive one can be inflated by the driver: two pixels of slack.
        covers = (rect.left <= screen.left + 2 and rect.top <= screen.top + 2
                  and rect.right >= screen.right - 2
                  and rect.bottom >= screen.bottom - 2)
        return name, covers
    except Exception:  # noqa: BLE001 - a failed query must not break the loop
        return "", False


def resolve_process(exe: Path, process: str | None = None) -> str:
    """Which application to capture: the window in front, confirmed by its frames.

    The game is the window the player is looking at, so the z-order decides and
    the frames only choose inside it. Reading the frames alone lost a run on
    2026-12-04: brave.exe was captured and stacked seven windows of "0 frames"
    while Wardogs was rendering behind it, because a mostly idle browser had
    presented in the two-second probe. Reading the window alone is just as bad -
    this program's own window is in front at launch.

    So: walk the shared stack from the front, and take the first window that is
    actually presenting frames. Nothing is excluded by name; a browser playing a
    video is presenting, and while it is in front the cap belongs on it.
    """
    if process:
        return process
    try:
        rows = frametimes.capture(exe, None, 2.0)
    except frametimes.PresentMonError:
        rows = []
    presenting = {(row.get("Application") or "").strip().lower()
                  for row in rows}
    presenting.discard("")
    presenting.discard("<unknown>")
    candidates = window_processes()
    for name in candidates:
        if name.lower() in presenting:
            return name
    # Nothing in front is presenting (a still page, a window that has just
    # opened): the front window is still the best answer, and if the stack
    # cannot be read at all, fall back to whatever produced the frames.
    return candidates[0] if candidates else frametimes.dominant_application(rows)


class PowerReference:
    """Peak board power that fades, so one spike cannot disarm the tripwire.

    The tripwire only counts a frame-rate collapse as saturation while the card
    is drawing near its peak, and that peak used to be the session's maximum: a
    single 514 W outlier on a 450 W card left the bar at 463 W for the rest of
    the session, and the tripwire quietly stopped firing. Halving the reference
    every few minutes forgets an outlier unless the card really does draw that
    much, while a sustained load keeps refreshing it every window.
    """

    def __init__(self, half_life_s: float = 180.0) -> None:
        self.half_life_s = half_life_s
        self.value: float | None = None
        self._at = time.monotonic()

    def _fade(self, now: float) -> None:
        if self.value is not None:
            elapsed = max(0.0, now - self._at)
            self.value *= 0.5 ** (elapsed / self.half_life_s)
        self._at = now

    def observe(self, power: float | None, now: float | None = None) -> float | None:
        """Record a sample and return the reference to use until the next one."""
        self._fade(time.monotonic() if now is None else now)
        if power:
            self.value = max(self.value or 0.0, power)
        return self.value

    def current(self, now: float | None = None) -> float | None:
        """The reference at this moment, without recording a sample."""
        if self.value is None:
            return None
        elapsed = max(0.0, (time.monotonic() if now is None else now) - self._at)
        return self.value * 0.5 ** (elapsed / self.half_life_s)


# How far the frame rate has to fall against the previous window before a dip
# counts as a scene change rather than the scene's own swing. It was 85%, which
# an ordinary sky/ground cycle crosses every second or two: measured on the
# 2026-12-03 route, the loop fired it 16 times in 30 s and dropped the cap 13 FPS
# each time, and that sawtooth cost 4 points of saturated seconds, a third of the
# slack and 1.3 FPS of settled 1% low against the same route with it switched
# off - where the loop moved 9 times, held 0% saturated seconds and matched a
# hand-picked fixed cap on worst frames. A dip worth a 15% cut is not a collapse;
# 70% is nearly a third of the frame rate gone in one second, which is a scene
# change the per-window busy can only report after it has already pinned.
TRIPWIRE_PERCENT = 70.0


def poll_tripwire(cap, controller, drop_percent: float, window: float,
                  applied: int, previous_fps: float | None = None,
                  power_peak: float | None = None,
                  stop: Callable[[], bool] | None = None,
                  hot_busy: float | None = None,
                  learned_cap: int | None = None) -> tuple[int, bool, str]:
    """Drop the cap the moment the frame rate collapses, mid-capture.

    The per-frame window is blind until PresentMon exits, which is what made a
    scene change cost 2-3 s of saturation. The driver's frame-rate counter is
    polled during the capture for that: it can only ever move the cap down, and
    the frame data still does the precise tracking afterwards.

    The trigger is a drop in the frame rate against the previous window, not the
    utilisation counter. That counter is driver-wide and disagrees with the
    per-frame busy figure that the tracking uses (it has read 100% while the
    frames sat at 80% busy and a steady 60 FPS), and firing on it produced a
    60<->62 oscillation. A GPU that is the limit always costs frames, so the
    frame rate is the one consistent definition of saturation.

    Where it lands is a jump, not a walk: ``learned_cap`` is the cap this title
    settled at in an earlier window of this run (or a previous one), and the
    drop goes straight there when that is further than the usual 15%. A menu's
    400 FPS under a 138 cap returns to a scene that wanted 65, and the six
    windows of walking down are six seconds of a pinned card.
    """
    cfg = controller.cfg
    fired = False
    message = ""
    dips = 0  # consecutive corroborated dips, so one bad sample cannot fire
    started = time.monotonic()
    deadline = started + window
    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        if stop is not None and stop():
            break
        if not fired and drop_percent > 0:
            fps_now = cap.read_fps_now()
            # Saturation is the frame rate *collapsing relative to what it just
            # was*, not being below the cap. A game that limits itself (a menu,
            # a 60 FPS cap, vsync) sits below any cap above its ceiling without
            # the GPU being the limit; comparing against the cap read that as
            # saturation and fired the tripwire on every window. previous_fps is
            # only supplied when the cap did not change since that window.
            collapsed = (previous_fps is not None and fps_now is not None
                         and fps_now > 1.0
                         and fps_now < previous_fps * drop_percent / 100.0)
            # A dip only means saturation when the GPU is working as hard as it
            # has lately. The engine can lose frames on its own (a menu, its own
            # frame cap, a loading hitch) with the GPU half idle, and firing on
            # those moved the cap on windows that measured 51% busy - the whole
            # point is that 100% busy is the problem. The reference fades over
            # minutes (PowerReference), so one spike cannot raise the bar for
            # the rest of the session and silence the tripwire.
            #
            # The power sensor is a witness, not a control input: it is asked
            # only about a dip that might be saturation. Polled on every pass it
            # was twenty driver reads per two-second window, asking a question
            # whose answer only matters once frames have already collapsed.
            #
            # Power is not available on every AMD GPU: integrated parts and some
            # mobile ones report no board power at all. There the last window's
            # per-frame GPU busy corroborates the dip instead, which is the same
            # question asked of the frame stream rather than the power sensor.
            if not collapsed:
                dips = 0
            else:
                power = cap.read_power()
                if power is not None and power_peak is not None:
                    hot = power >= power_peak * 0.90
                elif hot_busy is not None:
                    hot = hot_busy >= 90.0
                else:
                    hot = True  # nothing to corroborate with; the collapse must do
                dips = dips + 1 if hot else 0
            if dips >= 2 and applied > cfg.min_cap:
                # One jump, not a walking step: how heavy the new scene is is not
                # known yet, and the fast up-seek recovers if this overshoots.
                drop = max(cfg.step, int(round(applied * cfg.up_seek_fraction)))
                candidate = max(cfg.min_cap, applied - drop)
                if learned_cap is not None:
                    # This title has already been here and settled: the menu at
                    # 400 FPS under a 138 cap returns to a scene that wanted 65,
                    # and 138 -> 117 -> 103 -> 91 -> 82 -> 72 -> 65 is six
                    # windows of a pinned card (measured on the 2026-12-06 WWM
                    # session: 212 s at 97%+ busy within 30 s of each menu, at
                    # 49 ms input latency against 17.8). The remembered number
                    # is a measurement of this scene, so one jump lands on it.
                    # It only ever lowers the cap as far as the usual cut
                    # already would: a stale figure above that is no reason to
                    # drop more gently than the tripwire knows how.
                    candidate = max(cfg.min_cap, min(candidate, int(learned_cap)))
                if candidate < applied:
                    applied = cap.apply_cap(candidate)
                    controller.note_external_cap(applied)
                    fired = True
                    reason = f"FPS {fps_now:.0f} vs {previous_fps:.0f}"
                    message = (f"tripwire: {reason} -> frame limit {applied} "
                               f"after {time.monotonic() - started:.2f}s")
        # Poll faster than the driver's 250 ms counter refresh, so the tripwire
        # adds no quantisation of its own.
        time.sleep(min(0.1, max(0.02, deadline - now)))
    return applied, fired, message


# Tenths of a second per window: enough to see a scene move inside the window
# and small enough that a session log still costs about a kilobyte a second.
STEPS_PER_WINDOW = 10

#: How much of the card a window has to use before the screen is called the
#: limit. A card at a few percent busy is a desktop, not a scene, and its rate
#: with the whole frame to itself is a figure divided by almost zero.
PANEL_BOUND_MIN_BUSY = 10.0


@dataclass
class WindowEvent:
    """One capture, as the control loop saw it."""
    elapsed: float
    fps: float
    busy: float | None
    power: float | None
    cap: int
    stalls: int
    note: str
    tracked: bool
    skipped: bool = False
    # Median present-to-display time for the window, when PresentMon reports it.
    display_ms: float | None = None
    # The same window on a finer grid - (fps, busy %) per tenth of a second -
    # so a route rebuilt from the log can show what one average per second hid.
    steps: list[tuple[float, float | None]] | None = None
    # The capture's own column list, written once when it first arrives: this is
    # how a session says which sensors its PresentMon build actually fills.
    columns: list[str] | None = None
    # Every figure this window's frames support, for tuning.
    sensors: frametimes.Sensors | None = None


class FrameLoop:
    """The adaptive loop steered by per-frame data instead of the 1 Hz counter.

    Each window is a short PresentMon capture, so the loop sees real GPU busy
    and real stutters rather than a sampled utilisation figure and an averaged
    frame rate.
    """

    def __init__(self, cap, controller, window: float = 1.0,
                 tripwire: float = TRIPWIRE_PERCENT,
                 process: str | None = None, presentmon: str | None = None,
                 measure: bool = True) -> None:
        self.cap = cap
        self.controller = controller
        self.window = max(1.0, float(window))
        self.tripwire = float(tripwire)
        self.process = process
        self.presentmon = presentmon
        self.exe: Path | None = None
        self.process_name = ""
        self.applied: int | None = None
        # Optional per-frame trace (``dfl.frametrace``), set by a caller that
        # wants the frames themselves while the loop is being tuned. Off by
        # default: it writes tens of megabytes an hour and nothing steers on it.
        self.trace = None
        # Whether the extra tuning figures are computed for each window. They
        # are only ever read back from a log, so a run that writes nothing
        # turns them off and measures only what the cap steers on.
        self.measure = bool(measure)
        # Whether the capture's column list has been written to the log yet.
        self._columns_logged = False
        self.power = PowerReference()
        self.memory: learning.TitleMemory | None = None
        self.learned_cap: int | None = None
        self.learned_band = False
        self._settle_cap: int | None = None
        self._settle_count = 0
        # Clean windows spent at each cap this run, which is what the title is
        # remembered by - the last cap touched was only ever the last scene.
        self._held: dict[int, float] = {}
        # (cap, fps) of the last clean window; the tripwire compares against it
        # only when the cap has not changed since, so its own drops cannot
        # re-trigger it.
        self._previous: tuple[int, float] | None = None
        self._previous_busy: float | None = None
        # The panel's ceiling in FPS, resolved from the display mode: the cap
        # can never usefully go above it, whatever the card can do.
        self.display_cap: int | None = None
        # Foreground bookkeeping for the background cap: whether the game is
        # behind another application, how many windows in a row have agreed,
        # the rate the cap is held at while it is, and the cap to give back.
        self._background = False
        self._background_seen = 0
        # The application the last window named in front, so two different names
        # cannot add up to a confirmation.
        self._background_name = ""
        # Until when a handed-back cap stays handed back (BACKGROUND_HOLD_S).
        self._background_hold_until = 0.0
        # Windows in a row the cap in force did not hold, and background
        # episodes the driver never applied, with whether that has happened
        # often enough to leave the feature off for this run.
        self._background_miss = 0
        self._background_fails = 0
        self._background_off = False
        self._background_target = 0
        self._foreground_cap: int | None = None
        # Windows in a row that presented well above the cap in force: a driver
        # that holds a cap and does not enforce it is a different fault from a
        # loop that picked the wrong number, and it has to be visible.
        self._over_cap = 0
        # Set when the cap was released for a title the loop has just switched to:
        # the first window measured after it seeds the cap, instead of the loop
        # walking down from the ceiling two FPS at a time.
        self._reseed_pending = False
        # When a foreign low cap was last cleared. A game that caps itself at the
        # driver's floor would otherwise be released and re-seeded every window.
        self._repaired_at = 0.0
        # Whether this episode - windows in a row above the cap - has already
        # been answered. Cleared when a window comes back under the cap, so a
        # driver that keeps refusing is one line, not one every few seconds.
        self._reasserted = False
        # Whether this episode has already been escalated past the menu
        # sentence to a rewrite (see OVER_CAP_SUSTAINED and ESCALATE_AGAIN_S).
        self._escalated = False
        # When that rewrite last happened, so an episode that outlasts it is
        # answered again instead of being left to run free.
        self._escalated_at = 0.0
        # Windows in a row above the cap by UNHELD_MARGIN: the cap is in force by
        # its own report and not by the game's rate, which is what a game profile
        # taking the driver's slot looks like. Kept apart from the 1.3x episode
        # above because an ignored cap reads as 11% over, not 30%.
        self._unheld_windows = 0
        self._unheld_at = 0.0
        self._unheld_episodes = 0
        self._unheld_off = False
        # (when, rate) of the last stale-cap re-seed, so a write that did not
        # take is not repeated window after window.
        self._reseeded: tuple[float, float] | None = None
        # When the followed game was first seen closed, for GONE_WAIT_S.
        self._gone_since: float | None = None
        # What the window should say once when a run starts: a setting the driver
        # had to give up for the cap, or one that caps below it already.
        self.start_notes: list[str] = []
        # How many windows in a row the application in front has presented frames
        # of its own. A full-screen game needs none of this; a windowed one is
        # recognised by it, and a UI that renders once on its way past is not.
        self._front_streak_name = ""
        self._front_streak = 0
        # The notes that were written out lately. A state that lasts minutes - a
        # game waiting in the background, a closed one, a stall held through -
        # would otherwise be logged once a second for the whole of it (2026-12-06,
        # 40 s of "held through a stutter" and 18 s of "waiting for the game in
        # front"). One slot was not enough: a skipped desktop window and a reading
        # held through a stutter alternate, and each one wiped the other's memory,
        # so both came back every couple of seconds and the log was a wall of them
        # (2026-12-08). A handful of notes back is.
        self._recent_notes: deque[str] = deque(maxlen=8)
        # Told which application the loop is following, when it has to change.
        self.on_retarget: Callable[[str], None] | None = None
        # New numbers handed over by the window while the run is going: the
        # panel's rate can change under it, and the driver is only written here,
        # on the thread that owns it.
        self._cfg_request = None
        # The panel's own rate as this run resolved it, before any frame
        # generation. Halving it is derived for the run, never saved, and goes
        # back the moment the doubling stops.
        self._panel_hz: float | None = None
        self._generated = False
        self._generated_windows = 0
        self._plain_windows = 0
        # The rate the game has been holding by itself, and for how many
        # windows: a sentence about the window, never a ceiling.
        self._limited_rate: float | None = None
        self._limited_windows = 0
        self._limited_said = False
        # Whether the window has been told that the screen, not the card, is
        # what holds the frame rate down.
        self._panel_bound_said = False
        # Whether vsync is holding a whole-rate screen, so the ceiling stands
        # and the tripwire (which runs before the frames arrive) stays out too.
        self._vsync_hold = False
        # The last vsync reading that changed, for the sentence about it.
        self._vsync_now: bool | None = None
        # vsync on a screen that does not vary its rate: the screen holds the
        # rate, so DFL has taken its own limit off the driver and stays out.
        self._released = False
        self._vsync_only = False
        # Windows in a row asking for the opposite of the state in force: see
        # _wants_release.
        self._release_flip = 0
        # When a cap with no grip was last landed on the rate, and that rate;
        # and how many steps down in a row have changed nothing.
        self._landed: tuple[float, float] | None = None
        self._no_grip = 0
        # Asked whether an app is one the player wants figures kept for: the
        # window owns the preferences file and passes its answer in.
        self.ignores = None

    def _memory_for(self, name: str) -> learning.TitleMemory:
        """This title's learned figures, unless the player ignored the app.

        An app marked as not a game in the profile manager is still followed
        and still steered - the cap is not the player's objection - but the
        entry they removed is not written back by the next run.
        """
        if self.ignores is None:
            return learning.TitleMemory(name, gpu=self.cap.gpu_name)
        return learning.TitleMemory(name, gpu=self.cap.gpu_name,
                                    ignore=self.ignores)

    def prepare(self) -> tuple[Path, str]:
        """Find PresentMon and the game, then start from the rate it reaches.

        Beginning the loop must not itself change anything, so the first cap is
        the frame rate the game is actually delivering; the ADLX probe can
        return nothing while a game is in the background.
        """
        exe = frametimes.find_presentmon(self.presentmon)
        process = resolve_process(exe, self.process)
        if not process:
            raise frametimes.PresentMonError(
                "could not tell which application is rendering frames; start the "
                "game and try again")
        # A cap left at the driver's floor - the background cap of a game that
        # has since closed, or a run that stopped before restoring - makes this
        # first window read the floor, and the loop then seeds itself at 30 and
        # never climbs: that is the "next game is stuck at 30 FPS" report.
        # Release the cap for the measuring window rather than believe it.
        ceiling = self.controller.cfg.display_cap()
        if ceiling is not None:
            try:
                state = self.cap.state()
                if state.enabled and state.max_fps <= max(
                        self.controller.cfg.min_cap + self.controller.cfg.step, 45):
                    self.applied = self.cap.apply_cap(ceiling)
                    time.sleep(0.8)
            except Exception:  # noqa: BLE001 - a cap without state() is fine
                pass
        first = frametimes.window_stats(frametimes.capture(exe, process, self.window))
        # What the display can show bounds the cap from above just as the driver
        # does, so resolve it before the band is fitted to this card's limits.
        #
        # The display that matters is the one the game's window is on, not the
        # primary: a game on a 60 Hz TV beside a 144 Hz desktop panel used to be
        # capped for the wrong screen. Its own window is asked, and the rate the
        # window already holds is used when there is nothing to ask (the game has
        # not mapped a window yet, or the panel reports nothing usable).
        asked = self.controller.cfg.display_hz
        read_hz = display.game_refresh_hz(process)
        # A rate the player typed is theirs: it wins over the screen the game is
        # on, because lowering it on purpose is how a 60 FPS limit is tried on a
        # 144 Hz panel. The game's display is the answer only when no number was
        # typed, and then it is the authority in both directions.
        overridden = bool(getattr(self.controller.cfg, "display_override", False))
        game_hz = None if overridden else read_hz
        # VRR (FreeSync) is what decides whether the screen's rate is a wall at
        # all, and the answer belongs in the config before the ceiling is
        # resolved (see AdaptiveConfig.display_cap). It is read once, here: the
        # display does not change mid-run, and a driver that will not say is
        # None rather than a guess.
        vrr = None
        reader = getattr(self.cap, "freesync_on", None)
        if callable(reader):
            try:
                vrr = reader()
            except Exception:  # noqa: BLE001 - an unreadable display is no failure
                vrr = None
        self.controller.cfg.vrr = vrr
        self.display_cap = display.resolve_display(self.controller.cfg, game_hz)
        # The rate the panel is fed, before frame generation halves it: what the
        # Display Hz box and the game's own display both name.
        self._panel_hz = self.controller.cfg.display_hz
        # The ceiling just resolved is this run's top, in **both** directions.
        # resolve_display only ever lowers cfg.max_cap, and the window's own
        # settings pass had already lowered it from the panel box: a box left at
        # 60 Hz cuts the top to 57, and the game's real 144 Hz display could not
        # raise it back, so a whole session ran unable to pass 57 while its own
        # log said 144 (2026-12-07, wwm). The game's display is the authority on
        # what the panel can show, so it sets the top outright.
        ceiling_cfg = self.controller.cfg
        if self.display_cap:
            ceiling_cfg.max_cap = min(
                int(self.cap.max_limit),
                max(int(self.display_cap),
                    int(ceiling_cfg.min_cap) + int(ceiling_cfg.step)))
        if overridden:
            self.start_notes.append(
                f"the Display Hz box is set to {asked:g} Hz: the frame limit "
                "stays under your number"
                + (f", not the game's {read_hz:g} Hz display" if read_hz else ""))
        elif game_hz and asked and abs(game_hz - asked) >= 1.0:
            self.start_notes.append(
                f"the game is on a {game_hz:g} Hz display: the ceiling follows "
                f"it, not the {asked:g} Hz the panel box had")
        elif not game_hz:
            # The game's own window could not be asked - it has not mapped one
            # yet, or Windows will not name its monitor - so the ceiling came
            # from somewhere else: the panel box, or the primary display. A cap
            # set for the wrong screen looks exactly like a cap that works, so
            # which rate it fell back to is said out loud at the start.
            self.start_notes.append(self._fallback_note(asked))
        # Fit and start from the rate the game actually delivers: a seed above
        # what the renderer reaches can only open pinned.
        first_fps = first.fps
        # Fit the band to this card before the first write: the defaults assume
        # a desktop GPU playing well above 60 FPS.
        self.controller.fit_bounds(self.cap.min_limit, self.cap.max_limit, first_fps)
        self.memory = self._memory_for(process)
        self.memory.observe(first_fps, None)
        # The band comes from this title's own step history when it has one, so
        # the thresholds sit where this card and this game actually transition.
        # Written here, before the first window, and never again mid-run.
        cfg = self.controller.cfg
        low, high = self.memory.band(cfg.low_usage, cfg.high_usage)
        # Learning may tighten the band, never aim it lower than the tuned point.
        # One raise this title took at 71% busy dragged its band to 86/90, which
        # aims at 88 instead of 91.5 and cost 2 of the 60 s A/B's 63.9 FPS - a
        # setting that is confirmed by measurement should not be undone by
        # history, so a learned band below the configured aim is discarded.
        if (low + high) / 2.0 < (cfg.low_usage + cfg.high_usage) / 2.0:
            low, high = cfg.low_usage, cfg.high_usage
        self.learned_band = (low, high) != (cfg.low_usage, cfg.high_usage)
        cfg.low_usage, cfg.high_usage = low, high
        # Start where this title last settled, if it has taught us anything: the
        # descent into the band is the same every run, and skipping it is the
        # whole reason to carry state between runs.
        # Where this run's own measurement says the cap belongs: a cap above the
        # rate the game just delivered can do nothing but leave the card pinned
        # while the loop walks down to a number it can reach.
        # Nothing measured leaves nothing to seed from, and seed_cap(0) clamps to
        # the driver's floor - a run that opens at 30 and never climbs. The
        # panel's ceiling (or the driver's maximum, when no display answered) is
        # then the only figure known to be usable.
        # Placed in the band only when the measuring window says the card set
        # that rate; a game holding a rate of its own opens at the ceiling, where
        # the cap holds nothing (see AdaptiveController.seed_cap).
        seed = (self.controller.seed_cap(first_fps,
                                        getattr(first, "busy_pct", None))
                if first_fps
                else opening_cap(self.controller.cfg,
                                 maximum=self.cap.max_limit))
        learned = learning.start_cap(self.memory.envelope,
                                     self.controller.cfg.min_cap,
                                     self.controller.cfg.max_cap)
        if learned is not None:
            # A remembered cap is a starting point, not a promise. It was learned
            # in some other scene, and the ceiling it is checked against is the
            # best rate this title has *ever* reached, so on a heavier day a
            # stale figure sat well above what the card was delivering: the run
            # opened at 85 against a 74.5 FPS scene and spent its first fifteen
            # seconds pinned while the loop descended. Today's measurement wins.
            self.learned_cap = min(int(learned), seed)
            self.controller.note_external_cap(self.learned_cap)
        else:
            # Start in the band rather than at the rate the game reaches: a cap
            # there is 100% busy by definition, so the run would open pinned.
            self.controller.note_external_cap(seed)
        self.applied = self.cap.apply_cap(self.controller.cap)
        # Extended, not replaced: the notes gathered above are about where this
        # run's ceiling came from, and they used to be discarded here - the
        # window only ever showed the driver's own two sentences.
        self.start_notes.extend(self._start_notes())
        self.exe = exe
        self.process_name = process
        # A driver with per-game profiles applies the game's own, not the base
        # one this run has written to until now, so the limiter is asked to
        # steer that profile before anything else touches the number.
        followed = self._follow_profile(process)
        if followed:
            self.start_notes.append(followed)
            self.applied = self._apply(self.applied or self.controller.cap)
        self.power = PowerReference()
        self.power.observe(self.cap.read_power())
        self._previous = None
        self._previous_busy = None
        return exe, process

    def _fallback_note(self, asked: float | None) -> str:
        """Which rate the ceiling used when the game's own display was silent."""
        rate = self.controller.cfg.display_hz
        if not rate:
            return ("could not read the game's own display, and no rate to fall "
                    "back to: the driver's maximum is the only ceiling")
        if asked and abs(float(asked) - rate) < 0.5:
            source = "the rate in the Display Hz box"
        else:
            primary = display.refresh_hz()
            source = ("the primary panel" if primary
                      and abs(primary - rate) < 0.6 else "the only rate read here")
        return (f"could not read the game's own display: the ceiling falls back "
                f"to {rate:g} Hz, {source} - right only if the game is on that "
                f"screen")

    def _start_notes(self) -> list[str]:
        """What the window should say once, now that a cap is in force.

        The sentence changes no setting: Anti-Lag is the driver's own trade -
        it cannot run with the cap and clears it itself - so the note reports
        what happened at the write rather than asking for anything. The cap is
        the only thing written to the driver, and nothing else is read back.
        """
        notes: list[str] = []
        if getattr(self.cap, "write_took_anti_lag", False):
            notes.append("Radeon Anti-Lag was on: the driver cannot run it with the "
                         "frame limit, so it is off while the frame limit runs and comes back when "
                         "it stops")
        return notes

    def _logged(self, note: str) -> str:
        """Say a lasting state once, not once every window.

        The window is still written to the log either way; only the sentence that
        goes with it is dropped when it was said recently, so a game waiting for
        its next switch does not fill the file with the same line. Recent, not
        last: two kinds of window take turns (a skipped desktop one and a reading
        held through a stutter), and remembering only the last sentence let each
        of them reprint the other's every couple of seconds.
        """
        if not note or note in self._recent_notes:
            return ""
        self._recent_notes.append(note)
        return note

    def _note_front(self, rows: list[dict]) -> None:
        """Count window after window in which the one in front presented frames.

        A full-screen game is recognised at once, but a windowed one has nothing
        but its frames to speak for it, and one window of frames is also what a
        UI produces while it renders itself away. Several windows in a row is the
        cheapest thing that separates playing from passing through.
        """
        front = foreground_app().lower()
        seen = 0
        if front:
            seen = sum(1 for row in rows
                       if frametimes.application(row).lower() == front)
        if front and seen >= RETARGET_MIN_FRAMES:
            if front == self._front_streak_name:
                self._front_streak += 1
            else:
                self._front_streak_name, self._front_streak = front, 1
            return
        self._front_streak_name, self._front_streak = "", 0

    def _front_game(self, rows: list[dict]) -> str:
        """The application in front, when it is a game and not the followed one.

        The decisive tests come first and cost nothing: not this program, not
        already followed, and presenting frames of its own in this window. A
        window that fills the screen passes on those alone, so a game started
        full screen is followed at once. A smaller one has to be more than just a
        window: not one of the shell, browser or Electron classes, not Steam's own
        UI, and presenting for several windows in a row. That is what lets a
        windowed game take the cap from the one behind it without a browser video
        or a launcher ever doing so.
        """
        front = foreground_app().lower()
        if not front or front in _self_names():
            return ""
        if front == (self.process_name or "").lower():
            return ""
        if front in _NOT_GAME_APPS:
            return ""
        seen = 0
        for row in rows:
            if frametimes.application(row).lower() == front:
                seen += 1
        if seen < RETARGET_MIN_FRAMES:
            return ""
        window_class, fills_screen = foreground_window_info()
        if not fills_screen:
            if window_class.startswith(_NOT_GAME_CLASSES):
                return ""
            if self._front_streak < RETARGET_STEADY_WINDOWS:
                return ""
        stack = window_processes(limit=12)
        return next((c for c in stack if c.lower() == front), "") or front

    def _retarget(self, rows: list[dict]) -> str:
        """Follow the game in front instead of the one being captured.

        A run that picked the wrong window is blind for its whole length: on
        2026-12-04 brave.exe captured zero frames a window while the game was
        drawing behind it, so every window was skipped and the cap never moved.
        Two empty windows are enough to ask again, and the new application has
        to produce frames to keep the run, so a wrong pick costs two windows.

        The rows are the running session's own. A second capture just to ask
        who is rendering would stop it: PresentMon is started with
        ``--stop_existing_session``, so that probe ended the loop's session,
        and the loop then stopped with the cap where it stood (2026-12-04, with
        the game closed and the next one running).
        """
        if self.exe is None:
            return ""
        name = self._front_game(rows)
        if not name:
            return ""
        old = self.process_name or "nothing"
        if self.memory is not None:
            self.memory.save()
        self.process_name = name
        self.memory = self._memory_for(name)
        self._previous = None
        self._previous_busy = None
        self._settle_cap, self._settle_count = None, 0
        self._held = {}
        # The background bookkeeping belongs to the old game, and so does its cap.
        # The driver's cap is global, so inheriting the old game's 30 FPS throttled
        # the game the player had just started. Give the new title the panel
        # ceiling - never no cap at all - and let its own measured window seed the
        # figure, exactly as a fresh start does.
        self._background = False
        self._background_seen = 0
        self._background_name = ""
        self._background_off = False
        self._background_fails = 0
        self._reseeded = None
        self._escalated = False
        self._gone_since = None
        self._foreground_cap = None
        released = self.display_cap or self.controller.cfg.display_cap()
        target = released or self.applied or self.controller.cfg.max_cap
        # The new title has its own profile in the driver, exactly as the first
        # one did: the limiter moves there before the cap is written, so the
        # number lands in the profile this game reads.
        followed = self._follow_profile(name)
        self.controller.note_external_cap(target)
        self.applied = self._apply(target)
        self._reseed_pending = True
        if self.on_retarget is not None:
            self.on_retarget(name)
        return (f"now following {name} (no frames came from {old}); "
                f"frame limit -> {self.applied} until it is measured"
                + (f"; {followed}" if followed else ""))

    def _follow_profile(self, name: str) -> str:
        """Ask the limiter to steer this game's own driver profile.

        Only a backend with per-game profiles has anything to say here - the
        Radeon one is a single setting for the machine - so it is asked for the
        method rather than assumed to have it. A backend that cannot find the
        profile keeps the one it has, and its own sentence is what the window
        shows; the loop never fails over it.
        """
        setter = getattr(self.cap, "set_game", None)
        if not callable(setter) or not name:
            return ""
        try:
            return setter(name) or ""
        except Exception:  # noqa: BLE001 - the base profile still holds a cap
            return ""

    # -- foreground -------------------------------------------------------
    def _background_cap(self, applied: int) -> tuple[int, str]:
        """Drop the cap while some other application is in front.

        A game that keeps rendering behind the desktop is burning the card for
        frames nobody sees, which is what NVIDIA's per-profile "background
        application max frame rate" exists to stop. Chill's own floor is 30 FPS,
        so that is the lowest this can ask for, whatever the setting says.

        Dropping the cap takes two windows naming the *same* other application,
        because a game can report a different foreground for a moment while a
        window settles, and a background cap applied to a game in play is a
        stutter in the middle of play. A background cap that is not applied is
        the cheaper mistake, so any doubt keeps the cap as it is.

        Handing it back takes one window naming the game: the player looking at
        their game is not something to wait on, and leaving the 30 in force for
        an extra second is a second of play at the wrong rate. A read that flaps
        between the game and a browser used to alternate the cap between 30 and
        138 every two seconds (2026-12-06), and what stopped that was the hold,
        not a slower hand-back: a cap that was handed back is not re-armed for
        BACKGROUND_HOLD_S, so the next flap cannot write the 30 again.
        """
        if self._vsync_hold:
            # A run that handed its limit back to the driver (vsync holding a
            # screen that does not vary its rate) has no cap to lower, and
            # writing one here would be the second cap that case exists to
            # avoid.
            return applied, ""
        wanted = self.controller.cfg.background_fps
        if not self.process_name:
            return applied, ""
        if not wanted:
            # Switched off while the game was behind another window: the low cap
            # in force was written by this feature and nothing else hands it
            # back, so it stayed for the rest of the run and the game flipped
            # between it and the cap every time the foreground was
            # misread (2026-12-06, 30 <-> 111 FPS with the switch off).
            if self._background:
                self._resume_foreground()
                return self.applied, f"background limit off: frame limit -> {self.applied}"
            return applied, ""
        owner, foreground = self._foreground_owner()
        game = self.process_name.lower()
        if owner != "other":
            # The read names the game, this program's own window, or nothing at
            # all ("" or "unknown"): none of those is another application taking
            # the foreground, so the count of one starts again. The app's own window in front is
            # the player looking at it while the game keeps rendering behind,
            # and capping the game to 30 for that read back as "foreground
            # misread" on every second window, rewriting the cap every four
            # seconds.
            self._background_seen = 0
            self._background_name = ""
            if self._background and owner == "game":
                # One window is the player back in their game: the cap goes back
                # at once. The ten-second hold is what keeps the read that
                # flapped between a browser and the game from re-arming the 30 a
                # window later (2026-12-06).
                self._background_hold_until = (time.monotonic()
                                               + BACKGROUND_HOLD_S)
                self._resume_foreground()
                return self.applied, f"foreground: frame limit -> {self.applied}"
            return applied, ""
        if not process_running(game):
            # The followed game has closed. The cap in force is owed to it, and a
            # driver cap applies to every application: holding it throttles the
            # game the player started next. Hand it back, and let the retarget
            # decide who to follow. This runs whether or not the background cap
            # had been applied: a game quit from the desktop left its last
            # cap behind (2026-12-06, quit WWM at 52 and Wardogs opened
            # under 52), and the ceiling is the only honest number to leave.
            target = (self.display_cap or self.controller.cfg.display_cap()
                      or self._foreground_cap or applied)
            released = not self._background and applied >= target
            self._background = False
            self._background_seen = 0
            self._background_name = ""
            self._foreground_cap = None
            if released:
                return applied, ""
            self.controller.note_external_cap(target)
            self.applied = self._apply(target)
            self._previous = None
            self._previous_busy = None
            return self.applied, (f"{self.process_name} has closed: "
                                  f"frame limit -> {self.applied}")
        if self._background_off:
            # Three background caps in a row that the driver never applied: it
            # is not going to hold one now, and writing it again every few
            # seconds is exactly the storm this produced on 2026-12-06. Left
            # off until the run follows a different title.
            return applied, ""
        if foreground != self._background_name:
            # A different application each window is a read that is flapping,
            # not two applications taking turns: the count starts again rather
            # than adding two different names into one confirmation.
            self._background_name = foreground
            self._background_seen = 0
        self._background_seen += 1

        if self._background_seen < BACKGROUND_CONFIRM or self._background:
            return applied, ""
        if time.monotonic() < self._background_hold_until:
            # This cap was handed back a moment ago; re-arming it on the next
            # window is how 30 and 138 alternated every two seconds.
            return applied, ""
        target = max(int(wanted), self.cap.min_limit)
        if target >= applied:
            # The game is already at or under the background rate, so writing a
            # cap would only risk a visible change for no gain.
            return applied, ""
        self._foreground_cap = applied
        self._background_target = target
        self._background = True
        self.controller.note_external_cap(target)
        self.applied = self._apply(target)
        self._previous = None
        self._previous_busy = None
        return self.applied, f"background: frame limit -> {self.applied} ({foreground})"

    def _apply(self, target: int) -> int:
        """Write the dynamic frame limit."""
        self.applied = self.cap.apply_cap(target)
        return self.applied

    def _wants_release(self, vsync: bool | None) -> bool:
        """Whether this window asks for DFL's own limit to be handed back.

        Only vsync on a screen that does not vary its rate does that: the screen
        holds the rate, so a second limit at the same number has nothing to do.

        Two windows in a row, and a window with no reading keeps the state it
        found, because this decision writes and unwrites the driver cap. A
        window of frames that do not agree, or one that is too short to say,
        used to flip it: on 2026-12-11 that showed up as a stutter that repeated
        every second, and it was DFL's own limit coming and going.
        """
        cfg = self.controller.cfg
        if vsync is None:
            wanted = self._vsync_only
        else:
            wanted = bool(vsync and cfg.vrr is False
                          and cfg.display_hz is not None
                          and float(cfg.display_hz) <= WHOLE_RATE_HZ)
        if wanted == self._vsync_only:
            self._release_flip = 0
            return wanted
        self._release_flip += 1
        if self._release_flip < 2:
            return self._vsync_only
        self._release_flip = 0
        return wanted

    def _release_limit(self) -> None:
        """Take DFL's own frame limit off the driver; the screen holds the rate.

        vsync on a screen that does not vary its rate caps the game at the
        refresh by itself, so a second limit at the same number is one cap too
        many (2026-12-11). The player's own settings are what comes back - the
        snapshot the window saved before the run - and the driver's top is the
        fallback when there is none to put back: at the screen's rate it holds
        nothing, which is as close to no limit as this can get.
        """
        state = None
        try:
            state = adlx_chill.load_snapshot()
        except Exception:  # noqa: BLE001 - a missing snapshot is not a failure
            state = None
        if state is not None:
            try:
                self.cap.restore(state)
                self.applied = None
                self._previous = None
                self._previous_busy = None
                return
            except Exception:  # noqa: BLE001 - an unusable snapshot is no failure
                pass
        self.applied = self._apply(int(self.cap.max_limit))
        self._previous = None
        self._previous_busy = None

    def _vsync_sentence(self, kind: str) -> str:
        """The sentence a vsync change earns, in the numbers of this window.

        Built here rather than where the change was read: a window that also
        moved the cap used to say "stays at 57" next to "frame limit -> 60"
        (2026-12-11), because the number was taken before the step.
        """
        applied = self.applied
        if kind == "vrr":
            return (f"vsync is {'on' if self._vsync_now else 'off'}: the screen "
                    f"varies its rate, so the ceiling stays at {applied}")
        if kind == "released":
            return ("vsync is on and the screen does not vary its rate: the "
                    "screen holds the rate by itself, so DFL is not adding a limit")
        if kind == "retaken":
            return ("vsync is off or the screen varies its rate: DFL takes the "
                    f"frame limit up again (-> {applied})")
        if kind == "on":
            return ("vsync is on: the screen holds the rate itself, so the "
                    f"frame limit stays at {applied}")
        if kind == "off":
            return ("vsync is off: the screen is not a ceiling now, so the "
                    f"frame limit may run above {self._panel_hz:g} for a lower "
                    "delay")
        return ""

    def _set_panel_rate(self, hz: float) -> int | None:
        """Use ``hz`` as the rate the panel is fed; return a cap to write, if any.

        ``max_cap`` was narrowed to the panel's ceiling when the run started and
        has to follow the number the cap is compared with, or a later step climbs
        straight back over a rate that was just measured. ``adopt`` brings a cap
        above the new ceiling down at once and hands back the figure to write.
        """
        cfg = self.controller.cfg
        cfg.display_hz = hz
        ceiling = cfg.display_cap()
        if ceiling is not None:
            cfg.max_cap = min(int(self.cap.max_limit),
                              max(int(ceiling),
                                  int(cfg.min_cap) + int(cfg.step)))
        moved = self.controller.adopt(cfg)
        self.display_cap = cfg.display_cap()
        return moved

    def _unhalve(self) -> str:
        """Give the panel's own ceiling back after a run had halved it.

        The switch is what asked for the half ceiling, so turning it off ends the
        derivation with it: the panel's rate comes back, and the cap comes back
        under it at once rather than climbing there a step at a time, because the
        loop's own steps were measured against the half ceiling.
        """
        if not self._generated:
            return ""
        self._generated = False
        self._generated_windows = 0
        self._plain_windows = 0
        moved = self._set_panel_rate(self._panel_hz)
        if moved is not None:
            self.applied = self._apply(moved)
            self._previous = None
            self._previous_busy = None
        return ("frame generation compatibility is off: the ceiling is back to "
                f"{self._panel_hz:g} Hz ({self.display_cap} FPS)")

    def _note_frame_generation(self, ratio: float | None,
                               share: float | None = None) -> str:
        """Halve the ceiling while the panel is shown twice what the game presents.

        Frame generation - DLSS 3, FSR 3, and the drivers' own interpolation -
        leaves the game presenting at half the rate the panel is fed, so the rate
        the cap has to stay under is half the panel's. This is the one figure the
        run has to derive rather than read: the Display Hz box and the game's own
        display both name the panel, and neither knows the driver is doubling.

        Two readings say it. Two display changes per present is the first: a
        signature an ordinary game does not produce (1.00 on this machine's
        captures). The panel's own refresh can hide that one - with the screen at
        144 Hz fed 103 FPS, the panel simply changes at its own rate and the
        figure reads 1.39 (2026-12-09, wwm.exe with FSR generation on). So the
        frames are asked as well: generation paces every other present inside
        Present() to make room for the inserted one (see
        frametimes.paced_share), and half a window spent waiting is the same
        doubling read from the game instead of from the panel.

        Either reading has to hold for three windows, because halving the ceiling
        on a misread costs half the frame rate. A window between the readings
        changes nothing.

        None of this happens unless the player turned Frame Generation
        Compatibility on: the half ceiling was measured worse than no cap at all
        on 2026-12-09, so it is asked for rather than assumed. With the switch
        off the rate on screen is the rate the cap is compared with, and a run
        that had halved its ceiling gives it back.
        """
        if not getattr(self.controller.cfg, "fg_compat", False):
            return self._unhalve()
        if not self._panel_hz or self.display_cap is None:
            return ""
        doubled = ratio is not None and ratio >= frametimes.GENERATED_RATIO
        if not doubled and share is not None:
            low, high = frametimes.DOUBLED_SHARE
            doubled = low <= share <= high
        if doubled:
            self._generated_windows += 1
            self._plain_windows = 0
        elif ratio is not None and ratio <= frametimes.PLAIN_RATIO:
            self._generated_windows = 0
            self._plain_windows += 1
        else:
            # Neither reading: an ambiguous window cannot add to a streak that
            # halves the ceiling, so the streak starts again.
            self._generated_windows = 0
            return ""
        if not self._generated and self._generated_windows >= FG_CONFIRM_WINDOWS:
            self._generated = True
            self._generated_windows = 0
            half = self._panel_hz / 2.0
            moved = self._set_panel_rate(half)
            if moved is not None:
                self.applied = self._apply(moved)
                self._previous = None
                self._previous_busy = None
            return (f"frame generation is on: the panel is fed twice for every "
                    f"frame the game presents, so the ceiling is {half:g} Hz "
                    f"({self.display_cap} FPS)")
        if self._generated and self._plain_windows >= FG_CLEAR_WINDOWS:
            self._generated = False
            self._plain_windows = 0
            moved = self._set_panel_rate(self._panel_hz)
            if moved is not None:
                self.applied = self._apply(moved)
                self._previous = None
                self._previous_busy = None
            return (f"frame generation has stopped: the ceiling is back to "
                    f"{self._panel_hz:g} Hz ({self.display_cap} FPS)")
        return ""

    def _note_self_limited(self, fps: float, busy: float | None,
                           spread: float | None) -> str:
        """Say once that the game, not the card, is setting this rate.

        A title that holds a rate of its own - Elden Ring's 60 FPS lock - leaves
        the cap with nothing to do: the loop only raises a cap the game is
        reaching, and this one is nowhere near the ceiling. There is no cap that
        can raise it, so the sentence is the whole answer, and the GPU reading
        beside it is why the window would otherwise read as wasted headroom.

        It is a statement about the windows just seen, not a setting. Learning
        the rate as a ceiling is the one thing this must not do: a cutscene some
        games lock to 60 is a rate of its own too, and a cap lowered to it would
        still be at 60 when the cutscene ended.
        """
        cfg = self.controller.cfg
        quiet = busy is not None and busy < cfg.low_usage - cfg.hold_margin
        steady = spread is not None and spread <= 1.15
        if (not quiet or not steady or fps <= 0 or not self.applied
                or fps >= self.applied * 0.97):
            self._limited_rate = None
            self._limited_windows = 0
            self._limited_said = False
            return ""
        rate = self._limited_rate
        if rate is None or abs(fps - rate) > max(1.0, rate * 0.02):
            self._limited_rate = fps
            self._limited_windows = 1
            self._limited_said = False
            return ""
        self._limited_windows += 1
        if self._limited_said or self._limited_windows < SELF_LIMITED_WINDOWS:
            return ""
        self._limited_said = True
        return (f"{self.process_name} is holding {fps:.0f} FPS by itself with the "
                f"GPU at {busy:.0f}%: the frame limit at {self.applied} has nothing to "
                "steer")

    def _note_panel_bound(self, render: float | None = None,
                          busy: float | None = None) -> str:
        """Say once that the screen, not the card, is what holds the rate down.

        A card 10% faster than the panel cannot put the band's 89-94% busy on
        any cap the panel allows: the frames above the refresh are rendered and
        never shown, so the GPU reading under the ceiling is low by construction.
        Without the sentence that reads as headroom the loop failed to use, and
        the question it raises - why is the card at 55%? - has one answer.

        The sentence has to name a real scene, or it is a nonsense figure said at
        the wrong moment. On the 2026-12-11 60 Hz run it fired on the desktop at
        the start, with the card at 1.8% busy: "this scene could run 3418 FPS".
        Three guards keep it for gameplay. A window that presented well above
        the limit is a menu or a loading path, not a scene held by the screen. A
        window where the card did almost nothing is a desktop, and its busy is
        too small to divide by. And the card has to be at the limit, not under it.

        It is said once per run. The state is a fact about the scene and the
        screen, not a decision, so repeating it every second would be noise.
        """
        if self._panel_bound_said or not self.controller.panel_bound:
            return ""
        ceiling = self.display_cap or self.controller.cfg.display_cap()
        if not ceiling:
            return ""
        if busy is None or busy < PANEL_BOUND_MIN_BUSY:
            return ""
        if render is not None and render > ceiling * 1.05:
            return ""
        # The figure is this window's own: busy b at cap C means C * 100 / b
        # with the whole frame to itself. The controller's estimate is one
        # window older here, and on the 2026-12-11 run it was measured on the
        # desktop: a game window at 56.6% busy was said to reach 1758 FPS.
        natural = float(self.controller.cap) * 100.0 / float(busy)
        self._panel_bound_said = True
        return (f"the screen is the limit here: this scene could run "
                f"{natural:.0f} FPS and the screen shows {ceiling} FPS at most, "
                "so the idle GPU is the screen's doing")

    def _learned_cap(self) -> int | None:
        """The cap this title last settled at, or None when nothing is learned.

        The tripwire lands on it instead of walking down from the cap a menu
        left behind. It is the figure the next run already starts from
        (``prepare``), clamped the same way, so the tripwire and a fresh start
        agree on where this game's cap belongs.
        """
        if self.memory is None:
            return None
        cfg = self.controller.cfg
        return learning.start_cap(self.memory.envelope, cfg.min_cap,
                                  cfg.max_cap)

    @staticmethod
    def _merged(note: str, alarm: str) -> str:
        """A window's own line and the warning, when it managed both.

        The step text used to replace the warning, which is the one line worth
        reading when a cap is ignored.
        """
        if note and alarm:
            return f"{note}; {alarm}"
        return note or alarm

    def _note_over_cap(self, note: str, over: bool,
                       present_ms: float | None = None) -> str:
        """Count windows spent above the cap, and say why once the count adds up.

        One slow window is a hitch; three in a row at 1.3x the cap is a cap that
        is not holding. The sentence goes out once per episode and the count is
        cleared as soon as a window comes back under the cap, so a driver that
        keeps refusing produces one line rather than one on a timer.

        An episode that lasts OVER_CAP_SUSTAINED windows is escalated once more:
        a game at twice its cap for eight seconds is not a menu, and the menu
        sentence - which asks for nothing and leaves the cap as it is - is what
        let ten minutes of it run (2026-12-06).
        """
        if not over:
            self._over_cap = 0
            self._reasserted = False
            self._escalated = False
            return note
        self._over_cap += 1
        unheld = (present_ms is not None
                  and present_ms < frametimes.LIMITER_PRESENT_MS)
        now = time.monotonic()
        due_again = (self._escalated
                     and now - self._escalated_at >= ESCALATE_AGAIN_S)
        if ((self._over_cap >= OVER_CAP_SUSTAINED
             or (unheld and self._over_cap >= OVER_CAP_QUICK))
                and (not self._escalated or due_again)):
            self._escalated = True
            self._escalated_at = now
            self._reasserted = True
            return (note + "; " if note else "") + self._sustained_note(present_ms)
        if self._over_cap < 3 or self._reasserted:
            return note
        self._reasserted = True
        return (note + "; " if note else "") + self._over_cap_note()

    def _sustained_note(self, present_ms: float | None = None) -> str:
        """What a cap ignored for seconds is told, rather than for one window.

        The menu sentence is right for a loading screen and wrong here: a game
        that has presented twice its cap for this long, with the driver
        reporting the cap as set, has not been limited at all. The number is
        written once more - after the burst has passed, not every other second,
        because the write storm was part of that ten minutes - and the window is
        told what the frames did, so the next one either holds or says it again.
        """
        seconds = int(round(float(getattr(self, "_over_cap", 0))))
        if present_ms is not None and present_ms < frametimes.LIMITER_PRESENT_MS:
            why = (f"nothing was waiting inside Present ({present_ms:.2f} ms), so "
                   "the frame limit never reached the driver")
        else:
            why = f"the driver reports {self.applied} set"
        written = self._reassert_cap()
        return (f"{self.process_name} presented above the frame limit for {seconds} s "
                f"with {why}, so it is not in force: {written}")

    def _reseed_repeats(self, fps: float) -> bool:
        """Whether a stale cap was re-seeded to this rate a moment ago.

        A re-seed says the cap was left behind by a loading screen and the game
        is now delivering more. Saying it again ten seconds later, to within a
        few percent, means the write did not take: repeating it is a write every
        other second (2026-12-06, 136 and 138 alternating while the game ran at
        279 FPS), which is a worse fault than the stale cap it was meant to fix.
        The window is then counted above the cap instead, and that escalation
        writes the number once.
        """
        if self._reseeded is None:
            return False
        when, rate = self._reseeded
        return (time.monotonic() - when < RESEED_QUIET_S
                and abs(fps - rate) <= max(2.0, rate * 0.05))

    def _land_below(self, rate: float, busy: float | None) -> int | None:
        """The cap to write instead of walking down, when the cap has no grip.

        The loop steps a cap down two FPS at a time, which finds the band when
        the cap is the thing holding the frames back. A cap above the rate the
        game reaches holds nothing: the card is the limit, so the rate and the
        load do not move however far the number falls, and the walk spends a
        minute or more at 100% busy before it can start to bite. The figure that
        ends it is the one a run starts from - the rate placed in the band - so
        it is written once instead, and the normal stepping carries on from a
        number that does something.

        What says the cap is not doing anything is the window, not the number: a
        step down that leaves the rate where it was, with the card still pinned
        at the top of the band, bought nothing. Two in a row is the answer. A
        rate that moves with the cap is a cap doing its job, and the walk goes on
        - which is what keeps this from fighting the raise the controller makes
        when the card has room again.
        """
        cfg = self.controller.cfg
        if not rate or not self.applied:
            return None
        if (busy is None or busy < cfg.high_usage
                or self.applied <= rate * 1.02):
            self._no_grip = 0
            return None
        previous = self._previous
        flat = (previous is not None
                and abs(rate - previous[1]) <= max(1.0, previous[1] * 0.02))
        self._no_grip = self._no_grip + 1 if flat else 0
        if self._no_grip < NO_GRIP_STEPS:
            return None
        target = self.controller.seed_cap(rate, busy)
        if target >= self.applied:
            return None
        now = time.monotonic()
        if self._landed is not None:
            when, landed_rate = self._landed
            if (now - when < LAND_QUIET_S
                    and abs(rate - landed_rate) <= max(2.0, landed_rate * 0.05)):
                return None
        self._landed = (now, rate)
        self._no_grip = 0
        return target

    def _foreground_owner(self) -> tuple[str, str]:
        """Who the window in front belongs to, as one of three answers.

        ("game", "") when the read names the followed game, ("app", "") when it
        names this program or cannot be read at all - the player looking at the
        app is not another application, and neither is a read that failed - and
        ("other", name) otherwise. Both the background cap and the check that
        keeps it off a game in play read the foreground the same way, so they
        cannot disagree about who is in front.
        """
        front = foreground_app().lower()
        # "unknown" is foreground_app() failing - GetForegroundWindow returned
        # nothing, or the query threw - and an empty read is the same failure
        # telling it differently. Neither is evidence of another application:
        # counting them toward the confirmation dropped a game in play to 30 FPS
        # because a read that could not see the window came back empty-handed.
        if not front or front == "unknown" or front in _self_names():
            return "app", ""
        if front == (self.process_name or "").lower():
            return "game", ""
        return "other", front

    def _game_in_front(self) -> bool:
        """Whether the foreground read names the followed game right now."""
        return self._foreground_owner()[0] == "game"

    def _over_cap_note(self) -> str:
        """Ask the driver why the cap is not holding; put it back only if it was taken.

        Frames well above a cap say it is not in force; they do not say why. A
        cap the driver still has enabled and the game runs through is the game's
        own menu or loading path - a preview frame with no world in it, at 985
        FPS - and the cap catches gameplay again as soon as the match starts.
        Rewriting the same number every few seconds would be a write loop that
        changes nothing, so that case is only described. A cap that is not
        enabled at all was taken, and Radeon Anti-Lag is the setting that takes
        it: that is the case the write is for.
        """
        try:
            held = self.cap.state().enabled
        except Exception:  # noqa: BLE001 - a cap that cannot be read is left alone
            held = True
        if held:
            # A cap the driver reports as set and a game that presents frames
            # above it is not this program writing the wrong number and not
            # something left in AMD Software: it is the profile-less case, the
            # game's own menu, loading screen or cutscene drawing ahead of the
            # cap because there is no world in the frame to hold it back. The
            # old sentence sent the player to delete a per-game profile that did
            # not exist, so this one says what is happening and asks for nothing
            # - menus are allowed to run wild (2026-12-06).
            return (f"the driver holds {self.applied} and {self.process_name} "
                    "presented frames above it on its own menu or loading path - "
                    "menus are not gameplay, so the frame limit is left as it is")
        return self._reassert_cap()

    def _note_unheld(self, fps: float) -> str:
        """Count a cap the game is not held to, and write it again when it adds up.

        The louder episode above waits for 1.3x, and a cap the driver has been
        talked out of never gets there: it reads as about a tenth over, which is
        exactly what an ignored cap looks like (2026-12-08: wwm.exe at 81 FPS
        under the caps 73, 71, 69 and 67 this loop wrote every two seconds, with
        the log saying only that the cap had moved). Anti-Lag is what takes the
        slot - a game profile turns it back on for the game, Chill reads back as
        enabled and limits nothing - and the write that cleared it once clears it
        again.

        Three windows over UNHELD_MARGIN is a cap that is not in force; one is a
        hitch, and any window that comes back under it clears the count.
        """
        if (self._background or fps <= 0 or not self.applied
                or fps <= self.applied * UNHELD_MARGIN):
            self._unheld_windows = 0
            return ""
        self._unheld_windows += 1
        if self._unheld_windows < UNHELD_WINDOWS:
            return ""
        # The count is not cleared here: it is what tells the loop this window is
        # not a measurement to steer on, and a cap that is still out of force on
        # the next window must not be stepped down for it either.
        if self._unheld_off:
            return ""
        now = time.monotonic()
        if now - self._unheld_at < UNHELD_AGAIN_S:
            return ""
        self._unheld_at = now
        self._unheld_episodes += 1
        if self._unheld_episodes >= UNHELD_EPISODES:
            # Saying it again would be a write every twenty seconds for the rest
            # of the run: the honest answer is that this game's own profile owns
            # the setting, which no write from here can get past.
            self._unheld_off = True
            return (f"the {self.applied} frame limit keeps being taken back while "
                    f"{self.process_name} runs at {fps:.0f} FPS: "
                    + self._unheld_owner())
        return (f"the {self.applied} frame limit is not holding ({fps:.0f} FPS): "
                + self._reassert_cap())

    def _unheld_owner(self) -> str:
        """Who owns the frame limit this game is not being held to.

        Both vendors keep a per-game profile that can carry its own frame rate
        limit, and the one written here is the base profile: the per-game one
        wins. The two name it differently, and this said "AMD Software profile
        owns Radeon Chill" on every card - on 2026-12-11 an NVIDIA report named
        a control panel that machine does not have.
        """
        if getattr(self.cap, "backend", "amd") == "nvidia":
            return ("this game's own profile in NVIDIA Control Panel sets its "
                    "own frame rate limit, and the frame limit written here "
                    "cannot get past it")
        return ("this game's own AMD Software profile owns Radeon Chill for "
                "it, and the frame limit cannot be written past that")

    def _reassert_cap(self) -> str:
        """Write the cap the game is not being held to, once more.

        Something else claiming the driver's cap slot - Radeon Anti-Lag is the
        one that does it, and a game profile reloaded mid-run does it too -
        leaves the feature off while the loop believes it is on. Rewriting the
        same number re-enables the feature and clears what took its place, so
        the cap comes back instead of being reported as missing.
        """
        try:
            self._apply(self.applied)
        except Exception as exc:  # noqa: BLE001 - a refused write is a note, not a stop
            return f"the driver refused the frame limit again: {exc}"
        # The write reports what it had to clear, because it is the write that
        # asked: Anti-Lag taking the slot is a different fault from a cap that
        # quietly stopped, and only the write knows which this was.
        if getattr(self.cap, "write_took_anti_lag", False):
            return ("Radeon Anti-Lag had taken its place: turned off again, frame limit "
                    f"back at {self.applied}")
        return f"written again, frame limit back at {self.applied}"

    def request_config(self, cfg) -> None:
        """Ask for new numbers; this thread takes them at its next window."""
        self._cfg_request = cfg

    def _adopt_config(self) -> None:
        """Take the numbers the window handed over, here where the driver is.

        A cap above the new ceiling comes down at once - the panel never shows
        those frames, so leaving it there spends the GPU for nothing. The run's
        own history was measured under the old ceiling, so it starts again.
        """
        cfg, self._cfg_request = self._cfg_request, None
        if cfg is None:
            return
        # The box's rate is the panel's again, so frame generation has to be
        # derived from it once more rather than inherited from the old numbers.
        self._panel_hz = cfg.display_hz
        if not getattr(cfg, "fg_compat", False):
            # The switch was turned off mid-run: the half ceiling is no longer one
            # this run derives, so the panel's own rate is the ceiling again. The
            # new numbers below bring the cap under it.
            self._generated = False
            self._generated_windows = 0
            self._plain_windows = 0
        if self._generated and self._panel_hz:
            moved = self._set_panel_rate(self._panel_hz / 2.0)
        else:
            moved = self.controller.adopt(cfg)
        self.display_cap = cfg.display_cap()
        self._previous = None
        self._previous_busy = None
        if moved is not None and self._background:
            # The game is behind another window and 30 FPS is in force, so the
            # driver keeps it. What has to change is the number the game gets
            # back: the panel rate box can fall below a cap taken before it was
            # edited, and the restore below used to hand back the old, higher
            # one - "lowering Display Hz does not lower the cap" (2026-12-07).
            self._foreground_cap = moved
        elif moved is not None:
            self._apply(moved)

    def _resume_foreground(self) -> None:
        """Give the dynamic frame limit back when the game is the one in front again."""
        self._background = False
        self._background_seen = 0
        self._background_name = ""
        self._background_miss = 0
        # The panel's ceiling when the figure this feature took is not known: a
        # cap left at 30 FPS because the game was behind the desktop is the one
        # mistake worth never making.
        target = self._foreground_cap or self.display_cap or self.applied
        if self.display_cap:
            # A ceiling lowered while the game was behind the desktop applies to
            # the cap it comes back to as well as to the next step.
            target = min(int(target), int(self.display_cap))
        self._foreground_cap = None
        self.controller.note_external_cap(target)
        self.applied = self._apply(target)
        self._previous = None
        self._previous_busy = None

    def run(self, on_window: Callable[[WindowEvent], None],
            stop: Callable[[], bool] | None = None,
            duration: float = 0.0,
            on_rows: Callable[[list[dict]], None] | None = None) -> None:
        """Capture windows until ``stop()`` is true, ``duration`` elapses, or Ctrl+C.

        ``on_rows`` receives the raw PresentMon rows of every completed window.
        The comparison command needs the frames themselves, not the per-window
        summary, so that a run steered by this loop is measured with exactly the
        same statistics as a run held by a fixed cap.
        """
        if self.exe is None or not self.process_name or self.applied is None:
            raise RuntimeError("prepare() must run before run()")
        started_at = time.monotonic()
        deadline = started_at + duration if duration else None
        # Windows in a row that captured nothing, and how often the loop has
        # already changed application: a caption or a protected window can
        # never be captured, so the search has to end.
        empty = 0
        switches = 0
        # Windows in a row with no frame at all from a game that is alive and in
        # front: see BLIND_RESTART_WINDOWS.
        silent = 0
        # One capture for the whole run, drained a window at a time. Starting the
        # capture tool afresh every second meant a process spawn and an ETW
        # session start and stop sixty times a minute, and the player feels that
        # as a hitch even though every frame still presents on time.
        # No process filter: a filtered session ends with its process, and the
        # loop then stopped and left the cap frozen (2026-12-04: Where Winds
        # Meet closed, Wardogs started, and the menu sat at the old 66 FPS for
        # 20 minutes, with no background cap either). Windows are filtered to
        # the followed game below instead, which is the same frames.
        session_seconds = (duration + 60.0) if duration else 6 * 3600.0
        session = frametimes.LiveCapture(self.exe, None, session_seconds)
        try:
            while deadline is None or time.monotonic() < deadline:
                if stop is not None and stop():
                    break
                if session.poll() is not None:
                    # PresentMon exited: its own time limit, or a fault. A run
                    # that is still wanted gets a fresh session rather than a
                    # stream that quietly stopped. Backing off a second keeps a
                    # capture tool that cannot start from spinning.
                    # Which way it ended is the whole diagnosis: 19 restarts in
                    # one 20-minute session (2026-12-07) cost a second each and
                    # the log could not say whether the tool had reached a limit
                    # of its own or had faulted.
                    code = session.poll()
                    session.close()
                    time.sleep(1.0)
                    session = frametimes.LiveCapture(self.exe, None,
                                                     session_seconds)
                    on_window(WindowEvent(time.monotonic() - started_at, 0.0, None,
                                          None, self.applied, 0,
                                          "window skipped: capture session "
                                          f"restarted (exit {code})",
                                          False, True))
                    continue
                self._adopt_config()
                applied, background_note = self._background_cap(self.applied)
                self.applied = applied
                # Watch for saturation while the capture runs.
                armed_fps = (self._previous[1]
                             if (self._previous is not None and not self._background
                                 and self._previous[0] == self.applied
                                 # Only a window that was sitting at the cap is a
                                 # baseline: the driver's counter reads the cap
                                 # itself when it is limiting, and comparing a
                                 # menu's 985 FPS against that 138 fired the
                                 # tripwire on a scene change that had already
                                 # opened the game 20 FPS below the ceiling.
                                 and self._previous[1] <= self.applied * 1.15)
                             else None)
                fired = False
                tripwire_event = ""
                if not self._background and not self._vsync_hold:
                    self.applied, fired, tripwire_event = poll_tripwire(
                        self.cap, self.controller, self.tripwire, self.window,
                        self.applied, armed_fps, self.power.current(), stop,
                        self._previous_busy, learned_cap=self._learned_cap())
                # The tripwire spent the last second watching the driver; the
                # frames are usually in hand by then. The rows cover a window's
                # worth of presenting rather than a wall-clock second, because
                # the capture tool delivers them in buffered bursts.
                rows = session.read_window(self.window, self.window + 3.0)
                self._note_front(rows)
                # The game being played is the one in front. A windowed game keeps
                # the one behind it rendering, so this has to be asked every
                # window and not only when the capture goes empty: otherwise the
                # background cap throttles the game being played to the rate of
                # the one left open behind it (2026-12-06, second game at 30).
                takeover = self._front_game(rows)
                if takeover:
                    moved = self._retarget(rows)
                    if moved:
                        switches += 1
                        empty = 0
                        on_window(WindowEvent(time.monotonic() - started_at,
                                              0.0, None, None, self.applied, 0,
                                              moved, False, True))
                        continue
                # The session carries every application, so the window is the
                # game's own frames: exactly what a process-filtered capture
                # delivered before.
                own = frametimes.rows_for(rows, self.process_name)
                try:
                    stats = frametimes.window_stats(own, measure=self.measure)
                except frametimes.PresentMonError:
                    empty += 1
                    switched = ""
                    note = f"window skipped: no frames from {self.process_name}"
                    # The game the player is looking at is the one in front, and a
                    # windowed game keeps the one behind it rendering, so a
                    # replacement can happen while this process is alive. What it
                    # cannot be is a browser, a shell or Steam: see _front_game.
                    dead = not process_running(self.process_name)
                    if empty >= 2 and switches < 4:
                        switched = self._retarget(rows)
                        if switched:
                            switches += 1
                            empty = 0
                            silent = 0
                            self._gone_since = None
                            note = f"window skipped: {switched}"
                    if dead and not switched:
                        # A closed game is waited for, but not for the rest of the
                        # session: after the player stopped on 2026-12-06 the loop
                        # spent three hours and 7,192 empty windows waiting for a
                        # game that never came, into a log that is capped and
                        # rotated away. A replacement game still takes the run
                        # over inside the wait; after it the cap is handed back
                        # and the run ends.
                        now = time.monotonic()
                        if self._gone_since is None:
                            self._gone_since = now
                        elif now - self._gone_since >= GONE_WAIT_S:
                            target = (self.display_cap
                                      or self.controller.cfg.display_cap())
                            if target and target != self.applied:
                                self.controller.note_external_cap(target)
                                self.applied = self._apply(target)
                            on_window(WindowEvent(
                                now - started_at, 0.0, None, None, self.applied,
                                0,
                                f"{self.process_name} has been closed for "
                                f"{GONE_WAIT_S / 60.0:g} minutes: frame limit -> "
                                f"{self.applied}, stopping", False, True))
                            break
                        else:
                            note = (f"window skipped: {self.process_name} has "
                                    "closed; waiting for the game in front")
                    elif not switched and self._game_in_front():
                        # Alive and in front, and not one frame arrived. A game
                        # in play presents, so this is the capture that has gone
                        # quiet - a swapchain recreated out from under the
                        # session, an ETW session that stopped reporting. The
                        # session is replaced rather than believed.
                        silent += 1
                        if silent >= BLIND_RESTART_WINDOWS:
                            silent = 0
                            session.close()
                            # clear_first: a session whose owner died stays
                            # "Running" and blinds every replacement too, so
                            # replacing it is only worth anything once the
                            # session itself has been stopped (2026-12-08).
                            session = frametimes.LiveCapture(
                                self.exe, None, session_seconds,
                                clear_first=True)
                            note = (f"window skipped: no frame for "
                                    f"{BLIND_RESTART_WINDOWS} windows with "
                                    f"{self.process_name} in front: capture "
                                    "restarted")
                            if getattr(session, "cleared", "") == frametimes.BLOCKED:
                                # Replacing the session again would be the same
                                # blind session: say what has to happen instead.
                                note += (" - but a trace session from an earlier "
                                         "capture is still there and this copy "
                                         "of DFL may not stop it: run DFL as "
                                         "administrator to clear it")
                    on_window(WindowEvent(time.monotonic() - started_at, 0.0, None, None,
                                          self.applied, 0, self._logged(note),
                                          False, True))
                    continue
                if stop is not None and stop():
                    # The user asked to stop mid-window: hand back without writing a
                    # cap they did not wait for.
                    break
                empty = 0
                silent = 0
                self._gone_since = None
                # vsync decides what a slow screen's ceiling means (see
                # AdaptiveConfig.display_cap): with it on the screen holds the
                # rate and the loop stays out; with it off a 60 Hz screen is no
                # ceiling, and the driver's own range opens up for the climb.
                vsync = getattr(stats, "vsync", None)
                cfg = self.controller.cfg
                vsync_kind = ""
                if vsync is not None and vsync != cfg.vsync:
                    self._vsync_now = vsync
                    cfg.vsync = vsync
                    self.controller.fit_bounds(self.cap.min_limit,
                                               self.cap.max_limit, 0.0)
                    self.display_cap = cfg.display_cap()
                    if self.display_cap is None:
                        # A whole-rate screen with vsync off is no ceiling, so
                        # the band opens back up to what the driver allows. The
                        # run narrowed max_cap to the screen when it started,
                        # and a band still under the screen's rate leaves the
                        # loop unable to climb at all (2026-12-11: vsync off,
                        # the game ran at 160, and the limit sat at 60).
                        cfg.max_cap = int(self.cap.max_limit)
                    moved = self.controller.adopt(cfg)
                    # A released run has no limit of its own in the driver, so a
                    # write here would be the second limit that case exists to
                    # remove.
                    if (moved is not None and moved != self.applied
                            and not self._released):
                        self.applied = self._apply(moved)
                        self._previous = None
                        self._previous_busy = None
                    if cfg.vrr is True:
                        vsync_kind = "vrr"
                    elif vsync and self._released:
                        vsync_kind = "released"
                    elif vsync:
                        vsync_kind = "on"
                    else:
                        vsync_kind = "off"
                if vsync is not None:
                    self._vsync_hold = bool(
                        vsync and cfg.display_hz is not None
                        and float(cfg.display_hz) <= WHOLE_RATE_HZ)
                power = self.cap.read_power()
                self.power.observe(power)
                fps = stats.fps
                # With frame generation on, the frames are the rate on screen and
                # the cap is the rate the game renders: half of them. Every
                # comparison with the cap below uses the rendered rate, and the
                # log keeps the rate on screen, which is the one the player sees.
                # One window of lag on the moment it is detected; the note below
                # re-reads it in the window it is said in.
                render = fps / 2.0 if self._generated else fps
                corrected = False
                if (self._background and self._background_target
                        and render > self._background_target * 1.25
                        and not self._game_in_front()):
                    # The frames never fell to the background rate while another
                    # application is still the one in front: the cap is not being
                    # applied, which is a driver fault rather than a misread. Hand
                    # it back - a background cap that is not capping is only a lie
                    # in the log - but do not re-write it every other second: after
                    # BACKGROUND_GIVE_UP episodes the feature is left off for the
                    # rest of the run. One window is not an episode: a single
                    # window that reads high while the next reads the foreground
                    # correctly is the read settling, and handing the cap back for
                    # it was two seconds of uncapped background play per alt-tab
                    # (2026-12-07: 30 -> 77 and 30 -> 82, both corrected on the
                    # window after).
                    self._background_miss += 1
                    if self._background_miss >= BACKGROUND_TRUST_WINDOWS:
                        self._background_miss = 0
                        self._background_fails += 1
                        self._background_off = (self._background_fails
                                                >= BACKGROUND_GIVE_UP)
                        self._background_hold_until = (time.monotonic()
                                                       + BACKGROUND_HOLD_S)
                        self._resume_foreground()
                    corrected = True
                busy = stats.busy_pct
                if busy is None:
                    # PresentMon leaves MsGPUBusy empty on some GPUs, integrated
                    # ones especially. Without a fallback the loop would have no
                    # saturation signal at all and would sit still, so the driver's
                    # utilisation sample stands in: coarser, but present on every
                    # card.
                    busy = self.cap.read_usage()
                # vsync on a screen that does not vary its rate: the screen caps
                # the game at its own rate, so a limit at the same number is one
                # cap too many (2026-12-11). DFL hands the driver its own
                # settings back and stays out until that stops being true.
                only = self._wants_release(vsync)
                self._vsync_only = only
                self.controller.released = only
                if only and not self._released:
                    self._released = True
                    self._release_limit()
                    vsync_kind = "released"
                elif not only and self._released:
                    self._released = False
                    target = self.controller.seed_cap(render, busy)
                    self.applied = self._apply(target)
                    self.controller.note_external_cap(self.applied)
                    self._previous = None
                    self._previous_busy = None
                    vsync_kind = "retaken"
                if self._released:
                    # No limit of DFL's is in the driver, so this window has
                    # nothing to steer: the screen holds the rate. The frames are
                    # still reported, and the next window asks again whether that
                    # is still true. Steering here read a limit that was not
                    # there and ended the whole run on 2026-12-11: the window that
                    # handed the limit back was the window the panel went back to
                    # "Start DFL" by itself.
                    columns = None
                    if not self._columns_logged:
                        columns = session.columns or None
                        if columns:
                            self._columns_logged = True
                    if self.trace is not None:
                        self.trace.write(own)
                    on_window(WindowEvent(time.monotonic() - started_at,
                                          stats.fps, busy, power, None,
                                          stats.stalls,
                                          self._logged(self._vsync_sentence(
                                              vsync_kind)),
                                          not fired, False, stats.display_ms,
                                          frametimes.steps(own, STEPS_PER_WINDOW),
                                          columns, stats.sensors))
                    if on_rows is not None:
                        on_rows(rows)
                    continue
                # The rate the cap is compared with is the rate the panel is fed,
                # and frame generation feeds it twice for every frame the game
                # presents. Settled before this window can step the cap.
                generated = ""
                if not fired and not self._background and not corrected:
                    generated = self._note_frame_generation(
                        getattr(stats, "present_ratio", None),
                        getattr(stats, "present_share", None))
                render = fps / 2.0 if self._generated else fps
                # A cap at the driver's floor that the card is nowhere near pushing
                # against did not come from this loop: it is what a background cap
                # or a stopped run left in the driver. A binding cap can never show
                # the 1.5x the stale-cap branch below needs, so it is recognised
                # here and repaired there.
                now = time.monotonic()
                foreign = (not self._background and not corrected
                           and busy is not None and render > 0
                           and self.applied <= self.controller.cfg.min_cap
                           + self.controller.cfg.step
                           and render <= self.applied * 1.05
                           and busy < self.controller.cfg.low_usage - 15
                           and now - self._repaired_at > 30.0)
                if (self.memory is not None and not self._background
                        and not corrected and not foreign):
                    # A game behind the desktop is not a sample of this title's own
                    # envelope, and neither is a window capped by mistake.
                    self.memory.observe(render, power)
                # Kept apart from the window's own note: the cap moving and the
                # cap being ignored happen in the same window, and the step text
                # used to replace the warning, which is the one line the player
                # needs to see (2026-12-06: a run walked 108 down to 84 FPS with
                # the game at 126 and never said why).
                # Frames this far above the cap are the one case worth asking
                # the capture what it saw: a limiter holds frames inside the
                # Present() call, so a window that spent almost none of it there
                # while the game ran free is a cap that never reached the driver.
                present_ms = None
                if (not self._background and not corrected and self.applied
                        and render > self.applied * 1.3):
                    present_ms = frametimes.present_delay_ms(own)
                alarm = self._note_over_cap(
                    "", not self._background and not corrected and busy is not None
                    and render > self.applied * 1.3, present_ms)
                if not self._background and not corrected and not fired:
                    # A cap that is a tenth off is not a menu and not a hitch: the
                    # frames are saying the driver never took it.
                    alarm = self._merged(alarm, self._note_unheld(render))
                note = background_note or tripwire_event
                # p99/median says how ragged the window was; the controller uses
                # it to refuse a raise into a stuttering scene.
                spread = (stats.p99_ms / stats.median_ms
                          if stats.median_ms else None)
                if self._background or corrected:
                    # The cap in force is ours, not the loop's: a game behind the
                    # desktop says nothing about where this title's cap belongs.
                    if corrected and self._background_off:
                        note = ("the background limit is not being applied here: "
                                f"left off, frame limit -> {self.applied}")
                    elif corrected:
                        note = (f"background limit did not hold at "
                                f"{self._background_target}")
                        if self.applied != self._background_target:
                            note += f": frame limit -> {self.applied}"
                    else:
                        note = background_note or f"background limit {self.applied}"
                    self._previous = None
                    self._previous_busy = None
                elif foreign:
                    # Give it back the way a fresh start does: the panel ceiling
                    # first, so the game is never uncapped, then the cap it should
                    # have been at, from the next window's own measurement.
                    ceiling = self.display_cap or self.controller.cfg.display_cap()
                    if ceiling and ceiling > self.applied:
                        was = self.applied
                        self._repaired_at = now
                        self.controller.note_external_cap(ceiling)
                        self.applied = self._apply(ceiling)
                        self._reseed_pending = True
                        note = (f"frame limit {was} did not come from this loop: released "
                                f"to {self.applied}, re-seeding")
                        self._previous = None
                        self._previous_busy = None
                elif self._reseed_pending and not fired and render > 0:
                    # A retarget released the cap to the ceiling for a title the
                    # loop had just switched to; this window was measured under it,
                    # so it is that game's own rate and the cap belongs just under
                    # it. Seeding beats walking down from the ceiling two FPS at a
                    # time, which is pinning - the one thing this must not do.
                    reseed = self.controller.seed_cap(render, busy)
                    self._reseed_pending = False
                    self.controller.note_external_cap(reseed)
                    self.applied = self._apply(reseed)
                    # The measuring window can be a loading screen, and then the
                    # rate is far above anything the cap can be: say so instead of
                    # quoting 3883 FPS as if it had been applied (2026-12-06).
                    measured = f"{render:.0f} FPS"
                    if self.display_cap and render > self.display_cap:
                        measured += f", above the {self.display_cap} ceiling"
                    note = f"frame limit -> {self.applied} (seeded from {measured})"
                    self._previous = None
                    self._previous_busy = None
                elif (not fired and self.display_cap and self.applied
                        and render > self.applied * 1.5
                        and self.controller.seed_cap(render, busy) > self.applied
                        and not self._reseed_repeats(render)):
                    # The cap is stale, not wrong: a loading screen had driven it
                    # to the floor and the game then delivered 985 FPS, while the
                    # loop climbed two FPS at a time and took fifteen seconds to
                    # get back to the ceiling (2026-12-04). Re-seed from what the
                    # game is delivering instead of walking there - once. A rate
                    # nothing changed since the last re-seed is counted above the
                    # cap instead, which escalates to one rewrite and a sentence
                    # that says the cap is not in force, rather than a write every
                    # other second (2026-12-06).
                    reseed = self.controller.seed_cap(render, busy)
                    self._reseeded = (time.monotonic(), render)
                    self.controller.note_external_cap(reseed)
                    self.applied = self._apply(reseed)
                    note = (f"frame limit -> {self.applied} (frame rate was {render:.0f}, "
                            "well above the frame limit)")
                elif not fired and self._unheld_windows and not self._vsync_hold:
                    # The cap is not in force, so this window is not a measurement
                    # of where it belongs: the card is saturated by frames the cap
                    # never held. Stepping on those walks the number to the floor,
                    # and the write that repairs the cap then drops the game there
                    # (2026-12-08: 50 -> 37 over one stolen cap). The rewrite above
                    # answers this window; the next one measures under a cap that
                    # is really in force.
                    note = note or f"frame limit {self.applied} is not in force: not stepping"
                elif not fired:
                    new_cap = self.controller.update(
                        None, render, busy=busy,
                        hitches=stats.hitches, stalls=stats.stalls,
                        spread=spread, vsync=vsync,
                        held=getattr(stats, "present_share", None))
                    # A step down is only a step when the cap is under the rate
                    # the game reaches; above it the walk changes nothing and
                    # the number is landed on the rate instead (see _land_below).
                    landed = (self._land_below(render, busy)
                              if new_cap is not None and new_cap < self.applied
                              else None)
                    if landed is not None:
                        was = self.applied
                        self.controller.note_external_cap(landed)
                        self.applied = self._apply(landed)
                        note = (f"frame limit {was} held nothing at {render:.0f} FPS: "
                                f"-> {self.applied}, just under the rate the "
                                "card reaches, in one step")
                        self._previous = None
                        self._previous_busy = None
                    elif new_cap is not None:
                        if busy is not None and self.memory is not None:
                            # Where the step happened is where this title's band
                            # belongs, so the band calibrates itself from use: no
                            # separate calibration run for the player to sit through.
                            if new_cap < self.applied:
                                self.memory.note_hot(busy)
                            elif new_cap > self.applied:
                                self.memory.note_cool(busy)
                        self.applied = self._apply(new_cap)
                        note = f"frame limit -> {self.applied}"
                        pred = self.controller.last_prediction
                        # Only mention the trend when it is what crossed the band;
                        # printing it on every step made the log look like the trend
                        # drove decisions it had nothing to do with.
                        if (pred is not None and busy is not None
                                and pred >= self.controller.cfg.high_usage > busy):
                            note += f" (busy {busy:.0f}, trend {pred:.0f})"
                    elif self.controller.limit_hold:
                        # The frames were held in Present() by the limit itself,
                        # so the busy figure is that hold and not the card.
                        note = (f"frame limit {self.applied} is holding the "
                                "frames: not stepping")
                    elif stats.stalls or stats.hitches:
                        note = "held through a stutter"
                else:
                    # This window straddles the drop, so it is not a clean picture of
                    # either state; let the next clean window do the fine tracking.
                    note += " (window not used for tracking)"
                if (not fired and not self._background and not corrected
                        and not foreign):
                    # The sentence about a rate the game is holding by itself,
                    # never a step: the cap it is under is already doing nothing.
                    note = self._merged(note, self._vsync_sentence(vsync_kind))
                    note = self._merged(note, generated)
                    note = self._merged(note, self._note_self_limited(
                        render, busy, spread))
                    note = self._merged(note, self._note_panel_bound(render, busy))
                note = self._merged(note, alarm)
                # A cap that survives several clean windows is one this title can
                # be held at, and the one it was held at for most of the run is
                # where the next run starts. The last cap touched is not that: a
                # heavy final stretch used to be the only thing remembered, so the
                # next run began 20 FPS under what its own opening scene could do
                # (2026-12-06: settled 60 for a scene that ran at 83, then climbed
                # for fifteen seconds).
                if (not fired and not self._background and not corrected
                        and not foreign and self.memory is not None
                        and self.applied
                        and render <= self.applied * HELD_MARGIN):
                    # A window the cap did not hold is not where this title
                    # settled. On 2026-12-08 an inert cap left wwm.exe running
                    # free for a whole session and the loop remembered 138 from
                    # windows nothing had been held at.
                    # One clean window is one decision, so windows are as good a
                    # weight as seconds and do not depend on the clock.
                    self._held[self.applied] = self._held.get(self.applied, 0.0) + 1.0
                    if self.applied == self._settle_cap:
                        self._settle_count += 1
                    else:
                        self._settle_cap, self._settle_count = self.applied, 1
                    if self._settle_count == learning.SETTLE_WINDOWS:
                        settled = learning.settled_from(self._held)
                        if settled is not None and self.memory.note_settled(settled):
                            self.memory.save()
                if not self._background and not corrected:
                    self._previous = (self.applied, render)
                    self._previous_busy = busy
                columns = None
                if not self._columns_logged:
                    columns = session.columns or None
                    if columns:
                        self._columns_logged = True
                if self.trace is not None:
                    self.trace.write(own)
                on_window(WindowEvent(time.monotonic() - started_at, stats.fps, busy,
                                      power, self.applied, stats.stalls,
                                      self._logged(note), not fired,
                                      False, stats.display_ms,
                                      frametimes.steps(own, STEPS_PER_WINDOW),
                                      columns, stats.sensors))
                if on_rows is not None:
                    on_rows(rows)
        finally:
            session.close()
        if self.memory is not None:
            self.memory.save()
