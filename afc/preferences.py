"""Settings this installation keeps: startup behaviour and per-game profiles.

Two layers, one rule: a game profile only ever carries the values the player
changed for that game, and the global profile fills in everything else. That way
editing the global profile moves every game that has never disagreed with it,
while a value set for one game is never overwritten by a later global edit.

Nothing here is a tuning knob for the loop: the profile holds the preferences a
player actually owns - the background cap and the panel rate - so a wrong value
can never reach the closed-loop controller.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .adlx_chill import DATA_DIR

PREFS_PATH = DATA_DIR / "preferences.json"

# Only these may be overridden per game. The list is short on purpose: it is the
# settings that differ because of what is being played, not because of how the
# loop should behave.
PROFILE_KEYS = ("background_enabled", "background_fps", "display_hz")

STARTUP_KEYS = ("with_windows", "start_cap", "start_in_tray",
                "minimise_to_tray", "close_to_tray")

DEFAULT_STARTUP = {
    # Register this app in HKCU's Run key when Windows starts.
    "with_windows": False,
    # Begin the adaptive cap as soon as the window opens.
    "start_cap": False,
    # Open straight to the tray instead of showing the window.
    "start_in_tray": False,
    # Minimising sends the window to the tray instead of the taskbar.
    "minimise_to_tray": True,
    # The close button hides to the tray; the tray menu has the real Quit.
    "close_to_tray": True,
}

DEFAULT_GLOBAL = {
    "background_enabled": False,
    "background_fps": 30,
    "display_hz": 0.0,
    # The system-wide key that starts and stops the cap. Home by default; a
    # player who needs the key for something else rebinds it in the window, and
    # an empty name means no hotkey at all.
    "hotkey": "home",
}


def _number(value, fallback):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _load(path: Path) -> dict:
    """Read the file, filling in anything missing or unusable."""
    data: dict = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        data = {}

    startup = data.get("startup") if isinstance(data.get("startup"), dict) else {}
    merged_startup = {key: bool(startup.get(key, DEFAULT_STARTUP[key]))
                      for key in STARTUP_KEYS}

    glob = data.get("global") if isinstance(data.get("global"), dict) else {}
    merged_global = {
        "background_enabled": bool(glob.get("background_enabled",
                                            DEFAULT_GLOBAL["background_enabled"])),
        "background_fps": int(_number(glob.get("background_fps"),
                                      DEFAULT_GLOBAL["background_fps"])),
        "display_hz": _number(glob.get("display_hz"), DEFAULT_GLOBAL["display_hz"]),
        "hotkey": str(glob.get("hotkey", DEFAULT_GLOBAL["hotkey"]) or "")
        .strip().lower(),
    }

    games: dict[str, dict] = {}
    raw_games = data.get("games") if isinstance(data.get("games"), dict) else {}
    for name, entry in raw_games.items():
        if not isinstance(entry, dict):
            continue
        clean: dict = {}
        for key in PROFILE_KEYS:
            if key not in entry:
                continue
            if key in ("background_enabled",):
                clean[key] = bool(entry[key])
            elif key == "background_fps":
                clean[key] = int(_number(entry[key], DEFAULT_GLOBAL[key]))
            else:
                clean[key] = _number(entry[key], DEFAULT_GLOBAL[key])
        games[str(name).strip().lower()] = clean

    return {"startup": merged_startup, "global": merged_global, "games": games}


class Preferences:
    """The preferences file, loaded once and written back after every change."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or PREFS_PATH)
        self.data = _load(self.path)

    # -- startup -----------------------------------------------------------
    def startup(self, key: str) -> bool:
        return bool(self.data["startup"].get(key, DEFAULT_STARTUP.get(key, False)))

    def set_startup(self, key: str, value: bool) -> None:
        if key in STARTUP_KEYS:
            self.data["startup"][key] = bool(value)
            self.save()

    def set_global(self, key: str, value) -> None:
        """A value the whole installation shares, written only if it is known."""
        if key in DEFAULT_GLOBAL:
            self.data["global"][key] = value
            self.save()

    # -- profiles ----------------------------------------------------------
    def global_profile(self) -> dict:
        return dict(self.data["global"])

    def game_profile(self, process: str | None) -> dict:
        """Only the values this game set for itself; empty when it set none."""
        if not process:
            return {}
        return dict(self.data["games"].get(process.strip().lower(), {}))

    def profile(self, process: str | None) -> dict:
        """Global, with this game's own values laid over it.

        The game wins wherever it has a value, which is the whole point of a
        per-game profile: a later global edit must not reach in and undo it.
        """
        merged = self.global_profile()
        merged.update(self.game_profile(process))
        return merged

    def has_game_profile(self, process: str | None) -> bool:
        return bool(self.game_profile(process))

    def set_game(self, process: str | None, **values) -> None:
        if not process:
            return
        key = process.strip().lower()
        entry = self.data["games"].setdefault(key, {})
        for name, value in values.items():
            if name in PROFILE_KEYS:
                entry[name] = value
        if not entry:
            self.data["games"].pop(key, None)
        self.save()

    def clear_game(self, process: str | None) -> None:
        if not process:
            return
        self.data["games"].pop(process.strip().lower(), None)
        self.save()

    # -- persistence -------------------------------------------------------
    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.data, indent=2, sort_keys=True),
                                 encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass  # preferences are convenience; never a reason to fail a run
