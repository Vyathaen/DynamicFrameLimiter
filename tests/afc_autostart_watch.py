"""The cap must not need pressing: the launch default and the idle watch.

Two things made the app not set-and-forget. Launching with the cap asked for was
a single attempt, so a game opened after a run ended was capped by nothing; and
the default was off, so a fresh install waited to be told. This checks the
default, that unticking it survives a launch, and what the watch is allowed to
start a run for - with the window lookups stubbed, because the machines that run
these suites are not always the same, and one of them may even be showing a game.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tempfile  # noqa: E402

from dfl import engine, preferences  # noqa: E402


def fake(front, window_class="unrealwindow", stack=(), fills=False):
    """Stand in for the three win32 lookups game_in_front() reads."""
    engine.foreground_app = lambda: front
    engine.foreground_window_info = lambda: (window_class, fills)
    engine.window_processes = lambda limit=12: list(stack)


# -- the default ---------------------------------------------------------
with tempfile.TemporaryDirectory() as tmp:
    first = preferences.Preferences(Path(tmp) / "preferences.json")
    assert first.startup("start_cap") is True, \
        "a fresh install has to start the cap itself"
    first.set_startup("start_cap", False)
    again = preferences.Preferences(Path(tmp) / "preferences.json")
    assert again.startup("start_cap") is False, \
        "unticking it has to survive the next launch"

# -- what the watch may start for ---------------------------------------
fake("wwm.exe", stack=["wwm.exe"], fills=True)
assert engine.game_in_front() == "wwm.exe", engine.game_in_front()

fake("WardogsClient-Win64-Shipping.exe",
     stack=["WardogsClient-Win64-Shipping.exe"], fills=True)
assert engine.game_in_front() == "WardogsClient-Win64-Shipping.exe"

fake("explorer.exe", window_class="progman", stack=["explorer.exe"],
     fills=True)
assert engine.game_in_front() == "", \
    "the desktop fills the monitor, and is still not a game"

fake("explorer.exe", window_class="CabinetWClass", stack=["explorer.exe"],
     fills=True)
assert engine.game_in_front() == "", "a full-screen folder window is the shell"

# The exception the loop's own retarget test makes: filling the monitor is enough
# on its own, because a UWP or Game Pass title is behind ApplicationFrameWindow.
fake("game.exe", window_class="ApplicationFrameWindow", stack=["game.exe"],
     fills=True)
assert engine.game_in_front() == "game.exe", \
    "a full-screen UWP title has to start a run"

fake("game.exe", window_class="ApplicationFrameWindow", stack=["game.exe"])
assert engine.game_in_front() == "", \
    "windowed, ApplicationFrameWindow has nothing to speak for it"

fake("chrome.exe", window_class="chrome_widgetwin_1", stack=["chrome.exe"],
     fills=True)
assert engine.game_in_front() == "chrome.exe", \
    "full screen is enough for the loop, so it is enough here"

fake("chrome.exe", window_class="chrome_widgetwin_1", stack=["chrome.exe"])
assert engine.game_in_front() == "", "a browser window is not started for"

fake("steam.exe", window_class="vgui.popup", stack=["steam.exe"])
assert engine.game_in_front() == "", "Steam is not a game"

fake("notepad.exe", window_class="notepad", stack=["notepad.exe"])
assert engine.game_in_front() == "", "Notepad is excluded by its class"

fake("unknown")
assert engine.game_in_front() == "", "an unreadable window is not a game"

fake("pid 4120")
assert engine.game_in_front() == "", "a process that cannot be named is not a game"

own = next(iter(engine._self_names()), "")
if own:
    fake(own, stack=[own], fills=True)
    assert engine.game_in_front() == "", "this program's own window is not a game"

fake("wwm.exe", stack=["steam.exe"])
assert engine.game_in_front() == "", \
    "a foreground process with no top-level window of its own is not followed"

print("autostart watch ok")
