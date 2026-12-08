"""A capture session left behind by a dead process must not blind the app.

2026-12-08: two trace sessions (PresentMon, and one a test killed) were still
"Running" with no consumer. Every capture then started, reported thousands of
lost ETW events and wrote not one row - for the game, for the desktop
compositor, for every process - so the loop kept the cap it had been given and
the player saw an app that did nothing at all. PresentMon's own
--stop_existing_session does not clear a session in that state; logman does.
"""
import io
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine as E
from dfl import frametimes as F
from dfl.controller import AdaptiveConfig, AdaptiveController

REAL_RUN = F.subprocess.run
REAL_POPEN = F.subprocess.Popen
REAL_HIDE = F._hide_capture_window

# 1. logman's exit code is the answer: zero means a session was really stopped.
calls = []


class Done:
    def __init__(self, code):
        self.returncode = code


F.subprocess.run = lambda *a, **k: (calls.append(a[0]), Done(0))[1]
assert F.clear_stale_session() is True, "a stopped session was reported as none"
assert calls[0][:2] == ["logman", "stop"] and calls[0][3] == "-ets", calls[0]

F.subprocess.run = lambda *a, **k: Done(1)
assert F.clear_stale_session() is False, "no session running was reported as one"

F.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(OSError("no logman"))
assert F.clear_stale_session() is False, "a missing logman raised"
F.subprocess.run = REAL_RUN
print("logman answers ->", calls[0])

# 2. An empty recording is retried once, and only when a session was cleared.
attempts = []
clears = []


def fake_start(*a, **k):
    attempts.append(1)
    return object(), Path("x")


def finish(proc, path, timeout):
    return [] if len(attempts) == 1 else [{"TimeInMs": "1"}]


F.start_capture, F.finish_capture = fake_start, finish
F.clear_stale_session = lambda *a, **k: (clears.append(1), True)[1]
rows = F.capture(Path("x"), "wwm.exe", 1.0)
assert rows and len(attempts) == 2 and len(clears) == 1, (rows, attempts, clears)

attempts.clear()
clears.clear()
F.clear_stale_session = lambda *a, **k: (clears.append(1), False)[1]
rows = F.capture(Path("x"), "wwm.exe", 1.0)
assert rows == [] and len(attempts) == 1, ("retried with no session to clear", attempts)

attempts.clear()
clears.clear()
F.finish_capture = lambda proc, path, timeout: [{"TimeInMs": "1"}]
F.capture(Path("x"), "wwm.exe", 1.0)
assert len(attempts) == 1 and not clears, "a good recording was re-recorded"
print("probe retry -> one retry, only after a session was cleared")

# 3. A replacement session clears the stale one before it starts recording.
order = []


class FakeInit:
    pid = 1

    def __init__(self):
        self.stdout = io.BytesIO(b"")


F.clear_stale_session = lambda *a, **k: (order.append("clear"), True)[1]
F.subprocess.Popen = lambda *a, **k: (order.append("popen"), FakeInit())[1]
F._hide_capture_window = lambda *a, **k: None

session = F.LiveCapture(Path("x"), None, 5.0, clear_first=True)
assert order == ["clear", "popen"], order
assert session.cleared is True, session.cleared
order.clear()
session = F.LiveCapture(Path("x"), None, 5.0)
assert order == ["popen"], ("a fresh session cleared one for no reason", order)
assert session.cleared is False
F.subprocess.Popen, F._hide_capture_window = REAL_POPEN, REAL_HIDE
print("replacement session -> clears first only when asked")


# 4. The loop asks for that when it replaces a session that returned no frames.
made = []


class SilentSession:
    def __init__(self, *a, **k):
        made.append(k)

    def poll(self):
        return None

    def read_window(self, span, limit):
        return []

    @property
    def columns(self):
        return []

    def close(self):
        return []


class Cap:
    gpu_name = "AMD Radeon XTX"
    min_limit = 30
    max_limit = 300

    def apply_cap(self, n):
        return int(n)

    def state(self):
        return types.SimpleNamespace(enabled=True, min_fps=100, max_fps=100)

    def read_fps_now(self):
        return 0.0

    def read_power(self):
        return 320.0

    def read_usage(self):
        return 99.0


E.frametimes.LiveCapture = SilentSession
E.process_running = lambda name: True
E.foreground_app = lambda: "wwm.exe"
E.window_processes = lambda limit=6: ["wwm.exe"]
E.foreground_window_info = lambda: ("game", True)

cfg = AdaptiveConfig(display_hz=144.0, min_cap=30, max_cap=138, background_fps=30)
loop = E.FrameLoop(Cap(), AdaptiveController(cfg, 100), window=1.0)
loop.exe = Path("x")
loop.process_name = "wwm.exe"
loop.applied = 100
loop.display_cap = 138
notes = []
loop.run(lambda ev: notes.append(ev.note), stop=lambda: len(made) >= 2)

assert len(made) >= 2, "the silent session was never replaced"
assert "clear_first" not in made[0], made[0]
assert made[-1].get("clear_first") is True, ("the replacement did not clear", made)
assert any("capture restarted" in (n or "") for n in notes), notes[-3:]
print("loop replacement ->", made[-1])

print("all stale-session checks passed")
