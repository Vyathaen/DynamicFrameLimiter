"""A capture session left behind by a dead process must not blind the app.

2026-12-08: two trace sessions (PresentMon, and one a test killed) were still
"Running" with no consumer. Every capture then started, reported thousands of
lost ETW events and wrote not one row - for the game, for the desktop
compositor, for every process - so the loop kept the cap it had been given and
the player saw an app that did nothing at all. PresentMon's own
--stop_existing_session does not clear a session in that state.

Two ways out, because they fail differently: logman stops it, but a session an
elevated PresentMon started is denied to a non-elevated one (exit 5, "Access is
denied"), where PresentMon terminating it itself still works. When neither can,
the app says so instead of retrying into the same blind session.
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


class Done:
    def __init__(self, code):
        self.returncode = code


class Sessions:
    """A fake Windows that answers logman and PresentMon, and remembers the order."""

    def __init__(self, running=True, logman=True, presentmon=True):
        self.running = running
        self.logman = logman          # may logman stop it?
        self.presentmon = presentmon  # may PresentMon terminate it itself?
        self.calls = []

    def run(self, command, **kwargs):
        self.calls.append(list(command))
        if command[:2] == ["logman", "query"]:
            return Done(0 if self.running else 2)
        if command[:2] == ["logman", "stop"]:
            if self.logman:
                self.running = False
                return Done(0)
            return Done(5)  # Access is denied.
        if self.presentmon:  # PresentMon --terminate_existing_session
            self.running = False
        return Done(0)

    def kinds(self):
        return ["query" if c[1] == "query" else "stop" if c[1] == "stop"
                else "terminate" for c in self.calls]


def use(fake):
    """Point the module at this fake - a bound method from an earlier case would
    answer for an earlier session."""
    F.subprocess.run = fake.run
    return fake


# 1. Nothing running: no attempt to stop anything, and no false alarm.
fake = use(Sessions(running=False))
assert F.clear_stale_session(Path("pm.exe")) == F.NO_SESSION
assert fake.kinds() == ["query"], fake.kinds()

# 2. logman clears it: one query, one stop, one query to prove it.
fake = use(Sessions())
assert F.clear_stale_session(Path("pm.exe")) == F.CLEARED
assert fake.kinds() == ["query", "stop", "query"], fake.kinds()

# 3. Denied to logman, cleared by PresentMon itself - the non-elevated case.
fake = use(Sessions(logman=False))
assert F.clear_stale_session(Path("pm.exe")) == F.CLEARED
assert fake.kinds() == ["query", "stop", "query", "terminate", "query"], fake.kinds()
terminate = fake.calls[3]
assert terminate[1:] == ["--session_name", "PresentMon", "--terminate_existing_session"], terminate

# 4. Neither can: the session is still there and that is reported, not swallowed.
fake = use(Sessions(logman=False, presentmon=False))
assert F.clear_stale_session(Path("pm.exe")) == F.BLOCKED
assert fake.running, "a session reported as blocked was actually stopped"

# 5. Without a PresentMon to ask, logman's refusal is the answer.
fake = use(Sessions(logman=False))
assert F.clear_stale_session(None) == F.BLOCKED
assert "terminate" not in fake.kinds(), fake.kinds()
print("clearing ->", "no-session / cleared / presentmon fallback / blocked")

F.subprocess.run = REAL_RUN

# 6. An empty recording is retried once, and only when a session was cleared.
attempts = []
F.start_capture = lambda *a, **k: (attempts.append(1), (object(), Path("x")))[1]
F.finish_capture = lambda *a, **k: ([] if len(attempts) == 1 else [{"TimeInMs": "1"}])
F.clear_stale_session = lambda *a, **k: F.CLEARED
assert F.capture(Path("x"), "wwm.exe", 1.0) and len(attempts) == 2, attempts

attempts.clear()
F.clear_stale_session = lambda *a, **k: F.NO_SESSION
assert F.capture(Path("x"), "wwm.exe", 1.0) == [] and len(attempts) == 1, attempts

attempts.clear()
F.finish_capture = lambda *a, **k: [{"TimeInMs": "1"}]
F.capture(Path("x"), "wwm.exe", 1.0)
assert len(attempts) == 1, "a good recording was re-recorded"

# 7. A session that cannot be cleared is named, not retried into.
attempts.clear()
F.finish_capture = lambda *a, **k: []
F.clear_stale_session = lambda *a, **k: F.BLOCKED
try:
    F.capture(Path("x"), "wwm.exe", 1.0)
except F.PresentMonError as exc:
    assert "administrator" in str(exc), exc
    assert "logman stop PresentMon -ets" in str(exc), exc
else:
    raise AssertionError("a blocked session was retried into instead of reported")
assert len(attempts) == 1, attempts
print("probe ->", "one retry when cleared, an administrator message when blocked")

# 8. A replacement session clears before it records, and keeps the outcome.
order = []


class FakeProc:
    pid = 1

    def __init__(self):
        self.stdout = io.BytesIO(b"")


F.clear_stale_session = lambda exe=None, *a, **k: (order.append("clear"), F.CLEARED)[1]
F.subprocess.Popen = lambda *a, **k: (order.append("popen"), FakeProc())[1]
F._hide_capture_window = lambda *a, **k: None

session = F.LiveCapture(Path("x"), None, 5.0, clear_first=True)
assert order == ["clear", "popen"], order
assert session.cleared == F.CLEARED, session.cleared
order.clear()
session = F.LiveCapture(Path("x"), None, 5.0)
assert order == ["popen"], ("a fresh session cleared one for no reason", order)
assert session.cleared == F.NO_SESSION, session.cleared
F.subprocess.Popen, F._hide_capture_window = REAL_POPEN, REAL_HIDE
print("replacement session -> clears first only when asked")


# 9. The loop asks for that on a blind restart, and says what to do when the
#    session blocks the replacement.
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


def run_blind(cleared):
    made = []

    class SilentSession:
        def __init__(self, *a, **k):
            made.append(k)
            self.cleared = cleared if k.get("clear_first") else F.NO_SESSION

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
    return made, notes


made, notes = run_blind(F.CLEARED)
assert len(made) >= 2, "the silent session was never replaced"
assert "clear_first" not in made[0], made[0]
assert made[-1].get("clear_first") is True, ("the replacement did not clear", made)
assert any("capture restarted" in (n or "") for n in notes), notes[-3:]
assert not any("administrator" in (n or "") for n in notes), notes

made, notes = run_blind(F.BLOCKED)
blocked = [n for n in notes if "administrator" in (n or "")]
assert blocked, ("a blocked session was not reported to the player", notes[-3:])
print("loop ->", blocked[0][:110])

print("all stale-session checks passed")
