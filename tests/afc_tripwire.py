"""Checks for the tripwire's learned-cap jump and the loop's learned figure."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import learning
from dfl.controller import AdaptiveConfig, AdaptiveController
from dfl.engine import FrameLoop, poll_tripwire

failures = 0


def check(name, got, want):
    global failures
    ok = got == want
    failures += 0 if ok else 1
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {got!r}"
          + ("" if ok else f" (want {want!r})"))


class FakeCap:
    min_limit = 30
    max_limit = 300
    gpu_name = "fake"

    def __init__(self, fps_now, power=450.0):
        self.fps_now = fps_now
        self.power = power
        self.writes = []

    def read_fps_now(self):
        return self.fps_now

    def read_power(self):
        return self.power

    def apply_cap(self, value):
        self.writes.append(value)
        return value

    def state(self):
        raise RuntimeError("not needed")


def fire(applied=138, learned=None, fps_now=40.0, previous=200.0, power=450.0,
         window=0.5):
    cap = FakeCap(fps_now, power)
    ctrl = AdaptiveController(AdaptiveConfig(display_hz=144.0), applied, now=0.0)
    got, fired, message = poll_tripwire(
        cap, ctrl, 70.0, window, applied, previous, power, None, 95.0,
        learned_cap=learned)
    return got, fired, message, cap


# A menu at 400 FPS under a 138 cap returns to a scene that settled at 65.
got, fired, message, cap = fire(learned=65)
check("jumps to the learned cap", got, 65)
check("says it fired", fired, True)
check("wrote it once", cap.writes, [65])
check("message names the tripwire", message.startswith("tripwire:"), True)

# Nothing learned: the old 15% cut, unchanged.
got, fired, _, _ = fire(learned=None)
check("no learned cap: 15% cut", got, 117)

# A learned cap above the cut is not a reason to cut more gently.
got, _, _, _ = fire(learned=130)
check("stale high learned cap ignored", got, 117)

# A learned cap below the driver's floor is clamped to it.
got, _, _, _ = fire(learned=12)
check("learned cap clamped to the floor", got, 30)

# Only the drop is taken from the learned figure, never a raise.
got, _, _, _ = fire(applied=65, learned=138)
check("learned cap cannot raise", got, 55)

# A healthy window fires nothing at all.
got, fired, _, cap = fire(fps_now=195.0, learned=65)
check("no collapse: no write", (got, fired, cap.writes), (138, False, []))

# The loop hands over this title's own learned figure.
loop = FrameLoop(FakeCap(60.0), AdaptiveController(AdaptiveConfig(), 60))
check("no memory: no learned cap", loop._learned_cap(), None)
with tempfile.TemporaryDirectory() as tmp:
    loop.memory = learning.TitleMemory("wwm.exe", path=Path(tmp) / "learned.json")
    check("nothing learned yet", loop._learned_cap(), None)
    loop.memory.envelope.settled_cap = 65
    check("learned figure used", loop._learned_cap(), 65)
    loop.memory.envelope.ceiling_fps = 60.0
    check("clamped near the best rate", loop._learned_cap(), 63)

print(f"\n{failures} failure(s)")
raise SystemExit(1 if failures else 0)
