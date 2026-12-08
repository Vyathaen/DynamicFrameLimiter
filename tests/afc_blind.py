"""A capture that goes quiet while the game is alive is replaced, not believed.

2026-12-07 (wwm): 118 windows over 187 seconds captured nothing while the game
was in front, and the run then declared it closed and handed the cap back. The
process check and the frames are the only two witnesses the loop had, and a
broken session silences one of them.
"""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine as E
from dfl.controller import AdaptiveConfig, AdaptiveController


class Cap:
    gpu_name = "AMD Radeon XTX"
    min_limit = 30
    max_limit = 300

    def __init__(self):
        self.chill = None

    def apply_cap(self, n):
        self.chill = int(n)
        return int(n)

    def state(self):
        return types.SimpleNamespace(
            enabled=self.chill is not None, min_fps=self.chill,
            max_fps=self.chill)

    def read_fps_now(self):
        return 0.0

    def read_power(self):
        return 320.0

    def read_usage(self):
        return 99.0


def make_loop(front="wwm.exe", alive=True):
    """A loop whose capture session never returns a row."""
    state = {"made": 0, "events": []}

    class SilentSession:
        def __init__(self, *a, **k):
            state["made"] += 1

        def poll(self):
            return None

        def read_window(self, span, limit):
            return []

        @property
        def columns(self):
            return []

        def close(self):
            return []

    E.frametimes.LiveCapture = SilentSession
    E.process_running = lambda name: alive
    E.poll_tripwire = lambda *a, **k: (a[4], False, "")
    E.foreground_app = lambda: front
    E.window_processes = lambda limit=6: [front]
    E.foreground_window_info = lambda: ("unrealwindow", True)

    cfg = AdaptiveConfig(display_hz=144.0, min_cap=30, max_cap=138,
                         background_fps=30)
    loop = E.FrameLoop(Cap(), AdaptiveController(cfg, 100), window=1.0)
    loop.exe = Path("x")
    loop.process_name = "wwm.exe"
    loop.applied = 100
    loop.display_cap = 138

    def on_window(ev):
        state["events"].append(ev)

    return loop, state, on_window


# 1. Alive and in front, no frames: the session is replaced, once, and the log
#    says why. Eight windows is what BLIND_RESTART_WINDOWS allows.
loop, state, on_window = make_loop()
loop.run(on_window, stop=lambda: state["made"] >= 2)
notes = [e.note for e in state["events"] if e.note]
print("silent, game in front ->", state["made"], "sessions |", notes[-1:])
assert state["made"] >= 2, "a silent capture with the game in front was believed"
assert any("capture restarted" in n for n in notes), notes
assert not any("has closed" in n for n in notes), notes
assert len(state["events"]) >= E.BLIND_RESTART_WINDOWS - 1, len(state["events"])

# 2. The same silence with another window in front is a game that stopped
#    presenting (minimised, or the player looking elsewhere): no session churn.
loop, state, on_window = make_loop(front="explorer.exe")
loop.run(on_window, stop=lambda: len(state["events"]) >= 12)
notes = [e.note for e in state["events"] if e.note]
print("silent, other window ->", state["made"], "sessions |", notes[:1])
assert state["made"] == 1, "the session was replaced while the game was behind"
assert not any("capture restarted" in n for n in notes), notes

# 3. Silence with the process gone is the closed-game path, not a capture
#    problem: the wait runs and nothing is restarted.
loop, state, on_window = make_loop(alive=False)
loop.run(on_window, stop=lambda: len(state["events"]) >= 12)
notes = [e.note for e in state["events"] if e.note]
print("silent, game closed ->", state["made"], "sessions |", notes[:2])
assert state["made"] == 1, "a closed game had its capture session replaced"
assert any("has closed" in n for n in notes), notes
assert not any("capture restarted" in n for n in notes), notes

print("all blind-capture checks passed")
