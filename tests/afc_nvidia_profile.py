"""NVIDIA per-game profiles, with the driver stood in for.

No NVIDIA card is needed: this machine has a Radeon, so the driver is faked.
What is exercised is the rule that matters - a game with a profile of its own is
steered through that profile, the base profile is left as it was found, and a
stop puts the game's own limit back, in this process or the next one.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ctypes

from dfl import adlx_chill, nvapi

ok = fail = 0


def check(name, got, want):
    global ok, fail
    if got == want:
        ok += 1
        print(f"PASS {name}  {got!r}")
    else:
        fail += 1
        print(f"FAIL {name}  got {got!r}, wanted {want!r}")


ID = 0x10888888          # the limiter setting id the fake driver reports
OK = 0

GAME = "SCUM.exe"
PATH = r"C:\Games\SCUM\Binaries\Win64\SCUM.exe"


def copy_into(buffer, text):
    """Write a driver string into one of the fixed UTF-16 buffers."""
    ctypes.memmove(ctypes.byref(buffer), nvapi._unicode(text),
                   ctypes.sizeof(buffer))


class FakeDrs:
    """The handful of DRS calls NvidiaCap makes, over a dict of profiles.

    ``profiles`` maps a name to {"apps": [exe paths], "value": int | None}. A
    value of None means the profile carries no limiter at all, which is the
    state a game's own profile is usually in.
    """

    def __init__(self, profiles, base="Base Profile"):
        self.profiles = profiles
        self.base = base
        self.handles = {base: 1}
        self.by_handle = {1: base}
        self.next = 2

    def _handle(self, name):
        if name not in self.handles:
            self.handles[name] = self.next
            self.by_handle[self.next] = name
            self.next += 1
        return self.handles[name]

    # -- the calls the cap binds ------------------------------------------
    def find_application(self, session, name, out_profile, out_app):
        wanted = nvapi._text(name).lower()
        for title, data in self.profiles.items():
            if any(str(app).lower() == wanted for app in data.get("apps", [])):
                out_profile._obj.value = self._handle(title)
                copy_into(out_app._obj.appName, title)
                return OK
        return -163

    def find_profile(self, session, name, out_profile):
        title = nvapi._text(name)
        if title in self.profiles:
            out_profile._obj.value = self._handle(title)
            return OK
        return -163

    def profile_info(self, session, profile, out_info):
        title = self.by_handle.get(profile.value)
        if title is None:
            return -8
        copy_into(out_info._obj.profileName, title)
        return OK

    def get_setting(self, session, profile, setting_id, out_setting):
        title = self.by_handle.get(profile.value)
        value = self.profiles.get(title, {}).get("value")
        if value is None:
            return nvapi.NVAPI_SETTING_NOT_FOUND
        out_setting._obj.currentValue.u32Value = value
        return OK

    def set_setting(self, session, profile, setting):
        title = self.by_handle.get(profile.value)
        if title is None:
            return -8
        self.profiles.setdefault(title, {"apps": []})["value"] = \
            setting._obj.currentValue.u32Value
        return OK

    def delete_setting(self, session, profile, setting_id):
        title = self.by_handle.get(profile.value)
        if title is None:
            return -8
        self.profiles.setdefault(title, {"apps": []})["value"] = None
        return OK

    def save_settings(self, session):
        return OK


def make_cap(drs, base_value=None, game_path=None):
    """An NvidiaCap with a fake driver behind it and the base profile open."""
    game_path = PATH if game_path is None else game_path
    drs.profiles.setdefault(drs.base, {"apps": []})["value"] = base_value
    cap = object.__new__(nvapi.NvidiaCap)
    cap._api = drs
    cap._session = ctypes.c_void_p(99)
    cap._profile = ctypes.c_void_p(drs._handle(drs.base))
    cap._limiter = nvapi._Setting(ID, "Frame Rate Limiter V3", base_value)
    cap._game = None
    cap._game_title = ""
    cap._game_path = ""
    cap._game_before = None
    cap.min_limit, cap.max_limit, cap.step = 30, 1000, 1
    nvapi.process_image_path = lambda name: game_path
    return cap


with tempfile.TemporaryDirectory() as tmp:
    nvapi.GAME_RECORD = Path(tmp) / "nvidia_game.json"

    # -- a game with a profile of its own ---------------------------------
    drs = FakeDrs({})
    cap = make_cap(drs, base_value=None)
    drs.profiles["SCUM"] = {"apps": [PATH], "value": None}
    note = cap.set_game(GAME, 84)
    check("the game's own profile is found and named",
          "own profile in the NVIDIA driver" in note, True)
    check("the limit is written into that profile", drs.profiles["SCUM"]["value"], 84)
    check("the base profile is left as it was found",
          drs.profiles["Base Profile"]["value"], None)
    check("and the cap now reads back from the game's profile",
          cap.state().max_fps, 84)
    check("the profile is recorded for a restore",
          (nvapi._load_record() or {}).get("profile"), "SCUM")

    cap.apply_cap(120)
    check("a later write goes to the same profile", drs.profiles["SCUM"]["value"], 120)
    check("...and not to the base one", drs.profiles["Base Profile"]["value"], None)

    cap.restore(adlx_chill.ChillState(enabled=False, min_fps=30, max_fps=30))
    check("a stop puts the game's own profile back", drs.profiles["SCUM"]["value"], None)
    check("...and the base profile with it", drs.profiles["Base Profile"]["value"], None)
    check("...and forgets the record", nvapi._load_record(), None)

    # -- a game whose profile already carried a limit ----------------------
    drs = FakeDrs({})
    drs.profiles["SCUM"] = {"apps": [PATH], "value": 60}
    cap = make_cap(drs, base_value=120)
    cap.set_game(GAME, 84)
    check("a limit the profile already had is taken over",
          drs.profiles["SCUM"]["value"], 84)
    check("the base profile goes back to its own 120",
          drs.profiles["Base Profile"]["value"], 120)
    cap.restore(adlx_chill.ChillState(enabled=True, min_fps=120, max_fps=120))
    check("the stop gives the game back its own 60", drs.profiles["SCUM"]["value"], 60)
    check("...and the base back its 120", drs.profiles["Base Profile"]["value"], 120)

    # -- a game with no profile at all ------------------------------------
    drs = FakeDrs({})
    cap = make_cap(drs, base_value=None)
    note = cap.set_game(GAME, 84)
    check("a game with no profile keeps the base one", "base profile" in note, True)
    check("...which is where the limit goes", drs.profiles["Base Profile"]["value"], 84)
    check("...and nothing is recorded", nvapi._load_record(), None)

    # -- a fresh process restoring what a crashed run left ----------------
    drs = FakeDrs({})
    drs.profiles["SCUM"] = {"apps": [PATH], "value": None}
    nvapi._save_record({"profile": "SCUM", "path": PATH, "filename": GAME,
                        "value": 60})
    cap = make_cap(drs, base_value=84)
    cap.restore(adlx_chill.ChillState(enabled=True, min_fps=84, max_fps=84))
    check("a later run puts the game's profile back from the record",
          drs.profiles["SCUM"]["value"], 60)
    check("...and leaves the base as the snapshot says",
          drs.profiles["Base Profile"]["value"], 84)
    check("...with the record cleared", nvapi._load_record(), None)

    # -- switching games mid-run ------------------------------------------
    drs = FakeDrs({})
    drs.profiles["SCUM"] = {"apps": [PATH], "value": None}
    other = r"C:\Games\Other\other.exe"
    drs.profiles["Other"] = {"apps": [other], "value": 144}
    cap = make_cap(drs, base_value=None)
    cap.set_game(GAME, 84)
    nvapi.process_image_path = lambda name: other if name == "other.exe" else None
    cap.set_game("other.exe", 100)
    check("the game left behind gets its own limit back",
          drs.profiles["SCUM"]["value"], None)
    check("the new game's profile is the one steered",
          drs.profiles["Other"]["value"], 100)
    check("the record names the new game",
          (nvapi._load_record() or {}).get("profile"), "Other")

print()
print(f"{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
