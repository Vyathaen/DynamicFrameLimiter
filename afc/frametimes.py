"""Per-frame timings from PresentMon's ETW capture.

The ADLX FPS counter is a rolling average refreshed about once a second, which
is far too coarse to say anything about smoothness. PresentMon subscribes to the
OS-level DXGI/D3D present events instead, so every frame arrives with its own
timing and nothing is injected into the game:

* ``MsBetweenPresents`` - the frame time itself
* ``MsUntilDisplayed``  - from the Present() call to the frame being displayed
* ``MsGPUBusy``         - how long the GPU worked on that frame

PresentMon is a separate executable that Intel publishes; it is not vendored
here. An existing copy is reused from CapFrameX, AMD's driver install, Intel's
installer or PATH, or a path given by ``--presentmon`` / ``AFC_PRESENTMON``.
"""
from __future__ import annotations

import csv
import glob
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import ctypes
from ctypes import wintypes

# PresentMon has no silent-start flag, so hide its window once it exists; a
# visible capture window steals foreground from a fullscreen game the moment it
# appears. It can take a moment to create that window after launch, so poll for
# a short while instead of hiding once and hoping the handle already exists.
_SW_HIDE = 0
_HIDE_POLL_S = 5.0
_HIDE_POLL_INTERVAL_S = 0.05


def _hide_capture_window(pid: int, timeout_s: float = _HIDE_POLL_S) -> None:
    """Best-effort: hide the capture window owned by ``pid``, if any exists."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.EnumWindows.restype = ctypes.c_bool
        user32.EnumWindows.argtypes = [
            ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p),
            ctypes.c_void_p,
        ]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint
        user32.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.DWORD)]
        user32.GetProcessIdFromTid.restype = ctypes.c_uint
        user32.GetProcessIdFromTid.argtypes = [ctypes.wintypes.DWORD]
        user32.ShowWindow.restype = ctypes.c_bool
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]

        EnumWindow = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        state = {"hidden": False}

        def walk(hwnd, lparam) -> bool:
            if state["hidden"]:
                return True
            tid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(tid))
            window_pid = user32.GetProcessIdFromTid(tid)
            if window_pid == pid and hwnd:
                user32.ShowWindow(hwnd, _SW_HIDE)
                state["hidden"] = True
                return False
            return True

        deadline = time.monotonic() + timeout_s
        while not state["hidden"] and time.monotonic() < deadline:
            user32.EnumWindows(EnumWindow(walk), None)
            if state["hidden"]:
                break
            time.sleep(_HIDE_POLL_INTERVAL_S)
    except Exception:
        pass  # window management must never take a capture down with it

# Searched in order. CapFrameX and AMD both ship a PresentMon build.
_CANDIDATES = (
    r"C:\Program Files\CapFrameX\PresentMon\CX-PresentMon-*-x64.exe",
    r"C:\Program Files\CapFrameX\PresentMon\PresentMon*.exe",
    r"C:\Program Files\Intel\PresentMon\PresentMon.exe",
    r"C:\Program Files (x86)\Intel\PresentMon\PresentMon.exe",
    r"C:\Program Files\AMD\CNext\CNext\PresentMon-x64.exe",
)

# PresentMon's own "this frame was not shown" marker, alongside empty cells.
_NA = {"", "na", "n/a"}


class PresentMonError(RuntimeError):
    """PresentMon is missing, refused to capture, or produced nothing usable."""


def find_presentmon(explicit: str | None = None) -> Path:
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return path
        raise PresentMonError(f"no PresentMon executable at {explicit}")

    env = os.environ.get("AFC_PRESENTMON")
    if env and Path(env).is_file():
        return Path(env)

    for name in ("PresentMon.exe", "PresentMon", "CX-PresentMon-2.6.1-x64.exe"):
        found = shutil.which(name)
        if found:
            return Path(found)

    for pattern in _CANDIDATES:
        matches = sorted(glob.glob(pattern))
        if matches:
            return Path(matches[-1])

    raise PresentMonError(
        "PresentMon was not found. Install it from Intel's PresentMon page, or "
        "point at an existing build with --presentmon PATH (or AFC_PRESENTMON).")


def _command(exe: Path, process: str | None, path: str, seconds: float,
             to_stdout: bool = False) -> list[str]:
    # A capture killed mid-run (Ctrl+C on the control loop) leaves its ETW
    # session behind and every later capture then refuses to start, so always
    # clear a stale session first.
    head = (["--output_stdout"] if to_stdout else ["--output_file", path])
    command = [str(exe), *head, "--timed", f"{seconds:.1f}",
               "--terminate_after_timed", "--stop_existing_session",
               "--no_console_stats"]
    if process:
        command += ["--process_name", process]
    return command


def _span_ms(rows: list[dict]) -> float:
    """Presenting time covered by ``rows``, in milliseconds."""
    times = [at for at in (_number(row, "TimeInMs") for row in rows) if at is not None]
    return max(times) - min(times) if len(times) > 1 else 0.0


def _read_csv(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle_in:
            return list(csv.DictReader(handle_in))
    except OSError as exc:
        raise PresentMonError(f"could not read the capture: {exc}") from exc


def start_capture(exe: Path, process: str | None, seconds: float,
                  hide_timeout: float = _HIDE_POLL_S):
    """Begin a capture and return at once, so caps can be changed mid-run.

    ``hide_timeout`` bounds the wait for a window to hide. A one-second sample is
    shorter than the five seconds a long capture can afford to spend on it, so a
    caller taking a short sample passes a shorter deadline.
    """
    handle, path = tempfile.mkstemp(prefix="afc-presentmon-", suffix=".csv")
    os.close(handle)
    proc = subprocess.Popen(_command(exe, process, path, seconds),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            # The capture tool is a GUI app: never let it spawn a
                            # console window of its own just because we spawned it.
                            creationflags=subprocess.CREATE_NO_WINDOW)
    _hide_capture_window(proc.pid, hide_timeout)
    return proc, Path(path)


def finish_capture(proc, path: Path, timeout: float) -> list[dict]:
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise PresentMonError("PresentMon did not stop in time") from None
    try:
        if proc.returncode != 0:
            detail = (err or "").strip().splitlines()
            raise PresentMonError(
                "PresentMon failed: "
                + (detail[-1] if detail else f"exit {proc.returncode}"))
        return _read_csv(str(path))
    finally:
        path.unlink(missing_ok=True)


def capture(exe: Path, process: str | None, seconds: float,
            hide_timeout: float = _HIDE_POLL_S) -> list[dict]:
    """Record ``seconds`` of present events and return the CSV rows."""
    proc, path = start_capture(exe, process, seconds, hide_timeout)
    return finish_capture(proc, path, seconds + 45)


class LiveCapture:
    """One PresentMon session, drained a window at a time.

    Stepping the cap once a second used to mean starting and stopping the
    capture tool for every window: a process spawn and an ETW session start and
    stop, sixty times a minute, for the whole run. The tool writes its CSV as it
    goes, so a single session can be read incrementally instead - no per-second
    process, no per-second ETW churn, and no gap between windows.

    Reads are byte-offset based and tolerate a half-written last line, so a
    window can end in the middle of one without losing it.
    """

    def __init__(self, exe: Path, process: str | None, seconds: float,
                 hide_timeout: float = _HIDE_POLL_S) -> None:
        # The CSV on disk is held exclusively for the whole capture, so the file
        # cannot be read until the tool exits. Its stdout can: one session, piped
        # and parsed line by line as it runs.
        self._rows: list[dict] = []
        self._lock = threading.Lock()
        self._header: list[str] | None = None
        self._proc = subprocess.Popen(
            _command(exe, process, "", seconds, to_stdout=True),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW)
        _hide_capture_window(self._proc.pid, hide_timeout)
        self._pump_thread = threading.Thread(target=self._pump, daemon=True)
        self._pump_thread.start()

    def _pump(self) -> None:
        stream = self._proc.stdout
        if stream is None:
            return
        for line in stream:
            bare = line.rstrip("\r\n")
            if not bare:
                continue
            try:
                values = next(csv.reader([bare]))
            except (StopIteration, csv.Error):
                continue
            if self._header is None:
                if values and values[0].startswith("\ufeff"):
                    values[0] = values[0].lstrip("\ufeff")
                self._header = values
                continue
            with self._lock:
                self._rows.append(dict(zip(self._header, values)))

    def poll(self) -> int | None:
        """The tool's exit code once it has stopped, else None."""
        return self._proc.poll()

    def take(self) -> list[dict]:
        """Every row that has arrived since the last take."""
        with self._lock:
            rows, self._rows = self._rows, []
        return rows

    def read_for(self, seconds: float) -> list[dict]:
        """Every row that arrived over roughly ``seconds``."""
        deadline = time.monotonic() + seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0.0:
                break
            time.sleep(min(0.05, max(0.005, left)))
        return self.take()

    def read_window(self, span: float, limit: float) -> list[dict]:
        """Rows covering at least ``span`` seconds of presenting.

        The tool block-buffers its stdout, so rows arrive in bursts and a
        wall-clock second can catch only half of one. Waiting until the frames
        themselves span a second keeps every window a full sample whatever the
        buffer is doing. ``limit`` bounds the wait for a game that has stopped
        presenting altogether.
        """
        rows = self.take()
        horizon = time.monotonic() + limit
        while time.monotonic() < horizon:
            if _span_ms(rows) >= span * 1000.0:
                break
            time.sleep(0.02)
            rows.extend(self.take())
        return rows

    def close(self) -> list[dict]:
        """Stop the capture and return anything not yet taken."""
        if self._proc.poll() is None:
            # The session lasts most of a run; ending the run must not wait for
            # its own deadline. The leftover ETW session is cleared by the next
            # capture's --stop_existing_session.
            self._proc.terminate()
        try:
            self._proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.communicate()
        self._pump_thread.join(timeout=5)
        return self.take()


class WindowClock:
    """Puts the frames of successive windows on one continuous timeline.

    A capture counts its own milliseconds from zero, and one capture can feed
    many windows - ``LiveCapture`` is drained a window at a time for a whole run
    - in which case the windows arrive already continuous and shifting them
    again doubles the timeline. A window whose clock started over at zero (a
    replaced session, or a capture per window) is laid after the last one
    instead, one frame interval later, so the seam reads as a frame rather than
    as a step of nothing.

    The first window's own first frame becomes zero, so a run whose capture
    begins after a settle period graphs from the left edge.
    """

    SLACK_MS = 250.0

    def __init__(self) -> None:
        self._origin: float | None = None
        self._end = 0.0
        self._animation: float | None = None
        self._step: float | None = None

    def place(self, rows: list[dict]) -> float:
        """Rebase ``rows`` in place; return where the window starts, in ms."""
        first = _number(rows[0], "TimeInMs") if rows else None
        if first is None:
            return max(0.0, self._end - (self._origin or 0.0))
        restarted = first < self._end - self.SLACK_MS
        gap = (self._step if self._step is not None else 1000.0 / 60.0)
        base = (self._end + gap) if restarted else 0.0
        if self._origin is None:
            self._origin = first
        origin = self._origin
        # AnimationTime starts over with the capture too. Left alone, the seam
        # between two of them reads as a step of about zero instead of one frame,
        # and the animation-error series would paint a bogus negative spike of a
        # whole frame there. A continued window needs no such help: its animation
        # clock is the same one the previous window ended on.
        offset = 0.0
        first_animation = _number(rows[0], "AnimationTime")
        if (restarted and first_animation is not None
                and self._animation is not None and self._step is not None):
            offset = (self._animation + self._step) - (base + first_animation)
        for row in rows:
            at = _number(row, "TimeInMs")
            if at is None:
                continue
            placed = base + at
            row["TimeInMs"] = f"{placed - origin:.3f}"
            if placed > self._end:
                self._end = placed
            animation = _number(row, "AnimationTime")
            if animation is not None:
                row["AnimationTime"] = f"{base + animation - origin + offset:.3f}"
        tail_animation = _number(rows[-1], "AnimationTime")
        if tail_animation is not None:
            self._animation = tail_animation
        tail_step = _number(rows[-1], "MsBetweenPresents")
        if tail_step is not None:
            self._step = tail_step
        return max(0.0, base - origin)


def worst_frames(rows: list[dict], limit: int = 5) -> list[tuple[float, float]]:
    """The slowest frames as (milliseconds into the capture, frame time)."""
    frames = []
    for row in rows:
        at = _number(row, "TimeInMs")
        took = _number(row, "MsBetweenPresents")
        if at is not None and took is not None:
            frames.append((at, took))
    frames.sort(key=lambda item: item[1], reverse=True)
    return frames[:limit]


def count_over(rows: list[dict], threshold_ms: float) -> int:
    """How many frames took longer than ``threshold_ms``."""
    return sum(1 for row in rows
               if (_number(row, "MsBetweenPresents") or 0.0) > threshold_ms)


def series(rows: list[dict], key: str) -> list[tuple[float, float]]:
    """``(TimeInMs, value)`` for every frame that reports ``key``.

    The graphs need more than the frame time itself: GPU busy and
    present-to-display latency are per-frame columns too, and reading them
    through one helper keeps the column names in one place.
    """
    points: list[tuple[float, float]] = []
    for row in rows:
        at = _number(row, "TimeInMs")
        value = _number(row, key)
        if at is not None and value is not None:
            points.append((at, value))
    return points


def frame_series(rows: list[dict]) -> list[tuple[float, float]]:
    """``(TimeInMs, MsBetweenPresents)`` per usable frame, for graphs."""
    return [(at, took) for at, took in series(rows, "MsBetweenPresents") if took > 0.0]


def animation_error(rows: list[dict]) -> list[tuple[float, float]]:
    """``(TimeInMs, signed ms)`` per frame: animation step minus display step.

    PresentMon's animation error is how much game time passed between two frames
    minus how long the earlier one was actually on screen. Zero means the display
    kept up with the simulation exactly; a nonzero value is a frame that arrived
    early (negative) or late (positive), so it measures the stutter a player
    feels rather than the frame rate - a steady 64 FPS whose frames land off the
    panel's cadence reads flat on a frame-time graph and rough in the hand.

    PresentMon writes ``MsAnimationError`` itself when it tracks app timing, and
    that column is NA in this build's default output (only ``AnimationTime`` is
    filled), so the same figure is rebuilt from the columns it does write: the
    ``AnimationTime`` step against ``MsBetweenDisplayChange``, exactly Intel's
    formula. Without an animation clock the present interval stands in for it.
    """
    points: list[tuple[float, float]] = []
    previous_animation: float | None = None
    for row in rows:
        at = _number(row, "TimeInMs")
        if at is None:
            continue
        animation = _number(row, "AnimationTime")
        step: float | None = None
        if animation is not None:
            if previous_animation is not None:
                step = animation - previous_animation
            previous_animation = animation
        error = _number(row, "MsAnimationError")
        if error is None:
            displayed = _number(row, "MsBetweenDisplayChange")
            if step is None:
                step = _number(row, "MsBetweenPresents")
            if step is None or displayed is None:
                continue
            error = step - displayed
        points.append((at, error))
    return points


def low_fps(rows: list[dict], fraction: float) -> float | None:
    """Average FPS over the slowest ``fraction`` of frames (1% low, 0.1% low)."""
    times = sorted(t for _, t in frame_series(rows) if t > 0.0)
    if not times:
        return None
    tail_start = max(0, int(len(times) * (1.0 - fraction)))
    tail = times[tail_start:]
    if not tail:
        return None
    slow_average = sum(tail) / len(tail)
    return 1000.0 / slow_average if slow_average else None


@dataclass
class WindowStats:
    """One short capture, summarised for the control loop."""
    frames: int
    fps: float
    busy_pct: float | None
    median_ms: float
    p99_ms: float
    stalls: int
    hitches: int
    # Present() to display, median over the window: the queueing cost the cap
    # exists to keep down, so the loop can show it even though it does not steer
    # on it yet.
    display_ms: float | None = None


def window_stats(rows: list[dict]) -> WindowStats:
    """Frame statistics for a control-loop window."""
    stats = summarize(rows)
    return WindowStats(
        frames=stats.frames,
        fps=stats.fps,
        busy_pct=stats.gpu_busy_pct,
        median_ms=stats.median_ms,
        p99_ms=stats.p99_ms,
        stalls=count_over(rows, 50.0),
        hitches=count_over(rows, stats.median_ms * 3.0),
        display_ms=stats.display_median_ms,
    )


def _number(row: dict, key: str) -> float | None:
    value = (row.get(key) or "").strip().lower()
    if value in _NA:
        return None
    try:
        return float(value)
    except ValueError:
        return None


@dataclass
class FrameStats:
    frames: int
    fps: float
    median_ms: float
    p95_ms: float
    p99_ms: float
    slowest_ms: float
    low_1pct_fps: float
    stutter_pct: float
    display_median_ms: float | None
    display_p95_ms: float | None
    gpu_busy_ms: float | None
    gpu_busy_pct: float | None
    # Share of frames the GPU spent their whole duration on. This is the state
    # input latency comes from - a saturated GPU has no idle time in which to
    # absorb a frame that runs long - so it is counted per frame instead of
    # being averaged into a single utilisation figure.
    pinned_pct: float | None = None
    # Mean and p99 of |animation error|: the frame's arrival against the panel's
    # cadence. Frame times can look flat while this is what the hand feels.
    animation_ms: float | None = None
    animation_p99_ms: float | None = None
    application: str = ""


def _percentile(ordered: list[float], fraction: float) -> float:
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def summarize(rows: list[dict], application: str = "") -> FrameStats:
    """Frame-time and display-latency statistics for one capture."""
    times = [t for t in (_number(row, "MsBetweenPresents") for row in rows)
             if t is not None and t > 0.0]
    if len(times) < 30:
        raise PresentMonError(
            f"only {len(times)} frames were captured - is the game in front and "
            "rendering? Try a longer --seconds, or name the process with --process.")

    ordered = sorted(times)
    median = _percentile(ordered, 0.5)
    p99 = _percentile(ordered, 0.99)
    slowest = ordered[-1]
    # 1% low: the average frame rate of the slowest 1% of frames.
    tail = ordered[max(0, int(len(ordered) * 0.99)):] or [slowest]
    slow_average = sum(tail) / len(tail)
    stutter = sum(1 for t in times if t > median * 1.5) / len(times) * 100.0

    display = [d for d in (_number(row, "MsUntilDisplayed") for row in rows) if d is not None]
    display_ordered = sorted(display)
    busy = [b for b in (_number(row, "MsGPUBusy") for row in rows) if b is not None]

    # GPU busy over frame time is the honest "is the GPU the limit" figure: it
    # comes from per-frame timings, not from sampling a utilisation counter.
    busy_pct = None
    if busy and times:
        busy_pct = (sum(busy) / len(busy)) / (sum(times) / len(times)) * 100.0

    ratios = []
    for row in rows:
        worked = _number(row, "MsGPUBusy")
        took = _number(row, "MsBetweenPresents")
        if worked is not None and took is not None and took > 0.0:
            ratios.append(worked / took)
    pinned_pct = (100.0 * sum(1 for ratio in ratios if ratio >= 0.97) / len(ratios)
                  if ratios else None)

    errors = [abs(value) for _, value in animation_error(rows)]
    animation_ms = sum(errors) / len(errors) if errors else None
    animation_p99 = _percentile(sorted(errors), 0.99) if errors else None

    name = application or (rows[0].get("Application", "") if rows else "")
    return FrameStats(
        frames=len(times),
        fps=1000.0 / median if median else 0.0,
        median_ms=median,
        p95_ms=_percentile(ordered, 0.95),
        p99_ms=p99,
        slowest_ms=slowest,
        low_1pct_fps=1000.0 / slow_average if slow_average else 0.0,
        stutter_pct=stutter,
        display_median_ms=_percentile(display_ordered, 0.5) if display else None,
        display_p95_ms=_percentile(display_ordered, 0.95) if display else None,
        gpu_busy_ms=(sum(busy) / len(busy)) if busy else None,
        gpu_busy_pct=busy_pct,
        pinned_pct=pinned_pct,
        animation_ms=animation_ms,
        animation_p99_ms=animation_p99,
        application=name,
    )


@dataclass
class Bucket:
    """One slice of a capture: the rate and the GPU work over that slice."""

    start_s: float
    frames: int
    fps: float
    busy_pct: float | None


def buckets(rows: list[dict], seconds: float = 1.0) -> list[Bucket]:
    """Split a capture into fixed slices, so saturation can be counted as *time*.

    One average over a whole capture hides the thing this project exists for: a
    limiter that is right most of the time and pinned during a scene change
    averages to the same figure as one that is never pinned. Counting the
    seconds instead is what makes that difference measurable.
    """
    width = max(0.05, float(seconds)) * 1000.0
    frames: dict[int, list[float]] = {}
    worked: dict[int, list[float]] = {}
    for row in rows:
        at = _number(row, "TimeInMs")
        took = _number(row, "MsBetweenPresents")
        if at is None or took is None or took <= 0.0:
            continue
        index = int(at // width)
        frames.setdefault(index, []).append(took)
        busy = _number(row, "MsGPUBusy")
        if busy is not None:
            worked.setdefault(index, []).append(busy)
    out: list[Bucket] = []
    for index in sorted(frames):
        times = frames[index]
        total = sum(times)
        if total <= 0.0:
            continue
        busy = worked.get(index)
        out.append(Bucket(
            start_s=index * width / 1000.0,
            frames=len(times),
            fps=len(times) / (total / 1000.0),
            busy_pct=(sum(busy) / total * 100.0) if busy else None,
        ))
    return out


def dominant_application(rows: list[dict]) -> str:
    """The process that produced most of the captured frames."""
    counts: dict[str, int] = {}
    for row in rows:
        name = (row.get("Application") or "").strip()
        if name and name != "<unknown>":
            counts[name] = counts.get(name, 0) + 1
    return max(counts, key=counts.get) if counts else ""


def application(row: dict) -> str:
    """The process a present event came from."""
    return (row.get("Application") or "").strip()


def rows_for(rows: list[dict], name: str) -> list[dict]:
    """The rows that came from ``name``, case aside.

    A session that captures every application is filtered per window instead
    of by PresentMon: an unfiltered session outlives the game it was started
    for, which is what lets the loop follow a newly started one.
    """
    key = (name or "").strip().lower()
    if not key:
        return []
    return [row for row in rows if application(row).lower() == key]
