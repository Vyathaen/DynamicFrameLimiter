"""The profiles hint must not end a line on a bare article, at any scale.

Measured on the label the panel really builds: its wraplength, its font, and the
height the window asks for - the fix must reflow the sentence without adding a
line to the panel.
"""
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import dpi, gui, preferences

ok = fail = 0
ORPHANS = {"a", "an", "the", "and", "or", "of", "to", "per", ";"}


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


def profiles_hint(window):
    """The label under the profiles card: the second one in that card."""
    labels = []

    def visit(widget):
        for child in widget.winfo_children():
            if (child.winfo_class() == "Label"
                    and "wraplength" in child.keys()
                    and "panel rate" in str(child.cget("text"))):
                labels.append(child)
            visit(child)

    visit(window)
    for label in labels:
        if "panel rate" in label.cget("text"):
            return label
    return None


def wrap_lines(label, widget) -> list[str]:
    """The lines the label shows: Tk's own word wrap, and any hard breaks."""
    text = label.cget("text")
    width = int(label.cget("wraplength"))
    font = tkfont.Font(root=widget, font=label.cget("font"))
    lines = []
    for part in text.split("\n"):
        line = ""
        for word in part.split():
            trial = f"{line} {word}".strip()
            if line and font.measure(trial) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        if line:
            lines.append(line)
    return lines


heights = {}
for scale, name in ((1.0, "96"), (1.25, "125"), (1.5, "150"), (2.0, "200")):
    window = build(scale)
    label = profiles_hint(window)
    check(f"the profiles hint is there at {name}%", label is not None)
    if label is None:
        window.destroy()
        continue
    lines = wrap_lines(label, window)
    heights[name] = window.winfo_reqheight()
    ends = [line.split()[-1] for line in lines[:-1]]
    print(f"{name}%: wrap {label.cget('wraplength')} px, {len(lines)} lines, "
          f"window {heights[name]} px")
    for line in lines:
        print(f"    | {line}")
    check(f"no line ends on a bare word at {name}%",
          all(end.strip(";,").lower() not in ORPHANS for end in ends), ends)
    window.destroy()

print("heights:", heights)
Path(tempfile.gettempdir(), "dfl-hint-heights.json").write_text(
    repr(heights), encoding="utf-8")
print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
