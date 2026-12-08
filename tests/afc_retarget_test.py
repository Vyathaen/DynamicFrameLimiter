import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dfl.engine as e, dfl.frametimes as f

class Cap:
    gpu_name = "AMD Radeon RX 7900 XTX"
    def apply_cap(self, n): return n

class Ctrl:
    cfg = __import__("dfl.controller", fromlist=["AdaptiveConfig"]).AdaptiveConfig(display_hz=144.0)
    def note_external_cap(self, n): pass

loop = e.FrameLoop(Cap(), Ctrl())
loop.exe = Path("C:/PresentMon/PresentMon.exe")
loop.process_name = "wwm.exe"
loop.memory = None
seen = []
loop.on_retarget = seen.append
e.window_processes = lambda limit=6: ["explorer.exe", "adaptiveframecap.exe",
                                       "wardogsclient-win64-shipping.exe"]
def boom(*a, **k):
    raise AssertionError("a second PresentMon would stop the running session")
f.capture = boom
rows = [{"Application": "wardogsclient-win64-shipping.exe"}] * 8
print("retarget:", loop._retarget(rows))
print("following:", loop.process_name, "| on_retarget:", seen)
print("second call (same app):", repr(loop._retarget(rows)))
print("rows_for wwm:", len(f.rows_for(rows, "wwm.exe")),
      "| rows_for WARDOGS:", len(f.rows_for(rows, "WARDOGSCLIENT-win64-shipping.exe")))
mixed = rows + [{"Application": "wwm.exe"}] * 3
print("mixed rows_for wards:", len(f.rows_for(mixed, "wardogsclient-win64-shipping.exe")))

# A backgrounded game still has its window: the retarget must not follow the
# desktop window in front of it (that would cap Explorer, not the game).
loop2 = e.FrameLoop(Cap(), Ctrl())
loop2.exe = loop.exe
loop2.process_name = "wwm.exe"
loop2.memory = None
e.window_processes = lambda limit=6: ["explorer.exe", "wwm.exe"]
print("backgrounded game, retarget:", repr(loop2._retarget([{"Application": "explorer.exe"}])))
print("still following:", loop2.process_name)
