import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dfl import frametimes

exe = frametimes.find_presentmon(None)
start = time.monotonic()
proc, path = frametimes.start_capture(exe, "steamwebhelper.exe", 3.0)
print("start_capture blocked for %.2fs" % (time.monotonic() - start), flush=True)
frametimes.finish_capture(proc, path, 60)

start = time.monotonic()
rows = frametimes.capture(exe, None, 5.0)
print("all-process capture: %.1fs, rows %d" % (time.monotonic() - start, len(rows)), flush=True)
print("dominant:", frametimes.dominant_application(rows), flush=True)
print("sample:", rows[:2], flush=True)
import os
os._exit(0)
