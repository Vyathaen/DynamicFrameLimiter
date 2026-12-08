"""The startup card has to fill the rows it was given, one line at a time.

The card is as tall as the profiles card beside it and its toggles only reach
two thirds of that. This checks that the new hint sits on the bottom edge, is a
single line at every scale, and costs the panel no height.
"""
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import dpi, gui, preferences

ok = fail = 0
BASELINE = {"96": 842, "125": 960, "150": 931, "200": 944}


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


def build(scale):
    dpi.window_dpi = lambda hwnd: int(round(scale * 96))
    dpi.monitor_work_area = lambda hwnd: (1920, 1040)

    class Window(gui.App):
        def __init__(self):
            tk.Tk.__init__(self)
            self.tk.call("tk", "scaling", scale * 96.0 / 72.0)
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
            self._dpi = int(round(scale * 96))
            self._fit_window()

    window = Window()
    window.geometry("+6000+6000")
    window.deiconify()
    window.update()
    return window


def find(widget, pred):
    for child in widget.winfo_children():
        if pred(child):
            return child
        found = find(child, pred)
        if found is not None:
            return found
    return None


for scale, name in ((1.0, "96"), (1.25, "125"), (1.5, "150"), (2.0, "200")):
    window = build(scale)
    startup = find(window, lambda c: len([k for k in c.winfo_children()
                                          if k.winfo_class() == "TCheckbutton"]) == 5)
    profiles = find(window, lambda c: any(k.winfo_class() == "Label"
                                          and "panel rate" in str(k.cget("text"))
                                          for k in c.winfo_children()))
    hint = find(startup, lambda c: c.winfo_class() == "Label"
                and "in the tray" in str(c.cget("text")))
    check(f"the startup card has its hint at {name}%", hint is not None)
    if hint is None:
        window.destroy()
        continue

    height = window.winfo_reqheight()
    print(f"{name}%: panel {height} px | card {startup.winfo_height()} px | "
          f"hint at y={hint.winfo_y()} height={hint.winfo_height()} | "
          "text " + str(hint.cget("text")))
    check(f"the panel is no taller at {name}%", height == BASELINE[name],
          f"{height} vs {BASELINE[name]}")
    check(f"the hint is one line at {name}%",
          hint.winfo_height() < hint.winfo_reqheight() * 1.6
          and hint.winfo_height() <= 26 * scale + 4,
          f"{hint.winfo_height()} px tall")
    bottom = hint.winfo_y() + hint.winfo_height()
    check(f"it sits on the card's bottom edge at {name}%",
          startup.winfo_height() - bottom <= 12 * scale + 2,
          f"{startup.winfo_height() - bottom} px of card below it")
    check(f"the toggles still start at the top at {name}%",
          startup.winfo_children()[0].winfo_y() < 14 * scale)
    toggles = [k for k in startup.winfo_children()
               if k.winfo_class() == "TCheckbutton"]
    last = max(toggles, key=lambda k: k.winfo_y())
    gap = hint.winfo_y() - (last.winfo_y() + last.winfo_height())
    check(f"there is a gap between the last toggle and the hint at {name}%",
          gap > 4, f"{gap} px")
    window.destroy()

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
