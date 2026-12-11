"""A cap the game is not held to is written again, and said out loud.

2026-12-08, wwm.exe: the loop wrote 73, 71, 69 and 67 while the game presented
81 FPS, and the log said only that the cap had moved - the sentence for a cap
that is ignored waited for 1.3x, which an ignored cap never reaches. A game
profile that turns Anti-Lag back on for the game is what takes the slot, so the
write that cleared it once clears it again.

No driver, no capture, no game: the cap is this file's own.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine  # noqa: E402
from dfl.adlx_chill import ChillState  # noqa: E402
from dfl.controller import AdaptiveConfig, AdaptiveController  # noqa: E402
from dfl.learning import TitleEnvelope  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + name
          + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


class NoMemory:
    """No learned profile: these checks are about the cap, not about history."""

    def __init__(self, *_args, **_kwargs):
        self.envelope = TitleEnvelope()

    def band(self, low, high):
        return (low, high)

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


engine.learning.TitleMemory = NoMemory
engine.frametimes.find_presentmon = lambda p: Path("PresentMon.exe")
engine.resolve_process = lambda exe, process: "game.exe"
engine.frametimes.capture = lambda *a, **k: []
engine.display.game_refresh_hz = lambda process: 144.0


class Cap:
    """An AMD cap that records every write."""

    def __init__(self):
        self.writes: list[int] = []
        self.min_limit, self.max_limit, self.step = 30, 300, 1
        self.gpu_name = "AMD Radeon RX 7900 XTX"
        self.backend = "amd"
        self.write_took_anti_lag = False

    def state(self):
        return ChillState(True, 73, 73)

    def apply_cap(self, target):
        self.writes.append(target)
        return target

    def read_power(self):
        return None

    def read_usage(self):
        return 99.0


def loop_at(applied: int = 73) -> tuple[engine.FrameLoop, Cap]:
    engine.frametimes.window_stats = lambda rows, measure=True: (
        types.SimpleNamespace(fps=float(applied), busy_pct=99.0))
    cfg = AdaptiveConfig(display_hz=144.0)
    cfg.max_cap = 138
    cap = Cap()
    loop = engine.FrameLoop(cap, AdaptiveController(cfg, 138), window=1.0,
                            process="game.exe")
    loop.prepare()
    loop.applied = applied
    return loop, cap


# -- the cap that reads as set and limits nothing ---------------------------
loop, cap = loop_at()
writes_before = len(cap.writes)
notes = [loop._note_unheld(81.0) for _ in range(3)]
check("three windows 11% over the cap are a cap that is not in force",
      "not holding" in notes[2], notes)
check("...and the cap is written again", len(cap.writes) > writes_before,
      cap.writes)
check("...at the number the loop believes it is at", cap.writes[-1] == 73,
      cap.writes[-1])

# One window is a hitch, and a window at the cap ends the episode.
loop, cap = loop_at()
loop._note_unheld(81.0)
loop._note_unheld(81.0)
check("a window back at the cap clears the count",
      loop._note_unheld(73.0) == "" and loop._unheld_windows == 0,
      loop._unheld_windows)

loop, cap = loop_at()
quiet = [loop._note_unheld(78.0) for _ in range(4)]
check("7% over is timing, not a cap that failed",
      all(note == "" for note in quiet), quiet)

loop, cap = loop_at()
loop._background = True
behind = [loop._note_unheld(81.0) for _ in range(4)]
check("a game behind the desktop is not a cap that failed",
      all(note == "" for note in behind), behind)

# -- the game's own profile owns it: say so and stop writing ---------------
loop, cap = loop_at()
final = ""
for _episode in range(engine.UNHELD_EPISODES):
    loop._unheld_at = 0.0          # let the twenty-second hold pass
    for _window in range(engine.UNHELD_WINDOWS):
        final = loop._note_unheld(81.0) or final
check("the last episode names the game's own profile",
      "AMD Software profile" in final, final)

# The same sentence on an NVIDIA card, where that control panel does not exist.
loop, cap = loop_at()
cap.backend = "nvidia"
final = ""
for _episode in range(engine.UNHELD_EPISODES):
    loop._unheld_at = 0.0
    for _window in range(engine.UNHELD_WINDOWS):
        final = loop._note_unheld(81.0) or final
check("...on an NVIDIA card it names NVIDIA Control Panel, not Radeon Chill",
      "NVIDIA Control Panel" in final and not any(
          word in final for word in ("AMD", "Radeon", "Chill")), final)
writes = len(cap.writes)
loop._unheld_at = 0.0
for _window in range(engine.UNHELD_WINDOWS):
    again = loop._note_unheld(81.0)
check("...and nothing is written after it",
      len(cap.writes) == writes and again == "", f"{cap.writes[writes:]} {again}")

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all checks passed")
