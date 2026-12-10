"""A tray click brings the panel back at once, not on the next half-second tick.

The tray's own thread only posts to the window's queue. The window read that
queue once per tick, 500 ms, so a click sat there until the next tick before
anything on screen moved - the second the app took to open (2026-12-10). This
measures the queue on its own: the tick cannot help, because it is due long after
the answer must be there.
"""
from __future__ import annotations

import inspect
import queue
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import dpi, gui, preferences  # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


def build():
    dpi.window_dpi = lambda hwnd: 96
    dpi.monitor_work_area = lambda hwnd: (1920, 1040)

    class Window(gui.App):
        def __init__(self):
            tk.Tk.__init__(self)
            # Withdrawn, as it is while it sits in the tray.
            self.withdraw()
            self.backend = "amd"
            self.prefs = preferences.Preferences(
                Path(tempfile.mkdtemp(prefix="dfl-prefs-"))
                / "preferences.json")
            self.prefs.set_startup("auto_update", False)
            self._logging = False
            self.running = False
            self.cap = None
            self._loop = None
            self.applied_cap = None
            self._profile_process = None
            self._log = []
            self._compact = False
            # Made by App.__init__, which this window skips.
            self._events: queue.Queue = queue.Queue()
            self._closing = False
            self._build()

    return Window()


def pump(window, done, limit=1.0):
    """Run the window's own loop until done() is true, or the limit passes."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        window.update()
        if done():
            return True
        time.sleep(0.005)
    return False


window = build()
check("the queue is looked at far more often than the tick",
      gui.WAKE_MS * 4 <= gui.POLL_MS, f"{gui.WAKE_MS} ms vs {gui.POLL_MS} ms")
# A test window skips App.__init__, which is what starts both timers.
check("the window starts the fast check when it opens",
      "self.after(WAKE_MS, self._wake)" in inspect.getsource(gui.App.__init__))
window.after(gui.WAKE_MS, window._wake)

# The map itself cannot happen in a test window that must not appear, so the two
# steps after the queue - the map and the frame that turns the panel solid - are
# recorded instead of drawn.
shown: list[float] = []
window.deiconify = lambda: shown.append(time.monotonic())

started = time.monotonic()
window._emit("tray", "show")
solid = pump(window, lambda: bool(shown)
             and float(window.attributes("-alpha")) > 0.99)
elapsed = time.monotonic() - started
check("a tray click maps the window", bool(shown),
      f"{(shown[0] - started) * 1000:.0f} ms after the click")
check("and the panel is solid again inside a quarter of a second", solid
      and elapsed < 0.30, f"{elapsed * 1000:.0f} ms")
check("the half-second tick was not what answered it", elapsed < gui.POLL_MS / 1000,
      f"{elapsed * 1000:.0f} ms vs {gui.POLL_MS} ms")

# Everything else another thread sends uses the same queue: a run's line, the
# hotkey, an error. They are all owed the same answer.
lines: list[str] = []
window._log_line = lambda text, *args, **kwargs: lines.append(str(text))
window._emit("note", "the engine said something")
check("a line from another thread arrives at once",
      pump(window, lambda: lines, 0.2) and lines == ["the engine said something"],
      lines)

window.destroy()

print()
if fails := fail:
    print(f"{fail} check(s) failed")
    raise SystemExit(1)
print("all tray show checks passed")
