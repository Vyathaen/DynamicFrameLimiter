"""The frame-driven adaptive loop, shared by the window and the command line.

Start used to mean two different things. The window stepped the cap from the
driver's once-a-second utilisation counter, while ``afc watch --signal frames``
steered on per-frame GPU busy with a tripwire and trend prediction. Both now run
this loop, so what is left running overnight is the code path that was measured.

Nothing here touches a user interface: the command line prints the windows it
gets, the window logs them. The loop runs the same way in both.
"""
from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import display, frametimes, learning

def _self_names() -> set[str]:
    """This program's own process names, which are never the game."""
    # Both names: an installed 0.1 build may still be running under the old one.
    names = {"python.exe", "pythonw.exe", "adaptiveframecap.exe",
             "adaptiveframelimiter.exe"}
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

# Window classes that are never a game, whatever the executable is called: one
# entry covers every Chromium UI (browsers, Electron apps, Discord, the old Steam
# shell), one covers Firefox, and the rest are Windows' own shell furniture and a
# console. Games do not come in these classes; a browser or an Electron app does
# not come in any other.
_NOT_GAME_CLASSES = (
    "chrome_widgetwin", "mozilla", "applicationframe", "windows.ui.core",
    "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd",
    "dv2controlhost", "tasklistthumbnailwnd", "consolewindowclass",
    "cascadia_hosting_window_class", "cabinetwclass", "notepad",
)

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
                  hot_busy: float | None = None) -> tuple[int, bool, str]:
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
                if candidate < applied:
                    applied = cap.apply_cap(candidate)
                    controller.note_external_cap(applied)
                    fired = True
                    reason = f"FPS {fps_now:.0f} vs {previous_fps:.0f}"
                    message = (f"tripwire: {reason} -> cap {applied} "
                               f"after {time.monotonic() - started:.2f}s")
        # Poll faster than the driver's 250 ms counter refresh, so the tripwire
        # adds no quantisation of its own.
        time.sleep(min(0.1, max(0.02, deadline - now)))
    return applied, fired, message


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


class FrameLoop:
    """The adaptive loop steered by per-frame data instead of the 1 Hz counter.

    Each window is a short PresentMon capture, so the loop sees real GPU busy
    and real stutters rather than a sampled utilisation figure and an averaged
    frame rate.
    """

    def __init__(self, cap, controller, window: float = 1.0,
                 tripwire: float = TRIPWIRE_PERCENT,
                 process: str | None = None, presentmon: str | None = None) -> None:
        self.cap = cap
        self.controller = controller
        self.window = max(1.0, float(window))
        self.tripwire = float(tripwire)
        self.process = process
        self.presentmon = presentmon
        self.exe: Path | None = None
        self.process_name = ""
        self.applied: int | None = None
        self.power = PowerReference()
        self.memory: learning.TitleMemory | None = None
        self.learned_cap: int | None = None
        self.learned_band = False
        self._settle_cap: int | None = None
        self._settle_count = 0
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
        # What the window should say once when a run starts: a setting the driver
        # had to give up for the cap, or one that caps below it already.
        self.start_notes: list[str] = []
        # How many windows in a row the application in front has presented frames
        # of its own. A full-screen game needs none of this; a windowed one is
        # recognised by it, and a UI that renders once on its way past is not.
        self._front_streak_name = ""
        self._front_streak = 0
        # The last note that was written out. A state that lasts minutes - a game
        # waiting in the background, a closed one, a stall held through - would
        # otherwise be logged once a second for the whole of it (2026-12-06, 40 s
        # of "held through a stutter" and 18 s of "waiting for the game in front").
        self._last_note = ""
        # Told which application the loop is following, when it has to change.
        self.on_retarget: Callable[[str], None] | None = None
        # New numbers handed over by the window while the run is going: the
        # panel's rate can change under it, and the driver is only written here,
        # on the thread that owns it.
        self._cfg_request = None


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
        self.display_cap = display.resolve_display(self.controller.cfg)
        # Fit and start from the rate the game actually delivers: a seed above
        # what the renderer reaches can only open pinned.
        first_fps = first.fps
        # Fit the band to this card before the first write: the defaults assume
        # a desktop GPU playing well above 60 FPS.
        self.controller.fit_bounds(self.cap.min_limit, self.cap.max_limit, first_fps)
        self.memory = learning.TitleMemory(process, gpu=self.cap.gpu_name)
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
        seed = self.controller.seed_cap(first_fps)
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
        self.start_notes = self._start_notes()
        self.exe = exe
        self.process_name = process
        self.power = PowerReference()
        self.power.observe(self.cap.read_power())
        self._previous = None
        self._previous_busy = None
        return exe, process

    def _start_notes(self) -> list[str]:
        """What the window should say once, now that a cap is in force.

        Neither sentence changes a setting. Anti-Lag is the driver's own trade -
        it cannot run with the cap and clears it itself, which is why the note
        reports what happened at the write rather than asking for anything - and
        a Frame Rate Target Control the player set is theirs to keep, unless it
        sits below this cap, where it silently wins and left the loop steering a
        limit the game never sees.
        """
        notes: list[str] = []
        if getattr(self.cap, "write_took_anti_lag", False):
            notes.append("Radeon Anti-Lag was on: the driver cannot run it with the "
                         "cap, so it is off while the cap runs and comes back when "
                         "it stops")
        try:
            state = self.cap.state()
        except Exception:  # noqa: BLE001 - a cap that cannot be read is left alone
            state = None
        if (state is not None and state.frtc_enabled and state.frtc_fps
                and state.frtc_fps < self.applied):
            notes.append(f"FRTC is on at {int(state.frtc_fps)} FPS, below this cap: "
                         "the game cannot pass it, so raise it or turn it off in "
                         "AMD Software")
        return notes

    def _logged(self, note: str) -> str:
        """Say a lasting state once, not once every window.

        The window is still written to the log either way; only the sentence that
        goes with it is dropped when it has not changed, so a game waiting for
        its next switch does not fill the file with the same line.
        """
        if note and note == self._last_note:
            return ""
        self._last_note = note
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
        self.memory = learning.TitleMemory(name, gpu=self.cap.gpu_name)
        self._previous = None
        self._previous_busy = None
        self._settle_cap, self._settle_count = None, 0
        # The background bookkeeping belongs to the old game, and so does its cap.
        # The driver's cap is global, so inheriting the old game's 30 FPS throttled
        # the game the player had just started. Give the new title the panel
        # ceiling - never no cap at all - and let its own measured window seed the
        # figure, exactly as a fresh start does.
        self._background = False
        self._background_seen = 0
        self._foreground_cap = None
        released = self.display_cap or self.controller.cfg.display_cap()
        target = released or self.applied or self.controller.cfg.max_cap
        self.controller.note_external_cap(target)
        self.applied = self._apply(target)
        self._reseed_pending = True
        if self.on_retarget is not None:
            self.on_retarget(name)
        return (f"now following {name} (no frames came from {old}); "
                f"cap -> {self.applied} until it is measured")

    # -- foreground -------------------------------------------------------
    def _background_cap(self, applied: int) -> tuple[int, str]:
        """Drop the cap while some other application is in front.

        A game that keeps rendering behind the desktop is burning the card for
        frames nobody sees, which is what NVIDIA's per-profile "background
        application max frame rate" exists to stop. Chill's own floor is 30 FPS,
        so that is the lowest this can ask for, whatever the setting says.

        Two windows have to agree before anything moves, because a game can
        report a different foreground for a moment while a window settles. Any
        doubt keeps the cap as it is: a background cap applied to a game in play
        is a stutter in the middle of play, while an uncapped game behind the
        desktop only costs some power.
        """
        wanted = self.controller.cfg.background_fps
        if not wanted or not self.process_name:
            return applied, ""
        foreground = foreground_app().lower()
        game = self.process_name.lower()
        # This program's own window in front is not another application: the
        # player is looking at the app while the game keeps rendering behind it,
        # and capping the game to 30 for that read back as "foreground misread"
        # on every second window, rewriting the cap every four seconds.
        if (foreground in ("", "unknown") or foreground == game
                or foreground in _self_names()):
            self._background_seen = 0
            if self._background:
                self._resume_foreground()
                return self.applied, f"foreground: cap -> {self.applied}"
            return applied, ""
        if not process_running(game):
            # The followed game has closed. The cap in force is owed to it, and a
            # driver cap applies to every application: holding it throttles the
            # game the player started next. Hand it back, and let the retarget
            # decide who to follow. This runs whether or not the background cap
            # had been applied: a game quit from the desktop left its last
            # adaptive cap behind (2026-12-06, quit WWM at 52 and Wardogs opened
            # under 52), and the ceiling is the only honest number to leave.
            target = (self.display_cap or self.controller.cfg.display_cap()
                      or self._foreground_cap or applied)
            released = not self._background and applied >= target
            self._background = False
            self._background_seen = 0
            self._foreground_cap = None
            if released:
                return applied, ""
            self.controller.note_external_cap(target)
            self.applied = self.cap.apply_cap(target)
            self._previous = None
            self._previous_busy = None
            return self.applied, (f"{self.process_name} has closed: "
                                  f"cap -> {self.applied}")
        self._background_seen += 1

        if self._background_seen < 2 or self._background:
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
        self.applied = self.cap.apply_cap(target)
        self._previous = None
        self._previous_busy = None
        return self.applied, f"background: cap -> {self.applied} ({foreground})"

    def _apply(self, target: int) -> int:
        """Write the adaptive cap."""
        self.applied = self.cap.apply_cap(target)
        return self.applied

    @staticmethod
    def _merged(note: str, alarm: str) -> str:
        """A window's own line and the warning, when it managed both.

        The step text used to replace the warning, which is the one line worth
        reading when a cap is ignored.
        """
        if note and alarm:
            return f"{note}; {alarm}"
        return note or alarm

    def _note_over_cap(self, note: str, over: bool) -> str:
        """Count windows spent above the cap, and say why once the count adds up.

        One slow window is a hitch; three in a row at 1.3x the cap is a cap that
        is not holding. The sentence goes out once per episode and the count is
        cleared as soon as a window comes back under the cap, so a driver that
        keeps refusing produces one line rather than one on a timer.
        """
        if not over:
            self._over_cap = 0
            self._reasserted = False
            return note
        self._over_cap += 1
        if self._over_cap < 3 or self._reasserted:
            return note
        self._reasserted = True
        return (note + "; " if note else "") + self._over_cap_note()

    def _over_cap_note(self) -> str:
        """Ask the driver why the cap is not holding; put it back only if it was taken.

        Frames well above a cap say it is not in force; they do not say why. A
        cap the driver still has enabled and the game ignores is a title it does
        not manage - the menu at 985 FPS - and rewriting the same number every
        few seconds would be a write loop that changes nothing. A cap that is not
        enabled at all was taken, and Radeon Anti-Lag is the setting that takes
        it: that is the case the write is for.
        """
        try:
            held = self.cap.state().enabled
        except Exception:  # noqa: BLE001 - a cap that cannot be read is left alone
            held = True
        if held:
            # A cap the driver reports as set and a game that runs through it is
            # not this program writing the wrong number: AMD Software keeps a
            # profile per game, and a customised one overrides the cap set here -
            # its own frame-rate tile defaults to off, which is what a player who
            # turned a setting on for one title ends up with. Nothing can be
            # rewritten for that (the write is accepted and the profile discards
            # it), so this is the one place that says what to change.
            return (f"the driver holds {self.applied} and {self.process_name} is "
                    "above it - this game's own AMD Software profile is over"
                    "riding the cap; remove that profile, or enable the cap "
                    "inside it")
        return self._reassert_cap()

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
            return f"the driver refused the cap again: {exc}"
        # The write reports what it had to clear, because it is the write that
        # asked: Anti-Lag taking the slot is a different fault from a cap that
        # quietly stopped, and only the write knows which this was.
        if getattr(self.cap, "write_took_anti_lag", False):
            return ("Radeon Anti-Lag had taken its place: turned off again, cap "
                    f"back at {self.applied}")
        return f"written again, cap back at {self.applied}"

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
        moved = self.controller.adopt(cfg)
        self.display_cap = cfg.display_cap()
        self._previous = None
        self._previous_busy = None
        if moved is not None and not self._background:
            self._apply(moved)

    def _resume_foreground(self) -> None:
        """Give the adaptive cap back when the game is the one in front again."""
        self._background = False
        self._background_seen = 0
        target = self._foreground_cap or self.applied
        self._foreground_cap = None
        self.controller.note_external_cap(target)
        self.applied = self.cap.apply_cap(target)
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
        # One capture for the whole run, drained a window at a time. Starting the
        # capture tool afresh every second meant a process spawn and an ETW
        # session start and stop sixty times a minute, and the player feels that
        # as a hitch even though every frame still presents on time.
        # No process filter: a filtered session ends with its process, and the
        # loop then stopped and left the cap frozen (2026-12-04: Where Winds
        # Meet closed, Wardogs started, and the menu sat at the old 66 FPS for
        # 20 minutes, with no background cap either). Windows are filtered to
        # the followed game below instead, which is the same frames.
        session = frametimes.LiveCapture(
            self.exe, None,
            (duration + 60.0) if duration else 6 * 3600.0)
        try:
            while deadline is None or time.monotonic() < deadline:
                if stop is not None and stop():
                    break
                if session.poll() is not None:
                    # PresentMon exited: its own time limit, or a fault. A run
                    # that is still wanted gets a fresh session rather than a
                    # stream that quietly stopped. Backing off a second keeps a
                    # capture tool that cannot start from spinning.
                    session.close()
                    time.sleep(1.0)
                    session = frametimes.LiveCapture(self.exe, None, 6 * 3600.0)
                    on_window(WindowEvent(time.monotonic() - started_at, 0.0, None,
                                          None, self.applied, 0,
                                          "window skipped: capture session restarted",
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
                if not self._background:
                    self.applied, fired, tripwire_event = poll_tripwire(
                        self.cap, self.controller, self.tripwire, self.window,
                        self.applied, armed_fps, self.power.current(), stop,
                        self._previous_busy)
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
                    stats = frametimes.window_stats(own)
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
                            note = f"window skipped: {switched}"
                    if dead and not switched:
                        note = (f"window skipped: {self.process_name} has "
                                "closed; waiting for the game in front")
                    on_window(WindowEvent(time.monotonic() - started_at, 0.0, None, None,
                                          self.applied, 0, self._logged(note),
                                          False, True))
                    continue
                if stop is not None and stop():
                    # The user asked to stop mid-window: hand back without writing a
                    # cap they did not wait for.
                    break
                empty = 0
                power = self.cap.read_power()
                self.power.observe(power)
                fps = stats.fps
                corrected = False
                if (self._background and self._background_target
                        and fps > self._background_target * 1.25):
                    # The frames never fell to the background rate, so the foreground
                    # was misread - an overlay, a launcher, a borderless window that
                    # never took focus. Hand the cap back and do not measure this
                    # window: a background cap during play is the one outcome this
                    # feature must never produce.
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
                # A cap at the driver's floor that the card is nowhere near pushing
                # against did not come from this loop: it is what a background cap
                # or a stopped run left in the driver. A binding cap can never show
                # the 1.5x the stale-cap branch below needs, so it is recognised
                # here and repaired there.
                now = time.monotonic()
                foreign = (not self._background and not corrected
                           and busy is not None and fps > 0
                           and self.applied <= self.controller.cfg.min_cap
                           + self.controller.cfg.step
                           and fps <= self.applied * 1.05
                           and busy < self.controller.cfg.low_usage - 15
                           and now - self._repaired_at > 30.0)
                if (self.memory is not None and not self._background
                        and not corrected and not foreign):
                    # A game behind the desktop is not a sample of this title's own
                    # envelope, and neither is a window capped by mistake.
                    self.memory.observe(fps, power)
                # Kept apart from the window's own note: the cap moving and the
                # cap being ignored happen in the same window, and the step text
                # used to replace the warning, which is the one line the player
                # needs to see (2026-12-06: a run walked 108 down to 84 FPS with
                # the game at 126 and never said why).
                alarm = self._note_over_cap(
                    "", not self._background and not corrected and busy is not None
                    and fps > self.applied * 1.3)
                note = background_note or tripwire_event
                if self._background or corrected:
                    # The cap in force is ours, not the loop's: a game behind the
                    # desktop says nothing about where this title's cap belongs.
                    note = ("foreground misread: cap restored" if corrected
                            else background_note or f"background cap {self.applied}")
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
                        note = (f"cap {was} did not come from this loop: released "
                                f"to {self.applied}, re-seeding")
                        self._previous = None
                        self._previous_busy = None
                elif self._reseed_pending and not fired and fps > 0:
                    # A retarget released the cap to the ceiling for a title the
                    # loop had just switched to; this window was measured under it,
                    # so it is that game's own rate and the cap belongs just under
                    # it. Seeding beats walking down from the ceiling two FPS at a
                    # time, which is pinning - the one thing this must not do.
                    reseed = self.controller.seed_cap(fps)
                    self._reseed_pending = False
                    self.controller.note_external_cap(reseed)
                    self.applied = self._apply(reseed)
                    # The measuring window can be a loading screen, and then the
                    # rate is far above anything the cap can be: say so instead of
                    # quoting 3883 FPS as if it had been applied (2026-12-06).
                    measured = f"{fps:.0f} FPS"
                    if self.display_cap and fps > self.display_cap:
                        measured += f", above the {self.display_cap} ceiling"
                    note = f"cap -> {self.applied} (seeded from {measured})"
                    self._previous = None
                    self._previous_busy = None
                elif (not fired and self.display_cap
                        and fps > self.applied * 1.5
                        and self.controller.seed_cap(fps) > self.applied):
                    # The cap is stale, not wrong: a loading screen had driven it
                    # to the floor and the game then delivered 985 FPS, while the
                    # loop climbed two FPS at a time and took fifteen seconds to
                    # get back to the ceiling (2026-12-04). Re-seed from what the
                    # game is delivering instead of walking there.
                    reseed = self.controller.seed_cap(fps)
                    self.controller.note_external_cap(reseed)
                    self.applied = self._apply(reseed)
                    note = (f"cap -> {self.applied} (frame rate was {fps:.0f}, "
                            "well above the cap)")
                    self._previous = None
                    self._previous_busy = None
                elif not fired:
                    # p99/median says how ragged the window was; the controller uses
                    # it to refuse a raise into a stuttering scene.
                    spread = (stats.p99_ms / stats.median_ms
                              if stats.median_ms else None)
                    new_cap = self.controller.update(None, fps, busy=busy,
                                                     hitches=stats.hitches, stalls=stats.stalls,
                                                     spread=spread)
                    if new_cap is not None:
                        if busy is not None and self.memory is not None:
                            # Where the step happened is where this title's band
                            # belongs, so the band calibrates itself from use: no
                            # separate calibration run for the player to sit through.
                            if new_cap < self.applied:
                                self.memory.note_hot(busy)
                            elif new_cap > self.applied:
                                self.memory.note_cool(busy)
                        self.applied = self._apply(new_cap)
                        note = f"cap -> {self.applied}"
                        pred = self.controller.last_prediction
                        # Only mention the trend when it is what crossed the band;
                        # printing it on every step made the log look like the trend
                        # drove decisions it had nothing to do with.
                        if (pred is not None and busy is not None
                                and pred >= self.controller.cfg.high_usage > busy):
                            note += f" (busy {busy:.0f}, trend {pred:.0f})"
                    elif stats.stalls or stats.hitches:
                        note = "held through a stutter"
                else:
                    # This window straddles the drop, so it is not a clean picture of
                    # either state; let the next clean window do the fine tracking.
                    note += " (window not used for tracking)"
                note = self._merged(note, alarm)
                # A cap that survives several clean windows is this title's settled
                # cap; remembering it is what lets the next run start there instead
                # of walking the whole descent again.
                if (not fired and not self._background and not corrected
                        and not foreign and self.memory is not None):
                    if self.applied == self._settle_cap:
                        self._settle_count += 1
                    else:
                        self._settle_cap, self._settle_count = self.applied, 1
                    if (self._settle_count == learning.SETTLE_WINDOWS
                            and self.memory.note_settled(self.applied)):
                        self.memory.save()
                if not self._background and not corrected:
                    self._previous = (self.applied, stats.fps)
                    self._previous_busy = busy
                on_window(WindowEvent(time.monotonic() - started_at, stats.fps, busy,
                                      power, self.applied, stats.stalls,
                                      self._logged(note), not fired,
                                      False, stats.display_ms))
                if on_rows is not None:
                    on_rows(rows)
        finally:
            session.close()
        if self.memory is not None:
            self.memory.save()
