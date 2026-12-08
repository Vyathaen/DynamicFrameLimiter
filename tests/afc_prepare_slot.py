"""A run's start says what it cost, and says it without touching a setting."""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine  # noqa: E402
from dfl.adlx_chill import ChillState  # noqa: E402
from dfl.controller import AdaptiveConfig, AdaptiveController  # noqa: E402
from dfl.learning import TitleEnvelope  # noqa: E402


def check(condition, message):
    print(("ok    " if condition else "FAIL  ") + message)
    if not condition:
        raise SystemExit(1)


class Cap:
    def __init__(self, took=False):
        self.took = took
        self.writes = []
        self.min_limit, self.max_limit = 30, 300
        self.gpu_name = "AMD Radeon RX 7900 XTX"
        self.write_took_anti_lag = False

    def state(self):
        return ChillState(True, 100, 100)

    def apply_cap(self, target):
        self.writes.append(target)
        self.write_took_anti_lag = self.took
        return target

    def read_power(self):
        return None

    def read_usage(self):
        return 50.0


engine.frametimes.find_presentmon = lambda p: Path("PresentMon.exe")
engine.resolve_process = lambda exe, process: "wwm.exe"
engine.frametimes.capture = lambda *a, **k: []
engine.frametimes.window_stats = lambda rows, measure=True: types.SimpleNamespace(
    fps=120.0, busy_pct=50.0)
engine.display.resolve_display = lambda cfg, hz=None: 138


class NoMemory:
    """No learned profile, whatever this machine has played before.

    prepare() seeds its opening cap from the title's learned figure, and the
    notes below are about where the cap lands: on 2026-12-07 wwm.exe's settled
    cap fell to 57 through real play, so a machine-specific figure changed what
    this suite saw. The notes are the subject here, not the memory.
    """

    def __init__(self, *_args, **_kwargs):
        self.envelope = TitleEnvelope()

    def band(self, low, high):
        """Nothing learned, so the configured band is the band."""
        return (low, high)

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


engine.learning.TitleMemory = NoMemory


def prepared(cap):
    cfg = AdaptiveConfig()
    loop = engine.FrameLoop(cap, AdaptiveController(cfg, cfg.max_cap),
                            window=1.0, process="wwm.exe")
    loop.prepare()
    return loop


cap = Cap(took=True)
loop = prepared(cap)
check(len(cap.writes) == 1, f"the start writes the cap once: {cap.writes}")
check(any("Anti-Lag" in note for note in loop.start_notes),
      "a start that cost Anti-Lag says so: " + str(loop.start_notes))

cap = Cap(took=False)
loop = prepared(cap)
check(not any("Anti-Lag" in note for note in loop.start_notes),
      "a start that cost nothing does not mention Anti-Lag")
check(all("display" in note for note in loop.start_notes),
      "a start with nothing else to say reports only where its ceiling came "
      f"from: {loop.start_notes}")

print("prepare notes ok")
