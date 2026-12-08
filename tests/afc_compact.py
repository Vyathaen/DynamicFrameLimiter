"""Going compact must not rebuild the panel.

Three things are checked: the paragraph is hidden rather than absent, the log
keeps what was already written to it, and the window's children are the same
widgets before and after - no second pass, so no binding to undo.
"""
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import gui, preferences

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


class Window(gui.App):
    def __init__(self, fit: bool = False):
        tk.Tk.__init__(self)
        self.withdraw()
        self.backend = "amd"
        self.prefs = preferences.Preferences(
            Path(tempfile.mkdtemp(prefix="dfl-prefs-")) / "preferences.json")
        self._logging = False
        self.running = False
        self.cap = None
        self._loop = None
        self.applied_cap = None
        self._profile_process = None
        self._log = []
        self._compact = False
        self._build()
        self.bind("<Button-1>", self._click_outside, add="+")
        if fit:
            self._fit_window()
        self.update_idletasks()


window = Window()
window.geometry("+6000+6000")
window.deiconify()
window.update()

children_before = [str(w) for w in window.winfo_children()]
log_widget = window.log_text
full_height = window.winfo_reqheight()
print("full request:", full_height, "children:", len(children_before))
check("the paragraph is on screen in the full layout",
      window.explainer.winfo_ismapped(), window.explainer.winfo_height())
check("the log starts at its full height",
      int(window.log_text.cget("height")) == gui.LOG_LINES,
      window.log_text.cget("height"))

# A line written before the layout gives way - the case that used to be lost.
window._log_line("sentinel line written before compacting")
window.update_idletasks()

window._compact_layout(full_height - 120)
window.update_idletasks()

check("the paragraph is hidden, not rebuilt",
      not window.explainer.winfo_ismapped(), window.explainer.winfo_height())
check("the log is shorter", int(window.log_text.cget("height")) < gui.LOG_LINES,
      f"{window.log_text.cget('height')} lines")
check("what the log already said is still there",
      "sentinel line written before compacting" in window.log_text.get("1.0", "end"),
      repr(window.log_text.get("1.0", "end").strip()[-40:]))
check("the same log widget", window.log_text is log_widget)
check("the window was not rebuilt",
      [str(w) for w in window.winfo_children()] == children_before,
      f"{len(window.winfo_children())} children")
check("it fits the room it was given",
      window.winfo_reqheight() <= full_height - 120,
      f"{window.winfo_reqheight()} <= {full_height - 120}")
check("_compact is recorded", window._compact)

# The binding exists exactly once: Tk returns a script for each handler.
bound = window.bind("<Button-1>")
check("the click binding is on the window once",
      isinstance(bound, str) and bound.count("\n") == 1, repr(bound))

# And the automatic path: a short work area has to end up compact on its own.
gui.dpi.work_area = lambda: 1920, 620
gui.dpi.monitor_work_area = lambda hwnd: (1920, 620)
short = Window(fit=True)
short.geometry("+6000+6000")
short.deiconify()
short.update()
check("a short desktop goes compact by itself", short._compact)
check("and hides the paragraph there too",
      not short.explainer.winfo_ismapped(), short.explainer.winfo_height())
check("and keeps the log readable",
      int(short.log_text.cget("height")) >= 1,
      short.log_text.cget("height"))
# Below the content's own minimum the window opens at the work area's height and
# is clipped, which is the documented answer on a very short screen; what must
# hold is that it never opens taller than the desktop.
room = 620 - gui.dpi.frame_extra() - 16
check("and opens inside the 620 px work area", short.winfo_height() <= room,
      f"opened {short.winfo_height()} px, room {room}, content wants "
      f"{short.winfo_reqheight()}")
short.destroy()
window.destroy()

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
