"""NVIDIA frame cap through NVAPI driver settings, for the same adaptive loop.

Radeon Chill has no NVIDIA counterpart, so the cap here is the driver's own
frame limiter in the *base* profile - the same setting NVIDIA Control Panel's
"Max Frame Rate" writes. It is set and restored through an NVAPI DRS session,
which is what allows it to be moved while a game is running, exactly as the AMD
path moves Chill's min/max.

Nothing about the setting is assumed. The driver has carried several limiter
settings over the years - Frame Rate Limiter, its V2 and V3 revisions, and "Max
Frame Rate" - and which one a given driver honours has changed with it. So the
available setting ids are enumerated at open time, matched by name, written, and
read straight back: a limiter that quietly refuses the write is reported instead
of leaving the loop steering a cap that is not there.

A game that has its own profile in the driver is steered through that profile,
not the base one. The base profile only applies to an application with no
profile of its own: writing the limit there while the game's profile sits over
it changed a number the game never read, and the read-back passed because it
asked the same base profile (2026-12-11: SCUM ran at 115 FPS against a limit of
84 for a whole session). `set_game` finds the profile the driver would apply to
the running game, moves the limit there, and a record on disk says what that
profile held so a restore - in this process or the next one - can put it back.

`dfl nvidia-probe` prints what this driver actually offers, which is the first
thing to look at on a machine this has never run on.
"""
from __future__ import annotations

import ctypes
import json
import os
from ctypes import wintypes
from dataclasses import dataclass

from .adlx_chill import DATA_DIR, AdlxError, ChillState, load_snapshot

# What the game's own profile held before this app moved its limit, so a restore
# - `dfl restore`, the supervisor after a crash, or the next launch - can put it
# back. Kept beside the driver snapshot, and separate from it: the snapshot
# describes the base profile, this describes one game's.
GAME_RECORD = DATA_DIR / "nvidia_game.json"

# The same error the AMD path raises: everything above this module catches one
# driver-error type, whichever vendor produced it.
NvapiError = AdlxError

NVAPI_OK = 0
# NvU16 characters in a NvAPI_UnicodeString, so 4 KiB per string.
NVAPI_UNICODE_STRING_MAX = 2048

# The status codes that turn up on a machine this has never run on. Anything
# else prints as its number, which is enough to look it up.
STATUS_NAMES = {
    0: "NVAPI_OK",
    -1: "NVAPI_ERROR",
    -2: "NVAPI_LIBRARY_NOT_FOUND",
    -3: "NVAPI_NO_IMPLEMENTATION",
    -4: "NVAPI_API_NOT_INITIALIZED",
    -5: "NVAPI_INVALID_ARGUMENT",
    -6: "NVAPI_NVIDIA_DEVICE_NOT_FOUND",
    -7: "NVAPI_END_ENUMERATION",
    -8: "NVAPI_INVALID_HANDLE",
    -9: "NVAPI_INCOMPATIBLE_STRUCT_VERSION",
    -104: "NVAPI_NOT_SUPPORTED",
    -137: "NVAPI_INVALID_USER_PRIVILEGE",
    -158: "NVAPI_SET_NOT_ALLOWED",
    -160: "NVAPI_SETTING_NOT_FOUND",
    -163: "NVAPI_PROFILE_NOT_FOUND",
}

# Names the driver has used for its frame limiter, most recent first. The id is
# resolved from the name at runtime; these are only the order of preference.
LIMITER_NAMES = ("frame rate limiter v3", "max frame rate",
                 "frame rate limiter v2", "frame rate limiter")


@dataclass
class _Setting:
    """One driver setting: enough to restore what was there before."""

    setting_id: int
    name: str
    value: int | None      # None when the profile does not carry it at all


# NVAPI_BINARY_DATA_MAX: how many bytes a binary setting value can hold.
NVAPI_BINARY_DATA_MAX = 4096


class NVDRS_BINARY_SETTING(ctypes.Structure):
    """ndrs_binary_setting: a DWORD byte count and 4 KiB of data."""

    _pack_ = 4
    _fields_ = [("valueLength", wintypes.DWORD),
                ("valueData", ctypes.c_ubyte * NVAPI_BINARY_DATA_MAX)]


class NVDRS_SETTING_UNION(ctypes.Union):
    """One setting value: DWORD, binary, wide string, QWORD or float.

    The *binary* member is the largest one, not the string: 4100 bytes against
    the string's 4096, so the union is 4100 and NVDRS_SETTING_V1 is 12320. Both
    numbers are carried in the version field below and the driver checks them
    against its own header: a union sized by the string alone - the first
    version of this file - makes every call answer
    NVAPI_INCOMPATIBLE_STRUCT_VERSION (-9) and read back nothing, which is what
    a real RTX 3070 Ti reported for all four limiter settings (2026-12-06).
    """

    _pack_ = 4
    _fields_ = [("u32Value", wintypes.DWORD),
                ("binaryValue", NVDRS_BINARY_SETTING),
                ("wszValue", ctypes.c_wchar * NVAPI_UNICODE_STRING_MAX),
                ("u64Value", ctypes.c_uint64),
                ("f32Value", ctypes.c_float)]


class NVDRS_SETTING(ctypes.Structure):
    """NVDRS_SETTING_V1 as nvapi.h declares it, under its own `#pragma pack(4)`.

    The pack matters beyond the version: it is what puts currentValue at 8220,
    and the driver reads it there.
    """

    _pack_ = 4
    _fields_ = [
        ("version", wintypes.DWORD),
        ("settingName", ctypes.c_wchar * NVAPI_UNICODE_STRING_MAX),
        ("settingId", wintypes.DWORD),
        ("settingType", ctypes.c_int),
        ("settingLocation", ctypes.c_int),
        ("isCurrentPredefined", wintypes.DWORD),
        ("isPredefinedValid", wintypes.DWORD),
        ("predefinedValue", NVDRS_SETTING_UNION),
        ("currentValue", NVDRS_SETTING_UNION),
    ]


SETTING_VERSION = ctypes.sizeof(NVDRS_SETTING) | (1 << 16)
NVDRS_DWORD_TYPE = 0
# The enum starts at 0; 1 is the global profile, not the one being written.
NVDRS_CURRENT_PROFILE_LOCATION = 0
# -160, not -197: the wrong constant made a real "absent from this profile"
# answer look like a driver failure, and the other way round.
NVAPI_SETTING_NOT_FOUND = -160
NVAPI_END_ENUMERATION = -7


class NVML_UTILIZATION(ctypes.Structure):
    _fields_ = [("gpu", wintypes.UINT), ("memory", wintypes.UINT)]


# nvapi_QueryInterface is the export every nvapi64.dll carries; the individual
# functions were also exported by name for years, and are not on every driver:
# the first report from a machine with a current driver and a working NVIDIA card
# was "NvAPI_Initialize is missing from this driver" (2026-12-06). NVIDIA's own
# nvapi_interface.h carries these ids, and its static import library resolves to
# nothing else, so a call is looked up by id first and by name only as a fallback.
ENTRY_IDS = {
    "NvAPI_Initialize": 0x0150E828,
    "NvAPI_Unload": 0xD22BDD7E,
    "NvAPI_EnumPhysicalGPUs": 0xE5AC921F,
    "NvAPI_GPU_GetFullName": 0xCEEE8E9F,
    "NvAPI_DRS_CreateSession": 0x0694D52E,
    "NvAPI_DRS_DestroySession": 0xDAD9CFF8,
    "NvAPI_DRS_LoadSettings": 0x375DBD6B,
    "NvAPI_DRS_SaveSettings": 0xFCBC7E14,
    "NvAPI_DRS_GetBaseProfile": 0xDA8466A0,
    "NvAPI_DRS_SetSetting": 0x577DD202,
    "NvAPI_DRS_GetSetting": 0x73BF8338,
    "NvAPI_DRS_DeleteProfileSetting": 0xE4A26362,
    "NvAPI_DRS_EnumAvailableSettingIds": 0xF020614A,
    "NvAPI_DRS_GetSettingNameFromId": 0xD61CBE6E,
    "NvAPI_DRS_FindApplicationByName": 0xEEE566B2,
    "NvAPI_DRS_FindProfileByName": 0x7E4A9A0B,
    "NvAPI_DRS_GetProfileInfo": 0x61CD6FD6,
}


def _unicode(text: str) -> ctypes.Array:
    """A string in the shape the driver takes: 2048 UTF-16 units, zero-filled."""
    buffer = (ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX)()
    for index, char in enumerate(str(text)[:NVAPI_UNICODE_STRING_MAX - 1]):
        buffer[index] = ord(char)
    return buffer


def _text(buffer) -> str:
    """Read one of those back out again."""
    out: list[str] = []
    for unit in buffer:
        if not unit:
            break
        out.append(chr(unit))
    return "".join(out)


class NVDRS_PROFILE(ctypes.Structure):
    """NVDRS_PROFILE_V1: a profile's name, and how much it holds."""

    _pack_ = 4
    _fields_ = [("version", wintypes.DWORD),
                # A UTF-16 buffer, not ``c_wchar * n``: ctypes hands that shape
                # back as a Python str, and these strings are read after the
                # driver has written them, so the bytes have to stay addressable.
                ("profileName", ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX),
                ("gpuSupport", wintypes.DWORD),
                ("isPredefined", wintypes.DWORD),
                ("numOfApps", wintypes.DWORD),
                ("numOfSettings", wintypes.DWORD)]


class NVDRS_APPLICATION(ctypes.Structure):
    """NVDRS_APPLICATION_V4: the executable a profile is matched by."""

    _pack_ = 4
    _fields_ = [("version", wintypes.DWORD),
                ("isPredefined", wintypes.DWORD),
                ("appName", ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX),
                ("userFriendlyName", ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX),
                ("launcher", ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX),
                ("fileInFolder", ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX),
                ("flags", wintypes.DWORD),
                ("commandLine", ctypes.c_uint16 * NVAPI_UNICODE_STRING_MAX)]


PROFILE_VERSION = ctypes.sizeof(NVDRS_PROFILE) | (1 << 16)
APPLICATION_VERSION = ctypes.sizeof(NVDRS_APPLICATION) | (4 << 16)


def _function(lib, name: str, restype, argtypes):
    """A call exported by name - NVML's shape, which never moved behind a query."""
    try:
        fn = getattr(lib, name)
    except AttributeError as exc:
        raise NvapiError(f"{name} is missing from this driver") from exc
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


def _library_path(lib) -> str:
    """Which nvapi64.dll was loaded, for a report written on someone else's PC.

    The driver's copy lives in System32; a game or overlay that ships its own
    lands elsewhere in the search order, and that copy being old is a different
    answer from the driver not supporting a call.
    """
    try:
        # Declared, or ctypes passes the 64-bit module handle as a C int and the
        # call fails: the first report from another machine printed the bare
        # name for a DLL that had loaded from System32 just fine.
        kernel32 = ctypes.windll.kernel32
        kernel32.GetModuleFileNameW.argtypes = [wintypes.HMODULE,
                                               ctypes.c_wchar_p,
                                               wintypes.DWORD]
        kernel32.GetModuleFileNameW.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(1024)
        handle = wintypes.HMODULE(lib._handle)
        if kernel32.GetModuleFileNameW(handle, buffer, 1024):
            return buffer.value
    except Exception:  # noqa: BLE001 - the path is a nicety, not the answer
        pass
    return "nvapi64.dll"


def _status(code: int) -> str:
    """``NVAPI_NAME (-9)``, so a remote report says which call refused."""
    name = STATUS_NAMES.get(int(code))
    return f"{name} ({code})" if name else str(int(code))


def _check(what: str, code: int) -> int:
    if code != NVAPI_OK:
        raise NvapiError(f"{what} failed: NVAPI status {_status(code)}")
    return code


def _pick_limiter(names: dict[int, str]) -> tuple[int, str] | None:
    """The setting this app steers: one choice, for the loop and for the probe.

    The probe has to move the same setting the adaptive loop will move, or its
    round-trip proves the wrong thing.
    """
    by_lower = {name.strip().lower(): setting_id
                for setting_id, name in names.items()}
    for wanted in LIMITER_NAMES:
        if wanted in by_lower:
            setting_id = by_lower[wanted]
            return setting_id, names[setting_id]
    return None


def process_image_path(name: str) -> str | None:
    """The full path of a running process, by its file name.

    The driver matches an application by its full path, and PresentMon reports
    only the file name, so the path is read from the process table. None when no
    process has that name, or when Windows will not open it - the driver is then
    asked with the bare name, which it matches as well.
    """
    wanted = str(name or "").strip().lower()
    if not wanted or os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32

        class ENTRY(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD),
                        ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_void_p),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD,
                                                      wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p,
                                             ctypes.POINTER(ENTRY)]
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p,
                                            ctypes.POINTER(ENTRY)]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = ENTRY()
            entry.dwSize = ctypes.sizeof(ENTRY)
            more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                if str(entry.szExeFile).lower() == wanted:
                    # 0x1000 is PROCESS_QUERY_LIMITED_INFORMATION: enough for
                    # the path, and it is not refused for a process of the
                    # player's that runs at a higher level than this one.
                    handle = kernel32.OpenProcess(0x1000, False,
                                                  entry.th32ProcessID)
                    if handle:
                        try:
                            size = wintypes.DWORD(1024)
                            buffer = ctypes.create_unicode_buffer(1024)
                            if kernel32.QueryFullProcessImageNameW(
                                    handle, 0, buffer, ctypes.byref(size)):
                                return buffer.value or None
                        finally:
                            kernel32.CloseHandle(handle)
                more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(snapshot))
    except Exception:  # noqa: BLE001 - a name alone is still worth asking with
        return None
    return None


def _save_record(record: dict | None) -> None:
    """Remember (or forget) the game profile this app moved a limit into."""
    try:
        if record is None:
            GAME_RECORD.unlink(missing_ok=True)
        else:
            GAME_RECORD.parent.mkdir(parents=True, exist_ok=True)
            GAME_RECORD.write_text(json.dumps(record, indent=2), encoding="utf-8")
    except OSError:
        pass


def _load_record() -> dict | None:
    """The profile a previous run moved a limit into, if it left one behind."""
    try:
        data = json.loads(GAME_RECORD.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _get_value(api, session, profile,
               setting_id: int) -> tuple[int | None, int]:
    """The value in the profile and the status that produced it.

    The status comes back instead of raising because the probe prints it: on a
    machine nobody can look at, which call refused is most of the answer.
    """
    setting = NVDRS_SETTING()
    setting.version = SETTING_VERSION
    code = api.get_setting(session, profile, setting_id, ctypes.byref(setting))
    value = int(setting.currentValue.u32Value) if code == NVAPI_OK else None
    return value, int(code)


def _setting_struct(setting_id: int, value: int) -> NVDRS_SETTING:
    """A DWORD write, addressed to the setting and the profile being changed."""
    setting = NVDRS_SETTING()
    setting.version = SETTING_VERSION
    setting.settingId = setting_id
    setting.settingType = NVDRS_DWORD_TYPE
    setting.settingLocation = NVDRS_CURRENT_PROFILE_LOCATION
    setting.currentValue.u32Value = value
    return setting


# The probe's test cap: a plausible frame rate, so a driver that applies it is
# not asked for something it would clamp or refuse. The second is used when the
# profile is already at the first, so the read-back cannot be the old value.
PROBE_CAPS = (144, 120)


def _round_trip(api, session, profile, names: dict[int, str], say) -> None:
    """Move the limiter, read it back, and put the profile's own value back.

    The reads before this prove the struct and the setting ids; only a write
    proves the cap can be moved at all, and only the restore proves this app can
    leave the profile as it found it. The restore is in a `finally` because a
    diagnostic must never be the thing that leaves a cap behind - not even when
    the write itself failed halfway through, and not when it failed because the
    driver refused it.
    """
    picked = _pick_limiter(names)
    if picked is None:
        say("write round-trip: no frame-rate limiter setting in this driver")
        return
    setting_id, name = picked
    before, before_code = _get_value(api, session, profile, setting_id)
    seen = "absent" if before is None else str(before)
    tail = "" if before is not None else f"  ({_status(before_code)})"
    say(f"write round-trip on '{name}' (0x{setting_id:08X}), "
        f"base profile now: {seen}{tail}")
    target = PROBE_CAPS[0] if before != PROBE_CAPS[0] else PROBE_CAPS[1]
    moved = False
    try:
        code = int(api.set_setting(session, profile,
                                  ctypes.byref(_setting_struct(setting_id, target))))
        say(f"  NvAPI_DRS_SetSetting({target}): {_status(code)}")
        if code == NVAPI_OK:
            code = int(api.save_settings(session))
            say(f"  NvAPI_DRS_SaveSettings: {_status(code)}")
        if code == NVAPI_OK:
            after, after_code = _get_value(api, session, profile, setting_id)
            seen = "absent" if after is None else str(after)
            tail = "" if after is not None else f"  ({_status(after_code)})"
            say(f"  wrote {target}, reads back {seen}{tail}")
            moved = after == target
            say("  the frame limit moved" if moved else "  the frame limit did not move")
    except Exception as exc:  # noqa: BLE001 - the restore below matters more
        say(f"  write failed: {exc}")
    finally:
        if before is None:
            # It was not in the profile, so leaving a value behind would be this
            # diagnostic installing a cap of its own.
            code = int(api.delete_setting(session, profile, setting_id))
            say(f"  NvAPI_DRS_DeleteProfileSetting: {_status(code)}")
        else:
            code = int(api.set_setting(session, profile,
                                      ctypes.byref(_setting_struct(setting_id,
                                                                  before))))
            say(f"  NvAPI_DRS_SetSetting({before}) to put it back: {_status(code)}")
        code = int(api.save_settings(session))
        say(f"  NvAPI_DRS_SaveSettings: {_status(code)}")
        now, now_code = _get_value(api, session, profile, setting_id)
        seen = "absent" if now is None else str(now)
        tail = "" if now is not None else f"  ({_status(now_code)})"
        kept = (now is None and before is None) or (now is not None and now == before)
        say(f"  after the restore: {seen}{tail}"
            + ("  - the profile is as it was"
               if kept else "  - THE PROFILE WAS NOT PUT BACK"))
        if moved and kept:
            say("  round-trip: ok, the frame limit moves and goes back")
        elif moved:
            say("  round-trip: the frame limit moves, but the restore did not hold")
        else:
            say("  round-trip: the frame limit did not move")


class _Nvapi:
    """The handful of NVAPI calls this needs, bound once."""

    def __init__(self) -> None:
        try:
            self.lib = ctypes.WinDLL("nvapi64.dll")
        except OSError as exc:
            raise NvapiError("nvapi64.dll is not available on this system") from exc
        self.path = _library_path(self.lib)
        # Not every driver exports the functions by name, and every one exports
        # this, so it is the route the binding takes first.
        try:
            self._query = self.lib.nvapi_QueryInterface
        except AttributeError:
            self._query = None
        else:
            self._query.restype = ctypes.c_void_p
            self._query.argtypes = [wintypes.DWORD]
        self.entry = ("nvapi_QueryInterface" if self._query is not None
                      else "named exports")
        self.initialize = self._bind("NvAPI_Initialize", ctypes.c_int, [])
        self.unload = self._bind("NvAPI_Unload", ctypes.c_int, [])
        self.enum_gpus = self._bind("NvAPI_EnumPhysicalGPUs",
                                    ctypes.c_int,
                                    [ctypes.POINTER(ctypes.c_void_p),
                                     ctypes.POINTER(wintypes.DWORD)])
        self.gpu_name = self._bind("NvAPI_GPU_GetFullName",
                                   ctypes.c_int,
                                   [ctypes.c_void_p, ctypes.c_char_p])
        self.create_session = self._bind("NvAPI_DRS_CreateSession",
                                         ctypes.c_int,
                                         [ctypes.POINTER(ctypes.c_void_p)])
        self.destroy_session = self._bind("NvAPI_DRS_DestroySession",
                                          ctypes.c_int, [ctypes.c_void_p])
        self.load_settings = self._bind("NvAPI_DRS_LoadSettings",
                                        ctypes.c_int, [ctypes.c_void_p])
        self.save_settings = self._bind("NvAPI_DRS_SaveSettings",
                                        ctypes.c_int, [ctypes.c_void_p])
        self.base_profile = self._bind("NvAPI_DRS_GetBaseProfile",
                                       ctypes.c_int,
                                       [ctypes.c_void_p,
                                        ctypes.POINTER(ctypes.c_void_p)])
        self.set_setting = self._bind("NvAPI_DRS_SetSetting",
                                      ctypes.c_int,
                                      [ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.POINTER(NVDRS_SETTING)])
        self.get_setting = self._bind("NvAPI_DRS_GetSetting",
                                      ctypes.c_int,
                                      [ctypes.c_void_p, ctypes.c_void_p,
                                       wintypes.DWORD,
                                       ctypes.POINTER(NVDRS_SETTING)])
        self.delete_setting = self._bind("NvAPI_DRS_DeleteProfileSetting",
                                         ctypes.c_int,
                                         [ctypes.c_void_p, ctypes.c_void_p,
                                          wintypes.DWORD])
        self.enum_ids = self._bind("NvAPI_DRS_EnumAvailableSettingIds",
                                   ctypes.c_int,
                                   [ctypes.POINTER(wintypes.DWORD),
                                    ctypes.POINTER(wintypes.DWORD)])
        self.setting_name = self._bind("NvAPI_DRS_GetSettingNameFromId",
                                       ctypes.c_int,
                                       [wintypes.DWORD, ctypes.c_wchar_p])
        self.find_application = self._bind(
            "NvAPI_DRS_FindApplicationByName", ctypes.c_int,
            [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint16),
             ctypes.POINTER(ctypes.c_void_p),
             ctypes.POINTER(NVDRS_APPLICATION)])
        self.find_profile = self._bind(
            "NvAPI_DRS_FindProfileByName", ctypes.c_int,
            [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint16),
             ctypes.POINTER(ctypes.c_void_p)])
        self.profile_info = self._bind(
            "NvAPI_DRS_GetProfileInfo", ctypes.c_int,
            [ctypes.c_void_p, ctypes.c_void_p,
             ctypes.POINTER(NVDRS_PROFILE)])

    def _bind(self, name: str, restype, argtypes):
        """One call, by id through the query interface, by name only if it must.

        A driver that answers the query with nothing and does not export the
        name cannot be driven at all, so the error names both routes and the id
        it tried - that is what a report from another machine has to say.
        """
        entry_id = ENTRY_IDS[name]
        if self._query is not None:
            address = self._query(entry_id)
            if address:
                return ctypes.CFUNCTYPE(restype, *argtypes)(address)
        try:
            fn = getattr(self.lib, name)
        except AttributeError as exc:
            raise NvapiError(
                f"{name} is missing from this driver: "
                f"nvapi_QueryInterface(0x{entry_id:08X}) answered nothing and "
                "the function is not exported by name") from exc
        fn.restype = restype
        fn.argtypes = argtypes
        return fn


class NvidiaCap:
    """The frame limiter of an NVIDIA driver, presented like ``ChillCap``.

    The interface is deliberately the AMD one - ``state``, ``apply_cap``,
    ``restore``, ``read_usage``, ``read_power`` - because the adaptive loop must
    not know which vendor it is steering.
    """

    # See ``ChillCap.backend``: the words a note uses depend on the driver, and
    # this is the one fact the loop needs about which vendor it is steering.
    backend = "nvidia"

    def __init__(self) -> None:
        self._api = _Nvapi()
        _check("NvAPI_Initialize", self._api.initialize())
        self._session = ctypes.c_void_p()
        _check("NvAPI_DRS_CreateSession", self._api.create_session(ctypes.byref(self._session)))
        _check("NvAPI_DRS_LoadSettings", self._api.load_settings(self._session))
        self._profile = ctypes.c_void_p()
        _check("NvAPI_DRS_GetBaseProfile",
               self._api.base_profile(self._session, ctypes.byref(self._profile)))
        self._gpu = self._physical_gpu()
        self._limiter = self._find_limiter()
        # The game's own profile, once one is followed. Until then the base
        # profile above is the one that applies to everything.
        self._game = None
        self._game_title = ""
        self._game_path = ""
        self._game_before: int | None = None
        self._nvml = _Nvml()
        # Every NVIDIA GPU this binding can drive is a discrete card; the flag
        # exists so both backends answer ``discrete`` and the choice between
        # them needs no vendor test.
        self.discrete: bool | None = True
        # The driver's own range: NVIDIA accepts 1..1000, and the loop's band is
        # a frame rate rather than a percentage, so the driver's limits are what
        # bound it, exactly as Chill's range does on the AMD path.
        self.min_limit = 30
        # 1000 is the top of the driver's own range for the per-profile frame
        # limiter. Keeping 300 here silently capped a 480 Hz panel at 300 on
        # this path, where the Radeon path was only ever limited by Chill's
        # range: the loop raises until busy says stop, and there was nothing
        # for it to reach.
        self.max_limit = 1000
        self.step = 1

    # -- identity ---------------------------------------------------------
    def _physical_gpu(self) -> int:
        handles = (ctypes.c_void_p * 64)()
        count = wintypes.DWORD(64)
        _check("NvAPI_EnumPhysicalGPUs",
               self._api.enum_gpus(handles, ctypes.byref(count)))
        return handles[0] if count.value else None

    @property
    def gpu_name(self) -> str:
        if not self._gpu:
            return "NVIDIA GPU"
        buffer = ctypes.create_string_buffer(96)
        if self._api.gpu_name(self._gpu, buffer) != NVAPI_OK:
            return "NVIDIA GPU"
        return buffer.value.decode("mbcs", "replace") or "NVIDIA GPU"

    # -- the setting -------------------------------------------------------
    def _names(self) -> dict[int, str]:
        ids = (wintypes.DWORD * 4096)()
        count = wintypes.DWORD(4096)
        code = self._api.enum_ids(ids, ctypes.byref(count))
        # -7 only means the array was filled to its limit; count still says how
        # many ids are there. Anything else is a real failure and is reported.
        if code not in (NVAPI_OK, NVAPI_END_ENUMERATION):
            _check("NvAPI_DRS_EnumAvailableSettingIds", code)
        found: dict[int, str] = {}
        for index in range(min(count.value, 4096)):
            # The driver writes up to NVAPI_UNICODE_STRING_MAX characters; a
            # smaller buffer is an overflow, not a truncation.
            buffer = ctypes.create_unicode_buffer(NVAPI_UNICODE_STRING_MAX)
            if self._api.setting_name(ids[index], buffer) == NVAPI_OK:
                found[int(ids[index])] = buffer.value
        return found

    def _find_limiter(self) -> _Setting:
        names = self._names()
        picked = _pick_limiter(names)
        if picked is not None:
            setting_id, name = picked
            return _Setting(setting_id, name,
                            self._read(self._profile, setting_id))
        similar = sorted({name for name in names.values()
                          if "limit" in name.lower() or "fps" in name.lower()})
        raise NvapiError(
            f"this driver has no frame-rate-limiter setting (looked for "
            f"{', '.join(LIMITER_NAMES)}; {len(names)} setting(s) enumerated, "
            f"limiter-like names: {', '.join(similar) or 'none'})")

    # -- which profile is being steered ------------------------------------
    @property
    def _active(self) -> ctypes.c_void_p:
        """The profile the limiter is written to: the game's, or the base one."""
        return self._game if self._game else self._profile

    def _profile_name(self, profile) -> str:
        """The driver's own name for a profile handle; "" when it will not say."""
        info = NVDRS_PROFILE()
        info.version = PROFILE_VERSION
        code = self._api.profile_info(self._session, profile, ctypes.byref(info))
        if code != NVAPI_OK:
            return ""
        return _text(info.profileName).strip()

    def _profile_by_path(self, path: str) -> tuple[object, str]:
        """(handle, name) of the profile the driver applies to this executable.

        FindApplicationByName is the driver's own answer to "which profile does
        this exe get" - the same one NVIDIA Control Panel shows for the game.
        ``None`` when no profile maps it, which is also the answer from a driver
        that does not implement the call: the base profile then applies, and it
        is still steered exactly as before.
        """
        if not path:
            return None, ""
        profile = ctypes.c_void_p()
        app = NVDRS_APPLICATION()
        app.version = APPLICATION_VERSION
        try:
            code = self._api.find_application(
                self._session, _unicode(path), ctypes.byref(profile),
                ctypes.byref(app))
        except Exception:  # noqa: BLE001 - no per-app answer is survivable
            return None, ""
        if code != NVAPI_OK or not profile.value:
            return None, ""
        return (profile, self._profile_name(profile)
                or _text(app.userFriendlyName).strip()
                or _text(app.appName).strip()
                or str(path))

    def _read(self, profile, setting_id: int) -> int | None:
        """The value in that profile, or None when it carries no such setting.

        Every status but "not there" is raised: a read that failed is not the
        same as a setting that is absent, and ``restore`` deletes what it
        believes was never there - on a transient error that would be this app
        removing the player's own Max Frame Rate.
        """
        value, code = _get_value(self._api, self._session, profile, setting_id)
        if code == NVAPI_SETTING_NOT_FOUND:
            return None
        _check(f"NvAPI_DRS_GetSetting(0x{setting_id:08X})", code)
        return value

    def _write(self, profile, value: int) -> None:
        """Write the limiter and prove the driver kept it."""
        setting = _setting_struct(self._limiter.setting_id, value)
        _check("NvAPI_DRS_SetSetting",
               self._api.set_setting(self._session, profile,
                                     ctypes.byref(setting)))
        _check("NvAPI_DRS_SaveSettings", self._api.save_settings(self._session))
        actual = self._read(profile, self._limiter.setting_id)
        if actual is not None and int(actual) != int(value):
            raise NvapiError(
                f"the driver took the write but reads back {actual} instead of "
                f"{value} for '{self._limiter.name}' (id 0x"
                f"{self._limiter.setting_id:08X})")

    def _delete(self, profile) -> None:
        """Remove the setting from that profile, and prove it is gone."""
        _check("NvAPI_DRS_DeleteProfileSetting",
               self._api.delete_setting(self._session, profile,
                                        self._limiter.setting_id))
        _check("NvAPI_DRS_SaveSettings", self._api.save_settings(self._session))
        left = self._read(profile, self._limiter.setting_id)
        if left is not None:
            raise NvapiError(
                f"the limiter was deleted but still reads back {left} for "
                f"'{self._limiter.name}' (id 0x{self._limiter.setting_id:08X})")

    # -- the game's own profile --------------------------------------------
    def set_game(self, process: str | None, cap: int | None = None) -> str:
        """Steer the profile the driver applies to this game.

        A game with its own profile in the driver is not governed by the base
        profile, so a limit written there is saved, read back clean, and never
        applied: 2026-12-11, SCUM ran 115 FPS against a limit of 84 for a whole
        session and the loop could only report that the limit was not in force.

        The game's own profile is found by the driver's answer for the game's
        path, the limit is moved into it, and what the profile held before is
        written to disk so a restore can put it back. A game with no profile of
        its own keeps the base profile, which is what applies to it.

        Returns one sentence for the window, or "" when there is nothing to say.
        """
        self._leave_game()
        name = str(process or "").strip()
        if not name:
            return ""
        path = process_image_path(name) or name
        profile, title = self._profile_by_path(path)
        if profile is None and path != name:
            profile, title = self._profile_by_path(name)
        if profile is None:
            # No profile means the base one is what applies to this game, so
            # that is where the number goes - unchanged behaviour for it.
            if cap is not None:
                self._write(self._profile, int(cap))
            return (f"{name} has no profile of its own in the NVIDIA driver: "
                    "the frame limit is written to the base profile")
        before = self._read(profile, self._limiter.setting_id)
        self._game = profile
        self._game_title = title
        self._game_path = path
        self._game_before = before
        _save_record({"profile": title, "path": path,
                      "filename": name, "value": before})
        # The base profile governs everything else, so it goes back to what it
        # held before this run: a ceiling written there would cap every other
        # application at a number meant for this one game.
        self._base_as_found()
        if cap is not None:
            self._write(profile, int(cap))
        return (f"{name} has its own profile in the NVIDIA driver "
                f"('{title}'): the frame limit is written there, where the "
                "game reads it")

    def _base_as_found(self) -> None:
        """Put the base profile back to the value it had when this opened."""
        wanted = self._limiter.value
        current = self._read(self._profile, self._limiter.setting_id)
        if wanted is None:
            if current is not None:
                self._delete(self._profile)
        elif current != wanted:
            self._write(self._profile, int(wanted))

    def _leave_game(self) -> None:
        """Hand the game's own profile back, then steer the base one again.

        Called when the loop changes which game it follows: the old title's
        profile is owed its own setting back at once, because that game may run
        again in a minute and a limit left in it would be this app's, not the
        player's.
        """
        record: dict | None
        if self._game:
            record = {"profile": self._game_title, "path": self._game_path,
                      "value": self._game_before}
            self._game = None
        else:
            record = None
        if record is not None:
            try:
                self._restore_record(record)
            except Exception:  # noqa: BLE001 - the next restore tries again
                return
            _save_record(None)

    def _restore_record(self, record: dict) -> None:
        """Put one recorded game profile back the way it was found."""
        profile = None
        title = str(record.get("profile") or "")
        if title:
            found = ctypes.c_void_p()
            try:
                code = self._api.find_profile(self._session, _unicode(title),
                                             ctypes.byref(found))
            except Exception:  # noqa: BLE001 - the path below is the fallback
                code = NVAPI_OK + 1
            if code == NVAPI_OK and found.value:
                profile = found
        if profile is None:
            path = str(record.get("path") or record.get("filename") or "")
            profile = self._profile_by_path(path)[0]
        if profile is None:
            # The profile is gone, so nothing of this app's can be left in it.
            return
        value = record.get("value")
        if value is None:
            self._delete(profile)
        else:
            self._write(profile, int(value))

    # -- the ChillCap surface ---------------------------------------------
    def state(self) -> ChillState:
        value = self._read(self._active, self._limiter.setting_id) or 0
        fps = int(value)
        return ChillState(enabled=fps > 0, min_fps=fps, max_fps=fps)

    def apply_cap(self, target: int) -> int:
        target = max(self.min_limit, min(self.max_limit, int(target)))
        if self.state().max_fps == target and self.state().enabled:
            return target
        self._write(self._active, target)
        return target

    def _restore_target(self, state: ChillState) -> int | None:
        """What the profile should read once the restore is done.

        ``None`` means "no setting at all". The snapshot is the only record of
        what was there before this app touched anything: by the time a restore
        runs - always in a new process, ``dfl restore`` or the supervisor after
        a crash - the value in the profile is this app's own cap, so asking the
        profile is asking itself. That is how a base profile that started with
        no limiter got a 0 written into it instead of being left alone.

        A cap that was off is therefore deleted too, rather than written back as
        a 0: NVIDIA Control Panel shows "Off" for both, and a 0 this app wrote is
        indistinguishable from one the user set once the process that wrote it
        is gone.
        """
        return int(state.max_fps) if state.enabled else None

    def restore(self, state: ChillState) -> None:
        """Put back what the profiles had: the game's, then the base one.

        The game's profile is the one this run wrote last, and the base profile
        is the one the snapshot describes. Both are put back, so a stop leaves
        no limit anywhere - including a game profile a crashed earlier run never
        handed back, which is what the record on disk is for.
        """
        record = None
        if self._game:
            record = {"profile": self._game_title, "path": self._game_path,
                      "value": self._game_before}
            self._game = None
        else:
            record = _load_record()
        if record is not None:
            self._restore_record(record)
            _save_record(None)
        target = self._restore_target(state)
        if target is None:
            self._delete(self._profile)
        else:
            self._write(self._profile, int(target))

    def restore_verified(self, state: ChillState) -> None:
        """Restore and prove the driver took it, or raise.

        The same contract as the AMD path, because the same two callers use it:
        `dfl restore`, and the supervisor's restore after a crash. It was missing
        here, and both of those would have failed on an AttributeError and
        reported a restore that was never attempted.
        """
        self.restore(state)
        target = self._restore_target(state)
        actual = self._read(self._profile, self._limiter.setting_id)
        if actual != target:
            raise NvapiError(
                "the driver did not take the restore: wanted "
                f"{'no limiter' if target is None else target}, reads back "
                f"{'no limiter' if actual is None else actual}")

    def disable(self) -> None:
        """Remove the cap the way `restore` does, leaving no setting behind.

        `dfl off` runs in its own process, so a limiter this app created looks
        like the profile's own by the time it gets here. The snapshot is what
        says otherwise: with a record that there was no cap before, the setting
        is deleted rather than left as a 0 in the user's driver settings. With
        no record at all, a setting that is already absent is left alone and
        anything else is turned off.

        A game profile this app moved a limit into is settled first, from its
        own record: that limit is this app's, whatever the base profile says.
        """
        record = _load_record()
        if record is not None:
            self._restore_record(record)
            _save_record(None)
        if self._read(self._profile, self._limiter.setting_id) is None:
            return                        # already nothing there
        snapshot = load_snapshot()
        had_cap = (snapshot.enabled if snapshot is not None
                   else self._limiter.value is not None)
        if had_cap:
            self._write(self._profile, 0)  # the profile's own limiter: NVIDIA's off
        else:
            self._delete(self._profile)

    # -- telemetry ---------------------------------------------------------
    def read_usage(self) -> float | None:
        return self._nvml.utilization()

    def read_power(self) -> float | None:
        return self._nvml.power()

    def read_fps(self) -> float | None:
        """No driver-side frame counter exists here; the loop's own windows are
        the only frame rate this build knows."""
        return None

    def read_fps_now(self) -> float | None:
        return None

    def close(self) -> None:
        try:
            if self._session:
                self._api.destroy_session(self._session)
                self._session = ctypes.c_void_p()
        except Exception:  # noqa: BLE001 - shutdown must never raise
            pass

    def __enter__(self) -> "NvidiaCap":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


class _Nvml:
    """Utilisation and power from NVML; None everywhere if it is unavailable."""

    def __init__(self) -> None:
        self._handle = None
        try:
            lib = ctypes.WinDLL("nvml.dll")
            init = _function(lib, "nvmlInit_v2", ctypes.c_int, [])
            get = _function(lib, "nvmlDeviceGetHandleByIndex_v2", ctypes.c_int,
                            [wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)])
            self._util = _function(lib, "nvmlDeviceGetUtilizationRates",
                                   ctypes.c_int,
                                   [ctypes.c_void_p,
                                    ctypes.POINTER(NVML_UTILIZATION)])
            self._power = _function(lib, "nvmlDeviceGetPowerUsage", ctypes.c_int,
                                    [ctypes.c_void_p,
                                     ctypes.POINTER(wintypes.UINT)])
            if init() != 0:
                return
            handle = ctypes.c_void_p()
            if get(0, ctypes.byref(handle)) != 0:
                return
            self._handle = handle
        except Exception:  # noqa: BLE001 - telemetry is optional
            self._handle = None

    def utilization(self) -> float | None:
        if not self._handle:
            return None
        util = NVML_UTILIZATION()
        if self._util(self._handle, ctypes.byref(util)) != 0:
            return None
        return float(util.gpu)

    def power(self) -> float | None:
        if not self._handle:
            return None
        milliwatts = wintypes.UINT()
        if self._power(self._handle, ctypes.byref(milliwatts)) != 0:
            return None
        return milliwatts.value / 1000.0


def available_names() -> list[str]:
    """The NVIDIA cards this driver reports, by name; [] when it refuses.

    A list rather than an exception: on a Radeon-only machine nvapi64.dll is
    simply not there, and that is an answer - ``open_limiter`` asks this before
    deciding whether an integrated Radeon should give way to an NVIDIA card.
    The names, not just a count, because a machine that is limiting on the
    Radeon should still be able to say which NVIDIA card it is stepping past.
    """
    try:
        api = _Nvapi()
        if api.initialize() != NVAPI_OK:
            return []
        handles = (ctypes.c_void_p * 64)()
        count = wintypes.DWORD(64)
        if api.enum_gpus(handles, ctypes.byref(count)) != NVAPI_OK:
            return []
        names = []
        for index in range(int(count.value)):
            buffer = ctypes.create_string_buffer(96)
            if api.gpu_name(handles[index], buffer) != NVAPI_OK:
                continue
            name = buffer.value.decode("mbcs", "replace").strip()
            if name:
                names.append(name)
        # Left initialized on purpose: a driver that has been unloaded is not
        # always willing to initialize again in the same process, and the caller
        # may be about to open the real NvidiaCap a moment later.
        return names
    except Exception:  # noqa: BLE001 - no NVAPI is the normal AMD answer
        return []


def available_gpus() -> int:
    """How many NVIDIA GPUs this driver reports; 0 when NVAPI is not usable."""
    return len(available_names())


def probe(note=None, write: bool = False) -> list[tuple[int, str, int | None, str]]:
    """Every limiter-like setting this driver offers, for `nvidia-probe`.

    ``note`` is called with one line per step. A machine this build has never
    run on then reports how far it got and which call refused - the first
    failure alone says too little when the answer is, for example, the driver
    rejecting the struct version rather than a missing setting.

    With ``write``, it ends with a round-trip: the limiter the adaptive loop
    would steer is moved to a test cap, read back, and put back the way it was
    found. Reads only prove the struct and the ids; a write is what the cap path
    actually does, and a restore that holds is what keeps a stop from leaving a
    cap on the machine. It is not done by default because the startup self-test
    calls this too, and a launch must not move a cap.
    """

    def say(text: str) -> None:
        if note is not None:
            note(text)

    api = _Nvapi()
    # The path and the route the calls were bound by: an old nvapi64.dll copied
    # in by a game, and a driver that exports nothing by name, are the two
    # failures this report has already had to tell apart (2026-12-06).
    say(f"library: {api.path}")
    say(f"entry: {api.entry}")
    say(f"settings struct {ctypes.sizeof(NVDRS_SETTING)} bytes "
        f"(version 0x{SETTING_VERSION:08X})")
    code = api.initialize()
    say(f"NvAPI_Initialize: {_status(code)}")
    _check("NvAPI_Initialize", code)
    session = ctypes.c_void_p()
    code = api.create_session(ctypes.byref(session))
    say(f"NvAPI_DRS_CreateSession: {_status(code)}")
    _check("NvAPI_DRS_CreateSession", code)
    try:
        code = api.load_settings(session)
        say(f"NvAPI_DRS_LoadSettings: {_status(code)}")
        _check("NvAPI_DRS_LoadSettings", code)
        profile = ctypes.c_void_p()
        code = api.base_profile(session, ctypes.byref(profile))
        say(f"NvAPI_DRS_GetBaseProfile: {_status(code)}")
        _check("NvAPI_DRS_GetBaseProfile", code)
        handles = (ctypes.c_void_p * 64)()
        gpus = wintypes.DWORD(64)
        code = api.enum_gpus(handles, ctypes.byref(gpus))
        say(f"NvAPI_EnumPhysicalGPUs: {_status(code)}, {gpus.value} GPU(s)")
        if code == NVAPI_OK and gpus.value:
            buffer = ctypes.create_string_buffer(96)
            if api.gpu_name(handles[0], buffer) == NVAPI_OK:
                say("GPU: " + buffer.value.decode("mbcs", "replace"))
        ids = (wintypes.DWORD * 4096)()
        count = wintypes.DWORD(4096)
        code = api.enum_ids(ids, ctypes.byref(count))
        say(f"NvAPI_DRS_EnumAvailableSettingIds: {_status(code)}, "
            f"{count.value} id(s)")
        if code not in (NVAPI_OK, NVAPI_END_ENUMERATION):
            _check("NvAPI_DRS_EnumAvailableSettingIds", code)
        rows: list[tuple[int, str, int | None, str]] = []
        limiter_like: list[str] = []
        # Every id this driver names, so the round-trip picks its setting by the
        # same rule the loop does rather than by a second, drifting one.
        names: dict[int, str] = {}
        for index in range(min(count.value, 4096)):
            buffer = ctypes.create_unicode_buffer(NVAPI_UNICODE_STRING_MAX)
            if api.setting_name(ids[index], buffer) != NVAPI_OK:
                continue
            name = buffer.value
            setting_id = int(ids[index])
            names[setting_id] = name
            lower = name.lower()
            if "limit" in lower or "fps" in lower:
                limiter_like.append(name)
            if "frame rate" not in lower and "fps" not in lower:
                continue
            value, read = _get_value(api, session, profile, setting_id)
            rows.append((setting_id, name, value, _status(read)))
        say(f"limiter-like names: {', '.join(sorted(limiter_like)) or 'none'}")
        if write:
            _round_trip(api, session, profile, names, say)
        return rows
    finally:
        try:
            api.destroy_session(session)
        except Exception:  # noqa: BLE001
            pass
