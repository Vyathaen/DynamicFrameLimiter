import sys

from types import SimpleNamespace

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tkinter as tk

from dfl import gui



root = tk.Tk()

root.withdraw()

window = gui.CompareWindow(root, refresh_hz=144.0)

window.withdraw()

calls = []

window.on_phase = calls.append

assert str(window.without_button.cget("state")) == "normal"

window.expect("without")

assert str(window.without_button.cget("state")) == "normal"

assert str(window.with_button.cget("state")) == "disabled"

window._phase("without")

assert calls == ["without"], calls

assert str(window.without_button.cget("state")) == "disabled"

window.expect("with")

assert str(window.with_button.cget("state")) == "normal"

window.set_progress("waiting for you")

assert window.progress.cget("text") == "waiting for you"



# Closing the window must reach the app: the worker may be waiting for a button.

closed = []

window.on_close = lambda: closed.append(True)

window._close_window()  # what the X button runs

assert closed == [True], closed



window = gui.CompareWindow(root, refresh_hz=144.0)

window.withdraw()

stats = SimpleNamespace(fps=91.4, gpu_busy_ms=6.2, gpu_busy_pct=64.0,

                        display_median_ms=9.1, display_p95_ms=14.3,

                        p99_ms=17.8, animation_ms=0.42,

                        animation_p99_ms=1.10)

window.show_base("wardogs.exe", [], stats, "21:47")

window.show_after("wardogs.exe", [], stats, "21:49")

assert str(window.heading.cget("text")) == "wardogs.exe"

assert str(window.subheading.cget("text")).startswith("each half is 60 s")

assert str(window.before_time.cget("text")) == "recorded at 21:47"

assert str(window.after_time.cget("text")) == "recorded at 21:49"

print("table:", window.stats_text()[:60])

window._draw()

root.update()

window.destroy()

root.destroy()

print("ui smoke ok")

