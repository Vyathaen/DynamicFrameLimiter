"""The profile manager: every profile listed, edited before a game, ignored.

The panel can only ever show the profile of the game in front. This suite is
about what was added on 2026-12-08 for the rest of them: all of them in one
list, each one's values editable with no game running, and a way to drop an app
the loop learned about by itself - including an app that is not a game.

Since 2026-12-10 a profile holds the power-saving background cap and the frame
generation switch, and never the panel rate: a game runs on the display it is
played on, so the rate is one fact about the machine.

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
glob = {"background_enabled": False, "background_fps": 30, "display_hz": 0.0,
        "fg_compat": False}
check("a value equal to the global one is not stored",
      gui._profile_values(glob, False, 30, False), {})
check("a different background cap is stored",
      gui._profile_values(glob, True, 45, False),
      {"background_enabled": True, "background_fps": 45})
check("frame generation on for one game is stored",
      gui._profile_values(glob, False, 30, True), {"fg_compat": True})
check("frame generation off for one game is stored when the global has it on",
      gui._profile_values({**glob, "fg_compat": True}, False, 30, False),
      {"fg_compat": False})
check("the panel rate is never stored for a game",
      gui._profile_values({**glob, "display_hz": 144.0}, False, 30, False), {})

# -- the files ---------------------------------------------------------------
with tempfile.TemporaryDirectory() as tmp:
    prefs_path = Path(tmp) / "preferences.json"
    prefs = preferences.Preferences(prefs_path)
    prefs.set_game("eldenring.exe", fg_compat=True)
    prefs.set_game("wwm.exe", background_enabled=True, background_fps=40)
    check("two profiles saved", sorted(prefs.data["games"]),
          ["eldenring.exe", "wwm.exe"])
    check("a game's own profile is read back",
          prefs.game_profile("WWm.exe"),
          {"background_enabled": True, "background_fps": 40})
    check("a game's frame generation switch is read back",
          prefs.game_profile("eldenring.exe"), {"fg_compat": True})
    check("a panel rate is not kept per game even when asked for",
          (prefs.set_game("eldenring.exe", display_hz=60.0),
           "display_hz" in prefs.game_profile("eldenring.exe")), (None, False))
    prefs.set_ignored("wordcraft.exe", True)
    check("an ignore is written", prefs.ignored_names(), {"wordcraft.exe"})
    again = preferences.Preferences(prefs_path)
    check("...and is there on the next launch", again.is_ignored("WORDCRAFT.exe"),
          True)
    check("an app nobody ignored is not ignored", again.is_ignored("game.exe"),
          False)
    again.set_ignored("wordcraft.exe", False)
    check("an ignore can be taken back", again.ignored_names(), set())
    # A file written by an older build carried a panel rate for a game; it must
    # load without it rather than break the profile.
    stale = Path(tmp) / "stale.json"
    stale.write_text('{"games": {"oldgame.exe": {"display_hz": 60.0, '
                     '"background_fps": 44}}}', encoding="utf-8")
    old = preferences.Preferences(stale)
    check("an old profile keeps what is still a profile value",
          old.game_profile("oldgame.exe"), {"background_fps": 44})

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

# -- the page ----------------------------------------------------------------
root = tk.Tk()
root.withdraw()
gui._apply_dark(root)
changed: list[str] = []
forgotten: list[str] = []
gui.learning.learned_titles = lambda path=None: ["wordcraft.exe"]
gui.learning.forget_title = lambda name, path=None: forgotten.append(name) or True

with tempfile.TemporaryDirectory() as tmp:
    prefs = preferences.Preferences(Path(tmp) / "preferences.json")
    prefs.set_game("eldenring.exe", fg_compat=True)
    prefs.set_game("wwm.exe", background_enabled=True, background_fps=40)
    prefs.set_ignored("notepad.exe", True)
    window = gui.ProfilesPage(root, prefs, changed.append)
    window.pack(fill="both", expand=True)

    check("the learned list holds the apps DFL has a profile for",
          window.rows, ["eldenring.exe", "wordcraft.exe", "wwm.exe"])
    check("an ignored app is not mixed into that list",
          "notepad.exe" in window.rows, False)
    window.show_tab("ignored")
    check("the ignored list holds it on its own", window.rows,
          ["notepad.exe"])
    window.show_tab("learned")
    check("and the learned list comes back", window.rows,
          ["eldenring.exe", "wordcraft.exe", "wwm.exe"])
    check("there is no Save button: a change writes itself",
          hasattr(window, "save_button"), False)
    check("a saved value is named in its row",
          "frame generation on" in window._row_text("eldenring.exe"), True)
    check("a learned app says it was learned automatically",
          "learned" in window._row_text("wordcraft.exe"), True)
    check("an ignored app says so",
          "ignored" in window._row_text("notepad.exe"), True)
    check("the profile form carries no panel rate", hasattr(window, "hz_var"),
          False)
    # The two switches say what they set, in the panel's own words: one capital
    # letter at the start, and the number beside the limit it belongs to.
    check("the two switches are named in full",
          (window.background_check.cget("text"),
           window.fg_check.cget("text")),
          ("Background frame limit", "Frame generation compatibility"))

    window.listbox.selection_clear(0, "end")
    window.listbox.selection_set(window.rows.index("eldenring.exe"))
    window._select()
    check("selecting one fills the frame generation switch",
          (window.name_var.get(), window.fg_compat_on.get()),
          ("eldenring.exe", True))
    check("...and its background settings",
          (window.background_on.get(), window.fps_var.get()), (False, "30"))

    window.background_on.set(True)
    check("a switch writes the profile by itself",
          prefs.game_profile("eldenring.exe"),
          {"background_enabled": True, "fg_compat": True})
    window.fps_var.set("45")
    window._save()
    check("an edit is written for that game only",
          (prefs.game_profile("eldenring.exe"), prefs.game_profile("wwm.exe")),
          ({"background_enabled": True, "background_fps": 45, "fg_compat": True},
           {"background_enabled": True, "background_fps": 40}))
    check("...and the panel is told", changed[-1:], ["eldenring.exe"])

    window.background_on.set(False)
    window.fps_var.set("30")
    window.fg_compat_on.set(False)
    window._save()
    check("setting every value back to the global ones stores nothing",
          prefs.has_game_profile("eldenring.exe"), False)

    window.fps_var.set("banana")
    window._save()
    check("a number that does not parse is refused, not saved",
          (prefs.has_game_profile("eldenring.exe"),
           "must be a whole number" in window.status_var.get()), (False, True))

    window.listbox.selection_clear(0, "end")
    window.listbox.selection_set(window.rows.index("wordcraft.exe"))
    window._select()
    window._toggle_ignore()
    check("ignoring an app the loop found by itself",
          (prefs.is_ignored("wordcraft.exe"), forgotten),
          (True, ["wordcraft.exe"]))
    check("...moves it to the ignored list",
          (window.tab, window.rows), ("ignored", ["notepad.exe",
                                                  "wordcraft.exe"]))
    check("an ignored app takes no change",
          (str(window.background_check.cget("state")),
           str(window.fg_check.cget("state"))), ("disabled", "disabled"))
    check("...drops the figures it had",
          "learned figures are gone" in window.status_var.get(), True)
    check("...and the button offers the way back",
          window.ignore_button.cget("text"), "Stop ignoring")
    window._toggle_ignore()
    check("taking the ignore back leaves the row listed",
          (prefs.is_ignored("wordcraft.exe"), "wordcraft.exe" in window.rows),
          (False, True))
    check("...and the form takes changes again",
          str(window.fg_check.cget("state")), "normal")

    window.destroy()
root.destroy()

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all profile checks passed")
