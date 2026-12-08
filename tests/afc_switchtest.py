"""The game-switch transitions, with a fake driver and fake windows."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dfl import engine
from dfl.controller import AdaptiveConfig, AdaptiveController


class FakeCap:
    def __init__(self, start: int = 30):
        self.value = start
        self.min_limit, self.max_limit, self.step = 30, 300, 1
        self.gpu_name = "Fake GPU"
        self.writes = []

    def apply_cap(self, target: int) -> int:
        self.value = max(self.min_limit, min(self.max_limit, int(target)))
        self.writes.append(self.value)
        return self.value

    def read_usage(self):
        return 40.0

    def read_power(self):
        return None


cfg = AdaptiveConfig()
engine.window_processes = lambda limit=12: ["steamwebhelper.exe", "launcher.exe",
                                            "wwm.exe", "wardogs.exe"]


def loop_for(followed="wardogs.exe", applied=30, streak=0, streak_name=""):
    loop = engine.FrameLoop(FakeCap(30), AdaptiveController(cfg, 30), window=1.0)
    loop.exe = Path("presentmon.exe")
    loop.process_name = followed
    loop.applied = applied
    loop.display_cap = 138
    loop.memory = None
    loop._front_streak = streak
    loop._front_streak_name = streak_name
    return loop


def rows_for(name, count=60):
    return [{"Application": name} for _ in range(count)]


# 1. The followed game has closed while the background cap was in force: the cap
#    in force belonged to it, so the ceiling is handed back.
cap = FakeCap(30)
loop = engine.FrameLoop(cap, AdaptiveController(cfg, 30), window=1.0)
loop.process_name = "wardogs.exe"
loop.applied = 30
loop.display_cap = 138
loop._background = True
loop._background_seen = 2
loop._foreground_cap = 92
engine.foreground_app = lambda: "wwm.exe"
engine.process_running = lambda name: False
applied, note = loop._background_cap(30)
print("closed game      ->", applied, "|", note)
assert applied == 138 and not loop._background and cap.writes == [138], cap.writes

# 2. A full-screen game in front is followed at once, no frame history needed.
engine.foreground_app = lambda: "wwm.exe"
engine.foreground_window_info = lambda: ("unrealwindow", True)
loop2 = loop_for()
print("full-screen game ->", loop2._retarget(rows_for("wwm.exe")))
assert loop2.process_name == "wwm.exe" and loop2.applied == 138
assert loop2._reseed_pending

# 3. A windowed game needs a few windows of frames, then it is followed.
engine.foreground_app = lambda: "wardogs.exe"
engine.foreground_window_info = lambda: ("unitywndclass", False)
loop3 = loop_for(followed="wwm.exe", streak=2)
print("windowed, 2 win  ->", repr(loop3._retarget(rows_for("wardogs.exe"))))
assert loop3.process_name == "wwm.exe" and loop3.applied == 30
loop3 = loop_for(followed="wwm.exe", streak=3)
print("windowed, 3 win  ->", loop3._retarget(rows_for("wardogs.exe")))
assert loop3.process_name == "wardogs.exe" and loop3.applied == 138

# 4. A game left running loses the cap to the windowed game opened in front of
#    it - the old game must not hold the new one at its background 30.
loop4 = loop_for(followed="wwm.exe", streak=3)
engine.process_running = lambda name: True
engine.foreground_app = lambda: "wardogs.exe"
print("second game      ->", loop4._retarget(rows_for("wardogs.exe")))
assert loop4.process_name == "wardogs.exe" and loop4.applied == 138

# 5. Steam's own window renders through SDL and is in front after a game quits:
#    never adopted, however long it keeps presenting.
loop5 = loop_for(followed="wwm.exe", streak=9)
engine.foreground_app = lambda: "steamwebhelper.exe"
engine.foreground_window_info = lambda: ("sdl_app", False)
rows5 = rows_for("steamwebhelper.exe")
engine.process_running = lambda name: False
print("steam in front   ->", repr(loop5._retarget(rows5)))
assert loop5.process_name == "wwm.exe" and loop5.applied == 30

# 6. A browser is rejected by its window class, full screen or not.
loop6 = loop_for(followed="wwm.exe", streak=9)
engine.foreground_app = lambda: "brave.exe"
engine.foreground_window_info = lambda: ("chrome_widgetwin_1", False)
print("browser window   ->", repr(loop6._retarget(rows_for("brave.exe"))))
assert loop6.process_name == "wwm.exe" and loop6.applied == 30

# 7. A window that presented one frame on its way past is not the game.
loop7 = loop_for(followed="wwm.exe")
engine.foreground_app = lambda: "launcher.exe"
engine.foreground_window_info = lambda: ("unrealwindow", True)
print("one frame        ->", repr(loop7._retarget(rows_for("launcher.exe", 1))))
assert loop7.process_name == "wwm.exe" and loop7.applied == 30

# 8. This program's own window is never the game.
loop8 = loop_for(followed="wwm.exe")
engine.foreground_app = lambda: "DynamicFrameLimiter.exe"
print("own window       ->", repr(loop8._retarget(rows_for(
    "DynamicFrameLimiter.exe"))))
assert loop8.process_name == "wwm.exe" and loop8.applied == 30

# 9. A closed game with nothing convincing in front repeats the release without
#    rewriting the driver every second.
engine.foreground_app = lambda: "explorer.exe"
engine.foreground_window_info = lambda: ("workerw", False)
cap9 = FakeCap(138)
loop9 = engine.FrameLoop(cap9, AdaptiveController(cfg, 30), window=1.0)
loop9.process_name = "wwm.exe"
loop9.applied = 138
loop9.display_cap = 138
engine.process_running = lambda name: False
applied, note = loop9._background_cap(138)
print("still closed     ->", applied, "|", repr(note), "| writes:", cap9.writes)
assert applied == 138 and cap9.writes == []

# 10. The streak counts consecutive presenting windows and resets otherwise.
engine.foreground_window_info = lambda: ("unitywndclass", False)
loop10 = loop_for(followed="wwm.exe")
engine.foreground_app = lambda: "wardogs.exe"
for _ in range(3):
    loop10._note_front(rows_for("wardogs.exe"))
print("streak           ->", loop10._front_streak_name, loop10._front_streak)
assert (loop10._front_streak_name, loop10._front_streak) == ("wardogs.exe", 3)
loop10._note_front(rows_for("wardogs.exe", 4))
assert (loop10._front_streak_name, loop10._front_streak) == ("", 0)
# 11. A lasting state is written once, not once a window.
loop11 = loop_for()
first = loop11._logged("window skipped: wwm.exe has closed; waiting for the game in front")
second = loop11._logged("window skipped: wwm.exe has closed; waiting for the game in front")
changed = loop11._logged("cap -> 95")
print("dedupe           ->", repr(first), repr(second), repr(changed))
assert first and second == "" and changed == "cap -> 95"
# ...and two kinds of window taking turns do not wipe each other's memory: a
# skipped desktop window between two stutter readings used to reprint both.
loop11._logged("held through a stutter")
returned = loop11._logged("window skipped: wwm.exe has closed; waiting for the game in front")
print("alternating      ->", repr(returned))
assert returned == ""
print("\nall eleven transitions behave")
