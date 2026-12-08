"""A rate the game holds by itself is left alone, and frame generation halves it.

2026-12-08: a title locked to 60 FPS by design (Elden Ring) opens at 55, because
the run places the cap at 91.5% of the rate it measured, and then probes above
the lock for the whole session. The rate must never be learned as a ceiling,
either: the cutscenes some games lock to 60 would leave the rest of the game
capped when they ended.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine as E
from dfl.controller import AdaptiveConfig, AdaptiveController
from dfl.frametimes import PLAIN_RATIO, GENERATED_RATIO, present_ratio, window_stats

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


def rows(fps, busy, ratio=1.0, frames=60, app="EldenRing.exe"):
    """One window of PresentMon-shaped frames at ``fps`` and ``busy`` %."""
    step = 1000.0 / fps
    work = step * busy / 100.0
    out = []
    for i in range(frames):
        out.append({
            "Application": app,
            "TimeInMs": f"{i * step:.3f}",
            "MsBetweenPresents": f"{step:.4f}",
            "MsBetweenDisplayChange": f"{step / ratio:.4f}",
            "MsGPUBusy": f"{work:.4f}",
            "MsUntilDisplayed": f"{work + 1.0:.4f}",
            "MsInPresentAPI": "0.05",
        })
    return out


class Cap:
    gpu_name = "AMD Radeon XTX"
    min_limit = 30
    max_limit = 300

    def __init__(self):
        self.chill = None
        self.writes = []

    def apply_cap(self, n):
        self.chill = int(n)
        self.writes.append(int(n))
        return int(n)

    def state(self):
        import types
        return types.SimpleNamespace(
            enabled=self.chill is not None, min_fps=self.chill,
            max_fps=self.chill)

    def read_fps_now(self):
        return 0.0

    def read_power(self):
        return 320.0

    def read_usage(self):
        return 20.0


# The loop decides on the wall clock, and a window here is instant. A clock the
# scripted capture advances one window at a time is the same thing at speed.
CLOCK = {"t": 0.0}
REAL_MONOTONIC = E.time.monotonic
E.time.monotonic = lambda: CLOCK["t"]


class Script:
    """A capture session that hands back the next window of a script."""

    def __init__(self, windows):
        self.windows = list(windows)
        self.index = 0

    def poll(self):
        return None

    def read_window(self, span, limit):
        window = self.windows[min(self.index, len(self.windows) - 1)]
        self.index += 1
        CLOCK["t"] += 1.05
        return [dict(row) for row in window]

    @property
    def columns(self):
        return list(self.windows[0][0].keys())

    def close(self):
        return []


def make_loop(windows, start=138, hz=144.0):
    E.frametimes.LiveCapture = lambda *a, **k: Script(windows)
    E.process_running = lambda name: True
    E.poll_tripwire = lambda *a, **k: (a[4], False, "")
    E.foreground_app = lambda: "EldenRing.exe"
    E.window_processes = lambda limit=6: ["EldenRing.exe"]
    E.foreground_window_info = lambda: ("unrealwindow", True)
    cfg = AdaptiveConfig(display_hz=hz)
    loop = E.FrameLoop(Cap(), AdaptiveController(cfg, start, now=0.0),
                       window=1.0)
    loop.exe = Path("PresentMon.exe")
    loop.process_name = "EldenRing.exe"
    loop.applied = start
    loop.display_cap = cfg.display_cap()
    loop._panel_hz = cfg.display_hz
    loop.memory = None
    return loop


def feed(start, busy, fps, n=20):
    """The controller alone, shown a steady window: what the cap does over time."""
    ctl = AdaptiveController(AdaptiveConfig(display_hz=144.0), start, now=0.0)
    caps = []
    for i in range(n):
        ctl.update(None, fps, now=float(i) + 1.0, busy=busy)
        caps.append(ctl.cap)
    return caps


# --- 1. the seed knows whether the card set the rate ---------------------
ctl = AdaptiveController(AdaptiveConfig(display_hz=144.0), 138, now=0.0)
check("a saturated window still seeds into the band",
      ctl.seed_cap(60.0, busy=97.0) == 55, ctl.seed_cap(60.0, busy=97.0))
check("an idle-GPU window opens at the ceiling",
      ctl.seed_cap(60.0, busy=42.0) == 138, ctl.seed_cap(60.0, busy=42.0))
check("an unreported busy keeps the old figure",
      ctl.seed_cap(60.0) == 55, ctl.seed_cap(60.0))
check("the 144 Hz GPU-bound case is untouched",
      ctl.seed_cap(141.0, busy=93.0) == 129, ctl.seed_cap(141.0, busy=93.0))

# --- 2. a held rate under the ceiling moves nothing ---------------------
caps = feed(138, 42.0, 60.0)
check("a 60 FPS lock under the cap moves no cap at all",
      set(caps) == {138}, caps[:6])

# --- 3. a run opened on one says so, once, and stays off it -------------
loop = make_loop([rows(60, 42) for _ in range(8)])
events = []
loop.run(events.append, stop=lambda: len(events) >= 8)
notes = [e.note for e in events if e.note]
check("the run opens at the ceiling, not at 91.5% of the lock",
      loop.applied == 138, loop.applied)
check("the cap is never written down to the lock",
      all(e.cap == 138 for e in events), [e.cap for e in events])
check("the game holding its own rate is said once",
      sum("holding 60 FPS by itself" in n for n in notes) == 1, notes)

# --- 4. a cutscene at 60 does not take the cap with it ------------------
script = ([rows(60, 42) for _ in range(6)]
          + [rows(138, 92) for _ in range(6)]
          + [rows(138, 98) for _ in range(4)])
loop = make_loop(script)
events = []
loop.run(events.append, stop=lambda: len(events) >= 16)
check("no window of a 60 FPS cutscene lowers the cap",
      min(e.cap for e in events[:6]) == 138, [e.cap for e in events][:6])
check("gameplay after the cutscene is steered again",
      events[-1].cap < 138, [e.cap for e in events][-4:])

# --- 5. frame generation halves the ceiling, and gives it back ----------
plain = window_stats(rows(138, 92))
generated = window_stats(rows(72, 60, ratio=2.0))
check("an ordinary window is one display change per present",
      plain.present_ratio is not None
      and abs(plain.present_ratio - 1.0) < 0.02, plain.present_ratio)
check("frame generation reads as two changes per present",
      generated.present_ratio is not None
      and abs(generated.present_ratio - 2.0) < 0.05, generated.present_ratio)
check("a capture without the column reports nothing",
      present_ratio([{k: v for k, v in row.items()
                      if k != "MsBetweenDisplayChange"}
                     for row in rows(72, 60)]) is None)
check("and the thresholds are the wide pair",
      PLAIN_RATIO < GENERATED_RATIO, (PLAIN_RATIO, GENERATED_RATIO))

script = ([rows(72, 60, ratio=2.0) for _ in range(3)]
          + [rows(72, 60) for _ in range(6)])
loop = make_loop(script)
events = []
ceilings = []


def on_window(event):
    events.append(event)
    ceilings.append(loop.display_cap)


loop.run(on_window, stop=lambda: len(events) >= 9)
notes = [e.note for e in events if e.note]
check("frame generation halves the ceiling", ceilings[2] == 69, ceilings[:4])
check("the cap is brought under it at once", events[2].cap == 69,
      [e.cap for e in events])
check("the window says why", any("frame generation is on" in n for n in notes),
      notes)
check("the doubling stopping puts the panel's rate back",
      any("frame generation has stopped" in n for n in notes), notes)
check("and the ceiling with it",
      loop.display_cap == 138
      and loop.controller.cfg.display_hz == 144.0, loop.display_cap)

# --- 6. one window is not evidence either way ---------------------------
script = ([rows(72, 60, ratio=2.0) for _ in range(2)]
          + [rows(72, 60, ratio=1.6) for _ in range(2)]
          + [rows(72, 60, ratio=2.0) for _ in range(1)]
          + [rows(72, 60) for _ in range(4)])
loop = make_loop(script)
events = []
loop.run(events.append, stop=lambda: len(events) >= 11)
check("an ambiguous window does not confirm frame generation",
      not any("frame generation is on" in (e.note or "") for e in events),
      [e.note for e in events if e.note])
check("and the ceiling is still the panel's", loop.display_cap == 138,
      loop.display_cap)

E.time.monotonic = REAL_MONOTONIC
print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
