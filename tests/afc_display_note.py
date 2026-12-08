"""A run has to say where its ceiling came from when the game's display is mute.

Three cases: the game's window answered, it did not and the ceiling fell back to
a rate that is known, and it did not and there is no rate at all. The notes are
read off a real FrameLoop.prepare with the driver and the capture stood in for.
"""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import controller, display, engine

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


class State:
    enabled = False
    min_fps = 30
    max_fps = 300


class FakeCap:
    gpu_name = "AMD Radeon RX 7900 XTX"
    min_limit = 30
    max_limit = 300
    write_took_anti_lag = False

    def state(self):
        return State()

    def apply_cap(self, value):
        return value

    def read_power(self):
        return None

    def read_fps(self):
        return None


class StubMemory:
    def __init__(self, process, gpu=None):
        self.envelope = types.SimpleNamespace(settled_cap=None, ceiling_fps=None)

    def observe(self, fps, busy):
        pass

    def band(self, low, high):
        return low, high


REAL = {
    "find": engine.frametimes.find_presentmon,
    "capture": engine.frametimes.capture,
    "stats": engine.frametimes.window_stats,
    "game_hz": engine.display.game_refresh_hz,
    "refresh": display.refresh_hz,
    "memory": engine.learning.TitleMemory,
    "resolve": engine.resolve_process,
}


def prepare(game_hz, asked=None, primary=None, fps=141.0):
    engine.frametimes.find_presentmon = lambda path=None: Path("PresentMon.exe")
    engine.resolve_process = lambda exe, process=None: "game.exe"
    engine.frametimes.capture = lambda exe, process, seconds: Path("cap.csv")
    engine.frametimes.window_stats = lambda rows, measure=True: (
        types.SimpleNamespace(frames=0, fps=fps))
    engine.display.game_refresh_hz = lambda process: game_hz
    display.refresh_hz = lambda: primary
    engine.learning.TitleMemory = StubMemory
    cfg = controller.AdaptiveConfig()
    cfg.display_hz = asked
    loop = engine.FrameLoop(FakeCap(), controller.AdaptiveController(cfg, 1000),
                            window=1.0, process="game.exe")
    loop.prepare()
    return loop


def notes_of(loop) -> str:
    return " | ".join(loop.start_notes)


try:
    # --- the game's window answered, and says something else --------------
    loop = prepare(60.0, asked=144.0, primary=144.0)
    print("game 60 Hz, box 144:", notes_of(loop) or "(none)")
    check("a different game display is reported", "60 Hz display" in notes_of(loop))
    check("and still reaches the window after prepare",
          any("the ceiling follows" in note for note in loop.start_notes))

    # --- the game's window could not be read: falls back to the box --------
    loop = prepare(None, asked=144.0, primary=144.0)
    print("game display unreadable, box 144:", notes_of(loop) or "(none)")
    check("the unreadable display is said out loud",
          "could not read the game's own display" in notes_of(loop))
    check("with the rate it fell back to", "144 Hz" in notes_of(loop),
          notes_of(loop))
    check("and where that rate came from",
          "Display Hz box" in notes_of(loop), notes_of(loop))
    check("warning what it means", "only if the game is on that screen"
          in notes_of(loop))
    check("the ceiling really is that rate",
          loop.controller.cfg.display_cap() == 138,
          loop.controller.cfg.display_cap())

    # --- falls back to the primary panel ----------------------------------
    loop = prepare(None, asked=None, primary=60.0)
    print("game display unreadable, no box value, 60 Hz primary:",
          notes_of(loop) or "(none)")
    check("the primary panel is named as the fallback",
          "could not read the game's own display" in notes_of(loop)
          and "60 Hz" in notes_of(loop) and "primary panel" in notes_of(loop),
          notes_of(loop))

    # --- no rate at all ---------------------------------------------------
    loop = prepare(None, asked=None, primary=None)
    print("game display unreadable, nothing to fall back to:",
          notes_of(loop) or "(none)")
    check("a run with no rate says the driver is the only ceiling",
          "could not read the game's own display" in notes_of(loop)
          and "driver's maximum" in notes_of(loop), notes_of(loop))

    # --- nothing to report ------------------------------------------------
    loop = prepare(144.0, asked=144.0, primary=144.0)
    print("game 144 Hz, box 144:", notes_of(loop) or "(none)")
    check("a game display that agrees is not a note",
          not any("could not read" in note or "ceiling follows" in note
                  for note in loop.start_notes), loop.start_notes)

    # --- the driver's own notes still arrive as well ----------------------
    engine.frametimes.find_presentmon = lambda path=None: Path("PresentMon.exe")
    engine.resolve_process = lambda exe, process=None: "game.exe"
    engine.frametimes.capture = lambda exe, process, seconds: Path("cap.csv")
    engine.frametimes.window_stats = lambda rows, measure=True: (
        types.SimpleNamespace(frames=0, fps=141.0))
    engine.display.game_refresh_hz = lambda process: None
    display.refresh_hz = lambda: 144.0
    engine.learning.TitleMemory = StubMemory
    cap = FakeCap()
    cap.write_took_anti_lag = True
    cfg = controller.AdaptiveConfig()
    cfg.display_hz = 144.0
    loop = engine.FrameLoop(cap, controller.AdaptiveController(cfg, 1000),
                            window=1.0, process="game.exe")
    loop.prepare()
    print("both kinds of note:", notes_of(loop))
    check("the fallback and the driver's note both reach the window",
          any("could not read" in note for note in loop.start_notes)
          and any("Anti-Lag" in note for note in loop.start_notes),
          loop.start_notes)
finally:
    engine.frametimes.find_presentmon = REAL["find"]
    engine.frametimes.capture = REAL["capture"]
    engine.frametimes.window_stats = REAL["stats"]
    engine.display.game_refresh_hz = REAL["game_hz"]
    display.refresh_hz = REAL["refresh"]
    engine.learning.TitleMemory = REAL["memory"]
    engine.resolve_process = REAL["resolve"]

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
