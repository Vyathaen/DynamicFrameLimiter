"""Tkinter front end for DFL.

Start runs the frame-driven loop from ``dfl.engine`` - the same per-frame GPU
busy steering, tripwire and trend prediction the command line uses - in a worker
thread, because a PresentMon window blocks for its whole length. While it runs,
that thread is the only one that talks to ADLX; the window just shows what the
loop reports, so the two cannot call into the driver at the same time.

Record comparison captures the same game twice through PresentMon - once as the
player has set it up, and once with the adaptive loop steering - and draws both
minutes as frame-time graphs. Each half starts when the player presses its own
button, so whatever they change in between is theirs to decide and nothing is
timed.
"""
from __future__ import annotations

import json
import os
import platform
import queue
import re
import sys
import threading
import time
import tkinter as tk
import webbrowser
import zipfile
from dataclasses import asdict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from . import (
    APP_NAME,
    __version__,
    autostart,
    display,
    dpi,
    framegraph,
    frametimes,
    icon,
    learning,
    preferences,
)
from . import screencap, single
from .adlx_chill import (
    DATA_DIR,
    AdlxError,
    ChillCap,
    clear_snapshot,
    load_snapshot,
    save_snapshot,
)
from .controller import (AdaptiveConfig, AdaptiveController, apply_env_target,
                         opening_cap)
from .engine import (TRIPWIRE_PERCENT, FrameLoop, WindowEvent, game_in_front,
                     resolve_process)
from .frametrace import FrameTrace
from .hotkey import Hotkey, is_elevated
from .recorder import SessionRecorder

try:
    import winsound
except ImportError:  # pragma: no cover - the app is Windows-only
    winsound = None  # type: ignore[assignment]

# What the app does, in words that do not describe how it does it: a player
# needs to know what to expect, not the control law - and a screenshot of this
# text is not a specification.
EXPLAINER = (
    "This app holds your frame rate at the highest your graphics card can keep "
    "up right now, and no higher. It never picks one fixed number: it watches "
    "how loaded the card is and moves the frame limit with the scene, letting "
    "the rate rise towards your monitor's limit when there is room, and giving "
    "back only as much as it must when the game gets heavier. Aiming there is "
    "what keeps frames arriving on time, so the motion stays smooth without the "
    "delay of a fully loaded GPU."
)

# Two facts that decide whether the numbers can be trusted: the driver's own
# figure cannot be read back from the game, and the cap and the latency feature
# are mutually exclusive in the driver, so neither is left to be discovered.
# The cap is set through the graphics driver. On AMD that feature and the
# latency-reduction one exclude each other, which the player has to know before
# blaming the cap for it.
WARNING = (
    "\u26a0 While the frame limit runs, the driver turns AMD Anti-Lag off. "
    "Turning Anti-Lag back on stops the frame limit."
)


def warning_for(backend: str) -> str | None:
    """The warning this driver needs, or None when it has nothing to warn about.

    The cap and the latency feature share one slot in AMD's driver, which the
    player has to know before blaming the cap for it. NVIDIA's limiter has no
    such conflict, so a banner about Anti-Lag on a GeForce would be telling its
    owner about a feature their driver does not have.
    """
    return None if backend == "nvidia" else WARNING

# Audio cues for the record comparison: one when a capture starts and one when
# it ends, the same in both halves. The player pressed a button and knows which
# half it is; a cue that said "this one is uncapped" would be inventing it.
BEEP_START = ((660, 140), (990, 170))
BEEP_END = ((990, 150), (780, 150), (560, 230))

POLL_MS = 500
# How often the queue is looked at while nothing else is due. The tray and the
# hotkey arrive on other threads and used to wait for the next tick: half a
# second is a window that is slow to open, and this makes it 40 ms
# (2026-12-10). An empty queue is one method call.
WAKE_MS = 40
# How often an idle window looks for a game to start the cap for. Two seconds is
# soon enough that the cap is there before the first seconds of play are gone,
# and slow enough that the poll costs nothing worth counting.
GAME_WATCH_S = 2.0
# Lines the log box asks for, and lines it keeps. The box grows with the window
# and the buffer holds a session's worth: six kept entries was all a resize could
# ever show, and the older ones were gone rather than scrolled away (2026-12-07).
LOG_LINES = 6
LOG_KEEP = 500
# How often a window with nothing of its own to say reaches the log. Every window
# writes its figures into the Live panel anyway, so the log only needs the
# heartbeat: one line a second of "144 FPS, busy 4%, cap 138" pushed the notes
# that matter - a step, a lost cap, a closed game - out of a six-line box
# (2026-12-08).
LOG_QUIET_S = 15.0
# A session that ends a hundred megabytes heavier than it started is reported as
# a leak, and only the log can say when it happened. The process's own figure is
# read every half minute, and one line is written for each step it climbs: a
# climb that fills in slowly is told apart from a jump in one moment this way.
MEMORY_CHECK_S = 30.0
MEMORY_STEP_MB = 64.0
# Read once, on the first check, so the steps are counted from where this
# process settled rather than from nothing.
_MEMORY_COUNTERS = None
_MEMORY_APIS = None
# The log's share when the panel has to fit a short desktop at a large scale.
COMPACT_LOG_LINES = 4
# One second of frames per decision. The loop's tuning - the 89/94 usage band,
# the 2 FPS step, the one-second dwell, this window and the 70% tripwire - is the
# set this project measured, so it lives in AdaptiveConfig and engine.py instead
# of in a field the player can knock out of tune.
FRAME_WINDOW_S = 1.0
# The Live panel shows present-to-display latency even while nothing is steering,
# and the driver has no such counter at all: a short read-only PresentMon capture
# every few seconds is the only source.
LATENCY_POLL_S = 5.0
LATENCY_SAMPLE_S = 1.0
LATENCY_MIN_FRAMES = 10
# The two links that leave the machine: a tip page and the support Discord.
# Nothing in the cap depends on either.
SUPPORT_URL = "https://ko-fi.com/savitarmedia"
DISCORD_URL = "https://discord.com/invite/g5HzuXYPAs"
# The marks on those two pills: both drawn, because no font carries Discord's and
# a character for the heart cannot be made bigger than the words without setting
# the type larger, which pushes the pill - and the panel - taller. A canvas is
# sized in pixels and sits inside the height the words already ask for.
LINK_MARK_PX = 14
HEART_MARK_PX = 16
# A heart in a 0..1 box: the two lobes, then down to the point.
HEART_SHAPE = [(0.50, 0.94), (0.09, 0.52), (0.04, 0.28), (0.22, 0.08),
               (0.50, 0.28), (0.78, 0.08), (0.96, 0.28), (0.91, 0.52)]
DISCORD_ASPECT = 1.3117
DISCORD_BLURPLE = "#5865f2"
DISCORD_BODY = [
    (0.8466, 0.0829), (0.7297, 0.0261), (0.6397, 0.0021), (0.6143, 0.0704),
    (0.5281, 0.0598), (0.4424, 0.0619), (0.3857, 0.0704), (0.3567, 0.0001),
    (0.2359, 0.0400), (0.1517, 0.0844), (0.1074, 0.1794), (0.0715, 0.2739),
    (0.0434, 0.3678), (0.0227, 0.4613), (0.0089, 0.5543), (0.0015, 0.6469),
    (0.0000, 0.7392), (0.0053, 0.8342), (0.0690, 0.8902), (0.1317, 0.9355),
    (0.2245, 0.9866), (0.2585, 0.9983), (0.3079, 0.8835), (0.2296, 0.8278),
    (0.2483, 0.8113), (0.3102, 0.8434), (0.3731, 0.8664), (0.4366, 0.8802),
    (0.5003, 0.8848), (0.5640, 0.8802), (0.6272, 0.8664), (0.6896, 0.8434),
    (0.7695, 0.8347), (0.6897, 0.8893), (0.7443, 0.9998), (0.8368, 0.9546),
    (0.8992, 0.9141), (0.9625, 0.8636), (0.9957, 0.8312), (1.0000, 0.7268),
    (0.9973, 0.6258), (0.9879, 0.5280), (0.9720, 0.4334), (0.9498, 0.3419),
    (0.9215, 0.2533), (0.8875, 0.1675), (0.8466, 0.0829),
]
# centre x, centre y, radius x, radius y - the two eyes, in the same 0..1 box.
DISCORD_EYES = [(0.3341, 0.5499, 0.0899, 0.1322),
                (0.6664, 0.5499, 0.0899, 0.1322)]

# What a bug report is built from. The newest of each, because older sessions are
# other runs; the comparison halves are kept whole, because "it stutters with the
# cap on" is answered from them.
REPORT_PATTERNS = (("session-*.jsonl", 1), ("frames-*.csv.gz", 1),
                   ("compare-*.json", 4), ("compare-*.csv.gz", 2))
REPORT_FILES = ("crash.log", "preferences.json")

# The window, the comparison window and its graphs are one dark surface: a white
# pane beside a game played at night is the brightest thing in the room. Near-black
# cards sit on black, one crimson accent marks what is live, the numbers are warm
# white in a monospace face, and everything that is read once is muted ash.
DARK_BG = "#0b0b0f"
DARK_PANEL = "#111117"
DARK_FIELD = "#09090d"
DARK_BORDER = "#2b1219"
DARK_TEXT = "#f4f1f2"
DARK_MUTED = "#b0a1a6"
DARK_DIM = "#6b5d62"
DARK_LOG = "#050507"
DARK_WARN = "#fbbf24"
DARK_WARN_BG = "#241509"
DARK_WARN_BORDER = "#5a4318"
DARK_WARN_TEXT = "#fcd34d"

# The accent follows the card in the machine: crimson for a Radeon, green for a
# GeForce. Both are the same five roles, so only these values change with the
# driver - the surfaces, the text and the warning amber are one palette either
# way, and a screenshot of either is recognisably the same app.
ACCENT_AMD = {"accent": "#ff2a55", "deep": "#dc143c", "line": "#3d111c",
              "hover": "#1a1015", "press": "#220f17"}
ACCENT_NVIDIA = {"accent": "#76b900", "deep": "#5b8f00", "line": "#1f2a0b",
                 "hover": "#101607", "press": "#182010"}


def accent_for(backend: str) -> dict:
    """The accent this GPU's panel is drawn in."""
    return ACCENT_NVIDIA if backend == "nvidia" else ACCENT_AMD


def _restyle(style: ttk.Style, name: str, **options: object) -> None:
    """Set style options, skipping any this Tk build's theme does not know."""
    for key, value in options.items():
        try:
            style.configure(name, **{key: value})
        except tk.TclError:
            pass  # an option the theme does not draw with; the rest still apply


# The fonts the ttk styles use, by name so they can be re-resolved in place: a
# point size becomes a pixel size when the font is built, and a monitor at
# another scale has to make that conversion again.
BASE_FONTS = (("DflBody", "Segoe UI", 9, "normal"),
              ("DflBodyBold", "Segoe UI", 9, "bold"),
              ("DflMono", "Consolas", 9, "normal"))


# The Font objects behind those names, kept alive on purpose: a Font deletes
# the Tcl font it created when it is collected, and a style pointing at a name
# that no longer exists quietly falls back to the theme's default.
_STYLE_FONTS: dict[tuple[str, str], tkfont.Font] = {}


def _named_font(root: tk.Misc, name: str, family: str, size: int,
                weight: str = "normal") -> str:
    """The name of a font the styles can share, created once.

    ttk styles take a font *name*: handed a Font object they read it as the
    theme's own default (Arial at its own size, which made every control wider
    than its neighbours). A named font can also be reconfigured in place, and
    that is what lets a monitor change reach the controls without rebuilding
    them.
    """
    key = (str(root.tk), name)
    if key not in _STYLE_FONTS:
        try:
            _STYLE_FONTS[key] = tkfont.Font(root=root, name=name,
                                            exists=False, family=family,
                                            size=size, weight=weight)
        except tk.TclError:  # an earlier run in this interpreter made it
            _STYLE_FONTS[key] = tkfont.nametofont(name, root=root)
    return name


def _rescale_styles(root: tk.Misc) -> None:
    """Resolve the style fonts again at the scale the window is on now."""
    for name, _family, size, _weight in BASE_FONTS:
        font = _STYLE_FONTS.get((str(root.tk), name))
        if font is None:
            continue
        try:
            # The same size is reconfigured on purpose: the option changing is
            # what makes Tk turn the point size into pixels again.
            font.configure(size=size)
        except Exception:  # noqa: BLE001 - a missing named font is not fatal
            continue


def _apply_dark(root: tk.Misc, accent: dict | None = None) -> ttk.Style:
    """Clam plus this palette: the stock Windows theme ignores colours.

    ``accent`` is the GPU's colour; everything else is one palette either way.
    Every surface is a plain frame - a ttk labelframe draws its own titled box,
    which fights the cards - so these styles are only for the controls that are
    still ttk: buttons, checkboxes and the two entries.
    """
    tint = accent or ACCENT_AMD
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(background=DARK_BG)
    _restyle(style, ".", background=DARK_BG, foreground=DARK_TEXT,
             fieldbackground=DARK_FIELD, troughcolor=DARK_BG,
             focuscolor=DARK_BG, bordercolor=DARK_BORDER,
             lightcolor=DARK_BORDER, darkcolor=DARK_BORDER,
             selectbackground=tint["deep"], selectforeground="#ffffff",
             font=_named_font(root, *BASE_FONTS[0]))
    _restyle(style, "TFrame", background=DARK_BG)
    _restyle(style, "TLabel", background=DARK_BG, foreground=DARK_TEXT)
    _restyle(style, "TButton", background=DARK_PANEL, foreground=DARK_TEXT,
             bordercolor=DARK_BORDER, focuscolor=DARK_PANEL,
             lightcolor=DARK_PANEL, darkcolor=DARK_PANEL, padding=(10, 5))
    # The one primary action in the window: filled, warm white on the accent,
    # and visibly dead until the driver has answered.
    _restyle(style, "Primary.TButton", background=tint["deep"],
             foreground="#ffffff", bordercolor=tint["accent"],
             focuscolor=tint["deep"], lightcolor=tint["deep"],
             darkcolor=tint["deep"], padding=(13, 6),
             font=_named_font(root, *BASE_FONTS[1]))
    _restyle(style, "TCheckbutton", background=DARK_BG, foreground=DARK_TEXT,
             focuscolor=DARK_BG, indicatorbackground=DARK_FIELD,
             indicatorforeground=tint["accent"])
    _restyle(style, "Card.TCheckbutton", background=DARK_PANEL,
             foreground=DARK_TEXT, focuscolor=DARK_PANEL,
             indicatorbackground=DARK_FIELD, indicatorforeground=tint["accent"])
    # The same switch on the log's own surface, for the profile page that takes
    # the log's place: a switch drawn for a card is a lighter rectangle there.
    _restyle(style, "Log.TCheckbutton", background=DARK_LOG,
             foreground=DARK_TEXT, focuscolor=DARK_LOG,
             indicatorbackground=DARK_FIELD, indicatorforeground=tint["accent"],
             font=("Segoe UI", 8))
    # The same switch at the caption's size, for the one that sits in a section
    # caption row: a 9pt checkbutton is a few pixels taller than an 8pt caption
    # and would push every card under it down.
    _restyle(style, "Small.TCheckbutton", background=DARK_BG,
             foreground=DARK_TEXT, focuscolor=DARK_BG,
             indicatorbackground=DARK_FIELD, indicatorforeground=tint["accent"],
             font=("Segoe UI", 8))
    _restyle(style, "TEntry", fieldbackground=DARK_FIELD, foreground=DARK_TEXT,
             bordercolor=DARK_BORDER, lightcolor=DARK_FIELD,
             darkcolor=DARK_FIELD, insertcolor=DARK_TEXT, padding=(5, 3),
             font=_named_font(root, *BASE_FONTS[2]))
    _restyle(style, "TSeparator", background=DARK_BORDER)
    # The log's scrollbar is the window's one scrolling part. Clam draws it, so
    # the trough and thumb are the log's own colours; the stock classic bar is
    # painted in Windows' palette and its arrows are the brightest thing on
    # screen by a wide margin (2026-12-08).
    _restyle(style, "Dark.Vertical.TScrollbar", background=DARK_BORDER,
             troughcolor=DARK_LOG, bordercolor=DARK_LOG,
             lightcolor=DARK_BORDER, darkcolor=DARK_BORDER,
             arrowcolor=DARK_MUTED, gripcount=0)
    # Tk disables a scrollbar whose content fits, and clam draws a disabled
    # thumb from its own frame colour rather than from -background: the bar
    # turned light grey the moment the log was short enough to fit, and back to
    # the theme's colours as soon as it was not (2026-12-08). Every state of it
    # is named here, so no state can fall back to the theme's grey.
    style.map("Dark.Vertical.TScrollbar",
              background=[("disabled", DARK_BORDER), ("pressed", tint["press"]),
                          ("active", tint["line"])],
              arrowcolor=[("disabled", DARK_DIM)])
    _restyle(style, "Vertical.TSeparator", background=DARK_BORDER)
    for name, active, pressed, dead in (("TButton", tint["hover"],
                                         tint["press"], "#0d0d12"),
                                        ("Primary.TButton", tint["accent"],
                                         tint["press"], tint["line"])):
        try:
            style.map(name,
                      background=[("pressed", pressed), ("active", active),
                                  ("disabled", dead)],
                      foreground=[("disabled", DARK_DIM)])
        except tk.TclError:
            pass
    for name in ("TCheckbutton", "Small.TCheckbutton", "Card.TCheckbutton"):
        try:
            style.map(name,
                      background=[("active",
                                   DARK_BG if name in ("TCheckbutton",
                                                       "Small.TCheckbutton")
                                   else DARK_PANEL)],
                      indicatorbackground=[("selected", tint["deep"])])
        except tk.TclError:
            pass
    try:
        style.map("TEntry", fieldbackground=[("disabled", DARK_PANEL)],
                  foreground=[("disabled", DARK_DIM)],
                  bordercolor=[("focus", tint["accent"])])
    except tk.TclError:
        pass
    return style


def _dark_title_bar(window: tk.Misc) -> bool:
    """Ask the desktop compositor to draw this window's title bar dark.

    The title bar belongs to Windows, not to Tk, so no amount of theming reaches
    it: a dark window under a white bar is the one bright edge on the screen. The
    DwmSetWindowAttribute call is the supported way to ask (Windows 10 1809+);
    the attribute number moved from 19 to 20 along the way, so both are tried and
    a failure is ignored - a light title bar is cosmetic only.
    """
    try:
        import ctypes

        window.update_idletasks()
        # winfo_id() is Tk's child window; the decorated frame is its parent.
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        value = ctypes.c_int(1)
        for attribute in (20, 19):
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), ctypes.c_uint(attribute),
                ctypes.byref(value), ctypes.sizeof(value))
            if result == 0:
                return True
    except Exception:  # noqa: BLE001 - cosmetic, and never worth a failure
        pass
    return False


def _median_latency(rows: list[dict]) -> float | None:
    """Median present-to-display time of the frames in one short capture."""
    if not rows:
        return None
    # One capture holds whatever else is presenting too, and a browser's frame
    # timing says nothing about the game's.
    application = frametimes.dominant_application(rows)
    if application:
        rows = [row for row in rows
                if (row.get("Application") or "") == application]
    values = sorted(value for _, value in
                    frametimes.series(rows, "MsUntilDisplayed") if value > 0.0)
    if len(values) < LATENCY_MIN_FRAMES:
        return None
    return values[len(values) // 2]
# Seconds the player has to switch into the game after pressing start.
START_DELAY = 3.0
# Record comparison: two full captures, without DFL and with it,
# one graph each. Each is started by the player and neither follows the other on
# its own: what they change in between is the thing being compared.
RECORD_SECONDS = 60.0
# The pause between being back in the game and the capture counting, so the
# first frames of the minute are not the ones the window still had focus for.
RECORD_SETTLE_S = 2.0
# Pressing the button means this window has focus, so the player needs a moment
# to get back into the game: engines often render slower while backgrounded,
# which would poison both captures.
RECORD_DELAY_S = 5.0
RECORD_ROWS = ("Average FPS", "1% low (avg FPS)", "0.1% low (avg FPS)",
               "GPU busy", "PC latency (median)", "PC latency (p95)",
               "Frame time p99", "Animation error (avg)",
               "Animation error p99")
# The adaptive minute is measured only once the loop has settled: it starts from
# this title's learned cap or the measured rate, and that descent is not what the
# second minute is meant to show.
ADAPTIVE_SETTLE_S = 5.0


def _own_memory_mb() -> float | None:
    """How much memory this process is using, in MB, or None if unreadable.

    The working set is the figure Task Manager shows first, so it is the one a
    report of "it grew to 150 MB" is measured with.
    """
    global _MEMORY_COUNTERS, _MEMORY_APIS
    try:
        import ctypes
        from ctypes import wintypes

        if _MEMORY_COUNTERS is None:
            class _Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32")
            psapi = ctypes.WinDLL("psapi")
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE,
                                                   ctypes.POINTER(_Counters),
                                                   wintypes.DWORD)
            _MEMORY_COUNTERS = _Counters
            _MEMORY_APIS = (kernel32, psapi)
        kernel32, psapi = _MEMORY_APIS
        counters = _MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(_MEMORY_COUNTERS)
        if not psapi.GetProcessMemoryInfo(
                wintypes.HANDLE(kernel32.GetCurrentProcess()),
                ctypes.byref(counters), counters.cb):
            return None
        return counters.WorkingSetSize / (1024.0 * 1024.0)
    except Exception:  # noqa: BLE001 - a readout must never stop the app
        return None


class Hint:
    """One line of explanation, shown when the pointer rests on a control.

    Every setting used to carry its grey sentence beside it, and those sentences
    set the width of the cards and the height of the window: a paragraph of
    explanation can cost a row where a control costs none. The words are the
    same ones, and they wait for the pointer now (2026-12-10).
    """

    DELAY_MS = 200

    def __init__(self, widget: tk.Misc, text: str) -> None:
        self.widget = widget
        self.text = text
        self._timer: str | None = None
        self._box: tk.Toplevel | None = None
        widget.bind("<Enter>", self._rest, add="+")
        widget.bind("<Leave>", self._gone, add="+")
        widget.bind("<ButtonPress>", self._gone, add="+")
        widget.bind("<Destroy>", self._gone, add="+")

    # -- the pointer ------------------------------------------------------
    def _rest(self, _event: object = None) -> None:
        """The pointer is over the control: wait a moment, then say the words."""
        self._cancel()
        try:
            self._timer = self.widget.after(self.DELAY_MS, self._show)
        except tk.TclError:
            self._timer = None

    def _gone(self, _event: object = None) -> None:
        """The pointer left, the control was used, or it is gone."""
        self._cancel()
        if self._box is not None:
            try:
                self._box.destroy()
            except tk.TclError:
                pass
            self._box = None

    def _cancel(self) -> None:
        if self._timer is None:
            return
        try:
            self.widget.after_cancel(self._timer)
        except tk.TclError:
            pass
        self._timer = None

    def _show(self) -> None:
        self._timer = None
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_pointerx() + 14
            y = self.widget.winfo_pointery() + 18
            scale = max(1.0, self.widget.winfo_fpixels("1i") / 96.0)
            width = self.widget.winfo_screenwidth()
            height = self.widget.winfo_screenheight()
        except tk.TclError:
            return
        box = tk.Toplevel(self.widget)
        box.wm_overrideredirect(True)
        try:
            box.attributes("-topmost", True)
        except tk.TclError:
            pass
        box.configure(background=DARK_BORDER)
        tk.Label(box, text=self.text, background=DARK_FIELD,
                 foreground=DARK_TEXT, justify="left", font=("Segoe UI", 8),
                 padx=8, pady=5,
                 wraplength=int(round(320 * scale))).pack(padx=1, pady=1)
        box.update_idletasks()
        # Kept on the screen: a hint opened near the right edge or the bottom
        # would otherwise be cut off by the edge of the desktop.
        box_width = box.winfo_reqwidth()
        box_height = box.winfo_reqheight()
        if x + box_width > width - 8:
            x = max(0, width - box_width - 8)
        if y + box_height > height - 8:
            y = max(0, y - box_height - 22)
        box.wm_geometry(f"+{int(x)}+{int(y)}")
        self._box = box


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)
        # The title bar and the taskbar button, set as the window's default so
        # every window opened later - the comparison view included - wears it
        # too. Silent when the build shipped without its assets.
        icon.apply(self)

        # Startup behaviour and per-game profiles, read before the widgets are
        # built because they decide what those widgets show.
        self.prefs = preferences.Preferences()
        # A start in the tray must never be seen, and withdrawing at the end of
        # the build was a frame too late: measuring the layout maps the window,
        # so the panel appeared and vanished before the tray icon took it
        # (2026-12-07). Nothing below needs the window on screen - every size is
        # measured from what it asks for, not from what it shows - so it is
        # hidden here, before even the driver is opened.
        self._start_in_tray = bool(self.prefs.startup("start_in_tray"))
        if self._start_in_tray:
            self.withdraw()
        # Whether this run writes anything to disk. Off unless the box is
        # ticked: ordinary play should cost no writes and no extra measurement,
        # and the record exists to reproduce a problem, not to run every day.
        self._logging = bool(self.prefs.global_profile()["logging"])
        self.cap: ChillCap | None = None
        self.controller: AdaptiveController | None = None
        self.applied_cap: int | None = None
        self._tray = None
        # What a second launch sets when it finds this copy already open: the
        # window is hidden to the tray or minimised by then, and only the app
        # itself can bring it back without disagreeing with the tray about what
        # is on screen.
        self._show_request = single.ShowRequest()
        self._quitting = False
        self._profile_process: str | None = None
        # Which driver backend the cap came from: "amd" or "nvidia". The driver
        # is opened here rather than in _connect, because it decides the colour
        # the panel is drawn in: crimson for a Radeon, green for a GeForce.
        self.backend = "amd"
        self._connect_error: AdlxError | None = None
        try:
            from .limiter import open_limiter

            self.cap, self.backend = open_limiter()
        except AdlxError as exc:
            self._connect_error = exc
        # Set when the cap was asked for at launch: the game may not be running
        # yet, so a failed start waits and tries again instead of giving up.
        self._auto_start = False
        # When the idle watch last looked, so it polls at GAME_WATCH_S instead of
        # on every tick.
        self._last_game_watch = float("-inf")
        self._auto_retry_pending = False
        # The booked retry, so a stop can cancel it instead of letting it fire.
        self._retry_after: str | None = None
        self.snapshot = None
        self.running = False
        # The loop reports from its own thread; everything it has to say comes
        # back through this queue so only the window thread touches widgets.
        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        # The loop object of the run in progress: the window asks it for changes,
        # and it is where the ceiling line reads the numbers actually in force.
        self._loop: FrameLoop | None = None
        self._pending_restore = False
        self._closing = False
        self._close_deadline = 0.0
        self._starting = False
        self._start_at = 0.0
        self._log: list[str] = []
        # The steps the process's memory has been seen at, for the note below.
        self._memory_mark: float | None = None
        self._memory_check_at = 0.0
        # When the last plain reading was written: a window whose note says
        # nothing is a heartbeat in the log, not a line every second.
        self._last_window_log = float("-inf")
        # Recording runs its own thread, which then owns ADLX for two minutes;
        # these keep the rest of the window from calling into the driver at the
        # same time, and let a close end the capture in flight.
        self._recording = False
        self._record_stop = threading.Event()
        # The half a running worker is waiting for a button press on: a press
        # only means "start this half" when nothing is recording.
        self._record_waiting: str | None = None
        # The halves asked for while the loop was running: it is stopped first,
        # and that recording starts once it has stopped.
        self._record_pending: tuple[str, ...] | None = None
        # Whether that recording still waits for the player to press its own
        # button: the first half of a new comparison does.
        self._record_ask = False
        # Whether the loop was running when the comparison took it: closing the
        # comparison gives the cap back, so the panel is left as it was found.
        self._resume_after_record = False
        # The half the player has asked to record. The first button is usable the
        # moment the window opens, so a press that arrives while the worker is
        # still finding the game is remembered instead of ignored.
        self._phase_request = ""
        self._record_proc = None
        self._compare: CompareWindow | None = None

        # Live latency while nothing is steering: its own thread, which never
        # captures while the loop or a recording owns PresentMon.
        self._latency_stop = threading.Event()
        self._latency_thread: threading.Thread | None = None
        # Whether the panel is on screen. A plain flag, kept current by the
        # window thread, because the latency thread cannot ask Tk anything.
        self._visible = True
        self._driver_fps: float | None = None
        # Starts and stops the cap from inside the game. Registered after the
        # window exists; the listener only posts to the queue, because the window
        # thread is the only one allowed to act on it.
        self._hotkey = Hotkey(lambda: self._emit("hotkey", None))
        self._hotkey_capture = False
        self._hotkey_bind = ""
        self._hotkey_click = ""
        self._hotkey_focus = ""
        # The key to put back if the player abandons or loses the capture.
        self._hotkey_previous = ""

        self._compact = False
        self._build()
        # The scale this panel was built at. With per-monitor awareness the
        # window can be dragged to a monitor at another scale while it is open,
        # and then everything measured here has to be measured again.
        self._dpi = dpi.window_dpi(self.winfo_id())
        self.bind("<Configure>", self._check_dpi, add="+")
        # Bound once, and never taken off again: the panel above is built once
        # and only ever adjusted in place, so there is no second build that would
        # need this undone. Tk only moves the focus to a widget that asks for it,
        # so a click on a label, the log or the empty part of the window left a
        # box focused and its number uncommitted: the pane still looked mid-edit
        # and the value never reached the cap. Any click outside a box ends it.
        self.bind("<Button-1>", self._click_outside, add="+")
        # Sized before the driver's answers are put on screen, though not because
        # it has to be: going compact keeps what is already in the log, so this
        # order is only about the window opening at its final size.
        self._fit_window()
        self._connect()
        _dark_title_bar(self)
        # The bar is redrawn when the window is shown, which can undo an earlier
        # request; asking again on every map keeps it dark after minimise, restore
        # and the first show.
        self.bind("<Map>", lambda _event: _dark_title_bar(self), add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(POLL_MS, self._tick)
        # Beside the tick, not instead of it: the tick still does the driver's
        # work every half second, and this only carries what other threads send.
        self.after(WAKE_MS, self._wake)
        # Last, so a refusal has a log to go to. Registered for the whole life of
        # the app: the cap has to be togglable while the game has the focus. Said
        # out loud at startup, because a key another program holds leaves the app
        # looking like it has a hotkey when it does not.
        self._set_hotkey(str(self.prefs.global_profile().get("hotkey", "home")))
        if not is_elevated():
            # Not a refusal: the key works everywhere except in front of a window
            # at a higher integrity level, which some games are. Said once, so a
            # key that does nothing inside a game has an explanation.
            self._log_line("not running as administrator: Windows will not pass "
                           "the hotkey to a game that runs as administrator")
        moved = autostart.migrate()
        if moved:
            self._log_line(moved)
        # Belt and braces: when Windows owns the key it never reaches this window,
        # so this only fires when the registration failed or was never delivered -
        # and then the panel still toggles instead of looking dead.
        self.bind("<KeyPress>", self._hotkey_fallback, add="+")
        # Start where the player asked: hidden in the tray, or shown. It is
        # already withdrawn from the top of the build; here the icon is made,
        # and if the tray refuses it is shown again - an app that cannot be
        # reached is worse than one that opens where it was not wanted.
        if self._start_in_tray:
            if self._ensure_tray():
                self.withdraw()
            else:
                self.deiconify()
        # Not an elif: starting hidden and starting the cap are separate
        # choices, and asking for both used to start nothing at all.
        if self.prefs.startup("start_cap"):
            self._auto_start = True
            self.after(1500, self._toggle_if_ready)

    # -- layout -----------------------------------------------------------
    def _pack_back(self, widget: tk.Misc, **options) -> None:
        """Put a hidden section back where it was, ahead of what followed it.

        The sections are created in the order they are packed, so the next one
        in the child list is the one that used to come after this one.
        """
        children = self.winfo_children()
        index = children.index(widget) if widget in children else -1
        following = (children[index + 1]
                     if 0 <= index < len(children) - 1 else None)
        if following is not None:
            widget.pack(before=following, **options)
        else:
            widget.pack(**options)

    def _fit_window(self) -> None:
        """Start at the size this window's content needs, inside the desktop.

        The cards, the two-column strip and the log each ask for their own
        height, and the width is whatever the longest row of hints needs; the
        window opens at exactly that. A window taller than the desktop cannot be
        dragged back into it, so the height is the part that gives way.

        Point-sized text grows with the display's scale while the paddings stay
        in pixels, so at 150% on a 1080p screen the full panel can ask for more
        than the desktop has. Then the two pieces that are not controls - the
        onboarding paragraph and two log lines - give way, in place.
        """
        self.update_idletasks()
        # The monitor the window is on, not the desktop: dragged to a second
        # display the room may be smaller, and the panel has to fit where it is.
        area = (dpi.monitor_work_area(self.winfo_id())
                if self.winfo_exists() else None) or dpi.work_area()
        # The work area is room for the whole window, title bar included, and the
        # client area is what a geometry request sizes.
        room = (area[1] if area else self.winfo_screenheight())
        room -= dpi.frame_extra_for(self.winfo_id()) + 16
        if not self._compact and self.winfo_reqheight() > room:
            self._compact_layout(room)
        width = max(self.winfo_reqwidth(), 560)
        height = min(self.winfo_reqheight(), room)
        if self.state() not in ("zoomed", "iconic"):
            # A maximized window keeps the size the user gave it: the re-fit
            # after a monitor change is about the content, not that choice.
            # Where it was left wins over the content's own size, once: the
            # window opened at the top left of the desktop every single launch
            # because nothing remembered the place it was dragged to
            # (2026-12-07). A re-fit after a DPI change keeps the place it is.
            kept = self._recall_geometry() if not getattr(
                self, "_geometry_kept", False) else None
            self.geometry(kept or f"{width}x{height}")
            self._geometry_kept = True
        # The width the content needs is the floor: narrower clips the two
        # buttons that touch the driver, and a clipped control is worse than a
        # window that cannot be dragged smaller.
        self.minsize(width, max(340, height - 60))

    def _recall_geometry(self) -> str | None:
        """Where the window was left, if that place is still on a screen.

        The place is checked rather than trusted: a monitor unplugged since, or
        a window dragged almost entirely off the edge, would otherwise open an
        invisible panel, and the content's own size is the better answer then.
        """
        saved = str(self.prefs.data.get("global", {}).get("window") or "").strip()
        match = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", saved)
        if not match:
            return None
        width, height, left, top = (int(part) for part in match.groups())
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        if width < 480 or height < 340:
            return None
        width, height = min(width, screen_w), min(height, screen_h)
        # A second monitor lives at a negative coordinate on some desks, so the
        # test is "no further out than a screen", not "not negative".
        if not (-screen_w <= left <= screen_w) or not (-screen_h <= top <= screen_h):
            return None
        return f"{width}x{height}{left:+d}{top:+d}"

    def _remember_geometry(self) -> None:
        """Keep where the window is, so the next launch opens there."""
        try:
            self.prefs.data.setdefault("global", {})["window"] = self.winfo_geometry()
        except tk.TclError:
            pass

    def _remember_wraps(self) -> None:
        """Note each wrap width in unscaled pixels, for a later DPI change."""
        scale = getattr(self, "_scale", 1.0) or 1.0
        self._wrapped: list[tuple[tk.Misc, float]] = []

        def visit(widget) -> None:
            try:
                if "wraplength" in widget.keys():
                    value = int(widget.cget("wraplength"))
                    if value > 1:
                        self._wrapped.append((widget, value / scale))
            except Exception:  # noqa: BLE001 - an optionless widget
                pass
            for child in widget.winfo_children():
                visit(child)

        for child in self.winfo_children():
            visit(child)

    def _check_dpi(self, _event: object = None) -> None:
        """Follow the window when it moves to a monitor at another scale."""
        try:
            current = dpi.window_dpi(self.winfo_id())
        except Exception:  # noqa: BLE001 - no window to ask about
            return
        if not current or not getattr(self, "_dpi", None):
            return
        if current == self._dpi:
            return
        self._dpi = current
        self._reflow(self._dpi / 96.0)

    def _reflow(self, scale: float) -> None:
        """Redraw the panel at the scale of the monitor it is on now.

        Per-monitor v2 means Windows does not stretch the window when it moves
        to a monitor at another scale, so nothing here follows on its own: the
        fonts are point-sized but their pixel sizes were fixed when they were
        made, the wrap widths are pixels, and the height the panel asks for was
        measured against the old scale. All three are recomputed, then the
        window is fitted to the monitor it is on now - which can mean the
        paragraph gives way, or comes back.
        """
        scale = max(1.0, float(scale))
        self.tk.call("tk", "scaling", scale * 96.0 / 72.0)
        self._scale = scale
        # ttk styles carry their own fonts: the named ones are resolved again at
        # the scale just set, which re-sizes every button and checkbox.
        _rescale_styles(self)
        for widget, base in getattr(self, "_wrapped", []):
            try:
                widget.configure(wraplength=int(round(base * scale)))
            except Exception:  # noqa: BLE001 - a widget that has since gone
                continue
        self._refresh_fonts()
        self.update_idletasks()
        self._uncompact()
        self._fit_window()

    def _refresh_fonts(self) -> None:
        """Build every widget font again, at the scale in force now."""
        def visit(widget) -> None:
            try:
                if "font" in widget.keys():
                    actual = tkfont.Font(root=self,
                                         font=widget.cget("font")).actual()
                    widget.configure(font=tkfont.Font(
                        root=self, family=actual["family"],
                        size=actual["size"], weight=actual["weight"],
                        slant=actual["slant"], underline=actual["underline"],
                        overstrike=actual["overstrike"]))
            except Exception:  # noqa: BLE001 - a widget with no font of its own
                pass
            for child in widget.winfo_children():
                visit(child)

        for child in self.winfo_children():
            visit(child)

    def _uncompact(self) -> None:
        """Put the paragraph and the log lines back when there is room again."""
        self._compact = False
        explainer = getattr(self, "explainer", None)
        if explainer is not None and not explainer.winfo_manager():
            self._pack_back(explainer, fill="x", padx=14, pady=(0, 6))
        for slave, pady in self._pads.items():
            try:
                slave.pack_configure(pady=pady)
            except tk.TclError:  # a section that has since gone
                continue
        self._pads.clear()
        section = getattr(self, "_log_section", None)
        if section is not None and not section.winfo_manager():
            self._pack_back(section, fill="both", expand=True, padx=14,
                            pady=(10, 0))
            # _pack_back puts it where creation order says it goes, which is
            # after the footer: the footer takes its strip first, or a wrapped
            # status loses its second line to the log.
            footer = getattr(self, "status_row", None)
            if footer is not None and footer.winfo_manager():
                footer.pack_configure(before=section)
        if int(self.log_text.cget("height")) < LOG_LINES:
            self.log_text.configure(height=LOG_LINES)
        self._fit_page_to_log()

    def _fit_page_to_log(self) -> None:
        """The profiles page lives in the log's card, so it follows its height.

        A short screen takes lines off the log rather than cutting the buttons
        off the bottom of the window. The page is the one other thing in that
        card, so it gives way on the same terms (2026-12-10).
        """
        page = getattr(self, "_profiles_page", None)
        if page is not None:
            page.set_lines(int(self.log_text.cget("height")))

    def _compact_layout(self, room: int) -> None:
        """Give way where nothing is a control, without building anything again.

        The paragraph is the first thing to go, then the log drops to its compact
        height and, on a screen short enough to need it, a line at a time down to
        one. Hiding and resizing keep everything already on screen: a log line
        written before this runs is still there afterwards, which is what makes
        the order of _fit_window and _connect a matter of tidiness rather than
        correctness.
        """
        self._compact = True
        explainer = getattr(self, "explainer", None)
        if explainer is not None:
            # pack_forget leaves no gap behind: the padding goes with the widget.
            explainer.pack_forget()
        if int(self.log_text.cget("height")) > COMPACT_LOG_LINES:
            self.log_text.configure(height=COMPACT_LOG_LINES)
        self._fit_page_to_log()
        self.update_idletasks()
        # Still too tall - a very large scale on a short screen. The log is the
        # one block that is not a control and that gets taller with the window,
        # so it gives a line at a time rather than the buttons being cut off.
        while (self.winfo_reqheight() > room
               and int(self.log_text.cget("height")) > 1):
            self.log_text.configure(
                height=int(self.log_text.cget("height")) - 1)
            self._fit_page_to_log()
            self.update_idletasks()
        # One line still over the room - 200% on a 1080p screen. The log goes
        # whole, caption and padding with it: a single row of diagnostics is not
        # worth clipping the buttons, and its lines are kept in self._log and in
        # the session log for a report either way.
        section = getattr(self, "_log_section", None)
        if self.winfo_reqheight() > room and section is not None:
            # winfo_manager, not winfo_ismapped: a section squeezed out of a
            # window that is already too short is still packed, and asking
            # for its mapping would leave it asking for its height for ever.
            if section.winfo_manager():
                section.pack_forget()
            self.update_idletasks()
        if self.winfo_reqheight() > room:
            self._squeeze_gaps()

    def _squeeze_gaps(self) -> None:
        """Shave the space between the sections when the content is just over.

        Only reached once the log card has gone: at 200% on a 1080p screen the
        controls and their captions need every pixel they have, and the gaps
        between the sections are the only thing left that costs nothing to
        lose. Their original padding is kept, so the next roomier screen puts
        it back.
        """
        if self._pads:
            return
        for slave in self.pack_slaves():
            self._pads[slave] = slave.pack_info().get("pady")
            slave.pack_configure(pady=(2, 2))
        self.update_idletasks()


    def _build(self) -> None:
        # Built once, at whatever size the content asks for. A screen too short
        # for it is answered by _compact_layout, which adjusts this panel in
        # place - nothing here is ever thrown away, so nothing here has to be
        # registered to be undone on a second pass.
        # Wrapping is measured in pixels, so it has to be asked for in the pixels
        # this display uses: a fixed 600 is two thirds of a line at 150%, and the
        # hints wrapped twice as often as they needed to.
        self._scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self._pads: dict[tk.Misc, object] = {}
        self.accent = accent_for(self.backend)
        _apply_dark(self, self.accent)

        # -- header --------------------------------------------------------
        # The card's name over a crimson bar, the build number in mono on the
        # right: the two facts that tell one window from another when a
        # screenshot turns up in a report.
        header = tk.Frame(self, background=DARK_BG)
        header.pack(fill="x", padx=14, pady=(10, 3))
        tk.Frame(header, background=self.accent["accent"], width=3, height=22).pack(
            side="left", pady=1)
        # The card in charge, and under it the other vendor's card when the
        # machine has one that is present but not being limited. On a hybrid
        # laptop "connected" and "in charge" are two different facts, and only
        # the second one is worth anything to the person reading it.
        names = tk.Frame(header, background=DARK_BG)
        names.pack(side="left", padx=(9, 0), pady=1)
        self.gpu_label = tk.Label(names, text="connecting to the driver...",
                                  background=DARK_BG, foreground=DARK_TEXT,
                                  font=("Segoe UI", 12, "bold"), anchor="w")
        self.gpu_label.pack(anchor="w")
        self.other_label = tk.Label(names, text="", background=DARK_BG,
                                    foreground=DARK_MUTED, anchor="w",
                                    font=("Segoe UI", 8))
        tk.Label(header, text=f"v{__version__}", background=DARK_PANEL,
                 foreground=DARK_MUTED, font=("Consolas", 8), padx=7, pady=2,
                 highlightthickness=1,
                 highlightbackground=DARK_BORDER).pack(side="right")

        # The paragraph that explains the app is the first thing to go when the
        # screen is too short for the full panel: it is read once, and every
        # control it describes is still below it. Kept as an attribute rather
        # than built conditionally, so going compact is a hide, not a rebuild.
        self.explainer = tk.Label(self, text=EXPLAINER, background=DARK_BG,
                                  foreground=DARK_MUTED, justify="left",
                                  font=("Segoe UI", 9), anchor="w",
                                  wraplength=self._wrap(640))
        self.explainer.pack(fill="x", padx=14, pady=(0, 6))

        # The one fact that changes behaviour outside this window, said in the
        # colour of a warning rather than the colour of a caption - and only for
        # the driver it is true of.
        warning_text = warning_for(self.backend)
        if warning_text:
            warning = tk.Frame(self, background=DARK_WARN_BG,
                               highlightthickness=1,
                               highlightbackground=DARK_WARN_BORDER)
            warning.pack(fill="x", padx=14, pady=(0, 5))
            tk.Label(warning, text="\u26a0", background=DARK_WARN_BG,
                     foreground=DARK_WARN,
                     font=("Segoe UI", 10, "bold")).pack(
                side="left", padx=(10, 8), pady=6)
            tk.Label(warning, text=warning_text.replace("\u26a0", "").strip(),
                     background=DARK_WARN_BG, foreground=DARK_WARN_TEXT,
                     justify="left", font=("Segoe UI", 9), anchor="w",
                     wraplength=self._wrap(600)).pack(side="left", fill="x",
                                          expand=True, padx=(0, 10), pady=6)

        # -- live ----------------------------------------------------------
        live_wrap, live = self._section(self, "Live")
        live_wrap.pack(fill="x", padx=14, pady=(8, 0))
        grid = tk.Frame(live, background=DARK_PANEL)
        grid.pack(fill="x", padx=(10, 2), pady=8)
        self.fps_var = tk.StringVar(value="--")
        self.usage_var = tk.StringVar(value="--")
        self.latency_var = tk.StringVar(value="--")
        self.cap_var = tk.StringVar(value="--")
        for column, (title, var, lit) in enumerate((
                ("FPS", self.fps_var, False),
                ("GPU busy", self.usage_var, False),
                ("PC latency", self.latency_var, False),
                ("Active limit", self.cap_var, True))):
            grid.columnconfigure(column, weight=1, uniform="metric")
            # The same right inset on every card, so the four come out one width:
            # a first card with no inset beside three with 8 px is 8 px wider, and
            # four boxes that are almost the same size read as a mistake.
            self._metric(grid, title, var, lit).grid(
                row=0, column=column, sticky="nsew", padx=(0, 8))

        # -- adaptive control ----------------------------------------------
        control_wrap, control = self._section(self, "Adaptive control")
        control_wrap.pack(fill="x", padx=14, pady=(8, 0))
        control.columnconfigure(2, weight=1)
        self.fields: dict[str, tk.StringVar] = {}
        # The boxes themselves, so Enter and the focus leaving can be bound to
        # every one of them instead of to the two that happen to exist now.
        self.entries: dict[str, ttk.Entry] = {}
        # The last value in each box that made sense: what a refused edit is put
        # back to.
        self._accepted: dict[str, str] = {}

        def shown(value: float) -> str:
            return f"{value:g}"

        cell = self._row(control, 0, "Display Hz")
        saved_hz = self.prefs.global_profile()["display_hz"]
        panel_hz = display.refresh_hz()
        # A saved number is the player's own, but it cannot hold over a screen it
        # is higher than. A 144 Hz number carried onto a 60 Hz panel kept a 138
        # frame limit over a screen that shows 60, and the loop stayed pinned at
        # the panel while it walked down. The screen wins, and the saved number
        # is dropped so the box reads the screen again.
        if saved_hz and panel_hz and saved_hz > panel_hz + 0.6:
            saved_hz = 0.0
            self.prefs.set_global("display_hz", 0.0)
        self.fields["display_hz"] = tk.StringVar(
            value=shown(saved_hz or panel_hz or 0))
        self.entries["display_hz"] = ttk.Entry(
            cell, textvariable=self.fields["display_hz"], width=7)
        self.entries["display_hz"].pack(side="left")
        Hint(self.entries["display_hz"],
             "The refresh rate of your monitor, in Hz. DFL keeps the frame "
             "limit just under this number, and at the number itself on a "
             "60 Hz screen. It follows the game's screen by itself, and a "
             "number you type here wins over that screen and takes effect at "
             "once.")
        # The box holds the panel's rate; the cap stops a few percent under it,
        # and frame generation halves it again. Leaving that arithmetic to the
        # player is what made a Max cap of 300 beside a 144 Hz panel look sane.
        self.ceiling_var = tk.StringVar(value="")
        tk.Label(control, textvariable=self.ceiling_var, background=DARK_PANEL,
                 foreground=self.accent["accent"], font=("Consolas", 8)).grid(
            row=0, column=2, sticky="w", padx=(10, 12))

        # Its own switch, because it is a power saving - a game keeps rendering
        # behind another window - and it has nothing to do with the adaptive
        # cap: either can be used without the other.
        self.background_on = tk.BooleanVar(
            value=bool(self.prefs.global_profile()["background_enabled"]))
        background_check = ttk.Checkbutton(
            control, text="Power-saving background limit",
            variable=self.background_on, style="Card.TCheckbutton",
            command=self._background_changed)
        background_check.grid(row=1, column=0, sticky="w", padx=(12, 8), pady=3)
        cell = tk.Frame(control, background=DARK_PANEL)
        cell.grid(row=1, column=1, sticky="w", pady=3)
        self.fields["background"] = tk.StringVar(
            value=shown(int(self.prefs.global_profile()["background_fps"] or 0)))
        self.entries["background"] = ttk.Entry(
            cell, textvariable=self.fields["background"], width=7)
        self.entries["background"].pack(side="left")
        for widget in (background_check, self.entries["background"]):
            Hint(widget, "The frame limit your game gets while another window "
                         "is in front of it.")

        # Frame generation compatibility: off unless the player asked for it,
        # because the half ceiling only belongs there when the frames are really
        # generated. It sits under the power-saving switch, among the settings a
        # game can carry of its own, and a profile keeps it per game.
        self.fg_compat_on = tk.BooleanVar(
            value=bool(self.prefs.global_profile()["fg_compat"]))
        fg_check = ttk.Checkbutton(control, text="Frame Generation Compatibility",
                                   variable=self.fg_compat_on,
                                   style="Card.TCheckbutton",
                                   command=self._fg_compat_changed)
        fg_check.grid(row=2, column=0, sticky="w", padx=(12, 8), pady=3)
        Hint(fg_check, "Turn this on for a game that uses frame generation (FSR "
                       "or DLSS). DFL then limits the frames the game makes, "
                       "and the screen can show about twice as many.")

        # The system-wide key that starts and stops the cap. Click it and press
        # the key: nobody should have to type a key name and find out later
        # whether Windows accepted it.
        cell = self._row(control, 3, "Hotkey")
        self.hotkey_button = ttk.Button(cell, text="", width=12,
                                        command=self._capture_hotkey)
        self.hotkey_button.pack(side="left")
        Hint(self.hotkey_button,
             "Starts and stops the frame limit while you are in the game. Click "
             "to set the key.")

        tk.Frame(control, background=DARK_BORDER, height=1).grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        # Off by default, and the cost is spelled out beside it: the record is
        # what a tuning question or a bug report is answered from, but a run
        # being played should not write to the disk at all.
        self.logging_on = tk.BooleanVar(value=self._logging)
        logging_check = ttk.Checkbutton(control, text="Enable logging",
                                        variable=self.logging_on,
                                        style="Card.TCheckbutton",
                                        command=self._logging_changed)
        logging_check.grid(row=5, column=0, columnspan=3, sticky="w",
                           padx=(12, 8), pady=(4, 6))
        Hint(logging_check,
             "Writes a log of this run and a record of every frame, to send with "
             "a bug report. It uses more disk and a little CPU, so leave it off "
             "to play.")
        self.fields["display_hz"].trace_add("write",
                                            lambda *_: self._update_ceiling())

        # A number is taken when the player has finished with it - Enter, or the
        # focus moving on - not only when a run happens to start afterwards, so
        # a value that was typed is never quietly lost.
        self._remember_fields()
        for key, entry in self.entries.items():
            for sequence in ("<Return>", "<KP_Enter>", "<FocusOut>"):
                entry.bind(sequence,
                           lambda _event, k=key: self._commit_field(k))
        # No advanced panel: the cap's floor is the driver's 30, its ceiling is
        # the panel's refresh, and every other figure is the one this project
        # measured. A box that can only be set wrong is not a setting.
        self._update_ceiling()

        # -- actions -------------------------------------------------------
        actions = tk.Frame(self, background=DARK_BG)
        actions.pack(fill="x", padx=14, pady=(10, 0))
        self.toggle_button = ttk.Button(actions, text="Start DFL",
                                        command=self._toggle, state="disabled",
                                        style="Primary.TButton")
        self.toggle_button.pack(side="left")
        Hint(self.toggle_button,
             "Starts the frame limit. Press it again to stop and to get your own "
             "graphics settings back.")
        self.record_button = ttk.Button(actions, text="Record comparison",
                                        command=self._record, state="disabled")
        self.record_button.pack(side="left", padx=(8, 0))
        Hint(self.record_button,
             "Records the same game twice, once with your own settings and "
             "once with DFL. You start each recording, and both are drawn as "
             "graphs you can compare.")
        # For the bug, not for the run: it changes no driver setting and writes
        # nothing at all until it is pressed.
        self.report_button = ttk.Button(actions, text="Report a bug",
                                        command=self._report_bug)
        self.report_button.pack(side="left", padx=(8, 0))
        Hint(self.report_button,
             "Puts the log and the name of your graphics card into one file to "
             "send with your report.")
        # The two links that leave the machine, away from the buttons that touch
        # the driver so neither can be mistaken for a control.
        support = self._link_pill(actions, "heart", "Support", SUPPORT_URL,
                                  colour=self.accent["accent"])
        support.pack(side="right")
        Hint(support, "Opens the support page in your browser.")
        discord = self._link_pill(actions, "discord", "Discord", DISCORD_URL)
        discord.pack(side="right", padx=(0, 8))
        Hint(discord, "Opens the Discord invite in your browser.")

        # -- profiles and tray, side by side -------------------------------
        columns = tk.Frame(self, background=DARK_BG)
        columns.pack(fill="x", padx=14, pady=(10, 0))
        columns.columnconfigure(0, weight=1, uniform="half")
        columns.columnconfigure(1, weight=1, uniform="half")
        profiles_wrap, profile = self._section(
            columns, "Manage Profiles", click=self._toggle_profiles,
            hint="Opens every saved game profile in the log card. Click it "
                 "again to bring the log back.")
        profiles_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        tray_wrap, behaviour = self._section(columns, "Startup and tray")
        tray_wrap.grid(row=0, column=1, sticky="nsew")

        self.profile_var = tk.StringVar(
            value="no game detected yet - press Start DFL and this fills in by "
                  "itself")
        tk.Label(profile, textvariable=self.profile_var, background=DARK_FIELD,
                 foreground=DARK_MUTED, font=("Consolas", 8), justify="left",
                 anchor="w", wraplength=self._wrap(290), padx=8, pady=6,
                 highlightthickness=1, highlightbackground=DARK_BORDER).pack(
            fill="x", padx=10, pady=(8, 6))
        buttons = tk.Frame(profile, background=DARK_PANEL)
        buttons.pack(fill="x", padx=10, pady=(0, 10))
        self.profile_save = ttk.Button(buttons, text="Save for this game",
                                       command=self._save_profile,
                                       state="disabled")
        self.profile_save.pack(side="left")
        Hint(self.profile_save,
             "Saves the settings in this window for the game you are playing "
             "now.")
        self.profile_clear = ttk.Button(buttons, text="Use global for this game",
                                        command=self._clear_profile,
                                        state="disabled")
        self.profile_clear.pack(side="left", padx=(6, 0))
        Hint(self.profile_clear,
             "Deletes this game's own settings, so it uses the global ones "
             "again.")

        self._update_thread: threading.Thread | None = None
        self._pending_update: Path | None = None
        self.startup_vars: dict[str, tk.BooleanVar] = {}
        startup_hints = {
            "with_windows": "Starts DFL when Windows starts.",
            "start_cap": "Starts the frame limit when DFL opens.",
            "start_in_tray": "Opens DFL in the tray, with no window.",
            "minimise_to_tray": "Sends the window to the tray when you minimise "
                                "it.",
            "close_to_tray": "Hides the window in the tray when you close it. "
                             "The frame limit keeps running. Quit from the tray "
                             "menu.",
            "auto_update": "Looks for a new version when DFL opens and installs "
                           "it.",
        }
        for index, (key, label) in enumerate(
                (("with_windows", "Start with Windows"),
                 ("start_cap", "Start the frame limit when the app opens"),
                 ("start_in_tray", "Start in tray"),
                 ("minimise_to_tray", "Minimise to tray"),
                 ("close_to_tray", "Close to tray"),
                 ("auto_update", "Update automatically"))):
            var = tk.BooleanVar(value=self.prefs.startup(key))
            self.startup_vars[key] = var
            check = ttk.Checkbutton(behaviour, text=label, variable=var,
                                    style="Card.TCheckbutton",
                                    command=lambda k=key: self._startup_changed(k))
            check.grid(row=index // 2, column=index % 2, sticky="w",
                       padx=(12, 8), pady=3)
            Hint(check, startup_hints[key])

        if self.prefs.startup("auto_update"):
            # Once per launch, after the window is up and off the UI thread: the
            # check is one request, and drawing must never wait for it.
            self.after(1500, self._update_check)

        # The toggles come in pairs and the sixth fills the last row. What the
        # sixth means - the cap keeps running while the window is in the tray -
        # is one of its own hover hints now, so the card ends with its toggles.

        # -- log -----------------------------------------------------------
        log_wrap, log_card = self._section(self, "Log")
        log_wrap.pack(fill="both", expand=True, padx=14, pady=(10, 0))
        # Kept so a screen that cannot even hold one line can drop the whole
        # section, caption included, rather than clip the cards under it.
        self._log_section = log_wrap
        # Every profile at once, in this card rather than in a window of its
        # own: a second window on a machine whose game should be in front is one
        # more thing to close (2026-12-10). The MANAGE PROFILES caption above
        # the profiles card opens it, and the same caption brings the log back.
        # Its height is the compact layout's second lever, pulled in place. A
        # scrollbar beside it is not decoration: the buffer holds far more than
        # fits, and a session's worth of notes is read by dragging back.
        log_body = tk.Frame(log_card, background=DARK_LOG)
        log_body.pack(fill="both", expand=True, padx=8, pady=(8, 6))
        self._log_body = log_body
        self.log_scroll = ttk.Scrollbar(log_body, orient="vertical",
                                        style="Dark.Vertical.TScrollbar")
        self.log_text = tk.Text(log_body, height=LOG_LINES, wrap="word",
                                state="disabled", relief="flat",
                                background=DARK_LOG, foreground=DARK_TEXT,
                                insertbackground=DARK_TEXT, font=("Consolas", 8),
                                highlightthickness=0, borderwidth=0, padx=8,
                                pady=6, yscrollcommand=self.log_scroll.set)
        self.log_scroll.configure(command=self.log_text.yview)
        self.log_scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        # A time and a message are read differently, so they are coloured
        # differently: the stamp in the accent, the words in warm white.
        self.log_text.tag_configure("stamp", foreground=self.accent["accent"])
        self.log_text.tag_configure("note", foreground=DARK_TEXT)
        # The profiles page that takes this card's place. Built here and left
        # unpacked: it is the same size as the log, so opening it moves nothing.
        self._profiles_shown = False
        self._profiles_page = ProfilesPage(log_card, self.prefs,
                                           self._profile_changed,
                                           scale=self._scale,
                                           accent=self.accent)
        # The two lists are words in this card's own caption row. The card is
        # named there anyway, and a strip of its own would cost a row of the
        # panel, which stays the height it is (2026-12-10).
        self._profile_tabs = tk.Frame(self._heads["Log"], background=DARK_BG)
        self._profile_tab_labels: dict[str, tk.Label] = {}
        for index, (name, hint) in enumerate((
                ("Learned", "Every app DFL has a profile for, saved or found "
                            "by itself."),
                ("Ignored", "The apps you told DFL to leave alone."))):
            label = tk.Label(self._profile_tabs, text=name.upper(),
                             background=DARK_BG, foreground=DARK_MUTED,
                             font=("Segoe UI", 8, "bold"), cursor="hand2")
            label.pack(side="left", padx=(14 if index == 0 else 12, 0))
            label.bind("<Button-1>",
                       lambda _event, key=name: self._show_profile_tab(key),
                       add="+")
            label.bind("<Enter>", lambda _event, w=label: w.configure(
                foreground="#ffffff"), add="+")
            label.bind("<Leave>", lambda _event: self._paint_profile_tabs(),
                       add="+")
            Hint(label, hint)
            self._profile_tab_labels[name] = label

        # -- status --------------------------------------------------------
        self.status_var = tk.StringVar(value="")
        footer = tk.Frame(self, background=DARK_LOG)
        # Kept so the compact layout can put it back ahead of the log section
        # when it returns the section to the panel.
        self.status_row = footer
        # Bottom, and packed *ahead* of the log section: the packer gives the
        # widgets it reaches first their space, so a footer packed last lost its
        # second line to the log when a long status wrapped - the message was
        # clipped from below instead of from the right (2026-12-08).
        footer.pack(side="bottom", fill="x", pady=(8, 0),
                    before=self._log_section)
        tk.Frame(footer, background=self.accent["accent"], width=7, height=7).pack(
            side="left", padx=(14, 8), pady=8)
        self.status_label = tk.Label(footer, textvariable=self.status_var,
                                     background=DARK_LOG,
                                     foreground=DARK_WARN_TEXT, anchor="w",
                                     justify="left", font=("Consolas", 8),
                                     # A first width, so even a panel that is
                                     # never resized wraps: the footer's own
                                     # configure replaces it with the exact fit.
                                     wraplength=self._wrap(600))
        self.status_label.pack(side="left", fill="x", expand=True,
                               padx=(0, 14))
        # A status is one sentence, but rarely a short one: a PresentMon failure
        # names its own remedy in the same line, and a label with no wrap width
        # clipped exactly the part that said what to do (2026-12-08). The width
        # is the footer's own, so it follows every resize.
        footer.bind("<Configure>", self._fit_status)

        # Last, once every hint exists: a wrap width noted any earlier leaves the
        # hints built below it wrapping at the old display's pixels for good.
        self._remember_wraps()

    # -- the pieces a card is made of --------------------------------------
    def _wrap(self, pixels: int) -> int:
        """A wrap width in this display's pixels, for the design's 96-DPI one."""
        return int(round(pixels * getattr(self, "_scale", 1.0)))

    def _fit_status(self, event=None) -> None:
        """Wrap the footer's line to the panel, so all of it is read.

        The footer is one line of mono text; its width is whatever is left after
        the accent dot, and the label is given that width minus those pads. The
        guard is what keeps the configure that this very call triggers from
        calling itself again.
        """
        label = getattr(self, "status_label", None)
        if label is None:
            return
        width = (int(event.width) if event is not None
                 else self.winfo_width()) - 58
        width = max(160, width)
        try:
            current = int(label.cget("wraplength"))
        except (tk.TclError, ValueError):
            return
        if current != width:
            label.configure(wraplength=width)

    def _section(self, parent: tk.Misc, title: str, click=None,
                 hint: str = "") -> tuple[tk.Frame, tk.Frame]:
        """A caption with a crimson dot, and the card under it.

        A caption given `click` is the button itself: the words are the control,
        so the caption row keeps the height a plain title has and the panel stays
        as tall as it was.
        """
        wrap = tk.Frame(parent, background=DARK_BG)
        head = tk.Frame(wrap, background=DARK_BG)
        head.pack(fill="x", pady=(0, 4))
        tk.Frame(head, background=self.accent["accent"], width=5, height=5).pack(
            side="left", pady=(5, 0))
        caption = tk.Label(head, text=title.upper(), background=DARK_BG,
                           foreground=DARK_MUTED,
                           font=("Segoe UI", 8, "bold"))
        caption.pack(side="left", padx=(7, 0))
        if click is not None:
            # Crimson like the dot, white under the pointer: the one caption
            # that does something says so before the hint is read.
            caption.configure(cursor="hand2", foreground=self.accent["accent"])
            caption.bind("<Button-1>", lambda _event: click(), add="+")
            caption.bind("<Enter>", lambda _event: caption.configure(
                foreground="#ffffff"), add="+")
            caption.bind("<Leave>", lambda _event: caption.configure(
                foreground=self.accent["accent"]), add="+")
            if hint:
                Hint(caption, hint)
        card = tk.Frame(wrap, background=DARK_PANEL, highlightthickness=1,
                        highlightbackground=DARK_BORDER)
        card.pack(fill="both", expand=True)
        # Kept, so a section can act from its caption row: a widget beside the
        # title would set the row's height, so the words themselves are the
        # control and the row is exactly as tall as a plain caption.
        if not hasattr(self, "_heads"):
            self._heads = {}
            self._head_labels = {}
        self._heads[title] = head
        self._head_labels[title] = caption
        return wrap, card

    def _metric(self, parent: tk.Misc, caption: str, var: tk.StringVar,
                lit: bool = False) -> tk.Frame:
        """One reading: a hairline, a caption, and the number in mono."""
        card = tk.Frame(parent, background=DARK_PANEL, highlightthickness=1,
                        highlightbackground=self.accent["accent"] if lit else DARK_BORDER)
        tk.Frame(card, background=self.accent["accent"] if lit else self.accent["line"],
                 height=2).pack(fill="x")
        body = tk.Frame(card, background=DARK_PANEL)
        body.pack(fill="both", expand=True, padx=11, pady=(6, 7))
        tk.Label(body, text=caption, background=DARK_PANEL,
                 foreground=self.accent["accent"] if lit else DARK_MUTED,
                 font=("Segoe UI", 8)).pack(anchor="w")
        tk.Label(body, textvariable=var, background=DARK_PANEL,
                 foreground="#ffffff" if lit else DARK_TEXT,
                 font=("Consolas", 16, "bold")).pack(anchor="w")
        return card

    def _row(self, card: tk.Frame, row: int, label: str) -> tk.Frame:
        """A right-aligned row label, and the cell that sits beside it."""
        tk.Label(card, text=label, background=DARK_PANEL, foreground=DARK_TEXT,
                 font=("Segoe UI", 9)).grid(row=row, column=0, sticky="e",
                                            padx=(12, 8), pady=3)
        cell = tk.Frame(card, background=DARK_PANEL)
        cell.grid(row=row, column=1, sticky="w", pady=3)
        return cell




    # -- ADLX -------------------------------------------------------------
    def _connect(self) -> None:
        """Fill in the window from the driver that was opened before it existed."""
        if self.cap is None:
            self.gpu_label.configure(text="no supported GPU found")
            if self.other_label.winfo_manager():
                self.other_label.pack_forget()
                self.other_label.configure(text="")
            # The status line is a single clipped row, so the reason also goes
            # to the log: on a machine this build has never seen, why the
            # driver refused is the only thing that says what to fix.
            reason = (str(self._connect_error) if self._connect_error
                      else "no supported GPU found")
            self._log_line(reason)
            self.status_var.set(reason)
            return

        self.snapshot = load_snapshot() or self.cap.state()
        self.gpu_label.configure(text=self.cap.gpu_name)
        # Which card the cap is actually on, and why: on a hybrid laptop the
        # driver answering is not proof the game is being limited, so the choice
        # is named in the log rather than left to a chip in the header.
        if getattr(self.cap, "choice", ""):
            self._log_line(f"limiter: {self.cap.choice}")
        other = getattr(self.cap, "other", "")
        if other:
            self._name_unused(other)
        state = self.cap.state()
        self.applied_cap = state.max_fps if state.enabled else None
        self.cap_var.set(str(self.applied_cap) if self.applied_cap else "--")
        self.toggle_button.configure(state="normal")
        self.record_button.configure(state="normal")
        driver = ("the NVIDIA driver's frame limiter" if self.backend == "nvidia"
                  else "the graphics driver")
        self._log_line(f"connected to {driver}; your current settings were saved")


    def _name_unused(self, card: str) -> None:
        """Say which card is in the machine and not the one being limited.

        Under the name in the header, in the muted colour of a caption rather
        than the accent of a heading, and again in the log with the reason: a
        card that is present and idle is what makes a cap on the other one look
        like it is doing nothing.
        """
        self.other_label.configure(text=f"{card} is here and unused")
        if not self.other_label.winfo_manager():
            self.other_label.pack(anchor="w")
        self._log_line(f"not used: {card} - the frame limit is on {self.cap.gpu_name}")

    def _settings(self) -> AdaptiveConfig:
        def number(key: str, cast):
            try:
                return cast(self.fields[key].get())
            except ValueError as exc:
                raise ValueError(f"{key} must be a number") from exc

        background = number("background", int)
        cfg = AdaptiveConfig(
            # Its own switch: the background cap is a power saving for a game
            # rendering behind another window, not part of the adaptive loop.
            background_fps=(background if self.background_on.get()
                            and background > 0 else None),
            # Frame generation compatibility, off unless the player turned it on.
            fg_compat=bool(self.fg_compat_on.get()),
        )
        if cfg.background_fps is not None and cfg.background_fps < 0:
            raise ValueError("background limit must be 0 or more")
        hz = number("display_hz", float)
        # A number above the screen cannot be obeyed: the frame limit would sit
        # over the panel's own rate and the loop would stay pinned until it
        # walked down. The screen's rate is used instead.
        panel = display.refresh_hz()
        if hz > 20.0 and panel and hz > panel + 0.6:
            hz = panel
        # A number the player typed is in the saved profile, and a detected rate
        # is only shown in the box: that is what tells the two apart, so a typed
        # rate wins over the game's own display and a detected one does not.
        cfg.display_override = bool(
            self.prefs.global_profile()["display_hz"]) and hz > 20.0
        # At or below 20 Hz the box means "no panel ceiling", not "detect
        # again", so it stays an override rather than a reset.
        display.resolve_display(cfg, hz if hz > 20.0 else 0.0)
        # The cap's bounds are not settings: the driver sets the floor and the
        # panel sets the ceiling, so both are derived here rather than typed.
        if self.cap is not None:
            cfg.min_cap = max(AdaptiveConfig.min_cap, self.cap.min_limit)
            cfg.max_cap = min(AdaptiveConfig.max_cap, self.cap.max_limit)
        ceiling = cfg.display_cap()
        if ceiling is not None:
            # A panel slower than the driver's floor - 30 Hz, or 60 Hz halved to
            # 30 by frame generation and then under the 4% margin - leaves no
            # room between the two bounds. Refusing to start there is the bug,
            # not the panel: the controller already keeps one step of headroom
            # above the floor for exactly this case, so the ceiling is allowed
            # to sit below it and the loop runs just over the driver minimum.
            cfg.max_cap = min(cfg.max_cap, max(ceiling, cfg.min_cap + cfg.step))
        if cfg.min_cap >= cfg.max_cap:
            raise ValueError("this GPU offers no frame limit range above its own minimum")
        # Only an A/B run sets this, and it is applied last so nothing above can
        # overwrite it.
        return apply_env_target(cfg)

    # -- the panel ---------------------------------------------------------
    def _panel_hz(self) -> float:
        """The panel rate the ceiling uses, for the graph's refresh reference."""
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            return 0.0
        return hz if hz > 20.0 else 0.0

    def _ceiling(self) -> int | None:
        """The frame limit ceiling these boxes describe, before any run starts."""
        cfg = AdaptiveConfig()
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            return None
        return display.resolve_display(cfg, hz if hz > 20.0 else 0.0)

    def _ceiling_text(self, ceiling: int | None, floor: int) -> str:
        """The ceiling in words, from whichever set of numbers is in force."""
        if ceiling is None:
            return "→ no panel limit"
        text = f"→ frame limit {ceiling} FPS"
        if ceiling < floor:
            # A slow panel still runs: the cap stays just above the driver's
            # floor, and saying so is better than showing a ceiling the app is
            # not allowed to obey.
            text += f" (below the {floor} FPS driver floor)"
        return text

    def _update_ceiling(self) -> None:
        """Say what the panel allows - the loop's own figures while it runs."""
        live = self._loop if (self.running and self._loop is not None) else None
        if live is not None:
            # Not the boxes: a run fits the band to the card and the driver, and
            # the figure that belongs on screen is the one the cap is kept under.
            self.ceiling_var.set(self._ceiling_text(
                live.display_cap, live.controller.cfg.min_cap))
            return
        floor = (self.cap.min_limit if self.cap is not None
                 else AdaptiveConfig.min_cap)
        self.ceiling_var.set(self._ceiling_text(self._ceiling(), floor))

    # -- actions ----------------------------------------------------------
    def _toggle(self, auto: bool = False) -> None:
        if self.cap is None:
            return
        if self._recording:
            return
        if not auto:
            # A human click means the launch-time attempt is over, whatever it
            # wanted: a retry then would start a run they just cancelled.
            self._auto_start = False
        # A start that is still in its lead-in is running as far as the button
        # is concerned: the label already says "Stop DFL", and acting on
        # it as a fresh start cleared the stop, rebuilt the controller and pushed
        # the lead-in out again - so the click did nothing at all (2026-12-07).
        if self.running or self._starting or self._auto_retry_pending:
            self._request_stop()
            return

        try:
            cfg = self._settings()
        except ValueError as exc:
            messagebox.showerror("Invalid settings", str(exc))
            return

        try:
            save_snapshot(self.snapshot)
        except OSError as exc:
            messagebox.showerror(APP_NAME,
                                 f"could not save your current settings: {exc}")
            return

        # The panel's ceiling when nothing is in force, not the driver-wide
        # default in cfg.max_cap: opening there is seconds of a pinned card
        # while the loop walks down to a rate the panel can show.
        self.controller = AdaptiveController(
            cfg, opening_cap(cfg, existing=self.applied_cap,
                             maximum=self.cap.max_limit))
        self._stop.clear()
        self._pending_restore = False
        self.toggle_button.configure(text="Stop DFL", state="normal")
        self._set_busy(True)
        self.status_var.set("")
        panel = cfg.display_cap()
        self._log_line(f"DFL starting: {FRAME_WINDOW_S:.0f}s windows, band "
                       f"{cfg.low_usage:.0f}-{cfg.high_usage:.0f}%, step {cfg.step}, "
                       f"tripwire {TRIPWIRE_PERCENT:.0f}%"
                       + (f", panel limit {panel} FPS" if panel else "")
                       + (f", background limit {cfg.background_fps} FPS"
                          if cfg.background_fps else ""))
        # Give the player the lead to get into the game before capture begins.
        self._starting = True
        self._start_at = time.monotonic() + START_DELAY

    def _start_worker(self) -> None:
        self._starting = False
        self.running = True
        # A cap left at the driver's floor - the background cap of a game that
        # has since closed, or a stopped run that never restored - makes the
        # loop's first measurement read the floor, and it then seeds itself at
        # 30 and stays there: that is the "next game runs at 30 FPS" bug. Release
        # the ceiling before measuring instead of believing that figure.
        if self.cap is not None and self.controller is not None:
            cfg = self.controller.cfg
            ceiling = cfg.display_cap()
            if ceiling:
                try:
                    state = self.cap.state()
                    if state.enabled and state.max_fps <= max(cfg.min_cap + cfg.step, 45):
                        self.cap.apply_cap(ceiling)
                        self._log_line(f"released a {state.max_fps} FPS frame limit left in "
                                       f"the driver before measuring")
                except AdlxError:
                    pass
            # Hold the ceiling from the first second. Measuring comes next, and
            # when it fails - no game in front yet - the game is still capped at
            # the highest rate the panel shows, instead of running free while
            # the loop waits for it. That free window is what read as "the cap
            # turned itself off".
            if ceiling:
                try:
                    self.applied_cap = self.cap.apply_cap(ceiling)
                    self.cap_var.set(str(self.applied_cap))
                    self._log_line(f"holding {self.applied_cap} FPS until the game "
                                   "is measured")
                except AdlxError as exc:
                    self._log_line(f"could not hold a frame limit: {exc}")
        self._worker = threading.Thread(target=self._run_loop, daemon=True,
                                        name="dfl-frame-loop")
        self._worker.start()
        if self._tray is not None:
            self._tray.set_state(True)

    # -- preferences, profiles and tray -----------------------------------
    def _save_prefs(self, *keys: str) -> None:
        """Write the global profile, only for the boxes the player changed.

        The panel is also filled from the profile of the game in front, so
        writing all of it back meant a game's own background cap or frame
        generation setting reached in through this window and changed the
        global one (2026-12-10). A call with no key writes nothing.
        """
        given = set(keys)
        if not given:
            return
        try:
            fps = int(self.fields["background"].get())
        except (KeyError, ValueError):
            fps = 30
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            hz = 0.0
        glob = self.prefs.data["global"]
        if "background" in given:
            glob["background_enabled"] = bool(self.background_on.get())
            glob["background_fps"] = max(0, fps)
        if "display_hz" in given:
            glob["display_hz"] = hz if hz > 20.0 else 0.0
        if "fg_compat" in given:
            glob["fg_compat"] = bool(self.fg_compat_on.get())
        self.prefs.save()

    def _remember_fields(self) -> None:
        """Remember what the boxes hold, so a refused edit can be undone."""
        self._accepted = {key: var.get() for key, var in self.fields.items()}

    @staticmethod
    def _settle(entry) -> None:
        """Leave a box looking finished: no selection, caret at the end."""
        try:
            entry.selection_clear()
            entry.icursor("end")
        except tk.TclError:
            pass

    def _click_outside(self, event) -> None:
        """A click anywhere but a number box ends that box's edit.

        The class binding of a widget that takes the click has already moved the
        focus by the time the toplevel sees it, and its own FocusOut has taken
        the value; this is for the clicks that move no focus at all - a label, a
        caption, the empty window - which used to leave the box selected and the
        number unsaved.
        """
        clicked = event.widget if event is not None else None
        if any(clicked is entry for entry in self.entries.values()):
            return
        focused = self.focus_get()
        for key, entry in self.entries.items():
            if focused is entry:
                self._commit_field(key)
                # Take the focus off the box: a caret left blinking in it reads
                # as an edit that is still waiting for something.
                self.focus_set()
                return

    def _commit_field(self, key: str) -> str:
        """Take what a box says, on Enter or when the player moves on.

        The value is checked, written into the box in its tidied form and saved.
        An edit that does not parse is refused and the number in force stays,
        because keeping part of a mistyped number is worse than saying so.
        """
        field = self.fields[key]
        text = field.get().strip()
        if text == self._accepted.get(key):
            return "break"
        whole = key != "display_hz"
        try:
            value = int(text) if whole else float(text)
            if whole and value < 0:
                raise ValueError("negative")
        except ValueError:
            kept = self._accepted.get(key, "")
            field.set(kept)
            self._settle(self.entries[key])
            noun = key.replace("_", " ")
            if whole:
                self.status_var.set(f"{noun} must be a whole number of 0 or "
                                    f"more; kept {kept}")
            else:
                self.status_var.set(f"{noun} must be a number; kept {kept}")
            return "break"
        shown = f"{value:g}"
        field.set(shown)
        self._settle(self.entries[key])
        self._accepted[key] = shown
        self._save_prefs(key)
        self._update_ceiling()
        if key == "display_hz":
            self._push_settings("display")
        elif key == "background":
            self._push_settings("background")
        return "break"

    def _background_changed(self) -> None:
        """The power-saving switch, taken by a run that is already going.

        The checkbox used to write the preferences file and nothing else, so a
        run that had already started kept the numbers it started with. With the
        switch turned off the loop still dropped the cap to the background rate
        whenever another window came in front, and still restored it afterwards:
        that is the 30 <-> adaptive FPS flicker reported on 2026-12-06. A switch
        that only takes effect on the next start reads as a switch that does not
        work, so it reaches the loop the way a new panel rate does.
        """
        self._save_prefs("background")
        self._push_settings("background")

    def _fg_compat_changed(self) -> None:
        """The frame-generation switch.

        Saved for the next start, and handed to a run that is already going: a
        switch that only took effect on the next start reads as a switch that does
        not work, and this one changes the ceiling a run is holding.
        """
        self._save_prefs("fg_compat")
        self._push_settings("fg_compat")

    def _push_settings(self, what: str) -> None:
        """Hand the numbers on screen to a cap that is already running.

        The run keeps the numbers it started with, so without this a change
        only reached the driver on the next start. The window does not write the
        driver: it hands the numbers over and the loop thread, which owns the
        driver for the length of the run, takes them at its next window.
        """
        if what == "fg_compat":
            on = bool(self.fg_compat_on.get())
            phrase = ("frame generation compatibility on" if on
                      else "frame generation compatibility off")
        elif what == "background":
            fps = self._background_fps()
            phrase = f"background limit {fps} FPS" if fps else "background limit off"
        else:
            phrase = f"panel rate {self._panel_hz():g} Hz"
        if self.controller is None or not (self.running or self._starting):
            # Nothing is running off these numbers yet, so the next start is
            # where they land. Saying which beats a setting that is saved and
            # appears to have done nothing at all.
            if what == "fg_compat":
                self.status_var.set(f"{phrase} saved; the next start uses it")
            elif what == "background":
                self.status_var.set(f"{phrase} saved; the next start uses it")
            else:
                ceiling = self._ceiling()
                self.status_var.set(
                    f"{phrase} saved; "
                    + (f"{ceiling} FPS ceiling from the next start" if ceiling
                       else "no panel limit"))
            return
        try:
            cfg = self._settings()
        except ValueError as exc:
            self.status_var.set(str(exc))
            return
        loop = self._loop if self.running else None
        if loop is not None:
            loop.request_config(cfg)
        else:
            # Still in the lead-in: nothing is running off these numbers yet.
            self.controller.cfg = cfg
        ceiling = cfg.display_cap()
        self._log_line(f"{phrase} taken; the run takes it from the next window")
        if what == "fg_compat":
            self._log_line(
                "the ceiling halves while frames are generated" if on
                else "the panel's rate is the ceiling again")
            self.status_var.set(
                f"{phrase} taken; "
                + ("the ceiling halves while frames are generated" if on
                   else "the panel's rate is the ceiling"))
            return
        if what == "background":
            self.status_var.set(f"{phrase} taken; the frame limit is back to the "
                                "loop's own figure from the next window")
            return
        self.status_var.set(
            f"{phrase} taken; "
            + (f"the frame limit is held under {ceiling} FPS" if ceiling
               else "the frame limit runs without a panel limit"))

    def _background_fps(self) -> int:
        """The rate the background box asks for: 0 when the switch is off."""
        try:
            fps = int(self.fields["background"].get())
        except (KeyError, ValueError):
            return 0
        return max(0, fps) if self.background_on.get() else 0

    def _startup_changed(self, key: str) -> None:
        var = self.startup_vars.get(key)
        wanted = bool(var.get()) if var is not None else False
        self.prefs.set_startup(key, wanted)
        if key == "with_windows":
            if autostart.set_enabled(wanted) != wanted:
                self.prefs.set_startup("with_windows", autostart.is_enabled())
                self.startup_vars[key].set(self.prefs.startup(key))
                self._log_line("Windows refused the start-up entry, so the app is "
                               "not registered to start with it")
            else:
                self._log_line("registered to start with Windows" if wanted
                               else "removed from the Windows start-up list")
        if key == "start_cap":
            # Ticking it is the same request as launching with it ticked: the cap
            # begins now rather than at the next launch, and the watch that finds
            # the next game is armed. Unticking it ends that watch but never
            # stops a cap already running - the button is what stops one.
            self._auto_start = bool(wanted)
            if wanted:
                self.after(1500, self._toggle_if_ready)
        if key in ("start_in_tray", "minimise_to_tray", "close_to_tray") and wanted:
            self._ensure_tray()
        if key == "auto_update" and wanted:
            # Ticking it is the same request as launching with it ticked: ask
            # now, rather than at a restart the user may not get round to.
            self._update_check()

    # -- updates -----------------------------------------------------------
    def _update_check(self) -> None:
        """Ask the release page once per launch whether a newer build exists.

        Off the UI thread, because the window must never wait on the network:
        offline, rate limited and up to date all have to reach the same state as
        each other - a launch that simply works.
        """
        from . import __version__

        if self._update_thread is not None:
            return
        if not getattr(sys, "frozen", False):
            # A checkout updates with git; there is no folder to swap.
            return
        self._update_thread = threading.Thread(
            target=self._update_worker, args=(__version__,),
            name="dfl-update", daemon=True)
        self._update_thread.start()

    def _update_worker(self, current: str) -> None:
        from . import updater

        staged = updater.check_and_stage(current)
        self._update_thread = None
        if staged is not None:
            self._emit("update_ready", str(staged))

    def _update_ready(self, folder: str) -> None:
        """A verified newer build is unpacked; put it in place at the first gap.

        Restarting on the spot would drop a cap the player is relying on, so an
        update that lands while a run is going waits for the quit and installs as
        part of it. With nothing running there is no gap to leave, and the app
        restarts straight into the new build.
        """
        self._pending_update = Path(folder)
        self._log_line(f"{Path(folder).name} is downloaded and verified")
        if self.running or self._recording:
            self._log_line("it installs when the app closes")
            return
        # Close only once the helper has proved it is running. Closing first was
        # the bug the scratch run found: when the helper could not start, the app
        # went away and left the update staged and unapplied.
        if not self._install_update():
            return
        self._quitting = True
        self._on_close()

    def _install_update(self) -> bool:
        """Hand the staged folder to the swap script. False when there is none."""
        from . import updater

        staged, self._pending_update = self._pending_update, None
        root = updater.install_root()
        if staged is None or root is None:
            return False
        try:
            updater.apply_on_exit(root, staged, staged.name)
        except OSError as exc:
            self._log_line(f"could not start the update: {exc}")
            return False
        self._log_line("installing it - the app restarts on the new build")
        return True

    def _logging_changed(self) -> None:
        """Turn the on-disk record on or off, and remember the choice.

        The switch is read by the loop's own thread, so the plain flag is what
        it sees; the boolean variable stays with the widget. A run already
        started keeps the setting it started with rather than switching a file
        open halfway through.
        """
        wanted = bool(self.logging_on.get())
        self._logging = wanted
        self.prefs.set_global("logging", wanted)
        if wanted:
            self._log_line("logging on: the next run writes a session log and a "
                           "frame trace for tuning and bug reports")
            # A crash traceback has to be armed before the crash, so the switch
            # arms faulthandler now rather than at the next launch.
            from . import supervise

            supervise.enable_crash_log()
        else:
            self._log_line("logging off: nothing is written to disk")

    def _heart_mark(self, parent: tk.Misc, colour: str) -> tk.Canvas:
        """The support heart, drawn at its own size rather than set as a glyph."""
        size = HEART_MARK_PX
        mark = tk.Canvas(parent, width=size, height=size, background=DARK_PANEL,
                         highlightthickness=0, borderwidth=0, cursor="hand2")
        mark.create_polygon(*[(x * size, y * size) for x, y in HEART_SHAPE],
                            fill=colour, outline="", smooth=True)
        return mark

    def _discord_mark(self, parent: tk.Misc) -> tuple[tk.Canvas, list[int]]:
        """Discord's mark as a polygon, and the two eyes cut out of it.

        Traced from the vendor's own path into one polygon in a 0..1 box, so the
        pill ships no image file and the mark stays sharp at whatever scale
        Windows asks for. The eyes are cut in the pill's fill instead of being
        left hollow, which is why they are returned: the pill changes colour
        under the pointer and they have to be re-cut each time.
        """
        size = LINK_MARK_PX
        width = max(1, round(size * DISCORD_ASPECT))
        mark = tk.Canvas(parent, width=width, height=size, background=DARK_PANEL,
                         highlightthickness=0, borderwidth=0, cursor="hand2")
        mark.create_polygon(*[(x * width, y * size) for x, y in DISCORD_BODY],
                            fill=DISCORD_BLURPLE, outline="")
        eyes = [mark.create_oval((cx - rx) * width, (cy - ry) * size,
                                 (cx + rx) * width, (cy + ry) * size,
                                 fill=DARK_PANEL, outline="")
                for cx, cy, rx, ry in DISCORD_EYES]
        return mark, eyes

    def _link_pill(self, parent: tk.Misc, glyph: str, label: str, url: str,
                   colour: str | None = None) -> tk.Frame:
        """A small bordered link that opens ``url`` in the default browser.

        ``glyph`` is either the word "discord", which draws the mark itself, or
        a character to set before the words.

        The whole pill is the target, glyph and words alike: a link that only
        answers on the exact letters is a link most people will miss. It also
        looks clickable - a hover shade and an accent border, and a darker fill
        while the button is down - because a pill that only swaps the cursor sits
        beside real buttons looking like a caption.
        """
        pill = tk.Frame(parent, background=DARK_PANEL,
                        highlightthickness=1, highlightbackground=DARK_BORDER,
                        cursor="hand2")
        widgets = [pill]
        # Items cut out of a drawn mark, re-filled with the pill's own colour
        # whenever it changes: a hole that kept the resting fill would show as a
        # grey spot the moment the pointer arrived.
        cutouts: list[tuple[tk.Canvas, list[int]]] = []
        if glyph == "discord":
            mark, eyes = self._discord_mark(pill)
            mark.pack(side="left", padx=(8, 0))
            widgets.append(mark)
            cutouts.append((mark, eyes))
        elif glyph == "heart":
            mark = self._heart_mark(pill, colour or DARK_TEXT)
            mark.pack(side="left", padx=(8, 0))
            widgets.append(mark)
        elif glyph:
            icon = tk.Label(pill, text=glyph, background=DARK_PANEL,
                            foreground=colour or DARK_TEXT, cursor="hand2")
            icon.pack(side="left", padx=(8, 0), pady=2)
            widgets.append(icon)
        words = tk.Label(pill, text=label, background=DARK_PANEL,
                         foreground=DARK_TEXT, cursor="hand2")
        words.pack(side="left", padx=(8, 10) if not glyph else (4, 10), pady=2)
        widgets.append(words)

        def paint(background: str, border: str) -> None:
            for widget in widgets:
                widget.configure(background=background)
            for canvas, items in cutouts:
                for item in items:
                    canvas.itemconfigure(item, fill=background)
            pill.configure(highlightbackground=border, highlightcolor=border)

        def on_pill() -> bool:
            """Is the pointer still anywhere on this pill?

            The labels cover the frame, so moving from the border onto the words
            sends this widget a Leave: without asking where the pointer actually
            is, the hover would flicker off in the middle of the pill.
            """
            try:
                under = pill.winfo_containing(*pill.winfo_pointerxy())
            except tk.TclError:  # pragma: no cover - no pointer, no window
                return False
            while under is not None and under is not pill:
                under = getattr(under, "master", None)
            return under is pill

        state = {"pressed": False}

        def hover(_event: object = None) -> None:
            paint(self.accent["hover"], self.accent["accent"])

        def leave(_event: object = None) -> None:
            if on_pill():
                return
            state["pressed"] = False
            paint(DARK_PANEL, DARK_BORDER)

        def press(_event: object = None) -> None:
            state["pressed"] = True
            paint(self.accent["press"], self.accent["accent"])

        def came_up_on(widget: tk.Misc, event: object = None) -> bool:
            """Did the button come up on the pill, or out over the desktop?

            The pointer answers for a real drag. Tk hands the release to the
            widget that took the press, which is what makes a drag work at all,
            so the event's own coordinates are asked as well - and they are
            outside the widget that received it the moment the drag leaves.
            """
            if on_pill():
                return True
            if event is None:
                return False
            try:
                return (0 <= event.x < widget.winfo_width()
                        and 0 <= event.y < widget.winfo_height())
            except (AttributeError, tk.TclError):  # pragma: no cover
                return False

        def release(widget: tk.Misc, event: object = None) -> None:
            # Opened on the release, the way a button fires, so the darker fill
            # is a state the user sees rather than a flash. The release also
            # settles the fill: hover while the pointer is still on the pill,
            # plain rest the moment it has been dragged away. A press dragged
            # off and let go elsewhere is a press taken back, so it opens
            # nothing - the same rule every button follows.
            clicked = state["pressed"]
            state["pressed"] = False
            stays = came_up_on(widget, event)
            if stays:
                paint(self.accent["hover"], self.accent["accent"])
            else:
                paint(DARK_PANEL, DARK_BORDER)
            if clicked and stays:
                self._open_url(url)

        for widget in widgets:
            widget.bind("<Enter>", hover)
            widget.bind("<Leave>", leave)
            widget.bind("<ButtonPress-1>", press)
            widget.bind("<ButtonRelease-1>",
                        lambda event, w=widget: release(w, event))
        return pill

    def _open_url(self, url: str) -> None:
        """Open a link in the default browser, if there is one."""
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - no browser is not a cap failure
            self._log_line(f"could not open {url} in a browser")

    def _report_bug(self) -> None:
        """Zip what this install recorded, so a report can carry it.

        The one control here that exists for a bug rather than for a run. With
        logging off there is nothing to attach, and an empty zip arriving in a
        report is worse than being told to turn the record on first; with it on
        but no run yet, the same is true for a different reason.
        """
        if not self._logging:
            messagebox.showinfo(
                "Report a bug",
                "Logging is off, so nothing about this run was recorded.\n\n"
                "Tick \"Enable logging\" under Adaptive control, reproduce the "
                "problem, then press Report a bug again.")
            return
        if not any(path.name.startswith(("session-", "frames-", "compare-"))
                   for path in self._report_files()):
            messagebox.showinfo(
                "Report a bug",
                "No session has been recorded yet.\n\n"
                "Press Start DFL with logging on, play until the "
                "problem shows, then press Report a bug again.")
            return
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        desktop = Path.home() / "Desktop"
        path = filedialog.asksaveasfilename(
            parent=self, title="Save the report",
            defaultextension=".zip",
            initialdir=str(desktop if desktop.is_dir() else Path.home()),
            initialfile=f"DFL-report-{stamp}.zip",
            filetypes=(("Zip archive", "*.zip"), ("All files", "*.*")))
        if not path:
            return
        try:
            written = self._write_report(Path(path))
        except Exception as exc:  # noqa: BLE001 - a report must never crash
            messagebox.showerror(APP_NAME, f"could not write the report: {exc}")
            return
        self._log_line(f"report written: {path}")
        messagebox.showinfo(
            "Report a bug",
            f"Saved {len(written)} files to {Path(path).name}.\n\n"
            "Attach the zip to your report, and say what the game did, what "
            "you expected, and which game it was. Questions can go in the "
            "Discord - the link is in this window.")

    @staticmethod
    def _report_files() -> list[Path]:
        """The newest of everything a run leaves behind, in a stable order."""
        files: list[Path] = []
        try:
            for pattern, keep in REPORT_PATTERNS:
                matches = sorted(DATA_DIR.glob(pattern))
                files.extend(matches[-keep:])
        except OSError:
            pass
        for name in REPORT_FILES:
            candidate = DATA_DIR / name
            if candidate.is_file():
                files.append(candidate)
        return files

    def _report_info(self) -> str:
        """One page of facts an answer needs that the logs cannot carry."""
        from . import __version__

        try:
            gpu = self.cap.gpu_name if self.cap is not None else "none found"
        except Exception:  # noqa: BLE001 - a report must still be written
            gpu = "unknown"
        try:
            presentmon = frametimes.find_presentmon(None)
        except Exception:  # noqa: BLE001
            presentmon = ""
        panel = self._panel_hz()
        lines = (
            f"{APP_NAME} {__version__}",
            f"Windows: {platform.platform()}",
            f"GPU: {gpu}",
            f"driver backend: {self.backend}",
            f"panel: {panel:g} Hz" if panel else "panel: rate not read",
            f"running elevated: {is_elevated()}",
            f"PresentMon: {presentmon or 'not found'}",
            f"DFL running while this was written: {self.running}",
            f"memory now: {_own_memory_mb() or 0:.0f} MB",
        )
        return "\n".join(lines) + "\n"

    def _write_report(self, target: Path) -> list[str]:
        """Write the zip, and return the names it holds."""
        names: list[str] = []
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("info.txt", self._report_info())
            names.append("info.txt")
            # The panel's own lines: a driver refusal or a PresentMon failure
            # lands here and nowhere in the session log.
            archive.writestr("panel-log.txt", "\n".join(self._log) + "\n")
            names.append("panel-log.txt")
            for path in self._report_files():
                try:
                    archive.write(path, arcname=path.name)
                except OSError:
                    continue  # one file being written or already gone
                names.append(path.name)
        return names

    def _auto_retry(self) -> None:
        self._retry_after = None
        self._auto_retry_pending = False
        if not self._auto_start:
            # The player stopped it while the retry was waiting; starting again
            # now would undo that click.
            self.toggle_button.configure(text="Start DFL", state="normal")
            return
        self._toggle_if_ready()
        if not (self.running or self._starting):
            # Nothing started (a recording owns the driver, or it went away):
            # no cap is held for a retry, so the button is a start again.
            self.toggle_button.configure(text="Start DFL", state="normal")

    def _cancel_retry(self) -> None:
        """Drop the booked attempt, so a stop really stops."""
        self._auto_retry_pending = False
        if self._retry_after is not None:
            try:
                self.after_cancel(self._retry_after)
            except tk.TclError:
                pass
            self._retry_after = None

    def _toggle_if_ready(self) -> None:
        if self.cap is None or self.running or self._starting or self._recording:
            return
        self._toggle(auto=True)

    def _watch_for_game(self) -> None:
        """Begin the cap for a game that appears while nothing is running.

        The launch-time start was one attempt and one only: a run that ended -
        the game closed, the loop stopped itself - left the window at Start DFL,
        and the next game launched into a machine that was no longer being
        capped, with nothing on screen to say so. A player who asked for the cap
        asked for it for every game, so the window in front is looked at every
        couple of seconds instead and a run begins when one appears that could
        be a game.

        A stop by hand ends this: ``_auto_start`` is that request, and a click on
        the button is a player saying the cap is no longer wanted. Nothing here
        touches a run in progress - the loop follows a new game by itself.
        """
        if not self._auto_start or self._recording or self._closing:
            return
        if self.running or self._starting or self._auto_retry_pending:
            return
        now = time.monotonic()
        if now - self._last_game_watch < GAME_WATCH_S:
            return
        self._last_game_watch = now
        game = game_in_front()
        if not game:
            return
        self._log_line(f"{game} in front: starting the frame limit")
        self._toggle(auto=True)

    def _ensure_tray(self) -> bool:
        if self._tray is not None:
            return True
        try:
            from .tray import TrayIcon

            icon = TrayIcon(self._tray_action, "Start DFL")
            if not icon.start():
                self._log_line(f"tray icon unavailable: {icon.error}")
                return False
        except Exception as exc:  # noqa: BLE001 - no tray is survivable
            self._log_line(f"tray icon unavailable: {exc}")
            return False
        self._tray = icon
        icon.set_state(self.running)
        return True

    def _tray_action(self, action: str) -> None:
        """Called on the tray's own thread - only ever post to the queue."""
        self._emit("tray", action)

    def _show_from_tray(self) -> None:
        """Bring the panel back without the white frame it used to flash.

        A withdrawn window is mapped before Tk has drawn anything into it, so
        the first frame was the empty background - white, not this panel's dark
        one. It is mapped fully transparent and turned solid once its content is
        drawn, which is one frame later (2026-12-10).
        """
        shown = False
        try:
            self.attributes("-alpha", 0.0)
            shown = True
        except tk.TclError:
            pass  # no alpha on this window: show it as it always did
        self.deiconify()
        self.lift()
        if shown:
            self.after(30, self._show_finished)
            return
        try:
            self.focus_force()
        except tk.TclError:
            pass

    def _show_finished(self) -> None:
        """The second half of _show_from_tray: solid again, and in front."""
        try:
            self.attributes("-alpha", 1.0)
            self.focus_force()
        except tk.TclError:
            pass

    def _set_profile_process(self, process: str) -> None:
        """Record which game this is and fill the boxes from its profile."""
        self._profile_process = process
        if process and self.prefs.is_ignored(process):
            # The manager keeps nothing for this app, so there is nothing here
            # to save it into: saying so is better than a Save that writes an
            # entry the manager would not show.
            self.profile_var.set(f"{process}: ignored - the profile manager "
                                 "keeps no figures for it")
            self.profile_save.configure(state="disabled")
            self.profile_clear.configure(state="disabled")
            return
        own = self.prefs.game_profile(process)
        profile = self.prefs.profile(process)
        self.profile_var.set(f"{process}: " + ("this game's own profile" if own
                                              else "using the global profile"))
        self.profile_save.configure(state="normal")
        self.profile_clear.configure(state="normal" if own else "disabled")
        if own:
            # Autofill: a game the player has configured starts on its numbers.
            # The panel rate is not one of them: it belongs to the display the
            # game is played on, so a game follows the global profile.
            self.background_on.set(bool(profile["background_enabled"]))
            self.fields["background"].set(f"{int(profile['background_fps']):g}")
            self.fg_compat_on.set(bool(profile["fg_compat"]))
            # Autofilled values are valid values: an edit that follows has to be
            # undone to these, not to whatever the boxes held before.
            self._remember_fields()

    def _save_profile(self) -> None:
        process = self._profile_process
        if not process:
            return
        try:
            fps = int(self.fields["background"].get())
        except (KeyError, ValueError):
            fps = 30
        # Only what differs from the global profile is stored, so a later global
        # edit still reaches this game wherever the player never disagreed.
        values = _profile_values(self.prefs.global_profile(),
                                 bool(self.background_on.get()), fps,
                                 bool(self.fg_compat_on.get()))
        self.prefs.set_game(process, **values)
        self._set_profile_process(process)
        self._log_line(f"profile saved for {process} ({len(values)} setting"
                       f"{'s' if len(values) != 1 else ''} of its own)")

    def _toggle_profiles(self) -> None:
        """The MANAGE PROFILES caption: opens the list, or brings the log back."""
        self._show_profiles(not self._profiles_shown)

    def _show_profile_tab(self, tab: str) -> None:
        """One of the two words in the caption row: which list to show."""
        self._profiles_page.show_tab(tab)
        self._paint_profile_tabs()

    def _paint_profile_tabs(self) -> None:
        """The list on screen is crimson, the other one is muted."""
        current = getattr(self._profiles_page, "tab", "learned")
        for name, label in self._profile_tab_labels.items():
            label.configure(foreground=self.accent["accent"]
                            if name.lower() == current else DARK_MUTED)

    def _show_profiles(self, shown: bool) -> None:
        """Swap the log card between this run's log and the profile list.

        Every profile is here rather than in a window of its own: a profile for
        a game that is not running can be read and changed, and an app the loop
        learned about by following it by accident can be dropped, without a
        second window on top of the game (2026-12-10).
        """
        if shown == self._profiles_shown:
            return
        self._profiles_shown = shown
        if shown:
            self._log_body.pack_forget()
            self._profiles_page.pack(fill="both", expand=True, padx=8,
                                     pady=(8, 6))
            self._profiles_page.refresh()
            # Its real height is known only once it is on screen, and its rows
            # are counted from that.
            self._profiles_page.after_idle(self._profiles_page._fit_rows)
            self._profile_tabs.pack(side="left")
            self._paint_profile_tabs()
        else:
            self._profiles_page.pack_forget()
            self._profile_tabs.pack_forget()
            self._log_body.pack(fill="both", expand=True, padx=8, pady=(8, 6))
            self.log_text.see("end")
        # One card, two things in it: the caption names the one on screen.
        caption = self._head_labels.get("Log")
        if caption is not None:
            caption.configure(text="PROFILES" if shown else "LOG")

    def _profile_changed(self, process: str) -> None:
        """A profile was edited, dropped or ignored: the box above follows."""
        current = self._profile_process
        if not current or current.lower() != process.lower():
            return
        self._set_profile_process(current)
        if self._profiles_shown:
            self._profiles_page.refresh(current)
            self._paint_profile_tabs()
        self._log_line(f"the profile for {process} changed in the profiles page")
        # A run that is already going is steering by the numbers on screen, so
        # an edit that only reached the file would look like it did nothing.
        if self.running or self._starting:
            self._push_settings("display")
            self._push_settings("background")
            self._push_settings("fg_compat")

    def _clear_profile(self) -> None:
        process = self._profile_process
        if not process:
            return
        self.prefs.clear_game(process)
        glob = self.prefs.global_profile()
        self.background_on.set(bool(glob["background_enabled"]))
        self.fields["background"].set(f"{int(glob['background_fps']):g}")
        self.fg_compat_on.set(bool(glob["fg_compat"]))
        self._remember_fields()
        self._set_profile_process(process)
        self._log_line(f"{process} now follows the global profile")

    # -- audio -------------------------------------------------------------
    def _beep(self, pattern: tuple[tuple[int, int], ...]) -> None:
        """Play tones on a worker, so the window never blocks on the speaker."""
        if winsound is None:
            return
        tones = tuple(pattern)

        def play() -> None:
            for frequency, duration in tones:
                try:
                    winsound.Beep(frequency, duration)
                except Exception:  # noqa: BLE001 - audio must never break a run
                    return

        threading.Thread(target=play, daemon=True, name="dfl-beep").start()

    def _set_busy(self, busy: bool) -> None:
        """Profile buttons off while the loop owns the driver: a click there
        would rewrite the settings the running loop is steering with."""
        state = "normal" if (not busy and self._profile_process) else "disabled"
        self.profile_save.configure(state=state)
        self.profile_clear.configure(
            state=state if self.prefs.has_game_profile(self._profile_process)
            else "disabled")

    def _restore_now(self) -> None:
        if self.cap is None or self.snapshot is None:
            return
        try:
            self.cap.restore(self.snapshot)
        except AdlxError as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return
        clear_snapshot()
        self.applied_cap = None
        self._driver_fps = None
        self.cap_var.set("--")
        self.fps_var.set("--")
        self.usage_var.set("--")
        self.latency_var.set("--")
        self._log_line("settings restored")

    # -- loop -------------------------------------------------------------
    def _run_loop(self) -> None:
        """Worker thread: the frame-driven loop, reporting through the queue."""
        loop = FrameLoop(self.cap, self.controller, window=FRAME_WINDOW_S,
                         measure=self._logging)
        self._loop = loop
        # The loop can change which application it follows, and the profile box
        # has to name the one actually being capped.
        loop.on_retarget = lambda name: self._emit("profile", name)
        # An app the player ignored in the profile manager keeps no figures,
        # even when this run is the one following it.
        loop.ignores = self.prefs.is_ignored
        session: SessionRecorder | None = None
        trace: FrameTrace | None = None

        def record_end(reason: str) -> None:
            """Keep the reason a run ended in the session log, not only on screen.

            A run that ends by itself used to leave the log with a plain stop
            line and the panel back on "Start DFL", so the one sentence that
            said why lived only in the box on screen (2026-12-11).
            """
            if session is not None:
                session.event("ended", reason=reason)

        try:
            _, process = loop.prepare()
            for note in loop.start_notes:
                self._emit("note", note)
            # The game that is actually rendering is what a profile belongs to,
            # and it is only known once the loop has found it.
            self._emit("profile", process)
            self._emit("note", f"steering on frame data from {process}, "
                               f"{loop.window:.1f}s windows; starting at {loop.applied} FPS")
            # Everything a run writes goes through the logging box, and the box
            # is off by default: an edge case that shows up once in three hours
            # is what makes the session log worth having, and plain play is not
            # that. On, the session log keeps one row a second and the frame
            # trace keeps every frame of it, which is what a tuning question or
            # a bug report is answered from afterwards.
            if self._logging:
                session = SessionRecorder(DATA_DIR, {
                    "process": process,
                    "gpu": self.cap.gpu_name,
                    "window_s": loop.window,
                    "tripwire": TRIPWIRE_PERCENT,
                    "band": [self.controller.cfg.low_usage,
                             self.controller.cfg.high_usage],
                    "config": self.controller.cfg,
                })
                trace = FrameTrace(DATA_DIR)
                loop.trace = trace
                if session.path is not None:
                    self._emit("note", f"session log: {session.path}")
                if trace.path is not None:
                    self._emit("note", f"frame trace: {trace.path}")

            def on_window(event: WindowEvent) -> None:
                self._emit("window", event)
                # The game the window came from, which can change mid-run; the
                # session log would otherwise be one game's name over another's
                # frames and a route rebuilt from it would mix both.
                if session is not None:
                    session.window(event, loop.process_name)

            loop.run(on_window, stop=self._stop.is_set)
        except frametimes.PresentMonError as exc:
            record_end(f"frame capture unavailable: {exc}")
            self._emit("error", f"frame capture unavailable: {exc}")
        except AdlxError as exc:
            record_end(f"driver error: {exc}")
            self._emit("error", f"driver error: {exc}")
        except Exception as exc:  # noqa: BLE001 - a worker must never fail silently
            record_end(f"DFL stopped: {exc}")
            self._emit("error", f"DFL stopped: {exc}")
        finally:
            if trace is not None:
                trace.close()
            if session is not None:
                session.close()
            self._loop = None
            self._emit("stopped", None)

    # -- live latency ------------------------------------------------------
    def _latency_worker(self) -> None:
        """Read present-to-display latency while nothing else is capturing.

        Every window the adaptive loop captures already carries this figure, so
        the panel only needs a source when the loop is not running - and the
        driver exposes no latency counter at all. A short read-only PresentMon
        capture every few seconds is that source: the same subscription the loop
        uses, just less often, and never while the loop or a recording has
        PresentMon open.
        """
        exe = None
        while not self._latency_stop.wait(LATENCY_POLL_S):
            if (self.cap is None or self.running or self._recording
                    or self._starting):
                continue  # the loop reports the latency of its own windows
            if not self._visible:
                continue  # nothing on screen to keep the readout current for
            fps = self._driver_fps
            if not fps or fps < 1.0:
                self._emit("latency", None)
                continue
            try:
                if exe is None:
                    exe = frametimes.find_presentmon(None)
                rows = frametimes.capture(exe, None, LATENCY_SAMPLE_S,
                                          hide_timeout=0.6)
            except frametimes.PresentMonError:
                continue  # a missed sample is not worth a status line
            except Exception:  # noqa: BLE001 - a readout must never stop the app
                continue
            self._emit("latency", _median_latency(rows))

    def _emit(self, kind: str, payload: object) -> None:
        self._events.put((kind, payload))

    def _request_stop(self) -> None:
        if self._starting:
            # A start that has not fired yet can simply be cancelled.
            self._starting = False
            self.running = False
            self._worker = None
            self._stop.clear()
            self.toggle_button.configure(text="Start DFL", state="normal")
            self._set_busy(False)
            self._log_line("start cancelled before the delay elapsed")
            return
        if self._auto_retry_pending:
            # Started, no game was in front, and the next attempt is booked.
            # There is no worker to stop and no window in progress, but the
            # start wrote the panel's ceiling into the driver, so stopping means
            # cancelling the retry and handing the settings back - which is what
            # the button has been offering since the attempt ended.
            self._cancel_retry()
            self._auto_start = False
            self.toggle_button.configure(text="Start DFL", state="normal")
            self._set_busy(False)
            self.status_var.set("")
            self._log_line("stopped while waiting for a game: restoring your "
                           "settings")
            self._restore_now()
            return
        if not self.running:
            return
        self._stop.set()
        # Stopping means the cap is no longer wanted. Leaving the last value in
        # the driver kept the game limited after the button said it had stopped,
        # which reads as "stop does nothing"; the window in progress finishes and
        # then the settings found at connect go back.
        self._pending_restore = True
        self.toggle_button.configure(text="Stopping...", state="disabled")
        self._log_line("stopping after the window in progress, then restoring "
                       "your settings")

    def _finish_run(self) -> None:
        self._starting = False
        self.running = False
        self._worker = None
        # Back to the boxes: the loop's own ceiling went with the run.
        self._loop = None
        self._update_ceiling()
        # A retry booked by a start that found no game is still the cap the
        # player asked for: the button ends that wait rather than offering a
        # second start on top of it (2026-12-08).
        waiting = self._auto_retry_pending
        self.toggle_button.configure(
            text="Stop DFL" if waiting else "Start DFL",
            state="normal")
        self._set_busy(False)
        if self._tray is not None:
            self._tray.set_state(waiting)
        if self._pending_restore:
            self._pending_restore = False
            self._restore_now()
        elif self._auto_retry_pending:
            # Started at launch and the game was not there yet: the run is over,
            # the cap is not, and the next attempt is already booked.
            self._log_line("no game yet - frame limit held, trying again shortly")
        else:
            self._log_line("DFL stopped (frame limit left as it is)")
        if self._closing:
            self._close_now()
        elif self._record_pending:
            # Record was pressed while the loop was running: it has now stopped
            # and given the settings back, which is exactly the state the
            # recording has to be measured against.
            halves, self._record_pending = self._record_pending, None
            ask, self._record_ask = self._record_ask, False
            self._start_record(halves, ask)

    # -- record comparison -------------------------------------------------
    def _record(self) -> None:
        """The panel's Record comparison: open the window and take the first half.

        Only the Before half is asked for here. The two halves are independent:
        After used to follow Before inside one pass, so the worker sat waiting
        for a With DFL press, and the press that would have retaken Before was
        spent on a half the player had not asked for yet.
        """
        self._record_pass(("without",), ask=True)

    def _record_pass(self, halves: tuple[str, ...], ask: bool = False) -> None:
        """Record the halves asked for, stopping the loop first if it runs.

        Pressing Record comparison while the cap is steering used to do nothing
        until the player had pressed Stop themselves - a click with nothing to
        decide in it, since the first half has to be measured without the cap
        anyway. One click now does the whole thing: the loop stops, hands the
        settings back, and the comparison opens on its own.
        """
        if self.cap is None or self._recording or self._record_pending:
            return
        if self.running or self._starting:
            self._record_pending = halves
            self._record_ask = ask
            # Remembered, so closing the comparison gives the cap back: the
            # player had it running when they pressed Record comparison.
            self._resume_after_record = True
            self._log_line("stopping DFL to record a comparison")
            self._request_stop()
            if not self.running:
                # A start that had not fired yet held nothing, so there was
                # nothing to stop and the recording can begin now.
                self._record_pending = None
                self._record_ask = False
                self._start_record(halves, ask)
            return
        self._start_record(halves, ask)

    def _start_record(self, halves: tuple[str, ...], ask: bool = False) -> None:
        """Open the comparison window if needed, and start the capture worker."""
        window = self._compare_window()
        if self.cap is None or self._recording or self.running or self._starting:
            # The loop never stopped, or the driver is gone: say so where the
            # buttons are instead of leaving them greyed out with no reason.
            if window is not None:
                window.set_progress("the frame limit is still running - try again")
                window.idle()
            return
        try:
            cfg = self._settings()
        except ValueError as exc:
            messagebox.showerror("Invalid settings", str(exc))
            if window is not None:
                window.idle()
            return
        try:
            save_snapshot(self.snapshot)
        except OSError:
            pass  # recording is still worth doing; only crash recovery loses out
        self._recording = True
        self._record_stop.clear()
        self._phase_request = ""
        self._record_waiting = None
        self._record_proc = None
        self.record_button.configure(state="disabled", text="Recording...")
        self.toggle_button.configure(state="disabled")
        self._set_busy(True)
        # A window still open already holds the graphs, and a second window
        # would leave those graphs attached to nothing: this pass fills the
        # halves where they are instead of opening another one.
        if window is None:
            window = CompareWindow(self, refresh_hz=self._panel_hz())
            window.on_phase = self._phase_pressed
            window.on_close = self._record_cancel
            self._compare = window
        window.set_progress("finding the application that is rendering frames...")
        if ask:
            self._log_line(f"recording comparison: {RECORD_SECONDS:.0f}s without "
                           "DFL, started by you")
        else:
            self._log_line("re-recording the "
                           + ("Before" if halves[0] == "without" else "After")
                           + " half")
        self._record_ask = False
        threading.Thread(target=self._record_worker, args=(cfg, halves, ask),
                         daemon=True, name="dfl-record").start()

    def _record_worker(self, cfg: AdaptiveConfig,
                       halves: tuple[str, ...] = ("without",),
                       ask: bool = False) -> None:
        """Worker thread: the half or halves asked for, each with its own press.

        One half per press, so retaking Before must leave After where it is, and
        the other way round. ``ask`` means this pass opened the window: its
        first half waits for the button, so the capture starts when the player
        is in the game and not when the window appears.
        """
        before = self.applied_cap
        payload: dict = {"halves": list(halves)}
        base_pair: tuple[list, object] | None = None
        after_pair: tuple[list, object] | None = None
        note = ""
        try:
            exe = frametimes.find_presentmon(None)
            process = resolve_process(exe, None)
            if not process:
                raise frametimes.PresentMonError(
                    "could not tell which application is rendering frames; "
                    "start the game and try again")
            self._emit("record_note", f"capturing frames from {process}")
            # The graph's refresh reference belongs to the display these frames
            # are shown on: a comparison recorded on a second monitor would
            # otherwise be drawn against the desktop panel's rate. The window
            # opens before the process is known, so it is told now.
            panel_hz = display.game_refresh_hz(process)
            if panel_hz:
                self._emit("record_panel", panel_hz)
            # Fail in seconds rather than after two minutes if nothing is
            # rendering: an empty capture has nothing to graph.
            try:
                frametimes.window_stats(frametimes.capture(exe, process, 2.0))
            except frametimes.PresentMonError:
                raise frametimes.PresentMonError(
                    f"no frames from {process} - is the game running and showing "
                    "frames? Switch to it and press Record again") from None
            if "without" in halves:
                if ask or len(halves) > 1:
                    self._wait_for_phase(
                        "without",
                        "set the game up the way you want it measured with DFL "
                        "off, then press Record without DFL")
                # The first half is the game without this program, so the
                # driver goes back to the settings it was found with, not to a
                # number the comparison would have picked. What the game does
                # with those settings is the player's setup, and is what is
                # being compared.
                try:
                    self.cap.restore(self.snapshot)
                except AdlxError:
                    pass
                self._lead_in()
                time.sleep(RECORD_SETTLE_S)
                self._emit("beep", "start")
                at = time.strftime("%H:%M")
                self._emit("record_note",
                           f"recording {RECORD_SECONDS:.0f} s without DFL...")
                base_rows = self._capture(exe, process, RECORD_SECONDS)
                self._emit("beep", "end")
                base_stats = frametimes.summarize(base_rows)
                if self._record_stop.is_set():
                    raise frametimes.PresentMonError("recording cancelled")
                base_pair = (base_rows, base_stats)
                self._save_half("before", process, base_rows, base_stats, at)
                # Half a comparison is already a result: the first graph and its
                # column are handed over now, while the player goes back into
                # the game, instead of waiting for a second capture that may
                # never come.
                self._emit("record_base", {"process": process, "rows": base_rows,
                                           "stats": base_stats, "at": at})
            if "with" in halves:
                if base_pair is not None:
                    self._wait_for_phase(
                        "with",
                        f"recorded {base_pair[1].fps:.0f} FPS without it - set the "
                        "game up the way you want DFL to measure it, then "
                        "press Record with DFL")
                self._lead_in()
                at = time.strftime("%H:%M")
                # The second half with the loop itself steering, so what is
                # compared is how this program actually holds the cap, not a
                # number picked here.
                after_rows, note = self._run_adaptive(exe, process, cfg)
                after_stats = frametimes.summarize(after_rows)
                self._save_half("after", process, after_rows, after_stats, at)
                after_pair = (after_rows, after_stats)
                self._emit("record_after", {"process": process,
                                            "rows": after_rows,
                                            "stats": after_stats, "at": at})
            payload.update(process=process, note=note,
                           base=base_pair, after=after_pair)
        except Exception as exc:  # noqa: BLE001 - a worker must never fail silently
            payload = {"halves": list(halves), "error": str(exc)}
        finally:
            # Put the driver back the way it was found: the recording is not
            # allowed to leave the user's settings changed.
            try:
                if before is None:
                    self.cap.restore(self.snapshot)
                else:
                    self.cap.apply_cap(before)
            except AdlxError:
                pass
            payload["before"] = before
            self._emit("record_done", payload)

    def _save_half(self, kind: str, process: str, rows: list[dict],
                   stats: object, at: str) -> None:
        """Keep both halves of a comparison, next to the session logs.

        The table in the window is the result, and the JSON is that table
        without reading it off the screen: a comparison recorded once is a
        comparison not recorded again. The frames behind it are a tuning
        question, not part of the result, so they are written only while
        logging is on - a player who is just comparing should not spend tens of
        megabytes a press on data the window never reads back.
        """
        trace_path: str | None = None
        if self._logging:
            trace = FrameTrace(DATA_DIR, prefix=f"compare-{kind}", keep=2)
            try:
                trace.write(rows)
            finally:
                trace.close()
            trace_path = str(trace.path) if trace.path else None
        path = DATA_DIR / f"compare-{kind}.json"
        payload = {"kind": kind, "process": process, "at": at,
                   "windows": len(rows), "frames": len(rows),
                   "trace": trace_path,
                   "stats": asdict(stats)}
        try:
            path.write_text(json.dumps(payload, indent=1, default=str),
                            encoding="utf-8")
        except OSError:
            return
        self._emit("record_note", f"saved {kind} half: {path.name}")

    def _wait_for_phase(self, kind: str, prompt: str) -> None:
        """Wait for the player to start this half of the comparison.

        A press made before the worker got here counts: the button works from
        the moment the window opens, and dropping that press is what made the
        window look unclickable while the game was still being found.
        """
        self._record_waiting = kind
        self._emit("record_phase", kind)
        self._emit("record_note", prompt)
        while self._phase_request != kind:
            if self._record_stop.is_set():
                self._record_waiting = None
                raise frametimes.PresentMonError("recording cancelled")
            time.sleep(0.05)
        self._phase_request = ""
        self._record_waiting = None

    def _lead_in(self) -> None:
        """Give the player the moment they need to get back into the game.

        The button is in this window, so pressing it puts this window in front;
        an engine that renders slower while backgrounded would poison the
        capture it is about to make.
        """
        remaining = int(round(RECORD_DELAY_S))
        while remaining > 0:
            if self._record_stop.is_set():
                raise frametimes.PresentMonError("recording cancelled")
            self._emit("record_note",
                       f"switch to the game - recording starts in {remaining} s")
            time.sleep(1.0)
            remaining -= 1

    def _phase_pressed(self, kind: str) -> None:
        """The comparison window's phase button, on the window thread."""
        if self._recording:
            # A pass is running and takes the press - including one made before
            # the worker got as far as asking for it, which is why the window
            # looks clickable from the moment it opens.
            if self._record_waiting in (None, kind):
                self._phase_request = kind
            return
        self._record_single(kind)

    def _record_single(self, kind: str) -> None:
        """Record one half again, and leave the other graph where it is."""
        self._record_pass((kind,))

    def _record_cancel(self) -> None:
        """The comparison window was closed: stop waiting for its buttons.

        Closing it also ends what the recording did to the driver: the state
        this session found goes back, instead of being left there for the next
        Start to overwrite. While a capture is running the worker hands the
        settings back itself on its way out - it is the only thread allowed to
        touch the driver while it holds it.
        """
        # A recording asked for but not yet started goes with the window: it is
        # the window that would have shown it.
        self._record_pending = None
        self._record_ask = False
        if self._recording:
            self._record_stop.set()
            return
        self._restore_cap_state()
        self._resume_cap()

    def _resume_cap(self) -> None:
        """Start the cap again when the comparison took one away.

        Record comparison stops the loop, because the first half is measured
        without it. Closing the window left it stopped, so a player who was
        capped before the comparison had to press Start again after it: the
        button offered a state they never asked for (2026-12-10).
        """
        if not self._resume_after_record:
            return
        self._resume_after_record = False
        if (self.cap is None or self._closing or self.running or self._starting
                or self._recording or self._auto_retry_pending):
            return
        self._log_line("the comparison is closed: starting the frame limit again")
        self._toggle()

    def _restore_cap_state(self) -> None:
        """Put the driver back as this session found it, if it is not already.

        A comparison writes the driver in both halves - the adaptive minute
        steers the cap, and the settings found at connect are put back between
        them - so the found state is restored once the window is gone. Nothing
        is written when the driver still matches it: a restore that changes
        nothing is a driver call that can fail for no reason.
        """
        if (self.cap is None or self.snapshot is None or self.running
                or self._starting):
            # While the loop is running the cap is the loop's: putting the found
            # state back under it would be the window disabling the cap.
            return
        try:
            state = self.cap.state()
        except AdlxError:
            return
        if (state.enabled, state.min_fps, state.max_fps) == (
                self.snapshot.enabled, self.snapshot.min_fps,
                self.snapshot.max_fps):
            return
        self._restore_now()

    def _capture(self, exe, process: str, seconds: float) -> list[dict]:
        """One capture, with the running process kept for a close mid-recording."""
        proc, path = frametimes.start_capture(exe, process, seconds)
        self._record_proc = proc
        try:
            return frametimes.finish_capture(proc, path, seconds + 45)
        finally:
            self._record_proc = None

    def _run_adaptive(self, exe, process: str,
                      cfg: AdaptiveConfig) -> tuple[list[dict], str]:
        """One minute with the adaptive loop steering, as Start would run it.

        The loop captures the frames itself, one window at a time, so its own
        stream is the recording: every window it steers on is kept, shifted onto
        a single clock and summarised exactly like the first half. The first
        few seconds are a settle period - the loop opens at this title's learned
        cap or the measured rate and walks into its band, and that descent is not
        what the second minute is meant to show.
        """
        controller = AdaptiveController(
            cfg, opening_cap(cfg, existing=self.applied_cap,
                             maximum=self.cap.max_limit))
        loop = FrameLoop(self.cap, controller, window=FRAME_WINDOW_S,
                         process=process)
        loop.ignores = self.prefs.is_ignored
        loop.prepare()
        for note in loop.start_notes:
            self._emit("record_note", note)
        measure_from = time.monotonic() + ADAPTIVE_SETTLE_S
        rows_out: list[dict] = []
        cued = [False]
        caps: list[int] = []
        self._emit("record_note",
                   f"DFL starting at {loop.applied} FPS; settling "
                   f"{ADAPTIVE_SETTLE_S:.0f} s, then recording "
                   f"{RECORD_SECONDS:.0f} s...")

        def on_window(event: WindowEvent) -> None:
            if event.skipped or time.monotonic() < measure_from:
                return
            if not cued[0]:
                # The capture starts where the recording does, not where the loop
                # was created: the settle period is not part of the minute.
                cued[0] = True
                self._emit("beep", "start")
            caps.append(event.cap)
            if len(caps) % 10 == 0:
                busy = f"{event.busy:.0f}%" if event.busy is not None else "--"
                self._emit("record_note",
                           f"DFL: {event.fps:.0f} FPS, busy {busy}, "
                           f"frame limit {event.cap}")

        # One capture feeds every window of this minute, so its clock runs on
        # across them and the windows must not be shifted. What is subtracted is
        # an origin, so the second minute starts at zero instead of where the
        # settle period left the clock.
        clock = frametimes.WindowClock()

        def on_rows(rows: list[dict]) -> None:
            if time.monotonic() < measure_from or not rows:
                return
            # Each window's frames are timed from its capture's own start. One
            # capture feeds the whole minute, so the windows are already
            # continuous and are only rebased onto the minute's first frame;
            # shifting them by their own lengths as well doubled the axis and
            # squeezed the frames into the left edge of the graph.
            clock.place(rows)
            rows_out.extend(rows)

        loop.run(on_window, stop=self._record_stop.is_set,
                 duration=ADAPTIVE_SETTLE_S + RECORD_SECONDS, on_rows=on_rows)
        if self._record_stop.is_set():
            raise frametimes.PresentMonError("recording cancelled")
        self._emit("beep", "end")
        if not rows_out:
            raise frametimes.PresentMonError(
                "the adaptive minute captured no frames - try again with the "
                "game in front")
        moves = sum(1 for before_cap, after_cap in zip(caps, caps[1:])
                    if before_cap != after_cap)
        if caps:
            note = f"DFL {min(caps)}-{max(caps)} FPS"
            note += f", {moves} move{'s' if moves != 1 else ''}"
        else:
            note = "DFL"
        return rows_out, note

    def _compare_window(self) -> CompareWindow | None:
        if self._compare is not None and not self._compare.winfo_exists():
            self._compare = None
        return self._compare

    def _record_note(self, text: str) -> None:
        self._log_line(text)
        window = self._compare_window()
        if window is not None:
            window.set_progress(text)

    def _record_finished(self, payload: dict) -> None:
        self._recording = False
        self._record_proc = None
        self.record_button.configure(state="normal", text="Record comparison")
        self.toggle_button.configure(state="normal", text="Start DFL")
        self._set_busy(False)
        if self._tray is not None:
            self._tray.set_state(False)
        try:
            state = self.cap.state()
            self.applied_cap = state.max_fps if state.enabled else None
        except AdlxError:
            self.applied_cap = payload.get("before")
        self.cap_var.set(str(self.applied_cap) if self.applied_cap else "--")

        window = self._compare_window()
        if payload.get("error"):
            text = f"record comparison failed: {payload['error']}"
            self._log_line(text)
            if window is not None:
                window.set_progress(text)
        else:
            base = payload.get("base")
            after = payload.get("after")
            parts = []
            if base is not None:
                parts.append(f"without DFL {base[1].fps:.0f} FPS")
            if after is not None:
                parts.append(f"with it {after[1].fps:.0f} FPS")
            note = payload.get("note") or ""
            self._log_line("comparison recorded: " + ", ".join(parts)
                           + (f" ({note})" if note else ""))
            if base is not None and after is not None:
                if after[1].fps > base[1].fps * 0.97:
                    # The loop never had to hold anything down: the scene fits
                    # the card, so the second half is the same half again.
                    self._log_line("DFL never bound: the game "
                                   "stayed at the rate it had without it")
            if window is not None:
                window.set_progress("recorded - record either half again at "
                                    "any time")
        if window is not None:
            # Either half can be retaken now: the press that starts one must not
            # take the other graph with it.
            window.idle()
        if self._pending_restore:
            self._pending_restore = False
            self._restore_now()
        if window is None:
            # Closed while the pass ran: the cap the player had before the
            # comparison comes back once the driver is free.
            self._resume_cap()
        if self._closing:
            self._close_now()

    def _show_window(self, event: WindowEvent) -> None:
        if event.skipped:
            # A skipped window with nothing to say is the quiet case, not an
            # entry of its own.
            self._log_line(event.note)
            return
        self.applied_cap = event.cap
        self.fps_var.set(f"{event.fps:.0f}")
        self.usage_var.set(f"{event.busy:.0f}%" if event.busy is not None else "--")
        self.cap_var.set(str(event.cap))
        self.latency_var.set("--" if event.display_ms is None
                             else f"{event.display_ms:.1f} ms")
        # A window that says something is worth a line; one that does not is the
        # heartbeat, and fifteen seconds of quiet between heartbeats is what keeps
        # the log readable.
        now = time.monotonic()
        if not event.note and now - self._last_window_log < LOG_QUIET_S:
            return
        self._last_window_log = now
        busy = f"{event.busy:.0f}%" if event.busy is not None else "--"
        power = f", {event.power:.0f}W" if event.power else ""
        rate = f"{event.fps:.0f} FPS"
        self._log_line(f"{rate}, busy {busy}{power}, frame limit {event.cap}"
                       + (f": {event.note}" if event.note else ""))

    def _pump(self) -> None:
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                return
            if kind == "window":
                self._show_window(payload)  # type: ignore[arg-type]
            elif kind == "note":
                self._log_line(str(payload))
            elif kind == "update_ready":
                self._update_ready(str(payload))
            elif kind == "error":
                self.status_var.set(str(payload))
                self._log_line(str(payload))
                if self._auto_start and not self._auto_retry_pending:
                    # Asked for at launch and the game was not up yet. Waiting
                    # and trying again is the difference between a setting that
                    # works and one that looks dead.
                    self._auto_retry_pending = True
                    self._log_line("no game in front yet - retrying in 15 s; "
                                   "the frame limit stays on")
                    self._retry_after = self.after(15000, self._auto_retry)
                    # The run ended but the cap did not: the button ends the
                    # wait, because "Start" here read as "nothing is running"
                    # while a cap sat in the driver and another attempt was due.
                    self.toggle_button.configure(text="Stop DFL",
                                                 state="normal")
            elif kind == "stopped":
                self._finish_run()
            elif kind == "record_note":
                self._record_note(str(payload))
            elif kind == "record_base":
                window = self._compare_window()
                if window is not None:
                    window.show_base(str(payload["process"]), payload["rows"],
                                     payload["stats"], str(payload.get("at", "")))
            elif kind == "record_after":
                window = self._compare_window()
                if window is not None:
                    window.show_after(str(payload["process"]), payload["rows"],
                                      payload["stats"],
                                      str(payload.get("at", "")))
            elif kind == "record_panel":
                window = self._compare_window()
                if window is not None and window.set_refresh(float(payload)):
                    self._log_line(
                        f"the game is on a {float(payload):g} Hz display: the "
                        "comparison graphs are drawn against it")
            elif kind == "record_phase":
                window = self._compare_window()
                if window is not None:
                    window.expect(str(payload))
            elif kind == "record_done":
                self._record_finished(payload)  # type: ignore[arg-type]
            elif kind == "latency":
                self.latency_var.set("--" if payload is None
                                     else f"{float(payload):.1f} ms")
            elif kind == "beep":
                self._beep(BEEP_START if str(payload) == "start" else BEEP_END)
            elif kind == "profile":
                self._set_profile_process(str(payload))
            elif kind == "hotkey":
                # The key is read on the listener's thread; this is where the
                # window - the only thing allowed to touch the driver - acts.
                # Logged first, so "the key did nothing" can be told apart from
                # "the key never arrived": a key that reaches the window but
                # cannot act says so, and silence means Windows never sent it.
                self._log_line(f"hotkey {self._hotkey.name or ''} pressed")
                active = (self.running or self._starting
                          or self._auto_retry_pending)
                self.status_var.set(f"hotkey {self._hotkey.name}: "
                                    + ("stopping" if active else "starting"))
                self._toggle()
            elif kind == "tray":
                action = str(payload)
                if action == "show":
                    self._show_from_tray()
                elif action == "toggle":
                    self._toggle()
                elif action == "quit":
                    self._quitting = True
                    self._on_close()

    def _wake(self) -> None:
        """Handle what other threads send, the moment it arrives.

        A tray click, a hotkey press and every line a run reports are put in one
        queue by the thread that saw them. The window drained it on its half-
        second tick, so a click on the tray icon could sit there for 500 ms
        before the window began to come back (2026-12-10).
        """
        if not self._events.empty():
            try:
                self._pump()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                self._log_line(f"event failed: {exc}")
        request = getattr(self, "_show_request", None)
        if request is not None and request.waiting():
            # A second launch asked for this window. It cannot raise it from
            # outside without leaving the tray and the panel disagreeing about
            # whether it is shown, so the window comes back the way a tray
            # click brings it back.
            if str(self.state()) == "normal":
                self.lift()
                try:
                    self.focus_force()
                except tk.TclError:
                    pass
            else:
                self._show_from_tray()
                self._log_line("a second launch asked for this window")
        self.after(WAKE_MS, self._wake)

    def _watch_memory(self) -> None:
        """Say when this window's own memory has climbed another step.

        Nothing here changes a setting: a bug report that says "it grew to 150
        MB" has no line to point at, and this is that line. One entry per step,
        so an ordinary session costs the log nothing at all.
        """
        mb = _own_memory_mb()
        if mb is None:
            return
        if self._memory_mark is None:
            self._memory_mark = mb
            return
        while mb >= self._memory_mark + MEMORY_STEP_MB:
            self._memory_mark += MEMORY_STEP_MB
            self._log_line(f"memory: this window is using {mb:.0f} MB")

    def _tick(self) -> None:
        # A Configure only arrives while the window is being moved or resized;
        # a scale change that comes any other way is caught here.
        self._check_dpi()
        if time.monotonic() >= self._memory_check_at:
            self._memory_check_at = time.monotonic() + MEMORY_CHECK_S
            self._watch_memory()
        try:
            self._pump()
        except Exception as exc:  # noqa: BLE001 - the panel must keep scheduling
            # One bad event used to end this callback, and with it every later
            # tick: the window stopped updating and no further event - including
            # a hotkey press - was ever looked at again. Whatever is left in the
            # queue is handled on the next tick.
            self._log_line(f"event failed: {exc}")
        # A start stays pending for the delay so the player can get into the
        # game before PresentMon capture and the first cap write begin.
        if (self._starting and not self._recording and self.cap is not None
                and self._worker is None and time.monotonic() >= self._start_at):
            self._start_worker()
        # While the loop or the recording runs its thread owns ADLX; the window
        # only shows what that thread reports, so the two never call into the
        # driver at once.
        if self._latency_thread is None and self.cap is not None:
            # Latency is read from PresentMon, so its thread starts with the
            # event loop rather than with the connection: --self-test builds a
            # window but must never go and capture frames.
            self._latency_thread = threading.Thread(
                target=self._latency_worker, daemon=True, name="dfl-latency")
            self._latency_thread.start()
        # Hidden in the tray or minimised means nothing on screen to keep
        # current, so the panel stops polling the driver for the rest of this
        # tick. The queue is still drained every tick: tray clicks, the hotkey
        # and a run's own events all arrive through it and must never wait.
        self._visible = self.state() not in ("iconic", "withdrawn")
        # Minimise can mean the tray: this is a control panel, not something to
        # keep in the taskbar while playing.
        if (self.prefs.startup("minimise_to_tray") and self.state() == "iconic"
                and self._ensure_tray()):
            self.withdraw()
            self._log_line("minimised to the tray; right-click the icon for the menu")
        if (self.cap is not None and not self.running and not self._recording
                and self._visible):
            try:
                fps = self.cap.read_fps()
                usage = self.cap.read_usage()
                self._driver_fps = fps
                self.fps_var.set(f"{fps:.0f}" if fps else "--")
                self.usage_var.set(f"{usage:.0f}%" if usage is not None else "--")
            except AdlxError as exc:
                self.status_var.set(f"driver error: {exc}")
        # The ceiling line follows the loop, not the boxes: a run refits the band
        # to the card and the driver, and those numbers change without a keystroke.
        if self.running and self._visible:
            self._update_ceiling()
        if self._closing and not self._recording and time.monotonic() > self._close_deadline:
            self._close_now()
            return
        # Last: it starts a run, which the rest of this tick must not see as
        # already done.
        self._watch_for_game()
        self.after(POLL_MS, self._tick)

    # -- misc -------------------------------------------------------------

    # -- hotkey ------------------------------------------------------------
    def _show_hotkey(self) -> None:
        name = self._hotkey.name
        self.hotkey_button.configure(text=name.capitalize() if name else "none")

    def _set_hotkey(self, name: str, announce: bool = True) -> bool:
        """Bind the system-wide key; remember it only if Windows accepted it."""
        if not self._hotkey.set(name):
            if announce:
                self._log_line(f"{name or 'that key'} cannot be used as the "
                               "hotkey - it may be held by another program")
            return False
        self.prefs.set_global("hotkey", self._hotkey.name)
        self._show_hotkey()
        if announce:
            self._log_line(f"hotkey: {self._hotkey.name or 'none'} starts and "
                           "stops the frame limit")
        return True

    def _capture_hotkey(self) -> None:
        """Wait for one key press, and bind that.

        The key in force is unregistered first. Otherwise pressing it to rebind
        would never reach this window: the listener owns it system-wide and the
        key would toggle the cap instead of being captured. The preference is
        left alone until a new key is accepted, so an abandoned capture costs
        nothing.
        """
        if self._hotkey_capture:
            return
        self._hotkey_capture = True
        self._hotkey_previous = self._hotkey.name
        self._hotkey.set("")
        self.hotkey_button.configure(text="press a key...")
        self._hotkey_bind = self.bind("<KeyPress>", self._hotkey_key, add="+")
        # Clicking anywhere else in the window, or giving another window the
        # focus, means "never mind" as much as Escape does. Clicks inside the
        # window arrive here from their own widget too (a toplevel's binding is
        # in every child's bindtags), so only a click on the button itself is
        # not a cancel.
        self._hotkey_click = self.bind("<Button-1>", self._hotkey_clicked, add="+")
        self._hotkey_focus = self.bind("<FocusOut>", self._hotkey_focus_out,
                                       add="+")

    def _end_capture(self) -> None:
        """Stop waiting for a key: nothing is listening to it any more."""
        self._hotkey_capture = False
        for sequence, funcid in (("<KeyPress>", self._hotkey_bind),
                                 ("<Button-1>", self._hotkey_click),
                                 ("<FocusOut>", self._hotkey_focus)):
            if funcid:
                self.unbind(sequence, funcid)
        self._hotkey_bind = ""
        self._hotkey_click = ""
        self._hotkey_focus = ""

    def _hotkey_fallback(self, event: tk.Event) -> None:
        """The bound key pressed while this window has the focus."""
        if self._hotkey_capture:
            return
        name = self._hotkey.name
        if name and str(getattr(event, "keysym", "")).lower() == name:
            self._emit("hotkey", None)

    def _cancel_capture(self) -> None:
        """Abandon the capture and put the key that was in force back."""
        if not self._hotkey_capture:
            return
        self._end_capture()
        self._restore_hotkey()

    def _hotkey_clicked(self, event: tk.Event) -> None:
        if getattr(event, "widget", None) is not self.hotkey_button:
            self._cancel_capture()

    def _hotkey_focus_out(self, _event: tk.Event) -> None:
        # The player clicked into the game or anywhere else: the key they meant
        # to press has gone to that window, so this capture is over.
        self._cancel_capture()

    def _restore_hotkey(self) -> None:
        """Put the key that was in force back after an abandoned capture."""
        previous = self._hotkey_previous
        self._hotkey_previous = ""
        if not previous:
            self._show_hotkey()
            return
        # Not announced: the player did not ask for this key now, they asked for
        # it to still work.
        self._set_hotkey(previous, announce=False)
        self._show_hotkey()

    def _hotkey_key(self, event: tk.Event) -> None:
        keysym = str(getattr(event, "keysym", ""))
        self._end_capture()
        if keysym == "Escape":
            # Escape means "never mind", and it is also the one key nobody wants
            # to discover is now the cap's switch.
            self._restore_hotkey()
            return
        if not self._set_hotkey(keysym.lower()):
            self._restore_hotkey()
            return
        self._hotkey_previous = ""

    def _log_line(self, message: str) -> None:
        if not message:
            # A stamped line with no words after it is not an entry: it was the
            # other half of what filled the box.
            return
        stamp = time.strftime("%H:%M:%S")
        # Follow the newest line only when the newest line was the one on
        # screen: dragging back to read an older entry used to be undone by the
        # next note, which is why the log could not be scrolled at all.
        try:
            following = self.log_text.yview()[1] >= 0.995
        except tk.TclError:
            following = True
        line = f"{stamp}  {message}"
        self._log.append(line)
        when, _, words = line.partition("  ")
        self.log_text.configure(state="normal")
        # Only the new line is written. Rewriting the whole buffer on every note
        # put the box back at its first line, so a log scrolled back to read an
        # older entry sprang to the top when the next one arrived (2026-12-10).
        self.log_text.insert("end", when, ("stamp",))
        self.log_text.insert("end", f"  {words}\n", ("note",))
        # The buffer is capped, so the oldest lines leave from the top and the
        # window never holds more than a player could read.
        while len(self._log) > LOG_KEEP:
            del self._log[0]
            self.log_text.delete("1.0", "2.0")
        self.log_text.configure(state="disabled")
        if following:
            self.log_text.see("end")


    def _on_close(self) -> None:
        # A number typed and not yet taken goes in now: closing the window ends
        # the edit as much as a click elsewhere does.
        try:
            self._click_outside(None)
        except tk.TclError:
            pass
        if (self._quitting is False and not self._recording
                and self.prefs.startup("close_to_tray") and self._ensure_tray()):
            # Closing the panel is not stopping the cap, and the tray menu is
            # where the real quit lives.
            self.withdraw()
            self._log_line("closed to the tray - the frame limit keeps running; use the "
                           "tray menu to quit")
            return
        if self._recording:
            # End the capture in flight and let the worker hand the driver back
            # before the window goes away; ADLX must not be closed under it.
            self._closing = True
            self._record_stop.set()
            proc = self._record_proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            self._close_deadline = time.monotonic() + 90.0
            self._log_line("closing once the recording stops")
            return
        if self.running:
            # Let the loop finish its window and give the driver back, rather
            # than pulling ADLX out from under a running thread.
            self._closing = True
            self._pending_restore = True
            self._close_deadline = time.monotonic() + self._close_wait()
            self._request_stop()
            return
        self._close_now()

    def _close_wait(self) -> float:
        """How long to let the window in progress finish before closing anyway."""
        return FRAME_WINDOW_S + 3.0

    def _close_now(self) -> None:
        self._latency_stop.set()
        # The swap script waits for this process anyway, so a staged update is
        # simply the last thing a quit starts: closing the app has always been
        # the moment an update may safely land.
        self._install_update()
        self._remember_geometry()
        # Nothing writes the global profile here: every box was written when the
        # player left it, so closing cannot push a game's own values into it.
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:  # noqa: BLE001 - shutting down, nothing to report
                pass
            self._tray = None
        # The hotkey belongs to this app, not to the driver: stop it even when no
        # GPU was found.
        self._hotkey.close()
        if self.cap is not None:
            # Only put settings back if this session actually changed them.
            if self.snapshot is not None and self.applied_cap is not None:
                try:
                    self.cap.restore(self.snapshot)
                    clear_snapshot()
                except AdlxError:
                    pass
            self.cap.close()
        self.destroy()


def _profile_values(glob: dict, background_on: bool, fps: int,
                    fg_compat: bool) -> dict:
    """Only what a game disagrees with the global profile about.

    A value equal to the global one is stored as nothing, which is what lets a
    later global edit reach this game wherever the player never disagreed. The
    panel's own Save and the profile manager both go through here, so the two
    cannot store different shapes of entry for the same numbers.

    The panel rate is not here: a game is played on the display it is played on,
    so the rate belongs to the machine and to the global profile alone
    (2026-12-10).
    """
    values: dict = {}
    if bool(background_on) != bool(glob["background_enabled"]):
        values["background_enabled"] = bool(background_on)
    fps = max(0, int(fps))
    if fps != int(glob["background_fps"]):
        values["background_fps"] = fps
    if bool(fg_compat) != bool(glob.get("fg_compat")):
        values["fg_compat"] = bool(fg_compat)
    return values


class ProfilesPage(tk.Frame):
    """Every profile this installation holds, in the space the log uses.

    It had a window of its own until 2026-12-10. A second window on a machine
    whose game should be in front is one more thing to close, and the panel
    already has a box about the game in front: this is the rest of them, in the
    same card the log writes into.

    A row is one executable. Two lists share the card, never one list with the
    other mixed in: **Learned** is every app DFL has a profile for, saved or
    found by itself, and **Ignored** is the apps it was told to leave alone.
    Ignoring drops both kinds of file entry and is remembered, so the next run
    does not write the app back in.

    There is no Save button: a switch writes when it is clicked and the number
    when its box is left or Enter is pressed (2026-12-10).
    """

    def __init__(self, master: tk.Misc, prefs: preferences.Preferences,
                 on_change, scale: float = 1.0,
                 accent: dict | None = None) -> None:
        super().__init__(master, background=DARK_LOG)
        # The accent of the panel that holds this page: it is part of that
        # window, not a separate program with its own colours.
        self.accent = accent or accent_for("amd")
        self._scale = scale if isinstance(scale, (int, float)) else 1.0
        self.prefs = prefs
        self.on_change = on_change
        self.rows: list[str] = []
        self.learned: set[str] = set()
        self._shown: str | None = None
        # One row of the list in pixels: measured on the first fit, kept after.
        self._line_cache = 0
        # Which of the two lists the card holds: "learned" or "ignored".
        self.tab = "learned"
        # True while the form is filled from a profile, so the automatic save
        # does not fire on the values it has just written into the boxes.
        self._loading = False
        # True for an ignored app: nothing is kept for it, so the form shows
        # its global values and takes no change (2026-12-10).
        self._locked = False

        body = tk.Frame(self, background=DARK_LOG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        listing = tk.Frame(body, background=DARK_PANEL, highlightthickness=1,
                           highlightbackground=DARK_BORDER)
        listing.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 10))
        self.listbox = tk.Listbox(
            listing, height=3, width=50, exportselection=False,
            background=DARK_FIELD, foreground=DARK_TEXT,
            selectbackground=self.accent["deep"], selectforeground="#ffffff",
            highlightthickness=0, borderwidth=0, activestyle="none",
            font=("Consolas", 8), takefocus=True)
        # What the last action did. Two lines of it, under the list, because
        # this page is exactly as tall as the log it replaces.
        self.status_var = tk.StringVar(value="")
        self.status_label = tk.Label(listing, textvariable=self.status_var,
                                     background=DARK_PANEL,
                                     foreground=DARK_MUTED,
                                     font=("Consolas", 8), anchor="w",
                                     justify="left",
                                     wraplength=self._wrap(230))
        self.status_label.pack(side="bottom", fill="x", padx=4, pady=(0, 4))
        self.list_scroll = ttk.Scrollbar(listing, orient="vertical",
                                         style="Dark.Vertical.TScrollbar",
                                         command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=self.list_scroll.set)
        self.list_scroll.pack(side="right", fill="y", padx=(0, 3), pady=3)
        # No expand on the list itself: it is drawn in whole rows only, so the
        # room it does not use is left as the box's own background rather than
        # a row of text half cut off at the bottom (2026-12-10).
        self.listbox.pack(side="left", fill="x", padx=4, pady=4)
        self.listbox.bind("<<ListboxSelect>>", self._select)

        form = tk.Frame(body, background=DARK_LOG)
        form.grid(row=0, column=1, sticky="nsew")
        # Two rows and no column weights: the game's name with its two buttons
        # above, then its two settings side by side, each at its own width. The
        # card is only as tall as the log it replaces, so nothing here may take
        # a third row (2026-12-10).
        self.name_var = tk.StringVar(value="nothing selected")
        tk.Label(form, textvariable=self.name_var, background=DARK_LOG,
                 foreground=DARK_TEXT, font=("Consolas", 9, "bold"),
                 anchor="w", justify="left",
                 wraplength=self._wrap(170)).grid(row=0, column=0,
                                                 columnspan=2, sticky="w")
        # One button only: every change is written as it is made.
        self.ignore_button = ttk.Button(form, text="Ignore this app",
                                        state="disabled",
                                        command=self._toggle_ignore)
        self.ignore_button.grid(row=0, column=2, sticky="w", padx=(10, 0))
        # No panel rate here: a game runs on the display it is played on, so the
        # rate is one fact about the machine, not one per game.
        self.background_on = tk.BooleanVar(value=False)
        self.background_check = ttk.Checkbutton(
            form, text="Background frame limit",
            variable=self.background_on, style="Log.TCheckbutton",
            command=self._sync_fps)
        self.background_check.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.fps_var = tk.StringVar(value="30")
        self.fps_entry = ttk.Entry(form, width=5, textvariable=self.fps_var)
        self.fps_entry.grid(row=1, column=1, sticky="w", padx=(8, 0),
                           pady=(4, 0))
        self.fg_compat_on = tk.BooleanVar(value=False)
        self.fg_check = ttk.Checkbutton(
            form, text="Frame generation compatibility",
            variable=self.fg_compat_on, style="Log.TCheckbutton")
        self.fg_check.grid(row=1, column=2, sticky="w", padx=(10, 0),
                           pady=(4, 0))
        Hint(self.ignore_button,
             "Drops everything DFL keeps for this app, and remembers that you "
             "do not want it followed.")
        Hint(self.background_check,
             "The frame limit this game gets while another window is in front "
             "of it.")
        Hint(self.fps_entry,
             "The frame limit this game gets while it is not the window in "
             "front.")
        Hint(self.fg_check,
             "Turn this on for a game that uses frame generation (FSR or DLSS).")

        self.listbox.bind("<Return>", lambda _event: self._save())
        # A change is stored as it is made: the two switches as they are
        # clicked, the number when its box is left or Enter is pressed.
        self.background_on.trace_add("write", self._save)
        self.fg_compat_on.trace_add("write", self._save)
        self.fps_entry.bind("<FocusOut>", self._save, add="+")
        self.fps_entry.bind("<Return>", self._save, add="+")
        # Whole rows only: a half row at the bottom of a short card reads as a
        # line of text that was cut off (2026-12-10). The box around the list
        # is what is measured, so it is what says when it has a new size.
        listing.bind("<Configure>", self._fit_rows, add="+")
        self.refresh()

    # -- what the list holds -----------------------------------------------
    def _wrap(self, pixels: int) -> int:
        """A wrap width in this display's pixels, for the design's 96-DPI one."""
        return int(round(pixels * self._scale))

    def set_lines(self, lines: int) -> None:
        """The page takes the log's own height, so its list fits in pixels."""
        self._fit_rows()

    def _line_px(self) -> int:
        """One row of the list, in this display's pixels, measured once.

        A font's line space is not the height a listbox gives its rows - the
        widget draws them a little taller - so the widget is asked, one row at a
        time, and the answer is kept.
        """
        if self._line_cache:
            return self._line_cache
        box = self.listbox
        rows = int(box.cget("height"))
        box.configure(height=rows + 1)
        taller = box.winfo_reqheight()
        box.configure(height=rows)
        self._line_cache = max(1, taller - box.winfo_reqheight())
        return self._line_cache

    def _fit_rows(self, _event=None) -> None:
        """Give the list as many whole rows as the card has room for.

        The list is what grows when the card is taller than its rows, so it is
        sized from the space it actually has rather than from a count of log
        lines: a row that is only half drawn looks like a clipped line.
        """
        listing = self.listbox.master
        # Before the first layout there is no height to count rows in.
        if listing.winfo_height() <= 1:
            return
        # What the rows share: the card, less the lines the last action writes
        # under them, less the list's own border and padding.
        room = (listing.winfo_height()
                - self.status_label.winfo_reqheight() - 10)
        rows = max(1, int(room // self._line_px()))
        if rows != int(self.listbox.cget("height")):
            self.listbox.configure(height=rows)

    def _row_text(self, name: str) -> str:
        """One line per executable, short enough to fit the list as it is."""
        own = self.prefs.game_profile(name)
        marks: list[str] = []
        if self.prefs.is_ignored(name):
            marks.append("ignored")
        if "background_fps" in own:
            marks.append(f"{int(own['background_fps'])} FPS")
        elif "background_enabled" in own:
            marks.append("background "
                         + ("on" if own["background_enabled"] else "off"))
        if "fg_compat" in own:
            marks.append("frame generation "
                         + ("on" if own["fg_compat"] else "off"))
        if not marks:
            marks.append("learned" if name in self.learned
                         else "global values")
        return f"{name}  \u00b7  " + ", ".join(marks)

    def show_tab(self, tab: str) -> None:
        """Show one list: what DFL follows, or what it was told to leave alone."""
        tab = "ignored" if str(tab).lower().startswith("ignor") else "learned"
        if tab == self.tab and self.rows:
            return
        self.tab = tab
        self._shown = None
        self.refresh()

    def refresh(self, select: str | None = None) -> None:
        """Rebuild the one list on screen from the files, keeping its selection."""
        keep = select if select is not None else self._shown
        self.learned = set(learning.learned_titles())
        saved = set(self.prefs.data.get("games", {}))
        ignored = set(self.prefs.ignored_names())
        if self.tab == "ignored":
            self.rows = sorted(ignored)
        else:
            # An ignored app is in the other list, so one app is never in both.
            self.rows = sorted((saved | self.learned) - ignored)
        self.listbox.delete(0, "end")
        for name in self.rows:
            self.listbox.insert("end", self._row_text(name))
        # The counts live in the same lines as the last action's message: the
        # page is exactly as tall as the log it replaces, so nothing here may
        # add a row (2026-12-10).
        self.status_label.configure(foreground=DARK_MUTED)
        if self.tab == "ignored":
            self.status_var.set(f"{len(self.rows)} ignored")
        else:
            own = len(saved & set(self.rows))
            self.status_var.set(f"{len(self.rows)} apps, {own} with values "
                                f"of their own")
        if not self.rows:
            self.listbox.insert(
                "end", "nothing is ignored" if self.tab == "ignored"
                else "no apps yet - DFL keeps one for each game it follows")
            self._show(None)
            return
        index = self.rows.index(keep) if keep in self.rows else 0
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        self._show(self.rows[index])

    def _current(self) -> str | None:
        picked = self.listbox.curselection()
        if not picked:
            return None
        index = int(picked[0])
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def _select(self, _event=None) -> None:
        name = self._current()
        if name is not None:
            self._show(name)

    def _sync_fps(self) -> None:
        """The rate only means something while the switch is on.

        An ignored app keeps nothing, so its switches and boxes are frozen: the
        way back is the button, not a value that would undo the ignore.
        """
        self.fps_entry.configure(
            state="normal" if self.background_on.get()
            and not self._locked else "disabled")
        state = "disabled" if self._locked else "normal"
        self.background_check.configure(state=state)
        self.fg_check.configure(state=state)

    def _show(self, name: str | None) -> None:
        """Fill the form from one profile's effective values."""
        self._loading = True
        try:
            self._fill_form(name)
        finally:
            self._loading = False

    def _fill_form(self, name: str | None) -> None:
        """The boxes, set from the profile without writing it back."""
        changed = name != self._shown
        self._shown = name
        if name is None:
            self._locked = False
            self.name_var.set("nothing selected")
            self.background_on.set(False)
            self.fps_var.set("")
            self.fg_compat_on.set(False)
            self._sync_fps()
            self.ignore_button.configure(state="disabled", text="Ignore this app")
            if changed:
                self.status_var.set("")
            return
        profile = self.prefs.profile(name)
        ignored = self.prefs.is_ignored(name)
        self._locked = ignored
        self.name_var.set(name)
        self.background_on.set(bool(profile["background_enabled"]))
        self.fps_var.set(f"{int(profile['background_fps'])}")
        self.fg_compat_on.set(bool(profile.get("fg_compat")))
        self._sync_fps()
        self.ignore_button.configure(
            state="normal",
            text="Stop ignoring" if ignored else "Ignore this app")
        if not changed:
            return
        if ignored:
            self.status_var.set("ignored: nothing is kept for this app")
        elif name in self.learned and not self.prefs.game_profile(name):
            self.status_var.set("the app learned about this one by itself; "
                                "ignoring it drops those figures")
        else:
            self.status_var.set("")

    # -- what the buttons do ------------------------------------------------
    def _say(self, text: str) -> None:
        self.status_label.configure(foreground=DARK_WARN_TEXT)
        self.status_var.set(text)

    def _save(self, _event=None, *_args) -> None:
        """Store what the form shows for the selected app, as it is changed.

        Called by the two switches and by the number's box, so there is nothing
        to press: a value equal to the global one stores nothing, as the panel's
        own save does.
        """
        if self._loading or self._locked:
            return
        name = self._shown
        if not name:
            return
        try:
            fps = int(float(self.fps_var.get().strip() or 0))
        except ValueError:
            self._say(f"{name}: the background limit must be a whole number; "
                      "nothing was saved")
            return
        if fps < 0:
            self._say(f"{name}: the number cannot be negative; nothing was saved")
            return
        values = _profile_values(self.prefs.global_profile(),
                                 bool(self.background_on.get()), fps,
                                 bool(self.fg_compat_on.get()))
        ignored = self.prefs.is_ignored(name)
        if not ignored and values == self.prefs.game_profile(name):
            return  # The form already says what the files hold.
        self.prefs.set_game(name, **values)
        # Editing a profile for an app that was ignored is the player asking for
        # it back: an ignored row and a saved one cannot both be true.
        if ignored:
            self.prefs.set_ignored(name, False)
            self.tab = "learned"
        self.refresh(name)
        own = len(self.prefs.game_profile(name))
        if own:
            self._say(f"{name}: {own} value{'s' if own != 1 else ''} of its own")
        else:
            self._say(f"{name}: matches the global profile, so nothing is stored")
        self.on_change(name)

    def _toggle_ignore(self) -> None:
        name = self._shown
        if not name:
            return
        if self.prefs.is_ignored(name):
            self.prefs.set_ignored(name, False)
            # Back in the list of apps DFL follows, and shown there: the row
            # stays picked, so the form is still about the same app.
            self.tab = "learned"
            self.refresh(name)
            self._say(f"{name} is profiled again")
        else:
            self.prefs.clear_game(name)
            dropped = learning.forget_title(name)
            self.prefs.set_ignored(name, True)
            # The row it left is in the other list: show where it went.
            self.tab = "ignored"
            self.refresh(name)
            self._say(f"{name} ignored: "
                      + ("its saved profile and learned figures are gone"
                         if dropped else "its saved profile is gone"))
        self.on_change(name)


class CompareWindow(tk.Toplevel):
    """The two halves of a comparison, one frame-time graph each.

    Without DFL is whatever the player set the game up to be - their own cap, a
    different graphics setting, nothing at all - and With DFL is this program
    steering. Each graph is named only for which half it is, because only the
    player knows what the other half was set up to show.
    """

    def __init__(self, master: tk.Misc, refresh_hz: float = 0.0) -> None:
        super().__init__(master)
        # The accent of the panel that opened this one: a comparison is part of
        # that window, not a separate program with its own colours.
        self.accent = accent_for(getattr(master, "backend", "amd"))
        self.title(f"{APP_NAME} - record comparison")
        # The panel's rate, drawn as the frame budget both graphs are read against.
        self._refresh_hz = refresh_hz if refresh_hz > 20.0 else 0.0
        self.configure(background=DARK_BG)
        _dark_title_bar(self)
        self.bind("<Map>", lambda _event: _dark_title_bar(self), add="+")

        self._base: tuple[list, object] | None = None
        self._after: tuple[list, object] | None = None
        # When each half was recorded, as the wall clock read: "recorded at
        # 21:47" beside its heading, because two halves taken minutes apart are
        # read differently from two taken together.
        self._base_at = ""
        self._after_at = ""
        # One switch per line, shared by both graphs so the two halves are always
        # read through the same lines.
        self._series_vars: dict[str, tk.BooleanVar] = {}
        self._redraw_job: str | None = None
        # Set by the app: which half a button press is asking to record, and what
        # closing this window means (the worker may be waiting for a button that
        # is about to stop existing).
        self.on_phase = None
        self.on_close = None
        self.protocol("WM_DELETE_WINDOW", self._close_window)

        # One column, top to bottom. The two graphs are the only rows that give:
        # they take whatever height is left above their minimum, while every
        # other row keeps the height its text needs. Nothing scrolls, so nothing
        # can hide below the edge - the window's minimum is the layout's own
        # requested size (see _fit), which is already in scaled pixels.
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        # What an export reads: the whole content, headings and measurements
        # included, without the window's own title bar.
        self._body = body

        header = ttk.Frame(body)
        header.pack(fill="x", padx=16, pady=(12, 2))
        self.heading = ttk.Label(header, text="Recording comparison",
                                 font=("Segoe UI", 13, "bold"))
        self.heading.pack(anchor="w")
        self.subheading = ttk.Label(header, text="", foreground=DARK_MUTED)
        self.subheading.pack(anchor="w")

        # Each button sits directly above its own graph, so the row that says
        # which half it is is also the row that starts it.
        without_row = ttk.Frame(body)
        without_row.pack(fill="x", padx=16, pady=(8, 0))
        # Usable from the moment the window opens: the worker may still be
        # finding the game, and a press that arrives early is remembered rather
        # than lost - that is what made the window look unclickable.
        self.without_button = ttk.Button(without_row, text="Record without DFL",
                                         command=lambda: self._phase("without"))
        self.without_button.pack(side="left")

        # Above its graph, in words that say which half it is instead of making
        # the graph's own title carry that, with the time it was recorded beside
        # it in quieter type.
        self.before_row = ttk.Frame(body)
        self.before_row.pack(fill="x", padx=16, pady=(6, 2))
        self.before_label = ttk.Label(self.before_row,
                                      text="Before - DFL disabled",
                                      font=("Segoe UI", 10, "bold"))
        self.before_label.pack(side="left")
        self.before_time = ttk.Label(self.before_row, text="",
                                     foreground=DARK_MUTED)
        self.before_time.pack(side="left", padx=(10, 0))
        minimum = int(round(140 * self._dpi()))
        self.chart_without = tk.Canvas(body, height=minimum,
                                       background=framegraph.BACKGROUND,
                                       highlightthickness=1,
                                       highlightbackground=DARK_BORDER)
        self.chart_without.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        # The second half's button belongs to the second half, so it sits above
        # that graph rather than beside the first one's.
        with_row = ttk.Frame(body)
        with_row.pack(fill="x", padx=16, pady=(4, 0))
        self.with_button = ttk.Button(with_row, text="Record with DFL",
                                      command=lambda: self._phase("with"),
                                      state="disabled")
        self.with_button.pack(side="left")
        self.after_row = ttk.Frame(body)
        self.after_row.pack(fill="x", padx=16, pady=(6, 2))
        self.after_label = ttk.Label(self.after_row, text="After - DFL enabled",
                                     font=("Segoe UI", 10, "bold"))
        self.after_label.pack(side="left")
        self.after_time = ttk.Label(self.after_row, text="",
                                    foreground=DARK_MUTED)
        self.after_time.pack(side="left", padx=(10, 0))
        self.chart_with = tk.Canvas(body, height=minimum,
                                    background=framegraph.BACKGROUND,
                                    highlightthickness=1,
                                    highlightbackground=DARK_BORDER)
        self.chart_with.pack(fill="both", expand=True, padx=16, pady=(0, 8))

        # One switch per line. The legend inside each graph names the lines;
        # these turn them off, and both graphs answer to the same switches so a
        # comparison is never read through two different sets of lines. The
        # saved picture is this window's own content, so a line that is off is
        # missing from the picture exactly as it is missing from the graph.
        lines_row = ttk.Frame(body)
        lines_row.pack(fill="x", padx=16, pady=(0, 2))
        ttk.Label(lines_row, text="lines:",
                  foreground=DARK_MUTED).pack(side="left")
        for name in framegraph.SERIES_LABELS:
            var = tk.BooleanVar(value=True)
            self._series_vars[name] = var
            ttk.Checkbutton(lines_row, text=name, variable=var,
                            command=self._queue_redraw).pack(side="left",
                                                             padx=(10, 0))

        controls = ttk.Frame(body)
        controls.pack(fill="x", padx=16, pady=(0, 6))
        ttk.Button(controls, text="Save as PNG",
                   command=self.save_png).pack(side="left")
        ttk.Button(controls, text="Copy to clipboard",
                   command=self.copy_image).pack(side="left", padx=(8, 0))
        ttk.Label(controls,
                  text="beeps: chime = a capture started  \u00b7  "
                       "falling notes = that capture ended",
                  foreground=DARK_MUTED, wraplength=560,
                  justify="left").pack(side="left", padx=(12, 0))
        self._save_note = tk.StringVar(value="")
        ttk.Label(body, textvariable=self._save_note,
                  foreground=self.accent["accent"]).pack(fill="x", padx=16)

        table = ttk.Frame(body)
        table.pack(fill="x", padx=16, pady=(0, 4))
        for col, text in enumerate(("", "Before", "After")):
            ttk.Label(table, text=text, font=("Segoe UI", 9, "bold")).grid(
                row=0, column=col, sticky="w", padx=(0, 28), pady=2)
        self._cells: dict[tuple[int, int], ttk.Label] = {}
        for row, label in enumerate(RECORD_ROWS, start=1):
            ttk.Label(table, text=label, foreground=DARK_MUTED).grid(
                row=row, column=0, sticky="w", padx=(0, 28), pady=1)
            for col in (1, 2):
                cell = ttk.Label(table, text="--")
                cell.grid(row=row, column=col, sticky="w", padx=(0, 28), pady=1)
                self._cells[(row, col)] = cell

        self.progress = ttk.Label(body, text="", foreground=self.accent["accent"])
        self.progress.pack(fill="x", padx=16, pady=(4, 10))

        for canvas in (self.chart_without, self.chart_with):
            canvas.bind("<Configure>", self._queue_redraw)
        self._fit()

    def _dpi(self) -> float:
        """How many pixels this panel draws per 96, so sizes scale with it."""
        try:
            return max(1.0, self.winfo_fpixels("1i") / 96.0)
        except Exception:  # noqa: BLE001 - a size is not worth a failure
            return 1.0

    def _fit(self) -> None:
        """Start at a comfortable size, and never allow a size that clips.

        The requested size is what the content needs with the graphs at their
        minimum, so it is the floor: everything else - the headings, the
        buttons, the nine measurements - keeps the height its text asks for, and
        only the two graphs stretch or give. Because the request is already in
        the panel's own scaled pixels, that floor is right at any DPI.
        """
        self.update_idletasks()
        dpi = self._dpi()
        room = self.winfo_screenheight() - int(round(80 * dpi))
        hard = int(round(60 * dpi))
        # A short desktop at a large scale can be smaller even than the text
        # needs. Then the graphs give further, down to a hard minimum: the nine
        # measurements are the part that has to stay readable.
        while self.winfo_reqheight() > room:
            current = int(self.chart_without.cget("height"))
            if current <= hard:
                break
            current = max(hard, int(current * 0.85))
            for canvas in (self.chart_without, self.chart_with):
                canvas.configure(height=current)
            self.update_idletasks()
        floor_w = self.winfo_reqwidth()
        floor_h = self.winfo_reqheight()
        self.minsize(floor_w, floor_h)
        width = min(max(floor_w, int(round(1180 * dpi))),
                    self.winfo_screenwidth() - int(round(40 * dpi)))
        height = min(max(floor_h, int(round(880 * dpi))),
                     self.winfo_screenheight() - int(round(80 * dpi)))
        self.geometry(f"{max(width, floor_w)}x{max(height, floor_h)}")

    # -- export ------------------------------------------------------------
    def _composite(self) -> tuple[int, int, bytes]:
        """The window's content as one image: graphs and measurements together.

        Capturing only the two graphs is what cut the measurements off the
        picture - and the measurements are the part a comparison is read for.
        The content frame is read instead, so the heading, both graphs and every
        column are in the image that is saved or pasted.
        """
        return screencap.capture(self._body)

    def save_png(self) -> None:
        if self._base is None and self._after is None:
            self._save_note.set("nothing recorded yet")
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="Save the comparison as a picture",
            defaultextension=".png",
            initialfile="dfl-comparison.png",
            filetypes=(('PNG image', '*.png'), ('All files', '*.*')))
        if not path:
            return
        try:
            width, height, pixels = self._composite()
            saved = screencap.write_png(path, width, height, pixels)
            self._save_note.set(f"saved {saved.name} ({width}x{height})")
        except Exception as exc:  # noqa: BLE001 - report, never crash the window
            messagebox.showerror(APP_NAME, f"could not save the picture: {exc}")

    def copy_image(self) -> None:
        if self._base is None and self._after is None:
            self._save_note.set("nothing recorded yet")
            return
        try:
            width, height, pixels = self._composite()
            screencap.copy_to_clipboard(width, height, pixels)
            self._save_note.set(f"copied {width}x{height} to the clipboard")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, f"could not copy the picture: {exc}")

    # -- phases ------------------------------------------------------------
    def _close_window(self) -> None:
        if self.on_close is not None:
            self.on_close()
        self.destroy()

    def _phase(self, kind: str) -> None:
        """A record button: the worker is waiting for exactly this."""
        self.without_button.configure(state="disabled")
        self.with_button.configure(state="disabled")
        self.set_progress("starting the capture...")
        if self.on_phase is not None:
            self.on_phase(kind)

    def set_refresh(self, hz: float) -> bool:
        """Draw against another panel's rate, once the game's display is known.

        The window opens before the game's process has been resolved, so it
        starts on the rate the panel box holds. A comparison recorded on a
        second monitor has to be read against that monitor's refresh - the
        graph's reference line is what says which one it is.
        """
        if not hz or hz <= 20.0:
            return False
        if abs(float(hz) - self._refresh_hz) < 0.5:
            return False
        self._refresh_hz = float(hz)
        self._queue_redraw()
        return True

    def expect(self, kind: str) -> None:
        """Enable the button whose half the worker is ready to record."""
        self.without_button.configure(
            state="normal" if kind == "without" else "disabled")
        self.with_button.configure(
            state="normal" if kind == "with" else "disabled")

    # -- content ----------------------------------------------------------
    def set_progress(self, text: str) -> None:
        self.progress.configure(text=text)

    def idle(self) -> None:
        """Nothing is recording: a half that exists can be taken again.

        Retaking one half is the point - Before with a different setting, After
        in a quieter stretch - and it must not cost the other half its graph.
        With nothing recorded yet the second button stays closed, because there
        would be nothing to compare it with.
        """
        self.without_button.configure(state="normal")
        self.with_button.configure(
            state="normal" if self._base is not None or self._after is not None
            else "disabled")

    def _recorded_at(self) -> None:
        """Say when each half was recorded, beside the half it belongs to."""
        self.before_time.configure(
            text=f"recorded at {self._base_at}" if self._base_at else "")
        self.after_time.configure(
            text=f"recorded at {self._after_at}" if self._after_at else "")

    def show_base(self, process: str, base_rows: list, base_stats,
                  at: str = "") -> None:
        """The first half is recorded: draw it now, with the second still open.

        Everything the window already knows is shown - the heading, the first
        graph and its column of measurements - and the second graph keeps its
        place, waiting for the button that is sitting just above it. A second
        half recorded earlier is left exactly as it is: this is also how the
        Before half is retaken.
        """
        self._base = (base_rows, base_stats)
        self._base_at = at
        self.heading.configure(text=process or "Record comparison")
        self.subheading.configure(
            text=f"each half is {RECORD_SECONDS:.0f} s: one without DFL, "
                 "one with it")
        self._recorded_at()
        self._fill_table()
        self._draw()

    def show_after(self, process: str, after_rows: list, after_stats,
                   at: str = "") -> None:
        """The second half is recorded: fill its graph, keep the first."""
        self._after = (after_rows, after_stats)
        self._after_at = at
        if self._base is None:
            self.heading.configure(text=process or "Record comparison")
            self.subheading.configure(
                text=f"each half is {RECORD_SECONDS:.0f} s: one without DFL, "
                     "one with it")
        self._recorded_at()
        self._fill_table()
        self._draw()

    def stats_text(self) -> str:
        columns = []
        for col in (1, 2):
            columns.append(" ".join(self._cells[(row, col)].cget("text")
                                    for row in range(1, len(RECORD_ROWS) + 1)))
        return " | ".join(columns)

    def _fill_table(self) -> None:
        for col, item in ((1, self._base), (2, self._after)):
            values = self._stat_values(item)
            for row, text in enumerate(values, start=1):
                self._cells[(row, col)].configure(text=text)

    @staticmethod
    def _stat_values(item) -> list[str]:
        if item is None:
            return ["--"] * len(RECORD_ROWS)
        rows, stats = item
        if stats is None:
            return ["--"] * len(RECORD_ROWS)
        one = frametimes.low_fps(rows, 0.01)
        tenth = frametimes.low_fps(rows, 0.001)
        if stats.gpu_busy_ms is not None:
            busy = f"{stats.gpu_busy_ms:.1f} ms"
            if stats.gpu_busy_pct is not None:
                busy += f" ({stats.gpu_busy_pct:.0f}%)"
        else:
            busy = "--"
        latency = ("--" if stats.display_median_ms is None
                   else f"{stats.display_median_ms:.1f} ms")
        # The tail is where a saturated GPU shows up: a frame that misses its
        # slot is displayed one refresh late, which the median never sees.
        latency_p95 = ("--" if stats.display_p95_ms is None
                       else f"{stats.display_p95_ms:.1f} ms")
        return [
            f"{stats.fps:.1f}",
            "--" if one is None else f"{one:.1f}",
            "--" if tenth is None else f"{tenth:.1f}",
            busy,
            latency,
            latency_p95,
            f"{stats.p99_ms:.2f} ms",
            "--" if stats.animation_ms is None
            else f"{stats.animation_ms:.2f} ms",
            "--" if stats.animation_p99_ms is None
            else f"{stats.animation_p99_ms:.2f} ms",
        ]

    # -- drawing ----------------------------------------------------------
    def _queue_redraw(self, _event: object = None) -> None:
        if self._redraw_job is not None:
            try:
                self.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
        self._redraw_job = self.after(120, self._draw)

    def _draw(self) -> None:
        self._redraw_job = None
        if self._base is None and self._after is None:
            return
        base_rows = self._base[0] if self._base is not None else []
        after_rows = self._after[0] if self._after is not None else []
        tracks_without = framegraph.tracks_for(base_rows)
        tracks_with = framegraph.tracks_for(after_rows)
        # One scale for both graphs: a shared axis is what makes the two halves
        # comparable at a glance. It is taken from every line, switched off or
        # not, so turning one off does not move the axis under the others.
        both = tracks_without + tracks_with
        x_end = max((max((p[0] for p in track.points), default=0.0)
                     for track in both), default=0.0)
        y_max = framegraph.peak(both)
        # Just the length: a graph's caption is not the place for what the loop
        # did, and "no title" for a graph still waiting for its capture, because
        # a "60 s" caption over an empty canvas reads as a result.
        title_without = f"{RECORD_SECONDS:.0f} s" if tracks_without else ""
        title_with = f"{RECORD_SECONDS:.0f} s" if tracks_with else ""
        self._draw_one(self.chart_without, tracks_without, title_without,
                       x_end, y_max)
        self._draw_one(self.chart_with, tracks_with, title_with, x_end, y_max)

    def _draw_one(self, canvas: tk.Canvas, tracks: list, title: str,
                  x_end: float, y_max: float) -> None:
        """One graph, drawn through the lines that are switched on."""
        shown = [track for track in tracks
                 if self._series_vars.get(track.label) is None
                 or self._series_vars[track.label].get()]
        framegraph.draw(canvas, shown, title, x_end=x_end, y_max=y_max,
                        refresh_hz=self._refresh_hz,
                        empty_text="no frames captured" if not tracks
                        else "every line is switched off")


def run() -> int:
    App().mainloop()
    return 0
