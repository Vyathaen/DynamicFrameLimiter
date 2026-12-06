"""Tkinter front end for the adaptive cap.

Start runs the frame-driven loop from ``afc.engine`` - the same per-frame GPU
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

import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, autostart, display, framegraph, frametimes, preferences
from . import screencap
from .adlx_chill import (
    DATA_DIR,
    AdlxError,
    ChillCap,
    clear_snapshot,
    load_snapshot,
    save_snapshot,
)
from .controller import AdaptiveConfig, AdaptiveController
from .engine import TRIPWIRE_PERCENT, FrameLoop, WindowEvent, resolve_process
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
    "how loaded the card is and moves the cap with the scene, letting the frame "
    "rate rise towards your monitor's limit when there is room, and giving back "
    "only as much as it must when the game gets heavier. Aiming there is what "
    "keeps frames arriving on time, so the motion stays smooth without the "
    "input delay of a fully loaded GPU."
)

# Two facts that decide whether the numbers can be trusted: the driver's own
# figure cannot be read back from the game, and the cap and the latency feature
# are mutually exclusive in the driver, so neither is left to be discovered.
# The cap is set through the graphics driver. On AMD that feature and the
# latency-reduction one exclude each other, which the player has to know before
# blaming the cap for it.
WARNING = (
    "\u26a0 While the cap runs, AMD Anti-Lag is switched off by the driver, and "
    "turning Anti-Lag back on stops the cap."
)

# Audio cues for the record comparison: one when a capture starts and one when
# it ends, the same in both halves. The player pressed a button and knows which
# half it is; a cue that said "this one is uncapped" would be inventing it.
BEEP_START = ((660, 140), (990, 170))
BEEP_END = ((990, 150), (780, 150), (560, 230))

POLL_MS = 500
LOG_LINES = 8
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

# The window, the comparison window and its graphs are one dark surface: a white
# pane beside a game played at night is the brightest thing in the room.
DARK_BG = "#1e1f22"
DARK_PANEL = "#25262a"
DARK_FIELD = "#2c2e33"
DARK_BORDER = "#3a3d43"
DARK_TEXT = "#e4e6e9"
DARK_MUTED = "#9aa0a6"
DARK_ACCENT = "#e0a458"
DARK_LOG = "#191a1d"


def _restyle(style: ttk.Style, name: str, **options: object) -> None:
    """Set style options, skipping any this Tk build's theme does not know."""
    for key, value in options.items():
        try:
            style.configure(name, **{key: value})
        except tk.TclError:
            pass  # an option the theme does not draw with; the rest still apply


def _apply_dark(root: tk.Misc) -> ttk.Style:
    """Clam plus a dark palette: the stock Windows theme ignores colours."""
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(background=DARK_BG)
    _restyle(style, ".", background=DARK_BG, foreground=DARK_TEXT,
             fieldbackground=DARK_FIELD, troughcolor=DARK_BG,
             focuscolor=DARK_BG, bordercolor=DARK_BORDER,
             lightcolor=DARK_BORDER, darkcolor=DARK_BORDER,
             selectbackground="#3d5a80", selectforeground=DARK_TEXT)
    _restyle(style, "TFrame", background=DARK_BG)
    _restyle(style, "TLabel", background=DARK_BG, foreground=DARK_TEXT)
    _restyle(style, "TLabelframe", background=DARK_BG, bordercolor=DARK_BORDER)
    _restyle(style, "TLabelframe.Label", background=DARK_BG,
             foreground=DARK_MUTED)
    _restyle(style, "TButton", background=DARK_FIELD, foreground=DARK_TEXT,
             bordercolor=DARK_BORDER, focuscolor=DARK_FIELD, padding=(10, 4))
    _restyle(style, "TCheckbutton", background=DARK_BG, foreground=DARK_TEXT,
             focuscolor=DARK_BG, indicatorbackground=DARK_FIELD,
             indicatorforeground=DARK_TEXT)
    _restyle(style, "TEntry", fieldbackground=DARK_FIELD, foreground=DARK_TEXT,
             bordercolor=DARK_BORDER, lightcolor=DARK_FIELD,
             darkcolor=DARK_FIELD, insertcolor=DARK_TEXT, padding=(4, 2))
    _restyle(style, "TSeparator", background=DARK_BORDER)
    _restyle(style, "Vertical.TSeparator", background=DARK_BORDER)
    for name in ("TButton", "TCheckbutton"):
        try:
            style.map(name,
                      background=[("active", "#34373c"),
                                  ("disabled", DARK_PANEL)],
                      foreground=[("disabled", "#70757b")])
        except tk.TclError:
            pass
    try:
        style.map("TEntry", fieldbackground=[("disabled", DARK_PANEL)],
                  foreground=[("disabled", "#70757b")],
                  bordercolor=[("focus", "#4f74a8")])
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
# Record comparison: two full captures, without the adaptive cap and with it,
# one graph each. Each is started by the player and neither follows the other on
# its own: what they change in between is the thing being compared.
RECORD_SECONDS = 60.0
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


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)

        # Startup behaviour and per-game profiles, read before the widgets are
        # built because they decide what those widgets show.
        self.prefs = preferences.Preferences()
        self.cap: ChillCap | None = None
        self.controller: AdaptiveController | None = None
        self.applied_cap: int | None = None
        self._tray = None
        self._quitting = False
        self._profile_process: str | None = None
        # Which driver backend the cap came from: "amd" or "nvidia".
        self.backend = "amd"
        # Set when the cap was asked for at launch: the game may not be running
        # yet, so a failed start waits and tries again instead of giving up.
        self._auto_start = False
        self._auto_retry_pending = False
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
        # Recording runs its own thread, which then owns ADLX for two minutes;
        # these keep the rest of the window from calling into the driver at the
        # same time, and let a close end the capture in flight.
        self._recording = False
        self._record_stop = threading.Event()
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

        self._build()
        self._connect()
        self._fit_window()
        _dark_title_bar(self)
        # The bar is redrawn when the window is shown, which can undo an earlier
        # request; asking again on every map keeps it dark after minimise, restore
        # and the first show.
        self.bind("<Map>", lambda _event: _dark_title_bar(self), add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(POLL_MS, self._tick)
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
        # Start where the player asked: hidden in the tray, or shown. If the tray
        # refuses, the window stays visible - an app that cannot be reached is
        # worse than one that opens where it was not wanted.
        if self.prefs.startup("start_in_tray") and self._ensure_tray():
            self.withdraw()
        # Not an elif: starting hidden and starting the cap are separate
        # choices, and asking for both used to start nothing at all.
        if self.prefs.startup("start_cap"):
            self._auto_start = True
            self.after(1500, self._toggle_if_ready)

    # -- layout -----------------------------------------------------------
    def _fit_window(self) -> None:
        """Start at the size this window's content needs.

        The window carried a fixed 640x660 from when an Advanced panel sat under
        the settings; with that gone the leftover height was empty space in the
        log. The log is the only frame that expands, so making the window taller
        is what fills it - everything above keeps the height it asks for.
        """
        self.update_idletasks()
        width = max(self.winfo_reqwidth(), 560)
        height = self.winfo_reqheight()
        self.geometry(f"{width}x{height}")
        # Narrower than the content needs is what clipped the buttons. The floor
        # for the height keeps about four lines of log on screen, so the pane is
        # still readable when the window is dragged as small as it goes.
        self.minsize(min(width, 560), max(340, height - 60))

    def _build(self) -> None:
        _apply_dark(self)
        pad = {"padx": 10, "pady": 4}

        header = ttk.Frame(self)
        header.pack(fill="x", **pad)
        self.gpu_label = ttk.Label(header, text="connecting to the driver...",
                                  font=("Segoe UI", 11, "bold"))
        self.gpu_label.pack(anchor="w")

        ttk.Label(self, text=EXPLAINER, foreground=DARK_MUTED, justify="left",
                  wraplength=560).pack(fill="x", padx=12, pady=(0, 4))
        ttk.Label(self, text=WARNING, foreground=DARK_ACCENT, justify="left",
                  wraplength=560).pack(fill="x", padx=12, pady=(0, 6))

        metrics = ttk.LabelFrame(self, text="Live")
        metrics.pack(fill="x", **pad)
        self.fps_var = tk.StringVar(value="--")
        self.usage_var = tk.StringVar(value="--")
        self.latency_var = tk.StringVar(value="--")
        self.cap_var = tk.StringVar(value="--")
        cells = (("FPS", self.fps_var), ("GPU busy", self.usage_var),
                 ("PC latency", self.latency_var), ("Active cap", self.cap_var))
        for col, (title, var) in enumerate(cells):
            cell = ttk.Frame(metrics)
            cell.grid(row=0, column=col, sticky="w", padx=14, pady=8)
            ttk.Label(cell, text=title, foreground=DARK_MUTED).pack(anchor="w")
            ttk.Label(cell, textvariable=var, font=("Segoe UI", 16, "bold")).pack(anchor="w")

        settings = ttk.LabelFrame(self, text="Adaptive control")
        settings.pack(fill="x", **pad)
        self.fields: dict[str, tk.StringVar] = {}
        # The boxes themselves, so Enter and the focus leaving can be bound to
        # every one of them instead of to the two that happen to exist now.
        self.entries: dict[str, ttk.Entry] = {}
        # The last value in each box that made sense: what a refused edit is put
        # back to.
        self._accepted: dict[str, str] = {}

        def shown(value: float) -> str:
            return f"{value:g}"

        # The one thing a player decides: which panel they are on. Whether the
        # game generates frames is measured at the start of a run, and the
        # background cap is a preference rather than a physical fact.
        basic = ttk.Frame(settings)
        basic.pack(fill="x")
        self.fields["display_hz"] = tk.StringVar(
            value=shown(self.prefs.global_profile()["display_hz"]
                        or display.refresh_hz() or 0))
        ttk.Label(basic, text="Display Hz").grid(row=0, column=0, sticky="e",
                                                 padx=(10, 4), pady=6)
        self.entries["display_hz"] = ttk.Entry(
            basic, textvariable=self.fields["display_hz"], width=8)
        self.entries["display_hz"].grid(row=0, column=1, sticky="w", pady=6)
        # The box holds the panel's rate; the cap stops a few percent under it,
        # and frame generation halves it again. Leaving that arithmetic to the
        # player is what made a Max cap of 300 next to a 144 Hz panel look sane.
        self.ceiling_var = tk.StringVar(value="")
        ttk.Label(basic, textvariable=self.ceiling_var, foreground=DARK_MUTED).grid(
            row=0, column=2, sticky="w", padx=(12, 0))
        # Its own switch, because it is a power saving - a game keeps rendering
        # behind another window - and it has nothing to do with the adaptive
        # cap: either can be used without the other.
        self.background_on = tk.BooleanVar(
            value=bool(self.prefs.global_profile()["background_enabled"]))
        ttk.Checkbutton(basic, text="Power-saving background cap",
                        variable=self.background_on,
                        command=self._save_prefs).grid(
            row=1, column=0, sticky="e", padx=(10, 4), pady=(6, 8))
        self.fields["background"] = tk.StringVar(
            value=shown(int(self.prefs.global_profile()["background_fps"] or 0)))
        self.entries["background"] = ttk.Entry(
            basic, textvariable=self.fields["background"], width=8)
        self.entries["background"].grid(row=1, column=1, sticky="w", pady=(6, 8))
        ttk.Label(basic, text="FPS while another application is in front, "
                             "independent of the adaptive cap",
                  foreground=DARK_MUTED).grid(row=1, column=2, sticky="w",
                                              padx=(12, 0), pady=(6, 8))
        # The system-wide key that starts and stops the cap. Click it and press
        # the key: nobody should have to type a key name and find out later
        # whether Windows accepted it.
        ttk.Label(basic, text="Hotkey").grid(row=2, column=0, sticky="e",
                                             padx=(10, 4), pady=(0, 8))
        self.hotkey_button = ttk.Button(basic, text="", width=14,
                                        command=self._capture_hotkey)
        self.hotkey_button.grid(row=2, column=1, sticky="w", pady=(0, 8))
        ttk.Label(basic, text="starts and stops the cap from inside the game",
                  foreground=DARK_MUTED).grid(row=2, column=2, sticky="w",
                                              padx=(12, 0), pady=(0, 8))
        self.fields["display_hz"].trace_add("write", lambda *_: self._update_ceiling())

        # A number is taken when the player has finished with it - Enter, or the
        # focus moving on - not only when a run happens to start afterwards, so
        # a value that was typed is never quietly lost.
        self._remember_fields()
        for key, entry in self.entries.items():
            for sequence in ("<Return>", "<KP_Enter>", "<FocusOut>"):
                entry.bind(sequence,
                           lambda _event, k=key: self._commit_field(k))
        # Tk only moves the focus to a widget that asks for it, so a click on a
        # label, the log or the empty part of the window left the box focused and
        # its number uncommitted: the pane still looked mid-edit and the value
        # never reached the cap. Any click that is not in a box ends the edit.
        self.bind("<Button-1>", self._click_outside, add="+")

        # No advanced panel: the cap's floor is the driver's 30, its ceiling is
        # the panel's refresh, and every other figure is the one this project
        # measured. A box that can only be set wrong is not a setting.
        self._update_ceiling()

        actions = ttk.Frame(self)
        actions.pack(fill="x", **pad)
        self.toggle_button = ttk.Button(actions, text="Start adaptive cap",
                                        command=self._toggle, state="disabled")
        self.toggle_button.pack(side="left")
        self.record_button = ttk.Button(actions, text="Record comparison",
                                        command=self._record, state="disabled")
        self.record_button.pack(side="left", padx=(10, 0))

        profile = ttk.LabelFrame(self, text="Profiles")
        profile.pack(fill="x", **pad)
        self.profile_var = tk.StringVar(
            value="no game detected yet - start a cap and this fills in by itself")
        ttk.Label(profile, textvariable=self.profile_var, wraplength=440,
                  justify="left").grid(row=0, column=0, columnspan=3, sticky="w",
                                       padx=10, pady=(6, 3))
        self.profile_save = ttk.Button(profile, text="Save for this game",
                                      command=self._save_profile, state="disabled")
        self.profile_save.grid(row=1, column=0, sticky="w", padx=(10, 6),
                               pady=(0, 8))
        self.profile_clear = ttk.Button(profile, text="Use global for this game",
                                       command=self._clear_profile,
                                       state="disabled")
        self.profile_clear.grid(row=1, column=1, sticky="w", padx=(0, 6),
                                pady=(0, 8))
        ttk.Label(profile, text="the panel rate and the background cap are per "
                                "game; a game's own values always win over the "
                                "global ones", foreground=DARK_MUTED,
                  wraplength=255, justify="left").grid(
            row=1, column=2, sticky="w", padx=(0, 10), pady=(0, 8))

        behaviour = ttk.LabelFrame(self, text="Startup and tray")
        behaviour.pack(fill="x", **pad)
        self.startup_vars: dict[str, tk.BooleanVar] = {}
        for index, (key, label) in enumerate(
                (("with_windows", "Start with Windows"),
                 ("start_cap", "Start the cap when the app opens"),
                 ("start_in_tray", "Start in tray"),
                 ("minimise_to_tray", "Minimise to tray"),
                 ("close_to_tray", "Close to tray"))):
            var = tk.BooleanVar(value=self.prefs.startup(key))
            self.startup_vars[key] = var
            ttk.Checkbutton(behaviour, text=label, variable=var,
                            command=lambda k=key: self._startup_changed(k)).grid(
                row=index % 3, column=index // 3, sticky="w", padx=10, pady=3)

        log_frame = ttk.LabelFrame(self, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(log_frame, height=LOG_LINES, wrap="word",
                                state="disabled", relief="flat",
                                background=DARK_LOG, foreground=DARK_TEXT,
                                insertbackground=DARK_TEXT,
                                highlightthickness=0, borderwidth=0)
        self.log_text.pack(fill="both", expand=True, padx=6, pady=6)

        self.status_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status_var, foreground=DARK_ACCENT).pack(
            fill="x", padx=12, pady=(0, 8))

    # -- ADLX -------------------------------------------------------------
    def _connect(self) -> None:
        try:
            from .limiter import open_limiter

            self.cap, self.backend = open_limiter()
        except AdlxError as exc:
            self.gpu_label.configure(text="no supported GPU found")
            # The status line is a single clipped row, so the reason also goes
            # to the log: on a machine this build has never seen, why the
            # driver refused is the only thing that says what to fix.
            self._log_line(str(exc))
            self.status_var.set(str(exc))
            return

        self.snapshot = load_snapshot() or self.cap.state()
        self.gpu_label.configure(text=self.cap.gpu_name)
        state = self.cap.state()
        self.applied_cap = state.max_fps if state.enabled else None
        self.cap_var.set(str(self.applied_cap) if self.applied_cap else "--")
        self.toggle_button.configure(state="normal")
        self.record_button.configure(state="normal")
        driver = ("the NVIDIA driver's frame limiter" if self.backend == "nvidia"
                  else "the graphics driver")
        self._log_line(f"connected to {driver}; your current settings were saved")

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
        )
        if cfg.background_fps is not None and cfg.background_fps < 0:
            raise ValueError("background cap must be 0 or more")
        hz = number("display_hz", float)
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
            raise ValueError("this GPU offers no cap range above its own minimum")
        return cfg

    # -- the panel ---------------------------------------------------------
    def _panel_hz(self) -> float:
        """The panel rate the ceiling uses, for the graph's refresh reference."""
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            return 0.0
        return hz if hz > 20.0 else 0.0

    def _ceiling(self) -> int | None:
        """The cap ceiling these boxes describe, before any run starts."""
        cfg = AdaptiveConfig()
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            return None
        return display.resolve_display(cfg, hz if hz > 20.0 else 0.0)

    def _ceiling_text(self, ceiling: int | None, floor: int) -> str:
        """The ceiling in words, from whichever set of numbers is in force."""
        if ceiling is None:
            return "→ no panel ceiling"
        text = f"→ cap ceiling {ceiling} FPS"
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
        if self.running:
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

        self.controller = AdaptiveController(cfg, self.applied_cap or cfg.max_cap)
        self._stop.clear()
        self._pending_restore = False
        self.toggle_button.configure(text="Stop adaptive cap", state="normal")
        self._set_busy(True)
        self.status_var.set("")
        panel = cfg.display_cap()
        self._log_line(f"adaptive control starting: {FRAME_WINDOW_S:.0f}s windows, band "
                       f"{cfg.low_usage:.0f}-{cfg.high_usage:.0f}%, step {cfg.step}, "
                       f"tripwire {TRIPWIRE_PERCENT:.0f}%"
                       + (f", panel ceiling {panel} FPS" if panel else "")
                       + (f", background cap {cfg.background_fps} FPS"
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
                        self._log_line(f"released a {state.max_fps} FPS cap left in "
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
                    self._log_line(f"could not hold a cap: {exc}")
        self._worker = threading.Thread(target=self._run_loop, daemon=True,
                                        name="afc-frame-loop")
        self._worker.start()
        if self._tray is not None:
            self._tray.set_state(True)

    # -- preferences, profiles and tray -----------------------------------
    def _save_prefs(self) -> None:
        """Write the global profile from the boxes on screen."""
        try:
            fps = int(self.fields["background"].get())
        except (KeyError, ValueError):
            fps = 30
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            hz = 0.0
        self.prefs.data["global"].update({
            "background_enabled": bool(self.background_on.get()),
            "background_fps": max(0, fps),
            "display_hz": hz if hz > 20.0 else 0.0,
        })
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
        self._save_prefs()
        self._update_ceiling()
        if key == "display_hz":
            self._push_display_change()
        return "break"

    def _push_display_change(self) -> None:
        """Hand a new panel rate to a cap that is already running.

        The run keeps the numbers it started with, so without this a new rate
        only reached the driver on the next start. The window does not write the
        driver: it hands the numbers over and the loop thread, which owns the
        driver for the length of the run, takes them at its next window.
        """
        rate = self._panel_hz()
        if self.controller is None or not (self.running or self._starting):
            # Nothing is running off these numbers yet, so the next start is
            # where the new rate lands. Saying which beats a number that is
            # saved and appears to have done nothing at all.
            ceiling = self._ceiling()
            self.status_var.set(
                f"panel rate {rate:g} Hz saved; "
                + (f"{ceiling} FPS ceiling from the next start" if ceiling
                   else "no panel ceiling"))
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
        self._log_line("panel rate now "
                       + (f"{ceiling} FPS ceiling" if ceiling
                          else "without a ceiling")
                       + "; the run takes it from the next window")
        self.status_var.set(
            f"panel rate {rate:g} Hz taken; "
            + (f"the cap is held under {ceiling} FPS" if ceiling
               else "the cap runs without a panel ceiling"))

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
        if key in ("start_in_tray", "minimise_to_tray", "close_to_tray") and wanted:
            self._ensure_tray()

    def _auto_retry(self) -> None:
        self._auto_retry_pending = False
        if not self._auto_start:
            # The player stopped it while the retry was waiting; starting again
            # now would undo that click.
            return
        self._toggle_if_ready()

    def _toggle_if_ready(self) -> None:
        if self.cap is None or self.running or self._starting or self._recording:
            return
        self._toggle(auto=True)

    def _ensure_tray(self) -> bool:
        if self._tray is not None:
            return True
        try:
            from .tray import TrayIcon

            icon = TrayIcon(self._tray_action, "Start adaptive cap")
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
        self.deiconify()
        self.lift()
        try:
            self.focus_force()
        except tk.TclError:
            pass

    def _set_profile_process(self, process: str) -> None:
        """Record which game this is and fill the boxes from its profile."""
        self._profile_process = process
        own = self.prefs.game_profile(process)
        profile = self.prefs.profile(process)
        self.profile_var.set(f"{process}: " + ("this game's own profile" if own
                                              else "using the global profile"))
        self.profile_save.configure(state="normal")
        self.profile_clear.configure(state="normal" if own else "disabled")
        if own:
            # Autofill: a game the player has configured starts on its numbers.
            self.background_on.set(bool(profile["background_enabled"]))
            self.fields["background"].set(f"{int(profile['background_fps']):g}")
            hz = float(profile["display_hz"] or 0.0)
            if hz > 20.0:
                self.fields["display_hz"].set(f"{hz:g}")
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
        try:
            hz = float(self.fields["display_hz"].get())
        except (KeyError, ValueError):
            hz = 0.0
        # Only what differs from the global profile is stored, so a later global
        # edit still reaches this game wherever the player never disagreed.
        glob = self.prefs.global_profile()
        values: dict = {}
        if bool(self.background_on.get()) != bool(glob["background_enabled"]):
            values["background_enabled"] = bool(self.background_on.get())
        if max(0, fps) != int(glob["background_fps"]):
            values["background_fps"] = max(0, fps)
        if (hz if hz > 20.0 else 0.0) != float(glob["display_hz"]):
            values["display_hz"] = hz if hz > 20.0 else 0.0
        self.prefs.set_game(process, **values)
        self._set_profile_process(process)
        self._log_line(f"profile saved for {process} ({len(values)} setting"
                       f"{'s' if len(values) != 1 else ''} of its own)")

    def _clear_profile(self) -> None:
        process = self._profile_process
        if not process:
            return
        self.prefs.clear_game(process)
        glob = self.prefs.global_profile()
        self.background_on.set(bool(glob["background_enabled"]))
        self.fields["background"].set(f"{int(glob['background_fps']):g}")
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

        threading.Thread(target=play, daemon=True, name="afc-beep").start()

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
        loop = FrameLoop(self.cap, self.controller, window=FRAME_WINDOW_S)
        self._loop = loop
        # The loop can change which application it follows, and the profile box
        # has to name the one actually being capped.
        loop.on_retarget = lambda name: self._emit("profile", name)
        session: SessionRecorder | None = None
        try:
            _, process = loop.prepare()
            for note in loop.start_notes:
                self._emit("note", note)
            # The game that is actually rendering is what a profile belongs to,
            # and it is only known once the loop has found it.
            self._emit("profile", process)
            # Every window also goes to a session log: an edge case that shows
            # up once in three hours is invisible in a pane that holds eight
            # lines, and the file is what makes it reportable afterwards.
            session = SessionRecorder(DATA_DIR, {
                "process": process,
                "gpu": self.cap.gpu_name,
                "window_s": loop.window,
                "tripwire": TRIPWIRE_PERCENT,
                "band": [self.controller.cfg.low_usage,
                         self.controller.cfg.high_usage],
                "config": self.controller.cfg,
            })
            self._emit("note", f"steering on frame data from {process}, "
                               f"{loop.window:.1f}s windows; starting at {loop.applied} FPS")
            if session.path is not None:
                self._emit("note", f"session log: {session.path}")

            def on_window(event: WindowEvent) -> None:
                self._emit("window", event)
                # The game the window came from, which can change mid-run; the
                # session log would otherwise be one game's name over another's
                # frames and a route rebuilt from it would mix both.
                session.window(event, loop.process_name)

            loop.run(on_window, stop=self._stop.is_set)
        except frametimes.PresentMonError as exc:
            self._emit("error", f"frame capture unavailable: {exc}")
        except AdlxError as exc:
            self._emit("error", f"driver error: {exc}")
        except Exception as exc:  # noqa: BLE001 - a worker must never fail silently
            self._emit("error", f"adaptive control stopped: {exc}")
        finally:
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
            self.toggle_button.configure(text="Start adaptive cap", state="normal")
            self._set_busy(False)
            self._log_line("start cancelled before the delay elapsed")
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
        self.toggle_button.configure(text="Start adaptive cap", state="normal")
        self._set_busy(False)
        if self._tray is not None:
            self._tray.set_state(False)
        if self._pending_restore:
            self._pending_restore = False
            self._restore_now()
        elif self._auto_retry_pending:
            # Started at launch and the game was not there yet: the run is over,
            # the cap is not, and the next attempt is already booked.
            self._log_line("no game yet - cap held, trying again shortly")
        else:
            self._log_line("adaptive control stopped (cap left as it is)")
        if self._closing:
            self._close_now()

    # -- record comparison -------------------------------------------------
    def _record(self) -> None:
        if self.cap is None or self.running or self._recording or self._starting:
            return
        try:
            cfg = self._settings()
        except ValueError as exc:
            messagebox.showerror("Invalid settings", str(exc))
            return
        try:
            save_snapshot(self.snapshot)
        except OSError:
            pass  # recording is still worth doing; only crash recovery loses out

        self._recording = True
        self._record_stop.clear()
        self._phase_request = ""
        self._record_proc = None
        self.record_button.configure(state="disabled", text="Recording...")
        self.toggle_button.configure(state="disabled")
        self._set_busy(True)
        self._compare = CompareWindow(self, refresh_hz=self._panel_hz())
        self._compare.on_phase = self._phase_pressed
        self._compare.on_close = self._record_cancel
        self._compare.set_progress("finding the application that is rendering frames...")
        self._log_line(f"recording comparison: {RECORD_SECONDS:.0f}s without AFL, then "
                       f"{RECORD_SECONDS:.0f}s with it, each started by you")
        threading.Thread(target=self._record_worker, args=(cfg,), daemon=True,
                         name="afc-record").start()

    def _record_worker(self, cfg: AdaptiveConfig) -> None:
        """Worker thread: the player's own setup, then the adaptive cap.

        Nothing is timed between the two halves. Pressing the second button is
        what starts it, so whatever the player means to change - a cap in the
        game, a graphics setting, a different part of the level - they have as
        long as they need, and neither half assumes what it was.
        """
        before = self.applied_cap
        payload: dict = {}
        try:
            exe = frametimes.find_presentmon(None)
            process = resolve_process(exe, None)
            if not process:
                raise frametimes.PresentMonError(
                    "could not tell which application is rendering frames; "
                    "start the game and try again")
            self._emit("record_note", f"capturing frames from {process}")
            # Fail in seconds rather than after two minutes if nothing is
            # rendering: an empty capture has nothing to graph.
            try:
                frametimes.window_stats(frametimes.capture(exe, process, 2.0))
            except frametimes.PresentMonError:
                raise frametimes.PresentMonError(
                    f"no frames from {process} - is the game running and showing "
                    "frames? Switch to it and press Record again") from None
            self._wait_for_phase(
                "without",
                "set the game up the way you want it measured without the "
                "adaptive cap, then press Record without AFL")
            # The first half is the game without this program, so the driver goes
            # back to the settings it was found with, not to a number the
            # comparison would have picked. What the game does with those
            # settings is the player's setup, and is what is being compared.
            try:
                self.cap.restore(self.snapshot)
            except AdlxError:
                pass
            self._lead_in()
            time.sleep(RECORD_SETTLE_S)
            self._emit("beep", "start")
            self._emit("record_note",
                       f"recording {RECORD_SECONDS:.0f} s without AFL...")
            base_rows = self._capture(exe, process, RECORD_SECONDS)
            self._emit("beep", "end")
            base_stats = frametimes.summarize(base_rows)
            if self._record_stop.is_set():
                raise frametimes.PresentMonError("recording cancelled")
            # Half a comparison is already a result: the first graph and its
            # column are handed over now, while the player goes back into the
            # game, instead of waiting for a second capture that may never come.
            self._emit("record_base", {"process": process, "rows": base_rows,
                                       "stats": base_stats})
            self._wait_for_phase(
                "with",
                f"recorded {base_stats.fps:.0f} FPS without it - set the game up "
                "the way you want the adaptive cap to measure it, then press "
                "Record with AFL")
            self._lead_in()
            # Second half with the loop itself steering, so what is compared is
            # how this program actually holds the cap, not a number picked here.
            after_rows, note = self._run_adaptive(exe, process, cfg)
            after_stats = frametimes.summarize(after_rows)
            payload = {"process": process, "note": note,
                       "base": (base_rows, base_stats),
                       "after": (after_rows, after_stats)}
        except Exception as exc:  # noqa: BLE001 - a worker must never fail silently
            payload = {"error": str(exc)}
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

    def _wait_for_phase(self, kind: str, prompt: str) -> None:
        """Wait for the player to start this half of the comparison.

        A press made before the worker got here counts: the button works from
        the moment the window opens, and dropping that press is what made the
        window look unclickable while the game was still being found.
        """
        self._emit("record_phase", kind)
        self._emit("record_note", prompt)
        while self._phase_request != kind:
            if self._record_stop.is_set():
                raise frametimes.PresentMonError("recording cancelled")
            time.sleep(0.05)
        self._phase_request = ""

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
            self._phase_request = kind

    def _record_cancel(self) -> None:
        """The comparison window was closed: stop waiting for its buttons."""
        if self._recording:
            self._record_stop.set()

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
        controller = AdaptiveController(cfg, self.applied_cap or cfg.max_cap)
        loop = FrameLoop(self.cap, controller, window=FRAME_WINDOW_S,
                         process=process)
        loop.prepare()
        for note in loop.start_notes:
            self._emit("record_note", note)
        measure_from = time.monotonic() + ADAPTIVE_SETTLE_S
        rows_out: list[dict] = []
        cued = [False]
        caps: list[int] = []
        self._emit("record_note",
                   f"adaptive cap starting at {loop.applied} FPS; settling "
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
                           f"adaptive: {event.fps:.0f} FPS, busy {busy}, "
                           f"cap {event.cap}")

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
            note = f"Adaptive cap {min(caps)}-{max(caps)} FPS"
            note += f", {moves} move{'s' if moves != 1 else ''}"
        else:
            note = "Adaptive cap"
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
        self.toggle_button.configure(state="normal", text="Start adaptive cap")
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
            base_rows, base_stats = payload["base"]
            after_rows, after_stats = payload["after"]
            self._log_line(
                f"comparison recorded: without AFL {base_stats.fps:.0f} FPS, "
                f"with it {after_stats.fps:.0f} FPS ({payload['note']})")
            if after_stats.fps > base_stats.fps * 0.97:
                # The loop never had to hold anything down: the scene fits the
                # card, so the second half is the same half again.
                self._log_line("the adaptive cap never bound: the game stayed at "
                               "the rate it had without it")
            if window is not None:
                window.show(payload["process"], base_rows, base_stats,
                            after_rows, after_stats, payload["note"])
        if self._pending_restore:
            self._pending_restore = False
            self._restore_now()
        if self._closing:
            self._close_now()

    def _show_window(self, event: WindowEvent) -> None:
        if event.skipped:
            self._log_line(event.note)
            return
        self.applied_cap = event.cap
        self.fps_var.set(f"{event.fps:.0f}")
        self.usage_var.set(f"{event.busy:.0f}%" if event.busy is not None else "--")
        self.cap_var.set(str(event.cap))
        self.latency_var.set("--" if event.display_ms is None
                             else f"{event.display_ms:.1f} ms")
        busy = f"{event.busy:.0f}%" if event.busy is not None else "--"
        power = f", {event.power:.0f}W" if event.power else ""
        rate = f"{event.fps:.0f} FPS"
        self._log_line(f"{rate}, busy {busy}{power}, cap {event.cap}"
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
            elif kind == "error":
                self.status_var.set(str(payload))
                self._log_line(str(payload))
                if self._auto_start and not self._auto_retry_pending:
                    # Asked for at launch and the game was not up yet. Waiting
                    # and trying again is the difference between a setting that
                    # works and one that looks dead.
                    self._auto_retry_pending = True
                    self._log_line("no game in front yet - retrying in 15 s; "
                                   "the cap stays on")
                    self.after(15000, self._auto_retry)
            elif kind == "stopped":
                self._finish_run()
            elif kind == "record_note":
                self._record_note(str(payload))
            elif kind == "record_base":
                window = self._compare_window()
                if window is not None:
                    window.show_base(str(payload["process"]), payload["rows"],
                                     payload["stats"])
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
                self.status_var.set(f"hotkey {self._hotkey.name}: "
                                    + ("stopping" if self.running else "starting"))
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

    def _tick(self) -> None:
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
                target=self._latency_worker, daemon=True, name="afc-latency")
            self._latency_thread.start()
        # Minimise can mean the tray: this is a control panel, not something to
        # keep in the taskbar while playing.
        if (self.prefs.startup("minimise_to_tray") and self.state() == "iconic"
                and self._ensure_tray()):
            self.withdraw()
            self._log_line("minimised to the tray; right-click the icon for the menu")
        if self.cap is not None and not self.running and not self._recording:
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
        if self.running:
            self._update_ceiling()
        if self._closing and not self._recording and time.monotonic() > self._close_deadline:
            self._close_now()
            return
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
                           "stops the cap")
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
        stamp = time.strftime("%H:%M:%S")
        self._log.append(f"{stamp}  {message}")
        del self._log[:-LOG_LINES]
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("end", "\n".join(self._log))
        self.log_text.configure(state="disabled")
        self.log_text.see("end")

    def _on_close(self) -> None:
        if (self._quitting is False and not self._recording
                and self.prefs.startup("close_to_tray") and self._ensure_tray()):
            # Closing the panel is not stopping the cap, and the tray menu is
            # where the real quit lives.
            self.withdraw()
            self._log_line("closed to the tray - the cap keeps running; use the "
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
        try:
            # The boxes on screen are the global profile: keep the last edit of
            # the panel rate or the background cap even without pressing start.
            self._save_prefs()
        except Exception:  # noqa: BLE001 - closing must not fail on a preference
            pass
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


class CompareWindow(tk.Toplevel):
    """The two halves of a comparison, one frame-time graph each.

    Without AFL is whatever the player set the game up to be - their own cap, a
    different graphics setting, nothing at all - and With AFL is this program
    steering. Each graph is named only for which half it is, because only the
    player knows what the other half was set up to show.
    """

    def __init__(self, master: tk.Misc, refresh_hz: float = 0.0) -> None:
        super().__init__(master)
        self.title(f"{APP_NAME} - record comparison")
        # The panel's rate, drawn as the frame budget both graphs are read against.
        self._refresh_hz = refresh_hz if refresh_hz > 20.0 else 0.0
        self.configure(background=DARK_BG)
        _dark_title_bar(self)
        self.bind("<Map>", lambda _event: _dark_title_bar(self), add="+")

        self._base: tuple[list, object] | None = None
        self._after: tuple[list, object] | None = None
        self._after_note = ""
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
        self.without_button = ttk.Button(without_row, text="Record without AFL",
                                         command=lambda: self._phase("without"))
        self.without_button.pack(side="left")

        # Above its graph, in words that say which half it is instead of making
        # the graph's own title carry that.
        self.before_label = ttk.Label(body, text="Before - AFL disabled",
                                      font=("Segoe UI", 10, "bold"))
        self.before_label.pack(anchor="w", padx=16, pady=(6, 2))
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
        self.with_button = ttk.Button(with_row, text="Record with AFL",
                                      command=lambda: self._phase("with"),
                                      state="disabled")
        self.with_button.pack(side="left")
        self.after_label = ttk.Label(body, text="After - AFL enabled",
                                     font=("Segoe UI", 10, "bold"))
        self.after_label.pack(anchor="w", padx=16, pady=(6, 2))
        self.chart_with = tk.Canvas(body, height=minimum,
                                    background=framegraph.BACKGROUND,
                                    highlightthickness=1,
                                    highlightbackground=DARK_BORDER)
        self.chart_with.pack(fill="both", expand=True, padx=16, pady=(0, 8))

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
                  foreground=DARK_ACCENT).pack(fill="x", padx=16)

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

        self.progress = ttk.Label(body, text="", foreground=DARK_ACCENT)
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
        if self._base is None:
            self._save_note.set("nothing recorded yet")
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="Save the comparison as a picture",
            defaultextension=".png",
            initialfile="afc-comparison.png",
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
        if self._base is None:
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

    def expect(self, kind: str) -> None:
        """Enable the button whose half the worker is ready to record."""
        self.without_button.configure(
            state="normal" if kind == "without" else "disabled")
        self.with_button.configure(
            state="normal" if kind == "with" else "disabled")

    # -- content ----------------------------------------------------------
    def set_progress(self, text: str) -> None:
        self.progress.configure(text=text)

    def show_base(self, process: str, base_rows: list, base_stats) -> None:
        """The first half is recorded: draw it now, with the second still open.

        Everything the window already knows is shown - the heading, the first
        graph and its column of measurements - and the second graph keeps its
        place, waiting for the button that is sitting just above it.
        """
        self._base = (base_rows, base_stats)
        self.heading.configure(text=process or "Record comparison")
        self.subheading.configure(
            text=f"{RECORD_SECONDS:.0f} s without AFL, then {RECORD_SECONDS:.0f} s "
                 "with it")
        self._fill_table()
        self._draw()

    def show(self, process: str, base_rows: list, base_stats,
             after_rows: list, after_stats, after_note: str) -> None:
        self._base = (base_rows, base_stats)
        self._after = (after_rows, after_stats)
        self._after_note = after_note
        self.heading.configure(text=process or "Record comparison")
        self.subheading.configure(
            text=f"{RECORD_SECONDS:.0f} s without AFL, then {RECORD_SECONDS:.0f} s "
                 "with it")
        self.progress.configure(text="")
        self.without_button.configure(state="disabled")
        self.with_button.configure(state="disabled")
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
        if self._base is None:
            return
        base_rows, _ = self._base
        after_rows, _ = self._after if self._after is not None else ([], None)
        tracks_without = framegraph.tracks_for(base_rows)
        tracks_with = framegraph.tracks_for(after_rows)
        # One scale for both graphs: a shared axis is what makes the two halves
        # comparable at a glance.
        both = tracks_without + tracks_with
        x_end = max((max((p[0] for p in track.points), default=0.0)
                     for track in both), default=0.0)
        y_max = framegraph.peak(both)
        title = f"{RECORD_SECONDS:.0f} s"
        if self._after_note:
            title += f", {self._after_note}"
        elif self._after is None:
            # No title for a graph with no data yet: the canvas says it has
            # nothing, and a "60 s" caption over that would read as a result.
            title = ""
        framegraph.draw(self.chart_without, tracks_without,
                        f"{RECORD_SECONDS:.0f} s",
                        x_end=x_end, y_max=y_max, refresh_hz=self._refresh_hz)
        framegraph.draw(self.chart_with, tracks_with,
                        title,
                        x_end=x_end, y_max=y_max, refresh_hz=self._refresh_hz)


def run() -> int:
    App().mainloop()
    return 0
