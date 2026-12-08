"""The profile manager: every profile listed, edited before a game, ignored.

The panel can only ever show the profile of the game in front. This suite is
about what was added on 2026-12-08 for the rest of them: all of them in one
list, each one's values editable with no game running, and a way to drop an app
the loop learned about by itself - including an app that is not a game.

No driver, no capture, no game. The window is built for real, off screen, so
its list, its form and its two buttons are exercised as the player would.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tkinter as tk  # noqa: E402

from dfl import gui, learning, preferences  # noqa: E402

fails: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name
          + ("" if ok else f"   [got {got!r}, wanted {want!r}]"))
    if not ok:
        fails.append(name)


# -- the diff rule both saves go through ------------------------------------
glob = {"background_enabled": False, "background_fps": 30, "display_hz": 0.0}
check("a value equal to the global one is not stored",
      gui._profile_values(glob, 0.0, False, 30), {})
check("a different panel rate is stored",
      gui._profile_values(glob, 63.0, False, 30), {"display_hz": 63.0})
check("a different background cap is stored",
      gui._profile_values(glob, 0.0, True, 45),
      {"background_enabled": True, "background_fps": 45})
check("0 Hz means the global rate, not a 0 Hz panel",
      gui._profile_values({"background_enabled": False, "background_fps": 30,
                           "display_hz": 144.0}, 0.0, False, 30),
      {"display_hz": 0.0})

# -- the files ---------------------------------------------------------------
with tempfile.TemporaryDirectory() as tmp:
    prefs_path = Path(tmp) / "preferences.json"
    prefs = preferences.Preferences(prefs_path)
    prefs.set_game("eldenring.exe", display_hz=63.0)
    prefs.set_game("wwm.exe", background_enabled=True, background_fps=40)
    check("two profiles saved", sorted(prefs.data["games"]),
          ["eldenring.exe", "wwm.exe"])
    check("a game's own profile is read back",
          prefs.game_profile("WWm.exe"),
          {"background_enabled": True, "background_fps": 40})
    prefs.set_ignored("wordcraft.exe", True)
    check("an ignore is written", prefs.ignored_names(), {"wordcraft.exe"})
    again = preferences.Preferences(prefs_path)
    check("...and is there on the next launch", again.is_ignored("WORDCRAFT.exe"),
          True)
    check("an app nobody ignored is not ignored", again.is_ignored("game.exe"),
          False)
    again.set_ignored("wordcraft.exe", False)
    check("an ignore can be taken back", again.ignored_names(), set())

    learned_path = Path(tmp) / "learned.json"
    alive = learning.TitleMemory("wwm.exe", path=learned_path, gpu="rx 7900")
    alive.envelope.settled_cap = 75
    alive.save()
    check("a title is learned", learning.learned_titles(learned_path),
          ["wwm.exe"])
    ignored = learning.TitleMemory("wordcraft.exe", path=learned_path,
                                   ignore=lambda name: name == "wordcraft.exe")
    ignored.envelope.settled_cap = 30
    ignored.save()
    check("an ignored app writes nothing",
          learning.learned_titles(learned_path), ["wwm.exe"])
    check("forgetting drops it", learning.forget_title("wwm.exe", learned_path),
          True)
    check("...and the file no longer lists it",
          learning.learned_titles(learned_path), [])
    check("forgetting an app with no figures says so",
          learning.forget_title("wwm.exe", learned_path), False)

# -- the window --------------------------------------------------------------
root = tk.Tk()
root.withdraw()
gui._apply_dark(root)
changed: list[str] = []
forgotten: list[str] = []
gui.learning.learned_titles = lambda path=None: ["wordcraft.exe"]
gui.learning.forget_title = lambda name, path=None: forgotten.append(name) or True

with tempfile.TemporaryDirectory() as tmp:
    prefs = preferences.Preferences(Path(tmp) / "preferences.json")
    prefs.set_game("eldenring.exe", display_hz=63.0)
    prefs.set_game("wwm.exe", background_enabled=True, background_fps=40)
    prefs.set_ignored("notepad.exe", True)
    window = gui.ProfileWindow(root, prefs, changed.append)
    window.withdraw()

    check("the list holds every profile, learned and ignored alike",
          window.rows, ["eldenring.exe", "notepad.exe", "wordcraft.exe",
                        "wwm.exe"])
    check("a saved value is named in its row",
          "63 Hz" in window._row_text("eldenring.exe"), True)
    check("a learned app says it was learned automatically",
          "learned automatically" in window._row_text("wordcraft.exe"), True)
    check("an ignored app says so",
          "ignored" in window._row_text("notepad.exe"), True)

    window.listbox.selection_clear(0, "end")
    window.listbox.selection_set(window.rows.index("eldenring.exe"))
    window._select()
    check("selecting one fills the panel rate",
          (window.name_var.get(), window.hz_var.get()), ("eldenring.exe", "63"))
    check("...and its background settings",
          (window.background_on.get(), window.fps_var.get()), (False, "30"))

    window.hz_var.set("72")
    window._save()
    check("an edit is written for that game only",
          (prefs.game_profile("eldenring.exe"), prefs.game_profile("wwm.exe")),
          ({"display_hz": 72.0}, {"background_enabled": True,
                                  "background_fps": 40}))
    check("...and the panel is told", changed[-1:], ["eldenring.exe"])

    window.hz_var.set("")
    window._save()
    check("setting it back to the global value stores nothing",
          prefs.has_game_profile("eldenring.exe"), False)

    window.hz_var.set("banana")
    window._save()
    check("a number that does not parse is refused, not saved",
          (prefs.has_game_profile("eldenring.exe"),
           "must be a number" in window.status_var.get()), (False, True))

    window.listbox.selection_clear(0, "end")
    window.listbox.selection_set(window.rows.index("wordcraft.exe"))
    window._select()
    window._toggle_ignore()
    check("ignoring an app the loop found by itself",
          (prefs.is_ignored("wordcraft.exe"), forgotten),
          (True, ["wordcraft.exe"]))
    check("...drops the figures it had",
          "learned figures are gone" in window.status_var.get(), True)
    check("...and the button offers the way back",
          window.ignore_button.cget("text"), "Stop ignoring")
    window._toggle_ignore()
    check("taking the ignore back leaves the row listed",
          (prefs.is_ignored("wordcraft.exe"), "wordcraft.exe" in window.rows),
          (False, True))

    window.destroy()
root.destroy()

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all profile checks passed")
