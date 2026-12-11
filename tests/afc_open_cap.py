"""Every entry point must open at a figure the panel or the driver can take.

AdaptiveConfig.max_cap is 1000 because it has to reach any driver's top; a run
must never *start* there. Each of the three paths is driven here: the command
line, the loop's own prepare, and the window's start.
"""
import sys
import types
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import cli, controller, display, engine

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


def cfg_for(hz, max_cap=1000):
    cfg = controller.AdaptiveConfig(max_cap=max_cap)
    cfg.display_hz = hz
    return cfg


# --- the rule ------------------------------------------------------------
panel = cfg_for(144.0)
check("the default is still the driver-wide 1000",
      controller.AdaptiveConfig().max_cap == 1000)
check("nothing measured opens at the panel ceiling",
      controller.opening_cap(panel, maximum=300) == 138,
      controller.opening_cap(panel, maximum=300))
check("a measured rate is kept, under the ceiling",
      controller.opening_cap(panel, 141.8, maximum=300) == 138,
      controller.opening_cap(panel, 141.8, maximum=300))
check("a slow measured rate is kept as it is",
      controller.opening_cap(panel, 92.4, maximum=300) == 92,
      controller.opening_cap(panel, 92.4, maximum=300))
check("a cap already in force wins over the ceiling",
      controller.opening_cap(panel, existing=120, maximum=300) == 120)
check("a cap above the ceiling is brought down",
      controller.opening_cap(panel, existing=250, maximum=300) == 138)
check("no display detected lands on the driver's maximum, not 1000",
      controller.opening_cap(cfg_for(None), maximum=300) == 300,
      controller.opening_cap(cfg_for(None), maximum=300))
check("an unrecognised panel still honours the driver",
      controller.opening_cap(cfg_for(None), 240.0, maximum=300) == 240)

# The 144 Hz Radeon run before this change: start at the measured median, the
# controller then clamped it to the panel's 138.
before = controller.AdaptiveController(cfg_for(144.0), 138).cap
after = controller.AdaptiveController(
    panel, controller.opening_cap(panel, 141.8, maximum=300)).cap
check("a 144 Hz run opens exactly where it used to", before == after == 138,
      f"{before} vs {after}")
check("and the panel is still the ceiling", panel.display_cap() == 138)

# --- the command line ----------------------------------------------------
CLI_REAL = {name: getattr(cli, name) for name in
            ("_open", "resolve_process", "_display_hz", "_sample", "_stats",
             "load_snapshot", "save_snapshot", "clear_snapshot")}
find_presentmon = cli.frametimes.find_presentmon


class FakeCap:
    """A Radeon whose Chill range is 30-300, as this machine's is."""

    gpu_name = "AMD Radeon RX 7900 XTX"
    min_limit = 30
    max_limit = 300
    discrete = True

    def __init__(self):
        self.writes = []

    def state(self):
        return types.SimpleNamespace(enabled=False, min_fps=30, max_fps=300)

    def apply_cap(self, value):
        self.writes.append(value)
        return value

    def read_fps(self):
        return None

    def read_usage(self):
        return None

    def read_power(self):
        return None

    def restore(self, snapshot):
        pass

    def close(self):
        pass


def run_cli(hz, start=None, display_known=True):
    """One dfl watch, with the driver and the display stood in for."""
    real_refresh = display.refresh_hz
    display.refresh_hz = (lambda: hz) if display_known else (lambda: None)
    fake = FakeCap()
    cli._open = lambda: fake
    cli.resolve_process = lambda exe, process=None: "game.exe"
    cli.frametimes.find_presentmon = lambda path=None: Path("PresentMon.exe")
    cli._display_hz = lambda explicit, process: hz
    cli._sample = lambda cap, seconds: ([], [])
    cli._stats = lambda probe: None
    cli.load_snapshot = lambda: types.SimpleNamespace(
        enabled=False, min_fps=30, max_fps=300)
    cli.save_snapshot = lambda snapshot: None
    cli.clear_snapshot = lambda: None
    args = Namespace(min=30, max=1000, high=94.0, low=89.0, step=None,
                     dwell=None, signal="adlx", duration=0.001, start=start,
                     hz=None, presentmon=None, process=None)
    try:
        code = cli.cmd_watch(args)
    finally:
        display.refresh_hz = real_refresh
    return code, fake.writes


try:
    code, writes = run_cli(144.0)
    print("dfl watch at 144 Hz, nothing measured: first write", writes[:1], "exit", code)
    check("the CLI opens at the panel ceiling, not 1000",
          writes and writes[0] == 138, writes[:2])

    code, writes = run_cli(None, display_known=False)
    print("dfl watch with no display detected: first write", writes[:1])
    check("with no display the CLI opens under the driver's maximum",
          writes and writes[0] == 300, writes[:2])
    check("and never at the config default",
          all(value <= 300 for value in writes), writes[:3])

    code, writes = run_cli(144.0, start=200)
    check("--start above the ceiling is brought down",
          writes and writes[0] == 138, writes[:2])

    code, writes = run_cli(144.0, start=90)
    check("--start below the ceiling is honoured",
          writes and writes[0] == 90, writes[:2])
finally:
    for name, value in CLI_REAL.items():
        setattr(cli, name, value)
    cli.frametimes.find_presentmon = find_presentmon


# --- the loop's prepare --------------------------------------------------
class StubMemory:
    def __init__(self, process, gpu=None):
        self.envelope = types.SimpleNamespace(settled_cap=None, ceiling_fps=None)

    def observe(self, fps, busy):
        pass

    def band(self, low, high):
        return low, high


REAL = {"find": engine.frametimes.find_presentmon,
        "capture": engine.frametimes.capture,
        "stats": engine.frametimes.window_stats,
        "hzhook": engine.display.game_refresh_hz,
        "refresh": display.refresh_hz,
        "memory": engine.learning.TitleMemory,
        "resolve": engine.resolve_process}


def run_prepare(hz, fps=0.0, display_known=True):
    engine.frametimes.find_presentmon = lambda path=None: Path("PresentMon.exe")
    engine.resolve_process = lambda exe, process=None: "game.exe"
    engine.frametimes.capture = lambda exe, process, seconds: Path("cap.csv")
    engine.frametimes.window_stats = lambda rows, measure=True: (
        types.SimpleNamespace(frames=0, fps=fps))
    engine.display.game_refresh_hz = lambda process: hz if display_known else None
    display.refresh_hz = (lambda: hz) if display_known else (lambda: None)
    engine.learning.TitleMemory = StubMemory
    cap = FakeCap()
    controller_ = controller.AdaptiveController(cfg_for(None), 1000)
    loop = engine.FrameLoop(cap, controller_, window=1.0, process="game.exe")
    loop.prepare()
    return controller_, cap


try:
    # The seed is the measured rate placed in the usage band, exactly as before:
    # 141 FPS at a 91.5% target is 129, and it stays under the panel's 138.
    expected = controller.AdaptiveController(cfg_for(None), 1000).seed_cap(141.0)
    controller_, cap = run_prepare(144.0, fps=141.0)
    print("prepare, 144 Hz panel, 141 FPS measured: opens at", controller_.cap,
          "(seed was already", expected, ")")
    check("prepare opens at the seeded rate, as it did before",
          controller_.cap == expected == 129, f"{controller_.cap} vs {expected}")
    check("and under the panel's ceiling", controller_.cap <= 138,
          controller_.cap)
    check("the first write is that figure, not 1000",
          cap.writes and cap.writes[0] == expected, cap.writes[:2])

    controller_, cap = run_prepare(144.0, fps=0.0)
    print("prepare, 144 Hz panel, no frames measured: opens at", controller_.cap)
    check("with no frames the panel ceiling is the seed, not 30",
          controller_.cap == 138, controller_.cap)

    controller_, cap = run_prepare(144.0, fps=0.0, display_known=False)
    print("prepare, no display detected, no frames: opens at", controller_.cap)
    check("with no display either, the driver's maximum is the seed",
          controller_.cap == 300, controller_.cap)
    check("and it is never the config default",
          controller_.cap <= 300, controller_.cap)
finally:
    engine.frametimes.find_presentmon = REAL["find"]
    engine.frametimes.capture = REAL["capture"]
    engine.frametimes.window_stats = REAL["stats"]
    engine.display.game_refresh_hz = REAL["hzhook"]
    display.refresh_hz = REAL["refresh"]
    engine.learning.TitleMemory = REAL["memory"]
    engine.resolve_process = REAL["resolve"]

# --- the window ----------------------------------------------------------
import tempfile  # noqa: E402
import tkinter as tk  # noqa: E402

from dfl import gui, preferences  # noqa: E402


def open_window(hz_text, cap, saved=None):
    class Window(gui.App):
        def __init__(self):
            tk.Tk.__init__(self)
            self.tk.call("tk", "scaling", 96.0 / 72.0)
            self.withdraw()
            self.backend = "amd"
            self.prefs = preferences.Preferences(
                Path(tempfile.mkdtemp(prefix="dfl-prefs-")) / "preferences.json")
            if saved:
                self.prefs.set_global("display_hz", saved)
            self._logging = False
            self.running = False
            self.cap = None
            self._loop = None
            self.applied_cap = None
            self._profile_process = None
            self._log = []
            self._compact = False
            self._build()
            self._fit_window()
            self.cap = cap
            if hz_text is not None:
                self.fields["display_hz"].set(hz_text)
            self.update_idletasks()

    return Window()


real_refresh = display.refresh_hz
try:
    display.refresh_hz = lambda: 144.0
    window = open_window("144", FakeCap())
    cfg = window._settings()
    print("the window at 144 Hz: cfg.max_cap", cfg.max_cap, "| start",
          controller.opening_cap(cfg, existing=window.applied_cap,
                                 maximum=window.cap.max_limit))
    check("the window's own ceiling is the panel's, not 1000",
          cfg.max_cap == 138, cfg.max_cap)
    check("a run started there opens at 138, not at cfg.max_cap's default",
          controller.opening_cap(cfg, existing=window.applied_cap,
                                 maximum=window.cap.max_limit) == 138)

    # Pre-connect: no panel rate in the box and none detected either, so the
    # driver's maximum is the only ceiling there is - and still not 1000.
    display.refresh_hz = lambda: None
    window.fields["display_hz"].set("0")
    cfg = window._settings()
    start = controller.opening_cap(cfg, existing=None,
                                  maximum=window.cap.max_limit)
    print("the window with no display detected: start", start)
    check("a pre-connect start is the driver's maximum, not 1000", start == 300,
          start)

    # A saved 144 Hz number carried onto a 60 Hz screen used to keep a 138
    # frame limit over a panel that shows 60: the screen wins, and the box
    # reads the screen again.
    display.refresh_hz = lambda: 60.0
    stale = open_window(None, FakeCap(), saved=144.0)
    check("a stale saved rate is dropped at the window",
          stale.prefs.global_profile()["display_hz"] == 0.0
          and stale.fields["display_hz"].get() == "60",
          f"{stale.prefs.global_profile()['display_hz']} "
          f"{stale.fields['display_hz'].get()}")
    check("...and the ceiling is the screen's",
          stale._settings().display_cap() == 60, stale._settings().display_cap())
    stale.destroy()
    # A number above the screen is not obeyed either: a frame limit over the
    # panel's own rate can only stay pinned.
    over = open_window("144", FakeCap())
    check("a rate above the screen gives the screen's ceiling",
          over._settings().display_cap() == 60, over._settings().display_cap())
    over.destroy()

    # A rate the player typed is in the saved profile, so it wins over the
    # game's own display. A rate only shown in the box is a reading, and does
    # not: the game's screen stays the authority for that one.
    window.controller = None  # what the commit reports its saved rate to
    display.refresh_hz = lambda: 144.0
    window.fields["display_hz"].set("144")
    check("a detected rate is not an override",
          window._settings().display_override is False)
    window.fields["display_hz"].set("60")
    window._commit_field("display_hz")
    typed = window._settings()
    print("typed 60 Hz: override", typed.display_override, "ceiling",
          typed.display_cap())
    check("a typed rate is kept as an override",
          typed.display_override is True and typed.display_cap() == 60,
          f"{typed.display_override} {typed.display_cap()}")
    window.destroy()
finally:
    display.refresh_hz = real_refresh

source = (Path(__file__).resolve().parent.parent
          / "dfl" / "gui.py").read_text(encoding="utf-8")
check("no window start is the raw cfg.max_cap any more",
      "self.applied_cap or cfg.max_cap" not in source)
check("both window starts go through opening_cap",
      source.count("opening_cap(cfg") == 2, source.count("opening_cap(cfg"))

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
