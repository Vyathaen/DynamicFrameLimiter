"""Driver-level frame cap control through AMD ADLX (Radeon Chill).

Radeon Chill with Min FPS == Max FPS is a cap enforced by the GPU scheduler: no
hook is injected into the game, so changing it does not restage the game's
present path the way an RTSS profile reload does.  Unlike FRTC - which AMD
documents as "exit the game, change it, start the game again" - Chill targets
are designed to be changed while a game is running (that is what the in-game
overlay and the Alt+F11 toggle do), which is what makes an adaptive cap usable.

Two driver rules are enforced by ADLX and are handled here:

* Chill rejects target writes while the feature is disabled, so enabling comes
  first and the state is restored only after the values are written.
* Chill rejects Min > Max at any instant, so the far end is widened first when
  raising (Max, then Min) and narrowed first when lowering (Min, then Max).

Every change is made after snapshotting the user's existing Chill settings, and
`restore` puts them back exactly.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

from . import DATA_FOLDER, LEGACY_DATA_FOLDER


def _migrate(old: Path, new: Path) -> None:
    """Move what an older install wrote under the app's previous name.

    The folder holds two things worth keeping across a rename: the caps and usage
    bands learned per game, and a snapshot that may still have to put the user's
    Chill settings back. A rename is instant on one volume; the copy covers the
    case where the two paths are not on one.
    """
    if new.exists() or not old.is_dir():
        return
    try:
        old.rename(new)
        return
    except OSError:
        pass  # another process may still hold the old folder open
    try:
        shutil.copytree(old, new, dirs_exist_ok=True)
    except OSError:
        return  # unreadable just means this session starts from measurement
    # The copy is the live folder now; a second copy would only go stale.
    shutil.rmtree(old, ignore_errors=True)


def _data_dir() -> Path:
    """Where settings snapshots and reports live.

    Never next to the code: a frozen build unpacks to a temporary directory that
    disappears when the process ends, which would lose the snapshot that exists
    to put the user's Chill settings back after a crash.
    """
    root = os.environ.get("LOCALAPPDATA")
    if root:
        folder = Path(root) / DATA_FOLDER
        _migrate(Path(root) / LEGACY_DATA_FOLDER, folder)
    else:
        folder = Path.home() / ".adaptiveframerlimiter"
        _migrate(Path.home() / ".adaptiveframecap", folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return Path.cwd()
    return folder


DATA_DIR = _data_dir()
SNAPSHOT_PATH = DATA_DIR / "chill_snapshot.json"

# Anti-Lag is the one setting the cap turns off to exist, and it has to be given
# back even when this process does not survive to do it. The restore that matters
# most runs in its own process after a crash, so the fact is kept on disk.
#
# What it records is only that the cap took the setting - never the value to put
# back. A snapshot is written once, when the program starts, and a restore can
# come hours later; writing its old value back would overrule Anti-Lag that the
# player switched on or off themselves in the meantime.
ANTI_LAG_PATH = DATA_DIR / "anti_lag_cleared.flag"


def note_anti_lag_cleared() -> None:
    """Remember that the cap turned Anti-Lag off, so a restore can give it back."""
    try:
        ANTI_LAG_PATH.write_text("the cap turned Anti-Lag off\n", encoding="utf-8")
    except OSError:
        pass  # a restore that cannot know is the behaviour this replaces


def anti_lag_cleared() -> bool:
    """Whether the cap is holding Anti-Lag's setting for the player."""
    try:
        return ANTI_LAG_PATH.exists()
    except OSError:
        return False


def clear_anti_lag_note() -> None:
    """The setting is back: nothing is owed to Anti-Lag any more."""
    try:
        ANTI_LAG_PATH.unlink(missing_ok=True)
    except OSError:
        pass

# How long a reading stays usable after the driver last refreshed it. The driver
# updates its FPS counter roughly once a second and answers with None between
# updates, so polling faster than that must not be mistaken for "no game".
FPS_CACHE_S = 2.5

# The counter occasionally reports nonsense (2066, 9761) for a single refresh,
# so anything above this is treated as noise rather than a frame rate.
FPS_MAX_PLAUSIBLE = 1000.0


class AdlxError(RuntimeError):
    """ADLX is missing, initialized badly, or refused a setting."""


def _matches(wanted: ChillState, actual: ChillState) -> bool:
    """Whether the driver reads back the state that was asked for.

    The flat cap is only compared when the wanted state knows about it: a
    snapshot from before it existed must not fail every restore. The off half
    is compared too, because "restored" with the cap still enabled is the one
    outcome a restore must never report.
    """
    if (wanted.enabled, wanted.min_fps, wanted.max_fps) != (
            actual.enabled, actual.min_fps, actual.max_fps):
        return False
    if wanted.frtc_enabled is None:
        return True
    return (wanted.frtc_enabled, wanted.frtc_fps) == (actual.frtc_enabled, actual.frtc_fps)


@dataclass
class ChillState:
    enabled: bool
    min_fps: int
    max_fps: int
    # Frame Rate Target Control, the second and blunter cap the driver offers.
    # It is recorded and restored with the adaptive one because it is written
    # while the game is in the background, but it never follows the adaptive
    # cap: it costs input latency, so the frames the player is steering are
    # left to the dynamic cap alone.
    frtc_enabled: bool | None = None
    frtc_fps: int | None = None
    # Anti-Lag is deliberately not here. It is not restored from the snapshot -
    # see ChillCap.restore - and recording it would only invite that back.


def save_snapshot(state: ChillState) -> None:
    """Remember the user's settings, but never overwrite an older snapshot."""
    if SNAPSHOT_PATH.exists():
        return
    SNAPSHOT_PATH.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def load_snapshot() -> ChillState | None:
    if not SNAPSHOT_PATH.exists():
        return None
    try:
        data = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        frtc_enabled = data.get("frtc_enabled")
        frtc_fps = data.get("frtc_fps")
        # Snapshots written before Anti-Lag was handled still carry the field;
        # it is ignored, which is the point - it was only ever stale.
        return ChillState(bool(data["enabled"]), int(data["min_fps"]), int(data["max_fps"]),
                          None if frtc_enabled is None else bool(frtc_enabled),
                          None if frtc_fps is None else int(frtc_fps))
    except (OSError, ValueError, KeyError):
        return None


def clear_snapshot() -> None:
    SNAPSHOT_PATH.unlink(missing_ok=True)
    # The note is part of the same record: a snapshot and the Anti-Lag it cost
    # are what this program owes the driver, and both are settled together.
    clear_anti_lag_note()


def clamp_fps(value: int, min_limit: int, max_limit: int) -> int:
    return max(min_limit, min(max_limit, int(value)))


# Driver services kept until the process ends. The wrapper objects release their
# ADLX interfaces when they are collected, and that release is what segfaults
# this driver, so their last reference must never be dropped. This list is what
# the client table calls "cleaned up by the driver when the process ends".
_IMMORTAL: list[object] = []


class ChillCap:
    """Thin wrapper over the ADLX Chill interface for one GPU.

    ``gpu_index`` defaults to None, which picks the first GPU that supports
    Radeon Chill: on a laptop or an APU the first reported adapter is often the
    integrated one, which has no Chill at all.
    """

    def __init__(self, gpu_index: int | None = None) -> None:
        from adlx import ADLX

        self._ADLX = ADLX
        self._closed = False
        self._chill = None
        self._frtc = None
        self._antilag = None
        # Whether the last cap write had to turn Anti-Lag off. That write is the
        # one place that asks the driver, so it is the one place that answers;
        # anything that wants to know reads this rather than asking again.
        self.write_took_anti_lag = False
        self._d3d = None
        self._perf = None
        self._gpus = []
        self._fps_window: deque[float] = deque(maxlen=3)
        self._last_fps_at = 0.0

        self._helper = ADLX.ADLXHelper()
        result = self._helper.Initialize()
        if result != ADLX.ADLX_RESULT.ADLX_OK:
            self.close()
            raise AdlxError(f"ADLX initialization failed: {result}")

        system = self._helper.GetSystemServices()
        self._gpus = system.GetGPUs() or []
        if not self._gpus:
            self.close()
            raise AdlxError("ADLX reported no AMD GPU")

        self._d3d = system.Get3DSettingsServices()
        self._perf = system.GetPerformanceMonitoringServices()
        if self._d3d is None:
            self.close()
            raise AdlxError("ADLX 3D settings service is unavailable")

        indices = range(len(self._gpus)) if gpu_index is None else [gpu_index]
        chosen = None
        rejected: list[str] = []
        for index in indices:
            if index >= len(self._gpus):
                self.close()
                raise AdlxError(f"no AMD GPU at index {index} (found {len(self._gpus)})")
            gpu = self._gpus[index]
            try:
                chill = self._d3d.GetChill(gpu)
                supported = chill is not None and bool(chill.IsSupported())
            except Exception:  # noqa: BLE001 - a GPU without the feature may refuse
                chill, supported = None, False
            if supported:
                chosen = (index, gpu, chill)
                break
            rejected.append(f"{self._gpu_name(gpu)} (#{index})")
        if chosen is None:
            self.close()
            raise AdlxError("Radeon Chill is not supported on "
                            + (", ".join(rejected) or "this GPU"))
        self._index, self._gpu, self._chill = chosen
        # The flat cap alongside the dynamic one: None when this driver does not
        # offer it, in which case the cap is what it always was.
        try:
            frtc = self._d3d.GetFrameRateTargetControl(self._gpu)
            self._frtc = frtc if frtc is not None and bool(frtc.IsSupported()) else None
        except Exception:  # noqa: BLE001 - an optional second cap
            self._frtc = None
        # Anti-Lag is the one setting that can take the cap's place, so it is
        # read before every enable. None when this driver does not offer it.
        try:
            antilag = self._d3d.GetAntiLag(self._gpu)
            self._antilag = (antilag if antilag is not None
                             and bool(antilag.IsSupported()) else None)
        except Exception:  # noqa: BLE001 - not every driver has the interface
            self._antilag = None

        # The usage and FPS counters refresh once a second by default, and that
        # refresh interval *is* the reaction time of anything steering on them.
        # Ask the driver for the fastest interval it offers (typically 100 ms) so
        # a scene change shows up in ~0.1 s rather than ~1 s.
        self.sample_interval_ms = 1000
        try:
            interval_range = self._perf.GetSamplingIntervalRange()
            fastest = int(interval_range.minValue)
            if (fastest > 0
                    and self._perf.SetSamplingInterval(fastest) == ADLX.ADLX_RESULT.ADLX_OK):
                self.sample_interval_ms = fastest
        except Exception:  # noqa: BLE001 - the default interval still works
            pass

        # FPS readout needs metrics tracking switched on.
        try:
            self._perf.StartPerformanceMetricsTracking()
        except Exception:  # noqa: BLE001 - FPS readout is optional, control is not
            pass

        rng = self._chill.GetFPSRange() or {}
        self.min_limit = int(rng.get("minValue", 30))
        self.max_limit = int(rng.get("maxValue", 300))
        self.step = max(1, int(rng.get("step", 1)))

    # -- identity ---------------------------------------------------------
    @staticmethod
    def _gpu_name(gpu) -> str:
        try:
            return str(gpu.Name())
        except Exception:  # noqa: BLE001
            return "AMD GPU"

    @property
    def gpu_name(self) -> str:
        return self._gpu_name(self._gpu)

    # -- state ------------------------------------------------------------
    def state(self) -> ChillState:
        frtc_enabled = frtc_fps = None
        if self._frtc is not None:
            try:
                frtc_enabled = bool(self._frtc.IsEnabled())
                frtc_fps = int(self._frtc.GetFPS())
            except Exception:  # noqa: BLE001 - the flat cap is optional
                frtc_enabled = frtc_fps = None
        return ChillState(
            enabled=bool(self._chill.IsEnabled()),
            min_fps=int(self._chill.GetMinFPS()),
            max_fps=int(self._chill.GetMaxFPS()),
            frtc_enabled=frtc_enabled,
            frtc_fps=frtc_fps,
        )

    def anti_lag(self) -> bool | None:
        """Whether Radeon Anti-Lag is on; None when the driver lacks it."""
        if self._antilag is None:
            return None
        try:
            return bool(self._antilag.IsEnabled())
        except Exception:  # noqa: BLE001 - an optional feature
            return None

    def set_anti_lag(self, enabled: bool) -> None:
        """Ask the driver for Anti-Lag, best effort: it is not the cap."""
        if self._antilag is None:
            return
        try:
            self._antilag.SetEnabled(bool(enabled))
        except Exception:  # noqa: BLE001
            pass

    # -- control ----------------------------------------------------------
    def _set(self, name: str, value) -> None:
        result = getattr(self._chill, name)(value)
        if result != self._ADLX.ADLX_RESULT.ADLX_OK:
            raise AdlxError(f"Chill {name}({value!r}) failed: {result}")

    def apply_cap(self, target: int) -> int:
        """Set Min FPS = Max FPS = target, which behaves as a flat frame cap."""
        target = clamp_fps(target, self.min_limit, self.max_limit)
        enabled = bool(self._chill.IsEnabled())
        # The cap and Radeon Anti-Lag share one slot, and this driver hands it
        # back only when the cap clears Anti-Lag itself: enabling Chill while
        # Anti-Lag is on reads back as an enabled cap that limits nothing, so a
        # game keeps running uncapped with the loop believing it is in charge.
        # Every write checks for that, not just the first - Anti-Lag switched on
        # mid-run takes the slot the same way. The answer is kept so the caller
        # that reports on this write does not have to ask again, and the note is
        # what a restore in another process, after a crash, goes by.
        self.write_took_anti_lag = bool(self.anti_lag())
        if self.write_took_anti_lag:
            self.set_anti_lag(False)
            note_anti_lag_cleared()
        if not enabled:
            self._set("SetEnabled", True)
            # The enable can come back accepted and leave Chill off, which is a
            # cap that reads as set and does not exist. Read it back so that a
            # driver that preferred another setting is a named failure rather
            # than thirty silent seconds at the wrong frame rate.
            if not self._chill.IsEnabled():
                raise AdlxError(
                    "the driver will not enable Radeon Chill, which is the cap: "
                    "it does not run alongside Radeon Anti-Lag or Radeon Boost, "
                    "so turn those off in AMD Software")

        current_min = int(self._chill.GetMinFPS())
        current_max = int(self._chill.GetMaxFPS())
        if current_min != target or current_max != target:
            if target >= current_max:
                # Raising: widen Max first, then close Min up to it.
                self._set("SetMaxFPS", target)
                self._set("SetMinFPS", target)
            else:
                # Lowering: drop Min first, then bring Max down to it.
                self._set("SetMinFPS", target)
                self._set("SetMaxFPS", target)
        return target

    def apply_flat(self, target: int) -> None:
        """Write the flat cap, a plain maximum written beside the dynamic one.

        Frame Rate Target Control is the only thing that holds an application
        the driver's game list does not know - Where Winds Meet ran its menu at
        985 FPS with the dynamic cap enabled at 138/138 - but it also costs
        input latency, so the caller keeps it at the panel's own refresh rate:
        above what play is capped to, so play never reaches it.
        """
        if self._frtc is None:
            return
        try:
            if not self._frtc.IsSupported():
                self._frtc = None
                return
            rng = self._frtc.GetFPSRange() or {}
            low = int(rng.get("minValue", 15))
            high = int(rng.get("maxValue", 1000))
            value = max(low, min(high, int(target)))
            if not self._frtc.IsEnabled():
                result = self._frtc.SetEnabled(True)
                if result != self._ADLX.ADLX_RESULT.ADLX_OK:
                    self._frtc = None
                    return
            self._frtc.SetFPS(value)
        except Exception:  # noqa: BLE001 - the flat cap is a second line, not the only one
            self._frtc = None

    def clear_flat(self) -> None:
        """Take the flat cap off again, leaving the adaptive cap in charge."""
        if self._frtc is None:
            return
        try:
            self._frtc.SetEnabled(False)
        except Exception:  # noqa: BLE001 - an optional second cap
            pass

    def restore(self, state: ChillState) -> None:
        """Put the snapshot back, honouring Chill's enable-before-write rule.

        Anti-Lag is not part of the snapshot: what comes back is the setting in
        force when this started, or the one the note says the cap took. Writing
        the snapshot's own value back would be writing what the player had when
        the program launched - possibly hours ago, and possibly changed since.
        """
        # Read before the writes: enabling Chill below is itself enough to make
        # the driver clear Anti-Lag, so a restore can take it away as well.
        anti_lag_before = self.anti_lag()
        self._set("SetEnabled", True)
        if state.max_fps >= int(self._chill.GetMaxFPS()):
            self._set("SetMaxFPS", state.max_fps)
            self._set("SetMinFPS", state.min_fps)
        else:
            self._set("SetMinFPS", state.min_fps)
            self._set("SetMaxFPS", state.max_fps)
        if not state.enabled:
            self._set("SetEnabled", False)
        if not state.enabled and (anti_lag_before or anti_lag_cleared()):
            # The cap is off again, so Anti-Lag can have its setting: give back
            # what was on when the cap took it. A snapshot that leaves the cap
            # enabled has no room for it - the driver runs one of the two.
            self.set_anti_lag(True)
        # Nothing is owed once the cap is off, so the note goes with it.
        clear_anti_lag_note()
        self._restore_frtc(state)

    def _restore_frtc(self, state: ChillState) -> None:
        """Put the flat cap back, off when nothing was recorded for it.

        A snapshot written before the flat cap existed says nothing about it,
        and leaving the value this run wrote would keep a cap in the driver
        after a restore that reported success.
        """
        if self._frtc is None:
            return
        try:
            if state.frtc_fps is not None:
                # The rate can only be written while the feature is on, and it
                # is read back as part of the restore: leaving the value this
                # run wrote reported a restore that had not fully happened.
                if not self._frtc.IsEnabled():
                    self._frtc.SetEnabled(True)
                self._frtc.SetFPS(int(state.frtc_fps))
            if not state.frtc_enabled:
                self._frtc.SetEnabled(False)
        except Exception:  # noqa: BLE001 - a missing flat cap cannot be restored
            pass

    def restore_verified(self, state: ChillState) -> None:
        """Restore and prove the driver took it, or raise.

        A write can report success and leave the old values in place - which is
        the state a driver that has just faulted tends to be in - so the
        settings are read back. Raises AdlxError on a mismatch, and the caller
        must then keep the snapshot: reporting that as a restore would leave the
        user capped with nothing left to recover from.
        """
        self.restore(state)
        actual = self.state()
        if not _matches(state, actual):
            raise AdlxError(
                f"the driver did not take the restore: wanted enabled={state.enabled} "
                f"min={state.min_fps} max={state.max_fps}, reads back "
                f"enabled={actual.enabled} min={actual.min_fps} max={actual.max_fps}")

    def disable(self) -> None:
        self._set("SetEnabled", False)
        if self._frtc is not None:
            try:
                self._frtc.SetEnabled(False)
            except Exception:  # noqa: BLE001 - the flat cap is optional
                pass

    # -- telemetry --------------------------------------------------------
    def read_fps(self) -> float | None:
        """FPS of the presenting 3D application, or None when nothing renders.

        The counter is refreshed about once a second and reads None until the
        next refresh, so a fresh previous reading is returned instead of None.
        Polling at any rate therefore yields a usable frame rate while a 3D
        application is presenting, and None once it has stopped.
        """
        if self._perf is None:
            return None
        sample = self._perf.GetCurrentFPS()
        value = None
        if sample is not None:
            try:
                value = sample.FPS()
            except Exception:  # noqa: BLE001
                value = None
            finally:
                self._release(sample)

        try:
            numeric = float(value) if value is not None else None
        except (TypeError, ValueError):
            numeric = None

        now = time.monotonic()
        if numeric is not None and 0.5 < numeric <= FPS_MAX_PLAUSIBLE:
            self._fps_window.append(numeric)
            self._last_fps_at = now
            return self._window_median()
        if self._fps_window and now - self._last_fps_at <= FPS_CACHE_S:
            return self._window_median()
        self._fps_window.clear()
        self._last_fps_at = 0.0
        return None

    def read_fps_now(self) -> float | None:
        """Latest raw refresh, with none of the smoothing read_fps applies.

        Response-time measurements must not be filtered, otherwise the filter's
        own one-to-two second lag would be reported as driver latency.
        """
        if self._perf is None:
            return None
        sample = self._perf.GetCurrentFPS()
        value = None
        if sample is not None:
            try:
                value = sample.FPS()
            except Exception:  # noqa: BLE001
                value = None
            finally:
                self._release(sample)
        try:
            numeric = float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
        if numeric is None or not 0.5 < numeric <= FPS_MAX_PLAUSIBLE:
            return None
        return numeric

    def _window_median(self) -> float | None:
        """Median of the last few refreshes, so one spike cannot steer the loop."""
        if not self._fps_window:
            return None
        ordered = sorted(self._fps_window)
        return ordered[len(ordered) // 2]

    def read_power(self) -> float | None:
        """Board power in watts, useful when a card is limited by its power cap."""
        if self._perf is None:
            return None
        metrics = self._perf.GetCurrentGPUMetrics(self._gpu)
        if metrics is None:
            return None
        try:
            # Both getters exist; this driver fills only one of them.
            board = metrics.GPUTotalBoardPower()
            if board is not None:
                return float(board)
            power = metrics.GPUPower()
            return float(power) if power is not None else None
        except Exception:  # noqa: BLE001
            return None
        finally:
            self._release(metrics)

    def read_usage(self) -> float | None:
        if self._perf is None:
            return None
        metrics = self._perf.GetCurrentGPUMetrics(self._gpu)
        if metrics is None:
            return None
        try:
            return metrics.GPUUsage()
        except Exception:  # noqa: BLE001
            return None
        finally:
            self._release(metrics)

    # -- lifecycle --------------------------------------------------------
    @staticmethod
    def _release(obj) -> None:
        try:
            obj.Release()
        except Exception:  # noqa: BLE001 - releasing must never mask a result
            pass

    def close(self) -> None:
        """End the session without releasing the driver services.

        On this driver (Adrenalin 26.x, amdadlx64.dll 32.0.32029.2010) releasing
        the ADLX service interfaces at shutdown segfaults the process: the same
        command crashed 10/10 times with these releases and 0/10 without them.
        ADLXTerminate() after releasing them crashes too. The services are
        process-scoped and are cleaned up by the driver when the process ends,
        which is why the app exits through os._exit() (see __main__.py) rather
        than letting interpreter teardown touch them.

        Per-sample objects obtained while polling are still released after each
        read, so a long session does not accumulate handles; only the three
        long-lived service interfaces are held for the life of the process.
        """
        # Holding them here is the point: close() left the last reference to the
        # caller's frame, so unwinding main() released the services and took the
        # process down with an access violation after the command had finished.
        for obj in (self._helper, self._gpus, self._d3d, self._perf, self._chill,
                    self._frtc):
            if obj is not None:
                _IMMORTAL.append(obj)
        self._closed = True

    def __enter__(self) -> "ChillCap":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
