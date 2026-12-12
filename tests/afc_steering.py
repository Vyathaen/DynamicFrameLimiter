"""The ceiling's margin, the step size, and the panel-bound state.

Three rules that came out of asking what the loop knows about the screen:

* the margin is a share of the frame, raised to a floor in milliseconds so a
  fast panel's gap does not shrink under the jitter it has to clear;
* a step is half the band in frames, because the band is five busy points and a
  busy point is a bigger frame rate at a higher cap;
* a card far faster than the panel puts the band out of reach, so the loop says
  so once and holds the ceiling instead of probing for headroom it cannot use.

Run on its own: ./.venv/Scripts/python.exe tests/afc_steering.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dfl import adlx_chill, engine, frametimes  # noqa: E402
from dfl.controller import AdaptiveConfig, AdaptiveController  # noqa: E402

ok = 0
fail = 0


def check(name: str, condition: object, detail: object = "") -> None:
    global ok, fail
    if condition:
        ok += 1
        print(f"PASS {name}" + (f"  {detail}" if detail != "" else ""))
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


# -- 1. the margin: a share of the frame, floored in milliseconds ------------
# 4% is the share; 0.25 ms is the floor; 6% is the most one frame may give up,
# or a 480 Hz panel would lose the rate it was bought for.
expectations = {
    60.0: 60,     # no margin at all: the whole rate
    59.94: 59,
    75.0: 72,     # 4% still wins here
    144.0: 138,
    165.0: 158,
    240.0: 226,   # 4% of a 4.17 ms frame is 0.17 ms, under the floor
    360.0: 339,
    480.0: 452,   # the floor would ask for 428; the 6% ceiling stops it
}
for hz, wanted in expectations.items():
    got = AdaptiveConfig(display_hz=hz).display_cap()
    check(f"a {hz:g} Hz screen caps at {wanted}", got == wanted, got)

check("60 typed is 60 read",
      AdaptiveConfig(display_hz=60.0, display_override=True).display_cap()
      == AdaptiveConfig(display_hz=60.0).display_cap() == 60,
      AdaptiveConfig(display_hz=60.0, display_override=True).display_cap())
from dfl import display  # noqa: E402

check("the display helper gives 60 on a 60 Hz screen, not 57",
      display.ceiling_fps(60.0) == AdaptiveConfig(display_hz=60.0).display_cap()
      == 60, display.ceiling_fps(60.0))
check("...and still 138 on a 144 Hz one",
      display.ceiling_fps(144.0) == 138, display.ceiling_fps(144.0))
check("144 typed is 144 read",
      AdaptiveConfig(display_hz=144.0, display_override=True).display_cap()
      == AdaptiveConfig(display_hz=144.0).display_cap() == 138,
      AdaptiveConfig(display_hz=144.0, display_override=True).display_cap())

# -- 2. the step is half the band, in frames ---------------------------------
cfg = AdaptiveConfig()
ctl = AdaptiveController(cfg, 300, now=0.0)
steps = {cap: ctl.step_for(cap) for cap in (30, 60, 138, 230, 480)}
check("the step grows with the cap, and never shrinks under two",
      steps == {30: 2, 60: 2, 138: 3, 230: 6, 480: 12}, steps)

# A window exactly at the high edge with the cap binding asks for a step of
# about 2.6% of the cap, which is the band-scaled step at 300 (7.5 -> 8).
new = ctl.update(94.0, 300.0, now=5.0, busy=94.0)
check("at a 300 cap a step down is eight frames, not two", new == 292, new)

slow = AdaptiveController(AdaptiveConfig(), 60, now=0.0)
moved = slow.update(94.0, 60.0, now=5.0, busy=94.0)
check("at a 60 cap it is still two", moved == 58, moved)

# -- a limit that holds every frame is not a full card -----------------------
# 2026-12-12, PoE2: the limit held every frame inside Present(), the GPU busy
# figure read 100% at every cap, and the loop cut 106 -> 30 in forty seconds
# while the card drew 150 W of the 463 it drew unpinned.
held_cfg = AdaptiveConfig(display_hz=144.0)
held_cfg.max_cap = 138
ctl = AdaptiveController(held_cfg, 106, now=0.0)
moved = None
for step in range(1, 21):
    moved = ctl.update(100.0, 106.0, now=float(step) * 4.0, busy=100.0, held=1.0)
check("a window the limit holds leaves the cap where it is",
      moved is None and ctl.cap == 106, f"{moved} {ctl.cap}")
check("...and the hold is reported", ctl.limit_hold is True, ctl.limit_hold)

# The same busy with the frames presented freely is the card itself.
free_ctl = AdaptiveController(AdaptiveConfig(display_hz=144.0), 106, now=0.0)
moved = None
for step in range(1, 11):
    moved = free_ctl.update(100.0, 103.0, now=float(step) * 4.0, busy=100.0,
                            held=0.05)
check("a freely presented pinned window still steps down",
      moved is not None and moved < 106, f"{moved} {free_ctl.cap}")
check("...and no hold is reported", free_ctl.limit_hold is False,
      free_ctl.limit_hold)

# -- 3. the card far faster than the panel -----------------------------------
cfg = AdaptiveConfig(display_hz=144.0)
cfg.max_cap = 138
ctl = AdaptiveController(cfg, 138, now=0.0)
moved = ctl.update(55.0, 138.0, now=5.0, busy=55.0)
check("a card at 55% busy under the ceiling is panel-bound",
      ctl.panel_bound is True, ctl.panel_bound)
check("...and its rate with the whole frame is the card's own",
      round(ctl.last_natural or 0) == 251, ctl.last_natural)
check("...and the ceiling is held rather than probed",
      moved is None and ctl.cap == 138, f"{moved} {ctl.cap}")

# A heavier scene is still the loop's to answer.
moved = ctl.update(97.0, 120.0, now=9.0, busy=97.0)
check("a card-bound window clears the state", ctl.panel_bound is False,
      ctl.panel_bound)
check("...and steps the cap down as before", moved is not None and moved < 138,
      moved)


class NoteLoop(engine.FrameLoop):
    """Just the parts the note reads, so no driver or capture is needed."""

    def __init__(self, controller: AdaptiveController, ceiling: int) -> None:
        self._panel_bound_said = False
        self.controller = controller
        self.display_cap = ceiling


bound = AdaptiveController(cfg, 138, now=0.0)
bound.update(55.0, 138.0, now=5.0, busy=55.0)
loop = NoteLoop(bound, 138)
said = loop._note_panel_bound(138.0, 55.0)
check("the window says the screen is the limit",
      "screen is the limit" in said and "251 FPS" in said and "138" in said,
      said)
check("...once, not every window", loop._note_panel_bound(138.0, 55.0) == "",
      loop._note_panel_bound(138.0, 55.0))

# The 2026-12-11 60 Hz run: the sentence fired on the desktop at startup, with
# the card at 1.8% busy, and said the scene could run 3418 FPS. A once-per-run
# sentence spent there left the gameplay without it.
idle = AdaptiveController(AdaptiveConfig(display_hz=60.0), 60, now=0.0)
idle.update(1.8, 60.0, now=5.0, busy=1.8)
check("a desktop at 1.8% busy is panel-bound", idle.panel_bound is True,
      idle.panel_bound)
check("...but says nothing: the card did no work",
      NoteLoop(idle, 60)._note_panel_bound(60.0, 1.8) == "",
      NoteLoop(idle, 60)._note_panel_bound(60.0, 1.8))
# ...and the sentence is still available for the game that follows.
check("...and the run can still say it once gameplay is held at the screen",
      "screen is the limit" in NoteLoop(idle, 60)._note_panel_bound(60.0, 42.0),
      NoteLoop(idle, 60)._note_panel_bound(60.0, 42.0))

# A menu presents far above the limit; it is not a scene the screen holds.
menu = AdaptiveController(AdaptiveConfig(display_hz=60.0), 60, now=0.0)
menu.update(92.4, 279.0, now=5.0, busy=92.4)
check("a menu above the frame limit is panel-bound", menu.panel_bound is True,
      menu.panel_bound)
check("...but says nothing about the scene",
      NoteLoop(menu, 60)._note_panel_bound(279.0, 92.4) == "",
      NoteLoop(menu, 60)._note_panel_bound(279.0, 92.4))

free = AdaptiveController(AdaptiveConfig(display_hz=144.0), 100, now=0.0)
free.update(91.0, 100.0, now=5.0, busy=91.0)
check("a card that is the limit is not called panel-bound",
      free.panel_bound is False, free.panel_bound)
check("...and says nothing", NoteLoop(free, 138)._note_panel_bound(138.0, 91.0) == "",
      NoteLoop(free, 138)._note_panel_bound(138.0, 91.0))

# -- 4. vsync decides what a slow screen's ceiling means ---------------------
# 2026-12-11, asked by a player on a 60 Hz screen: with vsync on, a limit
# under the screen shows some pictures twice and is a stutter, so the loop must
# stay out. With vsync off the screen is no ceiling: frames above 60 are not
# shown, but the newest one is the lowest delay, so the loop climbs and only
# keeps the card out of the pinned state.
rows = [{"SyncInterval": "1"} for _ in range(40)]
check("a window that waited for the screen reads as vsync on",
      frametimes.vsync_on(rows) is True, frametimes.vsync_on(rows))
rows = [{"SyncInterval": "0"} for _ in range(40)]
check("a window that did not reads as vsync off",
      frametimes.vsync_on(rows) is False, frametimes.vsync_on(rows))
rows = [{"SyncInterval": "NA"} for _ in range(40)]
check("no reading is None, not a guess",
      frametimes.vsync_on(rows) is None, frametimes.vsync_on(rows))

on = AdaptiveConfig(display_hz=60.0, vsync=True)
check("vsync on a 60 Hz screen keeps its own rate as the ceiling",
      on.display_cap() == 60, on.display_cap())
ctl = AdaptiveController(on, 60, now=0.0)
for step in range(1, 21):
    ctl.update(99.0, 55.0, now=float(step), busy=99.0, spread=1.0, vsync=True)
check("vsync on: a pinned window does not step under the screen's rate",
      ctl.cap == 60, ctl.cap)
check("...and the loop reports the hold", ctl.vsync_hold is True,
      ctl.vsync_hold)

# A cap left below the screen by an earlier run comes back to it.
low = AdaptiveConfig(display_hz=60.0, vsync=True)
ctl = AdaptiveController(low, 51, now=0.0)
moved = ctl.update(94.0, 51.0, now=5.0, busy=94.0, spread=1.0, vsync=True)
check("vsync on: a cap under the screen comes back up to it",
      moved == 60 and ctl.cap == 60, f"{moved} {ctl.cap}")

# A fast screen is still the loop's to steer with vsync on.
fast = AdaptiveConfig(display_hz=144.0, vsync=True)
ctl = AdaptiveController(fast, 138, now=0.0)
moved = ctl.update(99.0, 130.0, now=5.0, busy=99.0, spread=1.0, vsync=True)
check("vsync on a 144 Hz screen is still the loop's to steer",
      moved is not None and moved < 138, moved)

# Case 1 hands the limit back to the driver: the screen holds the rate, so
# there is no cap to bring back up and none to write.
ctl = AdaptiveController(on, 60, now=0.0)
ctl.released = True
moved = ctl.update(99.0, 55.0, now=5.0, busy=99.0, spread=1.0, vsync=True)
check("a released run writes nothing, not even back at the screen",
      moved is None, moved)
loop = object.__new__(engine.FrameLoop)
loop._vsync_hold = True
check("a released run does not arm the background cap either",
      loop._background_cap(None) == (None, ""), loop._background_cap(None))

# The decision moves the driver cap, so it needs two windows and holds through
# a window with no reading. One flip per window is a stutter every second.
from types import SimpleNamespace  # noqa: E402


def flips(readings: list) -> list[bool]:
    loop = object.__new__(engine.FrameLoop)
    loop.controller = SimpleNamespace(cfg=AdaptiveConfig(display_hz=60.0,
                                                        vrr=False))
    loop._vsync_only = False
    loop._release_flip = 0
    answers = []
    for read in readings:
        # The loop stores the answer as the state for the next window; without
        # that, every call starts from "not released" and nothing can hold.
        loop._vsync_only = loop._wants_release(read)
        answers.append(loop._vsync_only)
    return answers


check("one vsync window is not enough to hand the limit back",
      flips([True]) == [False], flips([True]))
check("...two in a row are", flips([True, True]) == [False, True],
      flips([True, True]))
check("a window with no reading keeps the state",
      flips([True, True, None, None]) == [False, True, True, True],
      flips([True, True, None, None]))
check("one vsync-off window does not take it up again",
      flips([True, True, False]) == [False, True, True],
      flips([True, True, False]))
check("...two do",
      flips([True, True, False, False]) == [False, True, True, False],
      flips([True, True, False, False]))

# A whole run, not just the decision: the window that hands the limit back must
# not end it. On 2026-12-11 it did - the panel went back to "Start DFL" by
# itself in the middle of the game, and the session log stopped with one row and
# no reason. The window steered on a limit that was no longer in the driver.
class _Cap:
    gpu_name = "AMD Radeon XTX"
    min_limit = 30
    max_limit = 300

    def __init__(self) -> None:
        self.chill: int | None = 60
        self.writes: list[int] = []
        self.restored = None

    def apply_cap(self, n):
        self.chill = int(n)
        self.writes.append(int(n))
        return int(n)

    def restore(self, state):
        self.restored = state
        self.chill = None if state is None else state.get("max_fps")

    def state(self):
        return SimpleNamespace(enabled=self.chill is not None,
                               min_fps=self.chill, max_fps=self.chill)

    def read_fps_now(self):
        return 0.0

    def read_power(self):
        return 200.0

    def read_usage(self):
        return 40.0


class _Script:
    """A capture session that hands back the next window of a script."""

    def __init__(self, windows) -> None:
        self.windows = list(windows)
        self.index = 0

    def poll(self):
        return None

    def read_window(self, span, limit):
        window = self.windows[min(self.index, len(self.windows) - 1)]
        self.index += 1
        return [dict(row) for row in window]

    @property
    def columns(self):
        return list(self.windows[0][0].keys())

    def close(self):
        return []


def vsync_rows(vsync=1, frames=30, fps=60.0, busy=45.0):
    """One window of frames a game presents with vsync on, or off."""
    step = 1000.0 / fps
    work = step * busy / 100.0
    return [{"Application": "WardogsClient-Win64-Shipping.exe",
             "SyncInterval": str(vsync),
             "TimeInMs": f"{i * step:.3f}",
             "MsBetweenPresents": f"{step:.4f}",
             "MsBetweenDisplayChange": f"{step:.4f}",
             "MsGPUBusy": f"{work:.4f}",
             "MsUntilDisplayed": f"{work + 1.0:.4f}",
             "MsInPresentAPI": "0.05"} for i in range(frames)]


def case1_run(script, stop_after=5):
    """The 60 Hz, no VRR run, steered for real over a script of windows."""
    engine.frametimes.LiveCapture = lambda *a, **k: _Script(script)
    engine.process_running = lambda name: True
    engine.poll_tripwire = lambda *a, **k: (a[4], False, "")
    engine.foreground_app = lambda: "WardogsClient-Win64-Shipping.exe"
    engine.window_processes = lambda limit=6: ["WardogsClient-Win64-Shipping.exe"]
    engine.foreground_window_info = lambda: ("unrealwindow", True)
    engine.adlx_chill.load_snapshot = lambda: {"enabled": True, "min_fps": 60,
                                               "max_fps": 120}
    cfg = AdaptiveConfig(display_hz=60.0, vrr=False)
    cap = _Cap()
    loop = engine.FrameLoop(cap, AdaptiveController(cfg, 60, now=0.0),
                            window=1.0)
    loop.exe = Path("PresentMon.exe")
    loop.process_name = "WardogsClient-Win64-Shipping.exe"
    loop.applied = 60
    loop.display_cap = cfg.display_cap()
    loop._panel_hz = cfg.display_hz
    loop.memory = None
    events = []
    loop.run(events.append, stop=lambda: len(events) >= stop_after)
    return loop, cap, events


loop, cap, events = case1_run([vsync_rows() for _ in range(6)])
notes = [e.note for e in events]
check("the window that hands the limit back does not end the run",
      len(events) >= 5, len(events))
check("...the player is told, in the words this case uses",
      any("DFL is not adding a limit" in (n or "") for n in notes), notes)
check("...the driver gets the player's own settings back, once",
      cap.restored == {"enabled": True, "min_fps": 60, "max_fps": 120},
      cap.restored)
check("...and no frame limit is written after it",
      all(e.cap is None for e in events[1:]) and cap.writes == [],
      (cap.writes, [e.cap for e in events]))

# Case 2, in the same run: vsync off on that screen is no ceiling, so the band
# opens to the driver's top and the loop climbs above 60. The run narrowed
# max_cap to the screen when it started, and a band still under 60 left the
# limit sitting there for a minute on 2026-12-11 while the game ran at 160.
loop, cap, events = case1_run(
    [vsync_rows() for _ in range(2)]
    + [vsync_rows(vsync=0, fps=160.0, busy=99.0) for _ in range(8)],
    stop_after=8)
check("vsync off on a whole-rate screen opens the band to the driver's top",
      loop.controller.cfg.max_cap == cap.max_limit, loop.controller.cfg.max_cap)
check("...and the loop takes the frame limit up above 60",
      any(e.cap and e.cap > 100 for e in events),
      [e.cap for e in events])
check("...and keeps steering it afterwards",
      events[-1].cap is not None and cap.writes, cap.writes)

# vsync off on a 60 Hz screen: no ceiling, and the loop climbs for lower delay.
off = AdaptiveConfig(display_hz=60.0, vsync=False, vrr=False)
check("vsync off on a 60 Hz screen is no ceiling at all",
      off.display_cap() is None, off.display_cap())
ctl = AdaptiveController(off, 60, now=0.0)
settled = None
for step in range(1, 41):
    fps = min(float(ctl.cap), 140.0)
    busy = min(100.0, 100.0 * fps / 140.0)
    ctl.update(busy, fps, now=float(step), busy=busy, spread=1.0, vsync=False)
    settled = busy
check("vsync off: the loop climbs past the screen's 60", ctl.cap > 60, ctl.cap)
check("...and stops the card short of pinned instead of at 60",
      settled is not None and settled < 95.0, settled)
check("...and says nothing about holding", ctl.vsync_hold is False,
      ctl.vsync_hold)

# A driver that will not say is not a reason to free the ceiling.
unknown = AdaptiveConfig(display_hz=60.0, vsync=False)
check("vsync off with VRR unknown keeps the screen's rate as the ceiling",
      unknown.display_cap() == 60, unknown.display_cap())

# -- 5. VRR overrules both vsync states --------------------------------------
# A screen that follows the frames needs neither the hold nor the free range:
# the usual margin under its refresh rate is what the loop was tuned on.
vrr = AdaptiveConfig(display_hz=60.0, vsync=False, vrr=True)
check("VRR with vsync off on a 60 Hz screen keeps a cap just under it",
      vrr.display_cap() == 57, vrr.display_cap())
vrr = AdaptiveConfig(display_hz=144.0, vsync=False, vrr=True)
check("...and a 144 Hz VRR screen keeps 138", vrr.display_cap() == 138,
      vrr.display_cap())
vrr = AdaptiveConfig(display_hz=60.0, vsync=True, vrr=True)
ctl = AdaptiveController(vrr, 60, now=0.0)
moved = ctl.update(99.0, 55.0, now=5.0, busy=99.0, spread=1.0, vsync=True)
check("VRR: vsync on does not stop the loop from answering a pinned window",
      moved is not None and moved < 60, moved)
check("...and no hold is reported", ctl.vsync_hold is False, ctl.vsync_hold)

# The driver's own answer, shaped like the binding hands it back: a plain
# list of displays, each with a FreeSync interface.
class _FreeSync:
    def __init__(self, enabled: bool, supported: bool = True) -> None:
        self._enabled = enabled
        self._supported = supported

    def IsSupported(self) -> bool:
        return self._supported

    def IsEnabled(self) -> bool:
        return self._enabled if self._supported else None


class _Services:
    def __init__(self, states: list[bool]) -> None:
        self._states = states

    def GetDisplays(self) -> list[object]:
        return [object() for _ in self._states]

    def GetFreeSync(self, display) -> _FreeSync:
        return _FreeSync(self._states.pop(0))


class _System:
    def __init__(self, states: list[bool]) -> None:
        self._services = _Services(states)

    def GetDisplaysServices(self) -> _Services:
        return self._services


def freesync(states: list[bool]) -> bool | None:
    cap = object.__new__(adlx_chill.ChillCap)
    cap._closed = False
    cap._system = _System(states)
    return cap.freesync_on()


# -- 6. a game locked to 60 by its own engine on a 144 Hz VRR screen --------
# There is nothing for DFL to cap: the game already holds 60, so the target
# stays the screen's 138 and the ceiling is held. The loop only steps in when
# the card maxes out and the game falls under its own 60.
lock = AdaptiveConfig(display_hz=144.0, vsync=True, vrr=True)
ctl = AdaptiveController(lock, 138, now=0.0)
held = True
for step in range(1, 16):
    fps = min(float(ctl.cap), 60.0, 140.0)
    busy = min(100.0, 100.0 * fps / 140.0)
    held = held and ctl.update(busy, fps, now=float(step), busy=busy,
                               spread=1.1, vsync=True) is None
check("a 60-locked game at 40% busy leaves the 138 ceiling alone",
      held and ctl.cap == 138, ctl.cap)
check("...and a run opens at the screen's ceiling, not at the lock",
      AdaptiveController(lock, 138, now=0.0).seed_cap(60.0, 40.0) == 138,
      AdaptiveController(lock, 138, now=0.0).seed_cap(60.0, 40.0))
# The card maxes out and the game falls to 55: this is the loop's to answer.
ctl = AdaptiveController(lock, 138, now=0.0)
for step in range(1, 31):
    fps = min(float(ctl.cap), 60.0, 55.0)
    busy = min(100.0, 100.0 * fps / 55.0)
    ctl.update(busy, fps, now=float(step), busy=busy, spread=1.1, vsync=True)
check("a maxed card under the lock is answered below it, not at 60 or 57",
      ctl.cap < 55 and ctl.cap >= 45, ctl.cap)
# VRR, and the game still reaches its own 60 with the card at 95%: the band
# still wins (2026-12-11, the player's own answer). The loop steps under 60 and
# settles in the band instead of leaving the card pinned.
ctl = AdaptiveController(lock, 138, now=0.0)
settled_busy = None
for step in range(1, 31):
    fps = min(float(ctl.cap), 60.0, 63.0)
    busy = min(100.0, 100.0 * fps / 63.0)
    ctl.update(busy, fps, now=float(step), busy=busy, spread=1.1, vsync=True)
    settled_busy = busy
check("VRR: a 60-lock at 95% busy is answered under 60, not held at it",
      ctl.cap < 60, ctl.cap)
check("...and the card is left out of the pinned state",
      settled_busy is not None and settled_busy < 95.0, settled_busy)

check("a display with FreeSync on reads as VRR on", freesync([True]) is True,
      freesync([True]))
check("one with it off reads as VRR off", freesync([False]) is False,
      freesync([False]))


class _Unsupported(_Services):
    """What the driver reported for the M32UC once FreeSync was switched off."""

    def GetFreeSync(self, display) -> _FreeSync:
        return _FreeSync(False, supported=False)


cap = object.__new__(adlx_chill.ChillCap)
cap._closed = False
cap._system = _System([False])
cap._system._services = _Unsupported([False])
check("a display that reports FreeSync unsupported reads as VRR off",
      cap.freesync_on() is False, cap.freesync_on())


def no_displays() -> bool | None:
    class _None(_Services):
        def GetDisplays(self):
            return []

    item = object.__new__(adlx_chill.ChillCap)
    item._closed = False
    item._system = _System([])
    item._system._services = _None([])
    return item.freesync_on()


check("no display listed is unknown, not off", no_displays() is None,
      no_displays())
check("a second display with it on is enough", freesync([False, True]) is True,
      freesync([False, True]))
cap = object.__new__(adlx_chill.ChillCap)
cap._closed = True
cap._system = _System([True])
check("a closed limiter says nothing", cap.freesync_on() is None,
      cap.freesync_on())

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
