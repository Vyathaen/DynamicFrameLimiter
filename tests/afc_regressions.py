"""The eight faults of 2026-12-07, one check each where the log could settle it.

That session is the reason these exist: a cap that could not leave 57 FPS, a
panel rate that did not move it, a Stop button that restarted the start, a cap
the driver dropped mid-game (and the one rewrite this loop allows per episode
was spent), a window that opened at the top left of the desktop every launch,
and a log box that kept six lines and could not be scrolled.

No driver, no capture, no game: the objects are built here. The two window
checks need a Tk root, which the smoke suite already opens.
"""
from __future__ import annotations

import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine, gui  # noqa: E402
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
    """An AMD cap whose range is the card's own 30-300."""

    def __init__(self, enabled=True):
        self.writes: list[int] = []
        self.min_limit, self.max_limit, self.step = 30, 300, 1
        self.gpu_name = "AMD Radeon RX 7900 XTX"
        self.write_took_anti_lag = False
        self.enabled = enabled

    def state(self):
        return ChillState(self.enabled, 100, 100)

    def apply_cap(self, target):
        self.writes.append(target)
        return target

    def read_power(self):
        return None

    def read_usage(self):
        return 50.0


def prepared(cfg: AdaptiveConfig, cap: Cap, fps: float = 120.0):
    engine.frametimes.window_stats = lambda rows, measure=True: types.SimpleNamespace(
        fps=fps, busy_pct=50.0)
    loop = engine.FrameLoop(cap, AdaptiveController(cfg, cfg.max_cap),
                            window=1.0, process="game.exe")
    loop.prepare()
    return loop


# -- 1. the game's own display sets the ceiling, in both directions ---------
# The 19:18 wwm session: the window's settings pass had already cut the top to
# 57 from a 60 Hz panel box, prepare found the game's real 144 Hz display, and
# resolve_display only ever lowers - so the whole run could not pass 57 while
# its own log header said 144.
boxed = AdaptiveConfig(display_hz=60.0)
boxed.max_cap = 57
cap = Cap()
loop = prepared(boxed, cap)
check("a stale 60 Hz ceiling does not survive the game's real 144 Hz display",
      loop.controller.cfg.max_cap == 138, str(loop.controller.cfg.max_cap))
check("...and the loop may climb again", loop.controller._clamp(200) == 138,
      str(loop.controller._clamp(200)))

# A panel the game really is on still bounds it the other way.
engine.display.game_refresh_hz = lambda process: 60.0
slow = AdaptiveConfig(display_hz=144.0)
slow.max_cap = 1000
loop = prepared(slow, Cap())
check("a 60 Hz display gives the run its own rate, not 57",
      loop.controller.cfg.max_cap == 60 and loop.controller._clamp(300) == 60,
      f"{loop.controller.cfg.max_cap} {loop.controller._clamp(300)}")
engine.display.game_refresh_hz = lambda process: 144.0

# At 60 Hz the 4% margin is three frames, and such a screen is usually driven at
# 60 by the game's own lock or by vertical sync. A limit of 57 held a game below
# the rate it already held and made the panel show one frame twice, which is the
# one rule a 60 FPS lock must never see broken.
slow_cfg = AdaptiveConfig(display_hz=60.0)
check("a 60 Hz panel's ceiling is 60", slow_cfg.display_cap() == 60,
      slow_cfg.display_cap())
check("a 59.94 Hz panel's ceiling is 59",
      AdaptiveConfig(display_hz=59.94).display_cap() == 59,
      AdaptiveConfig(display_hz=59.94).display_cap())
slow_ctl = AdaptiveController(slow_cfg, 57, now=0.0)
check("a 60 FPS lock on a 60 Hz screen opens at 60, not under it",
      slow_ctl.seed_cap(60.0, busy=42.0) == 60
      and slow_ctl.seed_cap(60.0, busy=88.0) == 60,
      f"{slow_ctl.seed_cap(60.0, busy=42.0)} {slow_ctl.seed_cap(60.0, busy=88.0)}")
check("a card-bound 45 FPS scene still seeds into the band",
      slow_ctl.seed_cap(45.0, busy=97.0) == 41,
      slow_ctl.seed_cap(45.0, busy=97.0))
check("...and the band may not climb over it", slow_ctl._clamp(300) == 60,
      slow_ctl._clamp(300))
check("a 75 Hz panel keeps the margin",
      AdaptiveConfig(display_hz=75.0).display_cap() == 72,
      AdaptiveConfig(display_hz=75.0).display_cap())
check("60 typed and 60 read give the same ceiling",
      AdaptiveConfig(display_hz=60.0,
                     display_override=True).display_cap()
      == AdaptiveConfig(display_hz=60.0).display_cap() == 60,
      AdaptiveConfig(display_hz=60.0,
                     display_override=True).display_cap())

# A rate the player typed is not a stale reading: it wins over the game's own
# 144 Hz display, which is how a 60 FPS limit is tried on a 144 Hz panel.
typed = AdaptiveConfig(display_hz=60.0, display_override=True)
typed.max_cap = 1000
loop = prepared(typed, Cap())
check("a typed 60 Hz holds on a 144 Hz panel",
      loop.controller.cfg.max_cap == 60 and loop.controller._clamp(300) == 60,
      f"{loop.controller.cfg.max_cap} {loop.controller._clamp(300)}")
check("...and the run says whose number it is",
      any("Display Hz box is set to 60 Hz" in note for note in loop.start_notes),
      loop.start_notes)


def boxed_settings(hz: float) -> AdaptiveConfig:
    """What the window hands over when a number is typed in the Display Hz box."""
    cfg = AdaptiveConfig(display_hz=None, display_override=hz > 20.0)
    engine.display.resolve_display(cfg, hz if hz > 20.0 else 0.0)
    ceiling = cfg.display_cap()
    if ceiling is not None:
        cfg.max_cap = min(cfg.max_cap, max(ceiling, cfg.min_cap + cfg.step))
    return cfg


# ...and it reaches a run that is already going, without a stop and start: the
# band is fitted to the new ceiling from the next window.
live = prepared(AdaptiveConfig(display_hz=144.0), Cap())
live.applied = live.controller.cap
live.request_config(boxed_settings(60.0))
live._adopt_config()
check("a typed rate reaches the cap of a run in progress",
      live.controller.cfg.display_hz == 60.0 and live.controller.cap <= 60,
      f"{live.controller.cfg.display_hz} {live.controller.cap}")
check("...and the band may not climb over it",
      live.controller._clamp(300) == 60, str(live.controller._clamp(300)))

# -- 2. a ceiling lowered in the background reaches the cap it comes back to -
# "Lowering Display Hz does not lower the cap": while the game was behind
# another window the cap in force was 30, so the new ceiling moved the loop's
# number and not the one the foreground got back.
cfg = AdaptiveConfig(display_hz=144.0)
cfg.max_cap = 138
cap = Cap()
loop = prepared(cfg, cap)
loop.applied = 121
loop._foreground_cap = 121
loop._background = True
lowered = AdaptiveConfig(display_hz=100.0)
engine.display.resolve_display(lowered, None)
lowered.max_cap = 96
writes_before = len(cap.writes)
loop.request_config(lowered)          # what the window does on a committed edit
loop._adopt_config()                 # the loop thread takes it
check("a lower panel rate is not written while the game is behind the desktop",
      len(cap.writes) == writes_before and loop._foreground_cap == 96,
      f"{cap.writes[writes_before:]} {loop._foreground_cap}")
loop._resume_foreground()
check("...and the game gets the lower cap back, not the old one",
      cap.writes[-1] == 96, str(cap.writes[-1]))

# -- 3. Stop, pressed during the lead-in, stops ----------------------------
# The button said "Stop DFL" and _toggle only looked at self.running,
# which is set when the worker starts: the click took the start branch, cleared
# the stop, rebuilt the controller and pushed the lead-in out again.
app = object.__new__(gui.App)
app.cap = Cap()
app._recording = False
app.running = False
app._starting = True
app._auto_start = True
stopped = []
app._request_stop = lambda: stopped.append(True)
app._settings = lambda: (_ for _ in ()).throw(AssertionError("started a run"))
app._toggle()
check("a click during the lead-in stops rather than starting again",
      stopped == [True], str(stopped))

# -- 9. waiting for a game is a state the button can stop ------------------
# Started at launch, no game in front: the cap is held at the ceiling and a
# retry is booked, but the button said "Start DFL", so a click began a
# second attempt instead of ending the wait (2026-12-08).
app = object.__new__(gui.App)
app.cap = Cap()
app._recording = False
app.running = False
app._starting = False
app._auto_start = True
app._auto_retry_pending = True
stopped = []
app._request_stop = lambda: stopped.append(True)
app._settings = lambda: (_ for _ in ()).throw(AssertionError("started a run"))
app._toggle()
check("a click while waiting for a game stops the wait",
      stopped == [True], str(stopped))

app = object.__new__(gui.App)
app.running = False
app._starting = False
app._auto_start = True
app._auto_retry_pending = True
app._retry_after = "after#7"
cancelled, restored, labels = [], [], []
app.after_cancel = lambda token: cancelled.append(token)
app._restore_now = lambda: restored.append(True)
app._set_busy = lambda busy: None
app.status_var = types.SimpleNamespace(set=lambda text: None)
app._log_line = lambda text: None
app.toggle_button = types.SimpleNamespace(
    configure=lambda **options: labels.append(options.get("text")))
app._request_stop()
check("stopping the wait cancels the booked attempt",
      cancelled == ["after#7"], str(cancelled))
check("...and gives the driver settings back", restored == [True], str(restored))
check("...the button offers a start again",
      labels[-1] == "Start DFL", str(labels))
check("...and nothing is left waiting",
      not app._auto_retry_pending and not app._auto_start)

app = object.__new__(gui.App)
app.running = False
app._starting = False
app._worker = None
app._loop = None
app._update_ceiling = lambda: None
app._set_busy = lambda busy: None
app._pending_restore = False
app._auto_retry_pending = True
app._closing = False
app._record_pending = None
app._tray = None
app._log_line = lambda text: None
labels = []
app.toggle_button = types.SimpleNamespace(
    configure=lambda **options: labels.append(options.get("text")))
app._finish_run()
check("a failed attempt with a retry booked leaves the button at Stop",
      labels[-1] == "Stop DFL", str(labels))

# -- 4/5. a cap the driver drops again is written again --------------------
# One rewrite per episode assumed the driver lost it once. A game that loses it
# again later ran free for the rest of the session with nothing in the log.
cap = Cap(enabled=True)
cfg = AdaptiveConfig(display_hz=144.0)
cfg.max_cap = 138
loop = prepared(cfg, cap)
loop.applied = 90
notes = []
for _ in range(engine.OVER_CAP_SUSTAINED + 1):
    notes.append(loop._note_over_cap("", True, present_ms=7.0))
first = [n for n in notes if "not in force" in n]
check("a sustained episode is written once", len(first) == 1,
      f"{len(first)} of {len(notes)}")
writes_after_first = len(cap.writes)
for _ in range(engine.OVER_CAP_SUSTAINED + 2):
    notes = [loop._note_over_cap("", True, present_ms=7.0)]
check("...and not again inside the cooldown",
      len(cap.writes) == writes_after_first, str(cap.writes[writes_after_first:]))
loop._escalated_at = time.monotonic() - engine.ESCALATE_AGAIN_S - 1.0
again = [loop._note_over_cap("", True, present_ms=7.0)
         for _ in range(engine.OVER_CAP_SUSTAINED + 1)]
check("...but it is tried again once the cooldown has passed",
      any("not in force" in n for n in again), str(again[-1])[:120])
check("...and the write went out", len(cap.writes) > writes_after_first,
      str(cap.writes[-3:]))

# A window back under the cap starts a fresh episode at once.
loop._note_over_cap("", False)
loop._escalated_at = 0.0
fresh = [loop._note_over_cap("", True, present_ms=7.0)
         for _ in range(engine.OVER_CAP_SUSTAINED + 1)]
check("a fresh episode is answered without waiting for the cooldown",
      any("not in force" in n for n in fresh), str(fresh[-1])[:100])

# -- 6. the window remembers where it was ---------------------------------
saved = object.__new__(gui.App)
saved.winfo_screenwidth = lambda: 1920
saved.winfo_screenheight = lambda: 1080
saved.prefs = types.SimpleNamespace(data={"global": {"window": "700x900+310+120"}})
check("a place on the desktop is given back", saved._recall_geometry() == "700x900+310+120",
      str(saved._recall_geometry()))

saved.prefs.data["global"]["window"] = "700x900-1600+120"
check("a second monitor at a negative coordinate is kept",
      saved._recall_geometry() == "700x900-1600+120", str(saved._recall_geometry()))

saved.prefs.data["global"]["window"] = "700x900+9000+120"
check("a place no screen can hold is dropped", saved._recall_geometry() is None,
      str(saved._recall_geometry()))

saved.prefs.data["global"]["window"] = "120x80+10+10"
check("a window too small to use is dropped", saved._recall_geometry() is None,
      str(saved._recall_geometry()))

saved.prefs.data["global"]["window"] = ""
check("a fresh install has no place to go back to",
      saved._recall_geometry() is None)

# -- 7. the log keeps what it is given, and scrolls ------------------------
import tkinter as tk  # noqa: E402 - only this check needs a display

root = tk.Tk()
root.withdraw()
text = tk.Text(root, height=6, wrap="word")
text.tag_configure("stamp")
text.tag_configure("note")
logged = object.__new__(gui.App)
logged._log = []
logged.log_text = text
for index in range(20):
    logged._log_line(f"line {index}")
check("every line reaches the box, not just the last few",
      len(logged._log) == 20 and "line 0" in text.get("1.0", "end"),
      str(len(logged._log)))
check("...and the buffer is sized for a session", gui.LOG_KEEP >= 200,
      str(gui.LOG_KEEP))
text.yview_moveto(0.0)
before = text.yview()[0]
logged._log_line("while scrolled back")
check("a line arriving while the log is scrolled back does not jump it",
      text.yview()[0] == before, f"{before} -> {text.yview()[0]}")
text.destroy()

# The line count is the box's requested height, and the box stretches: the
# widget is packed with expand, so a taller window shows more of what it keeps.
check("the log box asks for a few lines and grows with the window",
      gui.LOG_LINES <= 8, str(gui.LOG_LINES))
root.destroy()

# -- 10. the footer wraps, and the scrollbar belongs to the log -----------
# A status is one long sentence - a PresentMon failure names its remedy in the
# same line - and a label with no wrap width clipped the part that said what to
# do. The scrollbar beside the log was a classic Tk bar, painted in Windows'
# colours with arrow buttons brighter than anything else in the window.
from tkinter import ttk  # noqa: E402 - only this check needs one


class FakeLabel:
    """The two label calls the wrap uses, keeping the option it sets."""

    def __init__(self):
        self.options = {"wraplength": 0}

    def cget(self, name):
        return self.options[name]

    def configure(self, **options):
        self.options.update(options)


app = object.__new__(gui.App)
label = FakeLabel()
app.status_label = label
app._fit_status(types.SimpleNamespace(width=900))
app._fit_status(types.SimpleNamespace(width=900))
check("a long status wraps to the panel instead of running off it",
      label.options["wraplength"] == 842, label.options["wraplength"])

root = tk.Tk()
root.withdraw()
style = gui._apply_dark(root)
trough = str(style.lookup("Dark.Vertical.TScrollbar", "troughcolor"))
bar = ttk.Scrollbar(root, orient="vertical", style="Dark.Vertical.TScrollbar")
check("the log's scrollbar is filled with the log's own colour",
      trough.lower() == gui.DARK_LOG.lower(), trough)
check("...and is drawn by the theme, not by Windows",
      isinstance(bar, ttk.Scrollbar)
      and str(bar.cget("style")) == "Dark.Vertical.TScrollbar")
# Tk disables a scrollbar whose content fits, and clam's disabled thumb was
# drawn in its own light grey - the log's bar turned white as soon as its lines
# fitted and went back to the theme as soon as they did not (2026-12-08).
bar.set(0.0, 1.0)
root.update_idletasks()
idle = str(style.lookup("Dark.Vertical.TScrollbar", "background", bar.state()))
check("a bar with nothing to scroll keeps the thumb's colour",
      "disabled" in bar.state() and idle.lower() == gui.DARK_BORDER.lower(),
      f"{bar.state()} {idle}")
bar.destroy()
root.destroy()

# -- 11. the memory note says when the window grew ------------------------
# A report of "it grew to 150 MB after a few hours" had no line to point at, so
# the window writes one each time its own figure climbs a step. Only that: the
# first look records where it started, and nothing is written for a window that
# stays where it was.
watch = object.__new__(gui.App)
said: list[str] = []
watch._log_line = said.append
watch._memory_mark = None
real_memory = gui._own_memory_mb
try:
    gui._own_memory_mb = lambda: 80.0
    watch._watch_memory()
    check("the first look only records where the window started",
          not said and watch._memory_mark == 80.0, f"{said} {watch._memory_mark}")
    gui._own_memory_mb = lambda: 145.0
    watch._watch_memory()
    check("a step past the start is said once",
          len(said) == 1 and "145 MB" in said[0], said)
    watch._watch_memory()
    check("...and not again until the next step", len(said) == 1, said)
    gui._own_memory_mb = lambda: None
    watch._watch_memory()
    check("a figure that cannot be read says nothing", len(said) == 1, said)
finally:
    gui._own_memory_mb = real_memory
check("the window reads a real figure for itself",
      (gui._own_memory_mb() or 0) > 1.0, str(gui._own_memory_mb()))

# -- a raise that bought frames is not a raise that bought nothing ----------
# 2026-12-11, Wardogs: the loop probed 91 -> 102, the game delivered 98.8 FPS
# and the 97%-of-the-new-cap test called that nothing. The cap went back to 91,
# the hint then held it there, and busy sat at 73% for the next 14 minutes.
def settled(from_cap: int, raised_to: int, fps: float) -> AdaptiveController:
    cfg = AdaptiveConfig(display_hz=144.0)
    cfg.vsync = False
    cfg.max_cap = 138
    ctrl = AdaptiveController(cfg, cfg.min_cap, now=0.0)
    ctrl.cap = raised_to
    ctrl._probe = (from_cap, raised_to)
    ctrl.update(None, fps, now=1.0, busy=100.0 * fps / 125.0)
    return ctrl

kept = settled(91, 102, 98.8)
check("a probe that delivered eight of its eleven frames is kept",
      kept.cap == 102 and kept._ceiling_hint is None,
      f"cap={kept.cap} hint={kept._ceiling_hint}")

fell = settled(60, 63, 59.1)
check("...and one that delivered none goes back, with the hint",
      fell.cap == 60 and fell._ceiling_hint == 60,
      f"cap={fell.cap} hint={fell._ceiling_hint}")

# -- a ceiling hint does not outlive the scene it was measured on ------------
# 2026-12-11, PoE2: a graphics setting change reloaded the renderer, the rate
# collapsed, the tripwire cut 71 -> 60, and the raise that followed was judged
# on the window that straddled the reload. The hint was set at the old cap (60)
# and could only clear at 61.2 FPS, which a cap of 60 never allows: the rest of
# the run sat at 60 with the card 40 points idle.
climbed = settled(60, 74, 67.1)
check("a failed raise keeps what it did deliver as the ceiling",
      climbed.cap == 60 and climbed._ceiling_hint == 67,
      f"cap={climbed.cap} hint={climbed._ceiling_hint}")

seen: list[tuple[float, int]] = []
for second in range(2, 45):
    # A scene the card could run at 100 FPS, held at the cap instead.
    moved = climbed.update(None, min(99.0, float(climbed.cap)),
                            now=float(second), busy=min(93.0, float(climbed.cap)),
                            spread=0.4)
    if moved is not None:
        seen.append((float(second), moved))
check("a lighter scene is not held at 60 by the old hint",
      climbed.cap > 70, f"cap={climbed.cap} after {len(seen)} moves {seen[:6]}")
check("...and the loop tries again within a few seconds",
      bool(seen) and seen[0][0] <= 25.0, str(seen[:6]))

# A game that really cannot beat 60 is still asked rarely, not every window.
locked = settled(60, 74, 67.1)
locked._ceiling_hint = 60  # the lock case: the raise delivered nothing
locked._ceiling_hint_wait = 12.0
network: list[tuple[float, int]] = []
for second in range(2, 305):
    moved = locked.update(None, 60.0, now=float(second), busy=60.6, spread=0.4)
    if moved is not None:
        network.append((float(second), moved))
check("a game locked at 60 is probed rarely, not every window",
      len(network) <= 10, f"{len(network)} moves in 5 minutes: {network[:8]}")
check("...and it is not left above its own rate",
      locked.cap in (60, 61), f"cap={locked.cap}")

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all checks passed")
