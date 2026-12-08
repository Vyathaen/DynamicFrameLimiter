"""Checks for the power-saving switch and for the graph's header label.

Two reported faults, both offline:

* turning the background cap off left a 30 FPS cap in force, so the game flipped
  between 30 and the adaptive cap (2026-12-06);
* the "144 Hz panel - 6.94 ms budget" label was drawn inside the plot, on top of
  the frame-time trace.

No driver is touched: the cap object, the foreground and the window are all
stand-ins.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import engine, framegraph  # noqa: E402
from dfl.controller import AdaptiveConfig, AdaptiveController  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + name
          + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


class FakeCap:
    """A driver that only remembers what it was told."""

    def __init__(self) -> None:
        self.writes: list[int] = []
        self.min_limit = 30
        self.max_limit = 300
        self.gpu_name = "fake"

    def apply_cap(self, value: int) -> int:
        self.writes.append(value)
        return value

    def state(self):
        return types.SimpleNamespace(
            enabled=bool(self.writes), min_fps=30,
            max_fps=self.writes[-1] if self.writes else None)

    def read_power(self):
        return None

    def read_usage(self):
        return None


def make_loop(background: int | None = 30, cap: int = 120):
    cfg = AdaptiveConfig(background_fps=background, display_hz=144.0)
    fake = FakeCap()
    loop = engine.FrameLoop(fake, AdaptiveController(cfg, cap))
    loop.process_name = "wwm.exe"
    loop.display_cap = 138
    loop.applied = cap
    loop._foreground_cap = None
    loop._background = False
    return loop, fake


engine.foreground_app = lambda: "explorer.exe"      # another window in front
engine.process_running = lambda name: True          # the game is still alive

# -- the switch off reaches a run that is already going --------------------
loop, fake = make_loop()
applied, note = loop._background_cap(120)
check("one window behind another app only counts",
      applied == 120 and not loop._background, f"{applied} {note}")
applied, note = loop._background_cap(120)
check("two windows apply the background cap",
      applied == 30 and loop._background, f"{applied} {note}")
check("the adaptive cap is remembered", loop._foreground_cap == 120,
      str(loop._foreground_cap))

loop.controller.adopt(AdaptiveConfig(background_fps=None, display_hz=144.0))
applied, note = loop._background_cap(30)
loop.applied = applied
check("switching it off hands the cap back", applied == 120, f"{applied} {note}")
check("...and forgets it was in the background", not loop._background,
      str(loop._background))
check("...saying so once", "off" in note and "120" in note, note)
applied, note = loop._background_cap(120)
check("...quietly from the next window on", applied == 120 and note == "",
      f"{applied} {note}")
check("...without writing 30 again", fake.writes.count(30) == 1, str(fake.writes))

# -- off from the start stays off ------------------------------------------
loop, fake = make_loop(background=None)
for _ in range(4):
    applied, note = loop._background_cap(120)
check("off from the start writes nothing", applied == 120 and not fake.writes,
      str(fake.writes))

# -- a resume with no remembered figure gives the ceiling, never a 30 -------
loop, fake = make_loop()
loop._background = True
loop._foreground_cap = None
loop._resume_foreground()
check("a lost figure resumes to the ceiling", loop.applied == 138,
      str(loop.applied))

# -- the window hands the switch to the loop -------------------------------
from dfl.gui import App  # noqa: E402


class Var:
    def __init__(self, value) -> None:
        self.value = value

    def get(self):
        return self.value

    def set(self, value) -> None:
        self.value = value


class Status:
    def __init__(self) -> None:
        self.text = ""

    def set(self, text: str) -> None:
        self.text = text


class FakeLoop:
    def __init__(self) -> None:
        self.cfg = None

    def request_config(self, cfg) -> None:
        self.cfg = cfg


class FakeController:
    def __init__(self) -> None:
        self.cfg = None


def make_app(switch_on: bool, fps: int, running: bool = True):
    app = App.__new__(App)
    app.fields = {"background": Var(str(fps)), "display_hz": Var("144")}
    app.background_on = Var(switch_on)
    app.status_var = Status()
    app.running = running
    app._starting = False
    app._loop = FakeLoop()
    app.controller = FakeController()
    logs: list[str] = []
    app._log_line = logs.append
    app._settings = lambda: AdaptiveConfig(
        background_fps=(fps if app.background_on.get() and fps > 0 else None),
        display_hz=144.0)
    return app, logs


app, logs = make_app(True, 30)
check("the box reads its own number", app._background_fps() == 30,
      str(app._background_fps()))
app.background_on.set(False)
App._push_settings(app, "background")
check("switching it off reaches the running loop",
      app._loop.cfg is not None and app._loop.cfg.background_fps is None,
      str(app._loop.cfg))
check("...and says so where the player looks", "off" in app.status_var.text,
      app.status_var.text)
check("...and in the log", any("off" in line for line in logs), str(logs))

app, logs = make_app(True, 30, running=False)
App._push_settings(app, "background")
check("nothing running: saved for the next start",
      "saved" in app.status_var.text, app.status_var.text)

# -- the panel budget belongs above the plot -------------------------------
import tkinter as tk  # noqa: E402

root = tk.Tk()
root.withdraw()
canvas = tk.Canvas(root, width=900, height=300)
tracks = [framegraph.Track(framegraph.FRAME_TIMES,
                           [(i * 8.0, 7.0 + (i % 7) * 0.5) for i in range(7500)],
                           framegraph.FRAME_COLOR)]
framegraph.draw(canvas, tracks, "60 s", width=900, height=300, refresh_hz=144.0)
texts = []
for item in canvas.find_all():
    if canvas.type(item) == "text":
        texts.append((canvas.itemcget(item, "text"), canvas.bbox(item)))
panels = [entry for entry in texts if "panel" in entry[0]]
check("the panel budget is written once", len(panels) == 1, str(panels))
check("...above the plot, off the trace",
      bool(panels) and panels[0][1][3] <= 36, str(panels))
check("...and the axis still says ms", any(t[0] == "ms" for t in texts),
      str([t[0] for t in texts]))
check("...and the legend is still drawn",
      any("Frame Times" in t[0] for t in texts), str([t[0] for t in texts]))
root.destroy()

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all checks passed")
