"""Every control explains itself on hover, and no grey sentence sits in a card.

The panel used to carry a line of description beside each setting. Those lines
set the card widths and the height of the window, so they live in hover hints
now (2026-12-10). This checks the three facts that matter: each control really
has a hint bound, the hint really appears when the pointer rests on it, and the
old sentences are gone from the panel.
"""
from __future__ import annotations

import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import dpi, gui, preferences  # noqa: E402

ok = fail = 0
# The heights with every description moved out of the cards.
BASELINE = {"96": 813, "125": 925, "150": 890, "200": 881}
# What used to be written beside a control, and is a hint now.
SENTENCES = ("The frame limit your game gets while another window",
             "Starts and stops the frame limit while you are in the game",
             "Writes a log of this run and a record of every frame",
             "Hides the window in the tray when you close it",
             "Every saved game profile")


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
            # No update request from a window that is about to be destroyed.
            self.prefs.set_startup("auto_update", False)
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


def walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from walk(child)


def text_of(widget) -> str:
    try:
        return str(widget.cget("text"))
    except tk.TclError:
        return ""


def hint_boxes(widget) -> list[tk.Toplevel]:
    """The hint windows open under a widget: a hint is a toplevel of the widget."""
    return [w for w in walk(widget)
            if isinstance(w, tk.Toplevel) and w.winfo_exists()]


heights = {}
for scale, name in ((1.0, "96"), (1.25, "125"), (1.5, "150"), (2.0, "200")):
    window = build(scale)
    heights[name] = window.winfo_reqheight()
    print(f"{name}%: panel {heights[name]} px")
    if BASELINE[name]:
        check(f"the panel is {BASELINE[name]} px tall at {name}%",
              heights[name] == BASELINE[name],
              f"{heights[name]} vs {BASELINE[name]}")

    controls = [w for w in walk(window)
                if w.winfo_class() in ("TButton", "TCheckbutton", "TEntry")]
    bare = [f"{w.winfo_class()} {text_of(w)}" for w in controls
            if not w.bind("<Enter>")]
    check(f"every control carries a hint at {name}%", not bare, bare or f"{len(controls)} controls")

    found = [text_of(w) for w in walk(window)
             if w.winfo_class() in ("Label", "TLabel")
             and any(sentence in text_of(w) for sentence in SENTENCES)]
    check(f"no description label is left in the panel at {name}%", not found, found)

    # The profiles page takes the log's place, so it must be no taller than the
    # space the log already uses: the window keeps its size when it opens.
    window._show_profiles(True)
    window.update_idletasks()
    swapped = window.winfo_reqheight()
    check(f"the profiles page fits the log's space at {name}%",
          swapped <= heights[name], f"{swapped} vs {heights[name]}")
    # Whole rows only: the list asks for the height of the rows it shows, so no
    # line is left half drawn at the bottom of a short card (2026-12-10).
    window.update()
    page = window._profiles_page
    line = page._line_px()
    check(f"the list is drawn in whole rows at {name}%",
          page.listbox.winfo_height() % line == 0,
          f"{page.listbox.winfo_height()} px, {line} px a row")
    check(f"the caption follows the page at {name}%",
          window._head_labels["Log"].cget("text"), "PROFILES")
    window._show_profiles(False)
    window.update_idletasks()
    check(f"and the log comes back at the same height at {name}%",
          window.winfo_reqheight() == heights[name],
          window.winfo_reqheight())
    window.destroy()

# -- the caption is the button ----------------------------------------------
window = build(1.0)
caption = window._head_labels.get("Manage Profiles")
check("the profile caption names the action",
      caption is not None and text_of(caption) == "MANAGE PROFILES",
      text_of(caption) if caption is not None else None)
linked = [text_of(w) for w in walk(window)
          if w.winfo_class() in ("Label", "TLabel")
          and text_of(w) in ("PROFILES \u2192", "LOG \u2192")]
check("no arrow link is left in the Log caption", not linked, linked)
if caption is not None:
    caption.event_generate("<Button-1>")
    window.update_idletasks()
    check("clicking the caption opens the profile list",
          window._profiles_shown, window._profiles_shown)
    check("the log card is named for what it holds",
          text_of(window._head_labels["Log"]), "PROFILES")
    # Two lists, never one mixed with the other: the words that switch between
    # them are in the caption row, so they cost the panel no height.
    tabs = window._profile_tab_labels
    check("the caption row carries the two lists", sorted(tabs),
          ["Ignored", "Learned"])
    check("both words are on screen", all(label.winfo_ismapped()
                                          for label in tabs.values()), True)
    if "Ignored" in tabs:
        tabs["Ignored"].event_generate("<Button-1>")
        window.update_idletasks()
        check("clicking Ignored shows that list",
              window._profiles_page.tab, "ignored")
        check("and the word in use is the one in colour",
              tabs["Ignored"].cget("foreground"), window.accent["accent"])
        check("the other word is muted again",
              tabs["Learned"].cget("foreground"), gui.DARK_MUTED)
        tabs["Learned"].event_generate("<Button-1>")
        window.update_idletasks()
        check("clicking Learned comes back", window._profiles_page.tab,
              "learned")
    caption.event_generate("<Button-1>")
    window.update_idletasks()
    check("clicking it again brings the log back", not window._profiles_shown,
          window._profiles_shown)
    check("and that card is named the log again",
          text_of(window._head_labels["Log"]), "LOG")

# -- the hint really appears ------------------------------------------------
labels = [w for w in walk(window)
          if w.winfo_class() == "TCheckbutton"
          and "Frame Generation" in text_of(w)]
check("the frame generation switch is there", bool(labels))
if labels:
    switch = labels[0]
    switch.event_generate("<Enter>")
    box = None
    for _ in range(24):
        window.update()
        boxes = hint_boxes(window)
        if boxes:
            box = boxes[-1]
            break
        time.sleep(0.05)
    text = ""
    if box is not None:
        labels_in_box = [w for w in walk(box) if w.winfo_class() == "Label"]
        text = text_of(labels_in_box[0]) if labels_in_box else ""
    check("resting on it opens a hint", box is not None, text[:60])
    check("the hint says what the switch is for",
          "frame generation" in text and "twice" in text, text[:80])
    switch.event_generate("<Leave>")
    window.update()
    time.sleep(0.05)
    window.update()
    check("and it goes away when the pointer leaves", not hint_boxes(window),
          len(hint_boxes(window)))

# A hint on a button, not only on the switches.
button = window.toggle_button
button.event_generate("<Enter>")
box = None
for _ in range(24):
    window.update()
    boxes = hint_boxes(window)
    if boxes:
        box = boxes[-1]
        break
    time.sleep(0.05)
check("the Start button has a hint of its own", box is not None)
window.destroy()

print("heights:", heights)
print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
