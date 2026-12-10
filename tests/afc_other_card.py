"""The header has to say which card is in charge, and which one is only present.

The hybrid rule lives in limiter; this checks what the window does with the
answer: the chosen card's name, a quiet line under it for the other vendor's
card, a log line with the reason, and the header staying inside the row.
"""
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import dpi, gui, preferences

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


class State:
    max_fps = 120
    enabled = True


class FakeCap:
    def __init__(self, name, choice, other):
        self.gpu_name = name
        self.choice = choice
        self.other = other

    def state(self):
        return State()


def open_window(cap):
    class Window(gui.App):
        def __init__(self):
            tk.Tk.__init__(self)
            self.tk.call("tk", "scaling", 96.0 / 72.0)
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
            self._fit_window()
            self.cap = cap
            self._connect()
            self.update_idletasks()

    window = Window()
    window.geometry("+6000+6000")
    window.deiconify()
    window.update()
    return window


def log_text(window) -> str:
    return window.log_text.get("1.0", "end")


dpi.work_area = lambda: (1920, 1040)
dpi.monitor_work_area = lambda hwnd: (1920, 1040)

# --- a Radeon in charge, a GeForce present and unused ----------------------
window = open_window(FakeCap(
    "AMD Radeon RX 7900 XTX",
    "AMD Radeon RX 7900 XTX - discrete adapter",
    "NVIDIA GeForce RTX 4060"))
header_tall = window.winfo_children()[0].winfo_reqheight()
print("with a second card: header", header_tall, "px |",
      window.other_label.cget("text"))

check("the header names the card that is limiting",
      window.gpu_label.cget("text") == "AMD Radeon RX 7900 XTX",
      window.gpu_label.cget("text"))
check("the unused GeForce is named in the header",
      "RTX 4060" in window.other_label.cget("text"),
      window.other_label.cget("text"))
check("and it says it is unused",
      "unused" in window.other_label.cget("text").lower(),
      window.other_label.cget("text"))
check("the line is on screen", window.other_label.winfo_ismapped())
check("the log says which card is not used and where the frame limit is",
      "not used: NVIDIA GeForce RTX 4060" in log_text(window)
      and "the frame limit is on AMD Radeon RX 7900 XTX" in log_text(window),
      log_text(window).strip().splitlines()[-2:])
check("the log still records the choice",
      "limiter: AMD Radeon RX 7900 XTX - discrete adapter" in log_text(window))
check("the header is one row taller for it, not clipped",
      header_tall >= 34, f"{header_tall} px")
window.destroy()

# --- one card only: no line, and the header is its usual height -----------
window = open_window(FakeCap(
    "AMD Radeon RX 7900 XTX", "AMD Radeon RX 7900 XTX - discrete adapter", ""))
solo_header = window.winfo_children()[0].winfo_reqheight()
print("one card: header", solo_header, "px")
check("with one card there is no unused line", not window.other_label.winfo_manager())
check("and the header is the height it used to be", solo_header < header_tall,
      f"{solo_header} vs {header_tall}")
check("the log has no not-used line", "not used:" not in log_text(window))
check("but the name is still there",
      window.gpu_label.cget("text") == "AMD Radeon RX 7900 XTX")
window.destroy()

# --- a GeForce in charge, the integrated Radeon named as the other one ----
window = open_window(FakeCap(
    "NVIDIA GeForce RTX 4070",
    "NVIDIA GeForce RTX 4070 - the Radeon adapter is integrated, so the game "
    "runs on the NVIDIA card",
    "AMD Radeon 780M"))
print("NVIDIA in charge:", window.gpu_label.cget("text"), "|",
      window.other_label.cget("text"))
check("the GeForce is named as the card in charge",
      window.gpu_label.cget("text") == "NVIDIA GeForce RTX 4070")
check("the integrated Radeon is named as present and unused",
      "780M" in window.other_label.cget("text")
      and "unused" in window.other_label.cget("text"))
check("the log explains the whole choice",
      "integrated" in log_text(window) and "not used: AMD Radeon 780M"
      in log_text(window))
window.destroy()

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
