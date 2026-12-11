"""One copy, and a second launch that asks the open one to come back.

The lock is checked in this process and in a child. The asking is checked here
too: the event is set the way a second launch sets it, and the window's own fast
check has to map a window that is sitting in the tray.

No driver, no game: the two halves are a mutex and a window that is withdrawn.
"""
from __future__ import annotations

import queue
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import dpi, gui, preferences, single  # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


# -- 1. the lock ---------------------------------------------------------
check("the first copy takes the lock", single.acquire())
check("...and taking it again in the same process is not a second copy",
      single.acquire())
child = subprocess.run(
    [sys.executable, "-c",
     "import sys; sys.path.insert(0, r'"
     + str(Path(__file__).resolve().parent.parent) + "');"
     "from dfl import single; print(single.acquire())"],
    capture_output=True, text=True)
check("a second copy is refused", child.stdout.strip() == "False",
      child.stdout.strip() or child.stderr.strip()[-160:])

# -- 2. the ask ----------------------------------------------------------
request = single.ShowRequest()
check("nothing is asking yet", not request.waiting())
check("a second launch can ask", single.request_show())
check("the running copy sees the ask", request.waiting())
check("...and one ask is answered once", not request.waiting())

# -- 3. the window answers it --------------------------------------------
dpi.window_dpi = lambda hwnd: 96
dpi.monitor_work_area = lambda hwnd: (1920, 1040)


class Window(gui.App):
    def __init__(self):
        tk.Tk.__init__(self)
        # Withdrawn: this is the window after a minimise to the tray.
        self.withdraw()
        self.backend = "amd"
        self.prefs = preferences.Preferences(
            Path(tempfile.mkdtemp(prefix="dfl-prefs-")) / "preferences.json")
        self.prefs.set_startup("auto_update", False)
        self._logging = False
        self.running = False
        self.cap = None
        self._loop = None
        self.applied_cap = None
        self._profile_process = None
        self._log = []
        self._compact = False
        self._events: queue.Queue = queue.Queue()
        self._closing = False
        self._build()
        self._show_request = single.ShowRequest()


window = Window()
shown: list[bool] = []
window.deiconify = lambda: shown.append(True)
lines: list[str] = []
window._log_line = lambda text, *args, **kwargs: lines.append(str(text))

single.request_show()
window._wake()  # what runs every WAKE_MS
check("a second launch maps a window that is hidden in the tray", bool(shown),
      f"{len(shown)} map(s)")
check("...and says why it came back", any("second launch" in line
                                          for line in lines), lines)
check("...and the ask is not answered twice", not request.waiting())
shown.clear()
window._wake()
check("another check with nothing asked maps nothing", not shown, str(shown))

# A window that is already on screen is lifted, not remapped.
window.state = lambda: "normal"
lifted: list[bool] = []
window.lift = lambda: lifted.append(True)
window.focus_force = lambda: None
single.request_show()
window._wake()
check("a window that is already up is brought to the front", bool(lifted),
      str(lifted))
check("...and is not mapped again", not shown, str(shown))

window.destroy()

print()
if fails := fail:
    print(f"{fail} check(s) failed")
    raise SystemExit(1)
print("all single-instance checks passed")
