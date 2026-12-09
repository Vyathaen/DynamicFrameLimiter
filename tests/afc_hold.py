"""A rate the game holds by itself is left alone, and frame generation halves it.

Adds the 2026-12-09 case: FSR generation under a panel whose own refresh hides
the doubling, where the paced share of the presents is what says it is on.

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


def make_loop(windows, start=138, hz=144.0, fg_compat=True):
    E.frametimes.LiveCapture = lambda *a, **k: Script(windows)
    E.process_running = lambda name: True
    E.poll_tripwire = lambda *a, **k: (a[4], False, "")
    E.foreground_app = lambda: "EldenRing.exe"
    E.window_processes = lambda limit=6: ["EldenRing.exe"]
    E.foreground_window_info = lambda: ("unrealwindow", True)
    cfg = AdaptiveConfig(display_hz=hz, fg_compat=fg_compat)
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

# --- 7. the panel's own rate hides the doubling: read the frames ---------
# 2026-12-09, wwm.exe with FSR generation on: the game was paced at 103 FPS on
# screen while the 144 Hz panel changed at its own rate, so display changes per
# present read 1.39 - under the 1.7 the ratio needs - and the ceiling stayed at
# the full 138 with the GPU at 100%. Half the presents spend time inside
# Present() and half do not, which is the same doubling read from the game.
def fsr_rows(fps=103.0, panel_hz=143.0, frames=60, app="EldenRing.exe"):
    """One window of FSR generation on a panel whose own rate hides it.

    The figures are the ones wwm.exe produced; the name is the one this loop is
    told to follow, because a window of another application is skipped.
    """
    step = 1000.0 / fps
    display = 1000.0 / panel_hz
    out = []
    for i in range(frames):
        out.append({
            "Application": app,
            "TimeInMs": f"{i * step:.3f}",
            "MsBetweenPresents": f"{step:.4f}",
            "MsBetweenDisplayChange": f"{display:.4f}",
            "MsGPUBusy": f"{step * 0.99:.4f}",
            "MsUntilDisplayed": f"{step + 1.0:.4f}",
            "MsInPresentAPI": "1.700" if i % 2 else "0.060",
        })
    return out


probe = window_stats(fsr_rows())
check("the display-change ratio alone reads under the threshold",
      probe.present_ratio is not None
      and probe.present_ratio < GENERATED_RATIO, probe.present_ratio)
check("the paced share reads the doubling instead",
      probe.present_share is not None
      and 0.4 <= probe.present_share <= 0.6, probe.present_share)
check("a plain window is paced by nothing",
      window_stats(rows(103, 99)).present_share == 0.0,
      window_stats(rows(103, 99)).present_share)

loop = make_loop([fsr_rows() for _ in range(8)])
events = []
loop.run(events.append, stop=lambda: len(events) >= 6)
notes = [e.note for e in events if e.note]
check("frame generation is seen through the panel's own rate",
      any("frame generation is on" in n for n in notes), notes)
check("the ceiling halves", loop.display_cap == 69, loop.display_cap)
check("and the cap comes under it", all(e.cap <= 69 for e in events[3:]),
      [e.cap for e in events])
check("the rate on screen is still the one logged",
      events[-1].fps > 90, events[-1].fps)

# --- 7b. the switch: off by default, and off means the old behaviour -----
check("frame generation compatibility is off unless it is asked for",
      AdaptiveConfig().fg_compat is False, AdaptiveConfig().fg_compat)

loop = make_loop([fsr_rows() for _ in range(6)], fg_compat=False)
events = []
loop.run(events.append, stop=lambda: len(events) >= 6)
notes = [e.note for e in events if e.note]
check("with the switch off the ceiling is the panel's",
      loop.display_cap == 138 and loop.controller.cfg.display_hz == 144.0,
      loop.display_cap)
check("and the window says nothing about frame generation",
      not any("frame generation" in n for n in notes), notes)

# A run that had halved its ceiling gives it back, and says so.
loop = make_loop([fsr_rows() for _ in range(8)])
events = []
loop.run(events.append, stop=lambda: len(events) >= 4)
check("the switch on halves the ceiling as before", loop.display_cap == 69,
      loop.display_cap)
loop.controller.cfg.fg_compat = False
told = loop._note_frame_generation(1.39, 0.5)
check("turning it off puts the panel's rate back", loop.display_cap == 138,
      loop.display_cap)
check("and the window says why", "compatibility is off" in told, told)

# The window's own switch reaches a run that is already going.
loop = make_loop([fsr_rows() for _ in range(10)])
events = []
ceilings = []


def off_at_four(event):
    events.append(event)
    ceilings.append(loop.display_cap)
    if len(events) == 4:
        loop.request_config(AdaptiveConfig(display_hz=144.0, fg_compat=False))


loop.run(off_at_four, stop=lambda: len(events) >= 7)
check("a switch flipped mid-run is taken by the run",
      ceilings[3] == 69 and ceilings[-1] == 138, ceilings)

# --- 8. a cap above the rate is landed in one step, not walked ----------
# 2026-12-09: the cap walked 138 -> 89 over 80 s while wwm.exe kept 103 FPS and
# the card sat at 100%. Nothing below the cap can move either figure, so the
# walk was a minute of nothing; the cap is written under the rate instead.
loop = make_loop([rows(60, 99.0) for _ in range(10)])
events = []
loop.run(events.append, stop=lambda: len(events) >= 4)
caps = [e.cap for e in events]
check("a cap above the rate is not walked down two FPS a time",
      min(caps) <= 56, caps)
check("and the window says the cap held nothing",
      any("held nothing" in (e.note or "") for e in events),
      [e.note for e in events if e.note])
check("the cap lands just under the rate, in the band",
      54 <= min(caps) <= 56, caps)

E.time.monotonic = REAL_MONOTONIC
print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
