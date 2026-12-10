"""The three fixes from the 6 Dec frame trace, offline.

1. A background cap needs the same other application named twice before it
   bites, a single game read hands it back at once, a failed read ("" or
   "unknown") is neutral, and a cap that was handed back is not re-armed inside
   the hold - the 30 <-> 138 flap.
2. A stale-cap re-seed is not repeated at the same rate inside the quiet period,
   and an over-cap episode that lasts is escalated to one rewrite instead of
   reading as a menu for ever.
3. A closed game is waited for GONE_WAIT_S, then the cap is handed back and the
   run stops instead of logging empty windows for hours.

No driver, no capture, no game: every one of them is a stand-in.
"""
from __future__ import annotations

import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine  # noqa: E402
from dfl.controller import AdaptiveConfig, AdaptiveController  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + name
          + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


class FakeCap:
    def __init__(self, start: int = 120) -> None:
        self.value = start
        self.min_limit, self.max_limit = 30, 300
        self.gpu_name = "fake"
        self.writes: list[int] = []

    def apply_cap(self, value: int) -> int:
        self.value = max(self.min_limit, min(self.max_limit, int(value)))
        self.writes.append(self.value)
        return self.value

    def state(self):
        return types.SimpleNamespace(enabled=True, min_fps=30,
                                     max_fps=self.value)

    def read_power(self):
        return None

    def read_usage(self):
        return 40.0


def make_loop(cap: int = 120, background: int | None = 30):
    cfg = AdaptiveConfig(background_fps=background, display_hz=144.0)
    fake = FakeCap(cap)
    loop = engine.FrameLoop(fake, AdaptiveController(cfg, cap), window=1.0)
    loop.process_name = "wardogs.exe"
    loop.display_cap = 138
    loop.applied = cap
    return loop, fake


FRONT = {"name": "brave.exe"}
engine.foreground_app = lambda: FRONT["name"]
engine.process_running = lambda name: True

# -- 1. the bite needs the same application twice --------------------------
loop, fake = make_loop()
bites = []
for name in ("brave.exe", "discord.exe", "brave.exe", "discord.exe",
             "brave.exe", "discord.exe"):
    FRONT["name"] = name
    applied, note = loop._background_cap(loop.applied)
    if note:
        bites.append(note)
check("a foreground that alternates never bites", not bites and not fake.writes,
      f"{bites} {fake.writes}")

loop, fake = make_loop()
FRONT["name"] = "brave.exe"
first = loop._background_cap(loop.applied)
second = loop._background_cap(loop.applied)
check("the same application twice does bite",
      loop._background and second[0] == 30 and fake.writes == [30],
      f"{first} {second} {fake.writes}")

# -- 2. one game read hands it back; the app's own window does not ----------
loop, fake = make_loop()
loop._background = True
loop._background_target = 30
loop._foreground_cap = 120
loop.applied = 30
fake.value = 30
FRONT["name"] = "dynamicframelimiter.exe"
applied, note = loop._background_cap(30)
check("the app's own window keeps the background cap",
      loop._background and applied == 30 and not note, f"{applied} {note}")
FRONT["name"] = "wardogs.exe"
applied, note = loop._background_cap(30)
check("one game read hands the cap back at once",
      not loop._background and applied == 120, f"{applied} {note}")
check("...and the window says which read did it",
      note == "foreground: frame limit -> 120", note)
check("...and hold it there for a while",
      loop._background_hold_until > time.monotonic(),
      str(loop._background_hold_until))

# -- 3. the hold stops the re-arm -----------------------------------------
FRONT["name"] = "brave.exe"
before = list(fake.writes)
for _ in range(3):
    applied, note = loop._background_cap(applied)
check("a handed-back cap is not re-armed inside the hold",
      not loop._background and fake.writes == before, f"{fake.writes} {note}")
loop._background_hold_until = 0.0
for _ in range(2):
    applied, note = loop._background_cap(applied)
check("...and bites again once the hold has passed",
      loop._background and applied == 30, f"{applied} {note}")

# -- 3b. a failed foreground read is neutral, not another application -----
loop, fake = make_loop()
loop._background = True
loop._background_target = 30
loop._foreground_cap = 120
loop.applied = 30
FRONT["name"] = "unknown"
applied, note = loop._background_cap(30)
check("a failed foreground read keeps the background cap",
      loop._background and applied == 30 and not note, f"{applied} {note}")

loop, fake = make_loop()
applied = 120
for _ in range(3):
    FRONT["name"] = "unknown"
    applied, note = loop._background_cap(applied)
check("a failed foreground read never bites",
      not loop._background and not fake.writes, f"{fake.writes} {note}")
check("...and does not count toward a confirmation",
      loop._background_seen == 0, str(loop._background_seen))
check("...and is not the game either",
      not loop._game_in_front() and loop._foreground_owner() == ("app", ""),
      str(loop._foreground_owner()))

# -- 4. a re-seed is not repeated at the same rate ------------------------
loop, fake = make_loop(138)
check("nothing has been re-seeded yet", not loop._reseed_repeats(279.0))
loop._reseeded = (time.monotonic(), 279.0)
check("the same rate a moment later is a repeat", loop._reseed_repeats(281.0))
check("a different rate is not", not loop._reseed_repeats(120.0))
loop._reseeded = (time.monotonic() - engine.RESEED_QUIET_S - 1.0, 279.0)
check("...and the quiet period expires", not loop._reseed_repeats(279.0))

# -- 5. an over-cap episode escalates once, not every window --------------
loop, fake = make_loop(138)
seen = []
for window in range(1, 4):
    seen.append(loop._note_over_cap("", True))
check("a three-window episode still reads as a menu",
      "menu" in seen[2] or "loading" in seen[2], seen[2])
check("...with no write", not fake.writes, str(fake.writes))
for window in range(4, 10):
    seen.append(loop._note_over_cap("", True))
sustained = [note for note in seen if "not in force" in note]
check("a sustained episode says the cap is not in force", bool(sustained), seen[8])
check("...and writes the number exactly once",
      fake.writes == [138], str(fake.writes))
check("...naming the seconds it lasted", "for 8 s" in sustained[0], sustained[0])
check("...without calling it a menu", "menu" not in sustained[0], sustained[0])
check("...and not again on the next windows",
      loop._note_over_cap("", True) == "", "wrote again")
for _ in range(3):
    loop._note_over_cap("", False)
for _ in range(int(engine.OVER_CAP_SUSTAINED)):
    loop._note_over_cap("", True)
check("a new episode escalates again", fake.writes == [138, 138], str(fake.writes))

# -- 5b. frames nothing is holding escalate sooner ------------------------
loop, fake = make_loop(138)
quick = [loop._note_over_cap("", True, 0.05) for _ in range(4)]
check("frames nothing is holding escalate after four windows",
      any("presented above the frame limit" in note and "0.05 ms" in note
          for note in quick), str(quick))
check("...with exactly one write", fake.writes == [138], str(fake.writes))

loop, fake = make_loop(138)
held = [loop._note_over_cap("", True, 5.25) for _ in range(4)]
check("frames the limiter is holding do not escalate early",
      not any("presented above the cap" in note for note in held), str(held))

# -- 6. a background cap the driver never applies is given up on ----------
class ScriptSession:
    """A capture that keeps delivering the game's frames, whatever happens."""

    def __init__(self, *a, **k):
        self.rows = [{"Application": "wardogs.exe", "TimeInMs": str(i),
                      "MsBetweenPresents": "3.6"} for i in range(60)]

    def poll(self):
        return None

    def read_window(self, a, b):
        return self.rows

    @property
    def columns(self):
        return ["Application"]

    def close(self):
        pass


def wide_open(rows, measure=True):
    """The window that produced the failure: 279 FPS, 100% busy, cap 138."""
    return types.SimpleNamespace(fps=279.0, busy_pct=100.0, stalls=0, hitches=0,
                                 median_ms=3.58, p99_ms=4.38, display_ms=14.75,
                                 sensors=None)


engine.frametimes.LiveCapture = ScriptSession
engine.frametimes.window_stats = wide_open
engine.poll_tripwire = lambda *a, **k: (a[4], False, "")
engine.BACKGROUND_HOLD_S = 0.0
FRONT["name"] = "brave.exe"

cap = FakeCap(120)
cfg = AdaptiveConfig(display_hz=144.0, background_fps=30)
loop = engine.FrameLoop(cap, AdaptiveController(cfg, 120), window=1.0)
loop.exe = Path("x")
loop.process_name = "wardogs.exe"
loop.applied = 120
loop.display_cap = 138
events: list = []
loop.run(events.append, stop=lambda: len(events) >= 11)
check("a background cap that never holds is tried three times, then left",
      cap.writes.count(30) == engine.BACKGROUND_GIVE_UP,
      str(cap.writes))
check("...and the feature is off for the rest of the run",
      loop._background_off, str(loop._background_fails))
check("...saying the cap was not applied",
      any("did not hold" in (e.note or "") for e in events)
      or any("not being applied" in (e.note or "") for e in events),
      str([e.note for e in events]))
check("...without the old misread sentence",
      not any("misread" in (e.note or "") for e in events),
      str([e.note for e in events]))

# -- 6b. one window the cap did not hold is not an episode ----------------
# 2026-12-07: two alt-tabs read 68 and 78 FPS against a 30 FPS background cap for
# one window each, the cap was handed back both times, and two seconds of
# background play went uncapped for it. A read that settles hands it back on the
# window after by itself.
cap = FakeCap(30)
loop = engine.FrameLoop(cap, AdaptiveController(cfg, 30), window=1.0)
loop.exe = Path("x")
loop.process_name = "wardogs.exe"
loop.applied = 30
loop.display_cap = 138
loop._background = True
loop._background_target = 30
loop._foreground_cap = 120
events = []
loop.run(events.append, stop=lambda: len(events) >= 1)
check("a single window the background cap did not hold keeps the cap",
      loop._background and cap.value == 30 and not cap.writes, str(cap.writes))
check("...says so without pretending the cap moved",
      "did not hold at 30" in (events[0].note or "")
      and "->" not in (events[0].note or ""), events[0].note)
check("...and is not counted as an episode yet",
      loop._background_fails == 0 and loop._background_miss == 1,
      f"{loop._background_fails} {loop._background_miss}")

# -- 7. a closed game is waited for, then the run stops -------------------
def no_frames(rows, measure=True):
    raise engine.frametimes.PresentMonError("no frames")


engine.frametimes.window_stats = no_frames
engine.process_running = lambda name: False
FRONT["name"] = "explorer.exe"
engine.GONE_WAIT_S = 0.15

cap = FakeCap(30)
loop = engine.FrameLoop(cap, AdaptiveController(cfg, 30), window=1.0)
loop.exe = Path("x")
loop.process_name = "wardogs.exe"
loop.applied = 30
loop.display_cap = 138
events = []
started = time.monotonic()
loop.run(events.append, stop=lambda: False)
elapsed = time.monotonic() - started
last = events[-1]
check("the run stops once the game has been gone long enough",
      elapsed < 5.0, f"{elapsed:.2f} s")
check("...saying so", "closed for" in last.note and "stopping" in last.note,
      last.note)
check("...with the cap handed back", cap.value == 138, str(cap.value))
check("...after waiting, not at once", len(events) >= 2, str(len(events)))

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all checks passed")
