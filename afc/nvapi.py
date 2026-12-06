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

This is a prototype: the base profile applies to every application rather than
to one game, and the value encoding below is the one the read-back confirms.
`afc nvidia-probe` prints what this driver actually offers, which is the first
thing to look at on a machine this has never run on.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from .adlx_chill import AdlxError, ChillState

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


class NVAPI_BINARY_DATA(ctypes.Structure):
    _fields_ = [("version", wintypes.DWORD), ("dataSize", wintypes.DWORD),
                ("data", ctypes.c_void_p)]


class NVDRS_SETTING_UNION(ctypes.Union):
    """One setting value: a DWORD, a binary blob, or a wide string.

    The string member is a 2048-character array, so the union is 4 KiB and the
    whole NVDRS_SETTING_V1 is 12312 bytes. That size is what the version field
    below carries, and the driver checks it: a smaller union here makes every
    call answer NVAPI_INCOMPATIBLE_STRUCT_VERSION (-9) and quietly returns
    nothing, which is how the frame limiter went missing on a real NVIDIA card.
    """

    _fields_ = [("dwordValue", wintypes.DWORD),
                ("binaryValue", NVAPI_BINARY_DATA),
                ("uniStringValue", ctypes.c_wchar * NVAPI_UNICODE_STRING_MAX)]


class NVDRS_SETTING(ctypes.Structure):
    """NVDRS_SETTING_V1, as nvapi.h declares it (name buffer and two unions)."""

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


def _function(lib, name: str, restype, argtypes):
    try:
        fn = getattr(lib, name)
    except AttributeError as exc:
        raise NvapiError(f"{name} is missing from this driver") from exc
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


def _status(code: int) -> str:
    """``NVAPI_NAME (-9)``, so a remote report says which call refused."""
    name = STATUS_NAMES.get(int(code))
    return f"{name} ({code})" if name else str(int(code))


def _check(what: str, code: int) -> int:
    if code != NVAPI_OK:
        raise NvapiError(f"{what} failed: NVAPI status {_status(code)}")
    return code


class _Nvapi:
    """The handful of NVAPI calls this needs, bound once."""

    def __init__(self) -> None:
        try:
            self.lib = ctypes.WinDLL("nvapi64.dll")
        except OSError as exc:
            raise NvapiError("nvapi64.dll is not available on this system") from exc
        self.initialize = _function(self.lib, "NvAPI_Initialize",
                                    ctypes.c_int, [])
        self.unload = _function(self.lib, "NvAPI_Unload", ctypes.c_int, [])
        self.enum_gpus = _function(self.lib, "NvAPI_EnumPhysicalGPUs",
                                   ctypes.c_int,
                                   [ctypes.POINTER(ctypes.c_void_p),
                                    ctypes.POINTER(wintypes.DWORD)])
        self.gpu_name = _function(self.lib, "NvAPI_GPU_GetFullName",
                                  ctypes.c_int,
                                  [ctypes.c_void_p, ctypes.c_char_p])
        self.create_session = _function(self.lib, "NvAPI_DRS_CreateSession",
                                        ctypes.c_int,
                                        [ctypes.POINTER(ctypes.c_void_p)])
        self.destroy_session = _function(self.lib, "NvAPI_DRS_DestroySession",
                                         ctypes.c_int, [ctypes.c_void_p])
        self.load_settings = _function(self.lib, "NvAPI_DRS_LoadSettings",
                                       ctypes.c_int, [ctypes.c_void_p])
        self.save_settings = _function(self.lib, "NvAPI_DRS_SaveSettings",
                                       ctypes.c_int, [ctypes.c_void_p])
        self.base_profile = _function(self.lib, "NvAPI_DRS_GetBaseProfile",
                                      ctypes.c_int,
                                      [ctypes.c_void_p,
                                       ctypes.POINTER(ctypes.c_void_p)])
        self.set_setting = _function(self.lib, "NvAPI_DRS_SetSetting",
                                     ctypes.c_int,
                                     [ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.POINTER(NVDRS_SETTING)])
        self.get_setting = _function(self.lib, "NvAPI_DRS_GetSetting",
                                     ctypes.c_int,
                                     [ctypes.c_void_p, ctypes.c_void_p,
                                      wintypes.DWORD,
                                      ctypes.POINTER(NVDRS_SETTING)])
        self.delete_setting = _function(self.lib, "NvAPI_DRS_DeleteProfileSetting",
                                        ctypes.c_int,
                                        [ctypes.c_void_p, ctypes.c_void_p,
                                         wintypes.DWORD])
        self.enum_ids = _function(self.lib, "NvAPI_DRS_EnumAvailableSettingIds",
                                  ctypes.c_int,
                                  [ctypes.POINTER(wintypes.DWORD),
                                   ctypes.POINTER(wintypes.DWORD)])
        self.setting_name = _function(self.lib, "NvAPI_DRS_GetSettingNameFromId",
                                      ctypes.c_int,
                                      [wintypes.DWORD, ctypes.c_wchar_p])


class NvidiaCap:
    """The frame limiter of an NVIDIA driver, presented like ``ChillCap``.

    The interface is deliberately the AMD one - ``state``, ``apply_cap``,
    ``restore``, ``read_usage``, ``read_power`` - because the adaptive loop must
    not know which vendor it is steering.
    """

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
        self._nvml = _Nvml()
        # The driver's own range: NVIDIA accepts 1..1000, and the loop's band is
        # a frame rate rather than a percentage, so the driver's limits are what
        # bound it, exactly as Chill's range does on the AMD path.
        self.min_limit = 30
        self.max_limit = 300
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
        by_lower = {name.strip().lower(): setting_id
                    for setting_id, name in names.items()}
        for wanted in LIMITER_NAMES:
            if wanted in by_lower:
                setting_id = by_lower[wanted]
                name = names[setting_id]
                return _Setting(setting_id, name, self._read(setting_id))
        similar = sorted({name for name in names.values()
                          if "limit" in name.lower() or "fps" in name.lower()})
        raise NvapiError(
            f"this driver has no frame-rate-limiter setting (looked for "
            f"{', '.join(LIMITER_NAMES)}; {len(names)} setting(s) enumerated, "
            f"limiter-like names: {', '.join(similar) or 'none'})")

    def _read(self, setting_id: int) -> int | None:
        """The value in this profile, or None when the profile has no such setting.

        Every other status is raised: a read that failed is not the same as a
        setting that is not there, and ``restore`` deletes what it believes was
        never there - on a transient error that would be this app removing the
        user's Max Frame Rate.
        """
        setting = NVDRS_SETTING()
        setting.version = SETTING_VERSION
        code = self._api.get_setting(self._session, self._profile, setting_id,
                                     ctypes.byref(setting))
        if code == NVAPI_SETTING_NOT_FOUND:
            return None
        _check(f"NvAPI_DRS_GetSetting(0x{setting_id:08X})", code)
        return int(setting.currentValue.dwordValue)

    def _write(self, value: int) -> None:
        """Write the limiter and prove the driver kept it."""
        setting = NVDRS_SETTING()
        setting.version = SETTING_VERSION
        setting.settingId = self._limiter.setting_id
        setting.settingType = NVDRS_DWORD_TYPE
        setting.settingLocation = NVDRS_CURRENT_PROFILE_LOCATION
        setting.currentValue.dwordValue = value
        _check("NvAPI_DRS_SetSetting",
               self._api.set_setting(self._session, self._profile,
                                     ctypes.byref(setting)))
        _check("NvAPI_DRS_SaveSettings", self._api.save_settings(self._session))
        actual = self._read(self._limiter.setting_id)
        if actual is not None and int(actual) != int(value):
            raise NvapiError(
                f"the driver took the write but reads back {actual} instead of "
                f"{value} for '{self._limiter.name}' (id 0x"
                f"{self._limiter.setting_id:08X})")

    # -- the ChillCap surface ---------------------------------------------
    def state(self) -> ChillState:
        value = self._read(self._limiter.setting_id) or 0
        fps = int(value)
        return ChillState(enabled=fps > 0, min_fps=fps, max_fps=fps)

    def apply_cap(self, target: int) -> int:
        target = max(self.min_limit, min(self.max_limit, int(target)))
        if self.state().max_fps == target and self.state().enabled:
            return target
        self._write(target)
        return target

    def restore(self, state: ChillState) -> None:
        """Put back what the profile had: a value, or no setting at all."""
        if self._limiter.value is None:
            # It was not in the profile before this app touched it, so leaving a
            # value behind would be this app's cap surviving a stop.
            self._api.delete_setting(self._session, self._profile,
                                     self._limiter.setting_id)
            self._api.save_settings(self._session)
            return
        self._write(int(state.max_fps) if state.enabled else int(state.min_fps))

    def disable(self) -> None:
        self._write(0)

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


def probe(note=None) -> list[tuple[int, str, int | None, str]]:
    """Every limiter-like setting this driver offers, for `nvidia-probe`.

    ``note`` is called with one line per step. A machine this build has never
    run on then reports how far it got and which call refused - the first
    failure alone says too little when the answer is, for example, the driver
    rejecting the struct version rather than a missing setting.
    """

    def say(text: str) -> None:
        if note is not None:
            note(text)

    api = _Nvapi()
    say(f"library: {getattr(api.lib, '_name', 'nvapi64.dll')}, "
        f"settings struct {ctypes.sizeof(NVDRS_SETTING)} bytes "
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
        for index in range(min(count.value, 4096)):
            buffer = ctypes.create_unicode_buffer(NVAPI_UNICODE_STRING_MAX)
            if api.setting_name(ids[index], buffer) != NVAPI_OK:
                continue
            name = buffer.value
            lower = name.lower()
            if "limit" in lower or "fps" in lower:
                limiter_like.append(name)
            if "frame rate" not in lower and "fps" not in lower:
                continue
            setting = NVDRS_SETTING()
            setting.version = SETTING_VERSION
            read = api.get_setting(session, profile, ids[index],
                                   ctypes.byref(setting))
            value = (int(setting.currentValue.dwordValue)
                     if read == NVAPI_OK else None)
            rows.append((int(ids[index]), name, value, _status(read)))
        say(f"limiter-like names: {', '.join(sorted(limiter_like)) or 'none'}")
        return rows
    finally:
        try:
            api.destroy_session(session)
        except Exception:  # noqa: BLE001
            pass
