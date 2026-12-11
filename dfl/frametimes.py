"""Per-frame timings from PresentMon's ETW capture.

The ADLX FPS counter is a rolling average refreshed about once a second, which
is far too coarse to say anything about smoothness. PresentMon subscribes to the
OS-level DXGI/D3D present events instead, so every frame arrives with its own
timing and nothing is injected into the game:

* ``MsBetweenPresents`` - the frame time itself
* ``MsUntilDisplayed``  - from the Present() call to the frame being displayed
* ``MsGPUBusy``         - how long the GPU worked on that frame

PresentMon is a separate executable that Intel publishes (MIT licensed, so a
copy ships beside this program in the release zip). Without one, an existing
copy is reused from CapFrameX, AMD's driver install, Intel's installer or PATH,
or a path given by ``--presentmon`` / ``AFC_PRESENTMON``.

Intel's own console build writes its CSV as UTF-16LE with a BOM; the CapFrameX
build most people end up with writes UTF-8. Both are transcribed here, because
which metric columns each emits is the same set.
"""
from __future__ import annotations

import codecs
import csv
import glob
import os
import shutil
import subprocess
import sys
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


def _program_dirs() -> tuple[Path, ...]:
    """Where this program lives, for a PresentMon shipped beside it."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False) and sys.executable:
        dirs.append(Path(sys.executable).resolve().parent)
    # Running from a checkout, the repository root is "beside the program".
    dirs.append(Path(__file__).resolve().parent.parent)
    return tuple(dict.fromkeys(dirs))


def shipped_presentmon() -> Path | None:
    """A PresentMon that came with this program, if the release includes one.

    A build shipped in the zip is the one this version was tested against, so
    it is preferred over whatever happens to be installed: a machine with no
    PresentMon at all is the normal case for someone who has never installed a
    benchmarking tool.
    """
    for folder in _program_dirs():
        for pattern in ("PresentMon*.exe", "presentmon/PresentMon*.exe"):
            matches = sorted(glob.glob(str(folder / pattern)))
            if matches:
                return Path(matches[-1])
    return None


def find_presentmon(explicit: str | None = None) -> Path:
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return path
        raise PresentMonError(f"no PresentMon executable at {explicit}")

    env = os.environ.get("AFC_PRESENTMON")
    if env and Path(env).is_file():
        return Path(env)

    shipped = shipped_presentmon()
    if shipped is not None:
        return shipped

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


# The trace session PresentMon starts when it is not told a name. Its own
# --stop_existing_session handles a session that is still cooperating, but not
# one whose owning process was killed: that session stays "Running" with a dead
# consumer, every later capture starts, reports "N ETW events were lost" and
# writes not one row - for any process, the captured game and the desktop
# compositor alike. On 2026-12-08 two such sessions (PresentMon and one a test
# left behind) blinded the app for hours: the loop kept the cap it had been
# given, the player saw an app that did nothing, and neither the game nor RTSS
# nor Discord was at fault. logman clears it where PresentMon's own flag cannot.
SESSION_NAME = "PresentMon"
# What clearing a session can come to. Named rather than a bool because the two
# failures are not the same thing: nothing was wrong, or the session is there and
# this process may not stop it - and only the second one is worth telling the
# player about instead of retrying into the same blind session.
NO_SESSION = "none"
CLEARED = "cleared"
BLOCKED = "blocked"

BLOCKED_HINT = (
    "a trace session left by an earlier PresentMon is blocking every frame "
    f'capture and Windows will not let this copy of DFL stop it: run "logman '
    f'stop {SESSION_NAME} -ets" in an administrator prompt, then start DFL '
    "again (or run DFL as administrator), or restart the PC")


def _session_running(timeout: float) -> bool:
    """Is PresentMon's trace session running right now?

    ``logman query NAME -ets`` exits zero for a session that exists and 2 for
    one that does not, which is the only reliable witness: a stopped session
    still answers, and a dead owner leaves one that looks alive.
    """
    try:
        done = subprocess.run(["logman", "query", SESSION_NAME, "-ets"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _run_quietly(command: list[str], timeout: float) -> None:
    try:
        subprocess.run(command, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return


def clear_stale_session(exe: Path | None = None, timeout: float = 8.0) -> str:
    """Stop a trace session a dead capture left running.

    Two attempts, because they fail for different reasons. ``logman`` is denied
    (exit 5, "Access is denied") for a session an elevated PresentMon started and
    this process may not stop; PresentMon terminates that same session itself
    without administrator rights (measured 2026-12-08 against a session left by
    an elevated capture), so it is tried before giving up. ``exe`` is what makes
    the second attempt possible.

    Returns NO_SESSION, CLEARED, or BLOCKED - the last one being the only case
    where the caller has something to tell the player.
    """
    if not _session_running(timeout):
        return NO_SESSION
    _run_quietly(["logman", "stop", SESSION_NAME, "-ets"], timeout)
    running = _session_running(timeout)
    if running and exe is not None:
        _run_quietly([str(exe), "--session_name", SESSION_NAME,
                      "--terminate_existing_session"], timeout)
        running = _session_running(timeout)
    return BLOCKED if running else CLEARED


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


def _codec_for(head: bytes) -> str:
    """The encoding of a capture's text, from the byte-order mark it starts with."""
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"  # Intel's console build, BOM included
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    return "utf-8"


def _read_csv(path: str) -> list[dict]:
    try:
        with open(path, "rb") as handle_in:
            codec = _codec_for(handle_in.read(4))
        with open(path, encoding=codec, newline="") as handle_in:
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
    handle, path = tempfile.mkstemp(prefix="dfl-presentmon-", suffix=".csv")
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
    """Record ``seconds`` of present events and return the CSV rows.

    A recording that comes back with nothing is recorded once more after a
    stale trace session is cleared, because that is what an empty recording
    means when the game is presenting: the session, not the game. A game that
    really is idle costs one extra sample at session start and nothing more.
    """
    proc, path = start_capture(exe, process, seconds, hide_timeout)
    rows = finish_capture(proc, path, seconds + 45)
    if rows:
        return rows
    outcome = clear_stale_session(exe)
    if outcome == BLOCKED:
        # Nothing can be recorded while it stands, so saying which session it is
        # and who can clear it beats a second empty sample and "no frames".
        raise PresentMonError(BLOCKED_HINT)
    if outcome == NO_SESSION:
        return rows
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
                 hide_timeout: float = _HIDE_POLL_S,
                 clear_first: bool = False) -> None:
        # Asked for by the loop when it replaces a session that returned no
        # frames: a session stuck at the ETW level outlives the process, so the
        # replacement has to clear it first or it is blind in the same way. The
        # outcome (NO_SESSION / CLEARED / BLOCKED) is kept for the loop's note.
        self.cleared = (clear_stale_session(exe) if clear_first else NO_SESSION)
        # The CSV on disk is held exclusively for the whole capture, so the file
        # cannot be read until the tool exits. Its stdout can: one session, piped
        # and parsed line by line as it runs.
        self._rows: list[dict] = []
        self._lock = threading.Lock()
        self._header: list[str] | None = None
        # Read as bytes and decode below: Intel's build writes UTF-16LE, the
        # CapFrameX build UTF-8, and the encoding is only known once the first
        # bytes have arrived.
        self._proc = subprocess.Popen(
            _command(exe, process, "", seconds, to_stdout=True),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        _hide_capture_window(self._proc.pid, hide_timeout)
        self._pump_thread = threading.Thread(target=self._pump, daemon=True)
        self._pump_thread.start()

    def _pump(self) -> None:
        stream = self._proc.stdout
        if stream is None:
            return
        decoder = None
        head = b""
        tail = ""
        while True:
            chunk = stream.read1(8192)
            if not chunk:
                break
            if decoder is None:
                head += chunk
                if len(head) < 3:
                    continue  # the BOM may be split across reads
                decoder = codecs.getincrementaldecoder(_codec_for(head))()
                chunk, head = head, b""
            tail += decoder.decode(chunk)
            lines = tail.split("\n")
            tail = lines.pop()
            for bare in lines:
                self._line(bare)
        if decoder is not None:
            tail += decoder.decode(b"", True)
        elif head:
            tail = head.decode("utf-8", "replace")
        for bare in tail.split("\n"):
            self._line(bare)

    def _line(self, bare: str) -> None:
        """One CSV line, header first, then a row per frame."""
        bare = bare.rstrip("\r")
        if not bare:
            return
        try:
            values = next(csv.reader([bare]))
        except (StopIteration, csv.Error):
            return
        if self._header is None:
            if values and values[0].startswith("\ufeff"):
                values[0] = values[0].lstrip("\ufeff")
            self._header = values
            return
        with self._lock:
            self._rows.append(dict(zip(self._header, values)))

    @property
    def columns(self) -> list[str]:
        """The capture's CSV columns, once its header has arrived."""
        return list(self._header or ())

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


#: Median time inside Present() above which something is holding frames there.
#: The driver's own limiter is what does it in practice: 5.25 ms per frame on a
#: 107 FPS cap, 31 ms on a 30 FPS one, and 0.05 ms when the same game runs free.
LIMITER_PRESENT_MS = 1.0

#: Input-to-photon latency as a multiple of the frame interval, above which the
#: capture is showing a second frame in flight. One frame of pipeline reads as
#: roughly one interval - on the 2026-12-07 Wardogs session the ratio was 0.94
#: at the cap and 1.01-1.24 across 50..140 FPS - while a frame queued behind the
#: one being shown reads as about 2. A cap that adds a frame costs the whole
#: interval that way, not the one or two milliseconds a proportional step costs,
#: so the number is worth a log line of its own. It is a reading, never an input
#: to the loop: no cap can undo a queue the engine or the driver put there.
EXTRA_FRAME_RATIO = 1.35

#: Display changes per presented frame. One rendered frame is shown once, so
#: ``MsBetweenPresents`` and ``MsBetweenDisplayChange`` are the same interval
#: and the ratio is 1.00 - measured at 1.001 and 0.999 on this machine's two
#: surviving frame traces, at 99 and 144 FPS, because a frame a panel holds for
#: two refreshes is still only one display change. Frame generation - DLSS 3,
#: FSR 3, AFMF, Smooth Motion - presents one frame and lets the driver
#: interpolate a second, so the display changes twice per present. That is the
#: only signature these columns offer: this PresentMon build has no FrameType
#: column, so a generated frame is not labelled - but it is countable.
GENERATED_RATIO = 1.7
#: Below this the capture is ordinary. The gap between the two is deliberate:
#: a window in between is no evidence either way and must not move the ceiling.
PLAIN_RATIO = 1.3
#: Longer than this inside Present() and the frame was held there: by a
#: limiter, or by the pacing that makes room for an inserted frame. A game
#: presenting freely spends a few hundredths of a millisecond in the call.
PACED_PRESENT_MS = 0.5
#: The share of a window's presents that may be paced and still be frame
#: generation: about half, because the inserted frame never passes through the
#: game's own Present() and so is never paced by it. 0.0 on this machine's
#: captures with it off, and 1.0 under a cap that holds every frame, so the band
#: is what is left in between (2026-12-09, wwm.exe with FSR frame generation:
#: 50.2% over eight windows, while the display-change ratio read 1.39).
DOUBLED_SHARE = (0.35, 0.65)


def present_ratio(rows: list[dict]) -> float | None:
    """Display changes per presented frame: 1.0 normally, 2.0 with frame generation.

    ``MsBetweenPresents`` is the interval between the game's own Present()
    calls, and ``MsBetweenDisplayChange`` is the interval between what the panel
    was actually shown. They are the same interval until something puts a
    second frame on screen for every one the game makes. None when either
    column is empty - most builds leave one of them NA on some games - and the
    caller then keeps the rate it already had instead of guessing.
    """
    presents = sorted(v for v in _values(rows, "MsBetweenPresents") if v > 0.0)
    changes = sorted(v for v in _values(rows, "MsBetweenDisplayChange") if v > 0.0)
    if len(presents) < 20 or len(changes) < 20:
        return None
    present_ms = _percentile(presents, 0.5)
    change_ms = _percentile(changes, 0.5)
    if present_ms <= 0.0 or change_ms <= 0.0:
        return None
    return present_ms / change_ms


def paced_share(rows: list[dict]) -> float | None:
    """Share of the presents held inside Present(): about half means doubled.

    ``MsInPresentAPI`` is what the game spent inside its own Present() call. A
    driver cap holds every frame there. Frame generation holds every *other*
    frame there, because the inserted one is made by the driver and never passes
    through the game - so a window that is paced for about half of its presents
    is one the panel is being fed twice for each frame the game makes.

    This is the reading to trust when the panel's own refresh hides the
    doubling: on a 144 Hz panel showing 103 FPS with FSR generation on, display
    changes per present came to 1.39 - under the 1.7 that ``present_ratio``
    needs - while the paced share read 0.50 and the same capture without it read
    0.00 (2026-12-09, wwm.exe). None when the column is empty or too short, and
    the caller then keeps the reading it already had.
    """
    values = _values(rows, "MsInPresentAPI")
    if len(values) < 20:
        return None
    return sum(1 for v in values if v > PACED_PRESENT_MS) / len(values)


def vsync_on(rows: list[dict]) -> bool | None:
    """Whether the game asked the screen to wait for it, or None when unclear.

    PresentMon's ``SyncInterval`` is the vblank wait each Present() asked for:
    1 or more means vsync, 0 means "show it as soon as you can". It is the one
    reading that separates the two cases the loop treats differently on a slow
    screen - on the 2026-12-11 60 Hz runs every game frame read 1 while the
    desktop read 0. A window whose frames disagree is split, and None then
    leaves the loop with the reading it already had instead of guessing.
    """
    values = []
    for row in rows:
        raw = (row.get("SyncInterval") or "").strip().lower()
        if raw in _NA:
            continue
        try:
            values.append(int(float(raw)))
        except ValueError:
            continue
    if len(values) < 20:
        return None
    share = sum(1 for v in values if v >= 1) / len(values)
    if share >= 0.8:
        return True
    if share <= 0.2:
        return False
    return None


def present_delay_ms(rows: list[dict]) -> float | None:
    """Median milliseconds spent inside Present(), or None when unreported.

    The frame rate cannot say whether a cap is in force. A cap the driver
    accepted and does not apply leaves the game running at twice the number,
    and a cap that works holds the rate at the number, so both read as "the loop
    asked for something". The Present() call itself can: a limiter holds the
    frame there, and a game presenting freely spends almost none of the call on
    anything. It is corroboration and not proof - a game with its own vsync also
    waits in Present - so it is only ever read as "nothing is holding these
    frames here", never as a reason to move the cap on its own.
    """
    values = sorted(_values(rows, "MsInPresentAPI"))
    return _percentile(values, 0.5) if values else None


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
class Sensors:
    """Every figure one window's frames support, for tuning only.

    The session log is kept small on purpose, but while the loop is being tuned
    a second is too coarse a place to look: the frame that runs long, the cap
    that arrives after the frame it was meant for, the GPU wait behind a
    stutter - all of it fits inside the window. Each figure is measured the same
    way for every window, so two windows, or two runs, can be compared directly.
    PresentMon fills these from its per-frame columns; a column this build leaves
    empty simply reports None instead of a zero.
    """

    frames: int
    median_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    # No 1% or 0.1% low here, deliberately: a window is about 120 frames, so a
    # 1% tail is the two slowest frames and a 0.1% tail is the single slowest
    # one. Those are the max frame restated in FPS, and they would read as a
    # catastrophic low whenever one frame ran long. The whole-run lows over
    # thousands of frames are the honest ones (see :func:`low_fps`), and p99 and
    # max already say what the tail did in this window.
    # Share of frames whose GPU work filled their whole interval, counted per
    # frame: the saturated state input delay comes from, which one averaged
    # utilisation figure cannot show.
    pinned_pct: float | None
    # Frames the compositor or the driver did not show (PresentMon's Punched
    # flag), and frames it never saw displayed at all. A cap that duplicates or
    # drops frames shows up here before it shows up in a percentile.
    punched: int
    unshown: int
    display_median_ms: float | None
    display_p95_ms: float | None
    display_p99_ms: float | None
    gpu_busy_ms: float | None
    gpu_wait_ms: float | None
    gpu_latency_ms: float | None
    cpu_busy_ms: float | None
    cpu_wait_ms: float | None
    # Present-to-photon including the input path. The column is
    # MsAllInputToPhotonLatency in the PresentMon build on this machine - a
    # session's logged column list is what settles a name, not the docs, and
    # reading a column the build does not have silently logged nothing.
    input_ms: float | None
    input_p99_ms: float | None
    # Input-to-photon against the frame interval it was delivered at (see
    # EXTRA_FRAME_RATIO), and whether that ratio says a second frame was in
    # flight. Both stay None when the build does not fill the input column:
    # most windows of a session have no input to attribute to them.
    input_ratio: float | None
    extra_frame: bool | None
    # The same ratio at the window's 90th percentile. A window whose median is
    # one frame but whose every third frame waits two reads as 0.98 on the
    # median and 1.8 here, and the two are different problems: the first is a
    # queue the cap built, the second is a scene that spiked. Kept beside the
    # median so the log can tell them apart; like the median it is a reading.
    input_ratio_p90: float | None
    deep_frames: bool | None
    # How far apart frames actually reached the display. A missed flip or a
    # duplicated frame widens this tail even when every present was on time,
    # which no frame-time percentile can see.
    display_delta_p99_ms: float | None
    # Present() to flip, CPU time inside Present(), and the interval the
    # application was pacing itself to: an in-game limiter shows in the last.
    flip_ms: float | None
    present_api_ms: float | None
    app_interval_ms: float | None
    anim_ms: float | None
    anim_p99_ms: float | None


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
    # Display changes per present: 1.0 for a game that renders every frame the
    # panel shows, about 2.0 when around half of them are generated. It steers
    # the ceiling, so it is measured whether or not the run writes a log.
    present_ratio: float | None = None
    # The share of those presents the game was held inside Present() for: about
    # half is the same doubling, read from the frames instead of the panel.
    present_share: float | None = None
    # Whether the game asked the screen to wait for it. On a 60 Hz screen this
    # decides what the ceiling means, so it is read every window.
    vsync: bool | None = None
    # Everything else this window's frames support, for tuning only: the loop
    # still steers on exactly the numbers it steered on before.
    sensors: Sensors | None = None


def window_stats(rows: list[dict], measure: bool = True) -> WindowStats:
    """Frame statistics for a control-loop window.

    ``measure=False`` leaves out the extra ``Sensors`` block. Nothing that
    steers the cap lives behind it - it exists for the tuning log - so a run
    that writes no log does not measure it either.
    """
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
        present_ratio=present_ratio(rows),
        present_share=paced_share(rows),
        vsync=vsync_on(rows),
        sensors=sensors(rows) if measure else None,
    )


def _mean(rows: list[dict], key: str) -> float | None:
    values = [v for v in (_number(row, key) for row in rows) if v is not None]
    return sum(values) / len(values) if values else None


def sensors(rows: list[dict]) -> Sensors | None:
    """Fill in :class:`Sensors` from one window of frames."""
    times = [t for t in (_number(row, "MsBetweenPresents") for row in rows)
             if t is not None and t > 0.0]
    if not times:
        return None
    ordered = sorted(times)
    display = sorted(d for d in (_number(row, "MsUntilDisplayed") for row in rows)
                     if d is not None)
    ratios = []
    for row in rows:
        worked = _number(row, "MsGPUBusy")
        took = _number(row, "MsBetweenPresents")
        if worked is not None and took is not None and took > 0.0:
            ratios.append(worked / took)
    errors = [abs(value) for value in
              (value for _, value in animation_error(rows)) if value is not None]
    inputs = sorted(_values(rows, "MsAllInputToPhotonLatency"))
    deltas = sorted(_values(rows, "MsBetweenDisplayChange"))
    median_ms = _percentile(ordered, 0.5)
    input_median = _percentile(inputs, 0.5) if inputs else None
    input_ratio = (input_median / median_ms
                   if input_median is not None and median_ms > 0.0 else None)
    input_ratio_p90 = (None if not inputs or median_ms <= 0.0
                       else _percentile(inputs, 0.9) / median_ms)
    punched = sum(1 for row in rows
                  if "punched" in (row.get("PresentFlags") or "").lower())
    unshown = sum(1 for row in rows
                  if (_number(row, "MsBetweenPresents") or 0.0) > 0.0
                  and _number(row, "MsUntilDisplayed") is None)
    return Sensors(
        frames=len(times),
        median_ms=median_ms,
        p95_ms=_percentile(ordered, 0.95),
        p99_ms=_percentile(ordered, 0.99),
        max_ms=ordered[-1],
        pinned_pct=(100.0 * sum(1 for ratio in ratios if ratio >= 0.97)
                    / len(ratios) if ratios else None),
        punched=punched,
        unshown=unshown,
        display_median_ms=_percentile(display, 0.5) if display else None,
        display_p95_ms=_percentile(display, 0.95) if display else None,
        display_p99_ms=_percentile(display, 0.99) if display else None,
        gpu_busy_ms=_mean(rows, "MsGPUBusy"),
        gpu_wait_ms=_mean(rows, "MsGPUWait"),
        gpu_latency_ms=_mean(rows, "MsGPULatency"),
        cpu_busy_ms=_mean(rows, "MsCPUBusy"),
        cpu_wait_ms=_mean(rows, "MsCPUWait"),
        input_ms=input_median,
        input_p99_ms=_percentile(inputs, 0.99) if inputs else None,
        input_ratio=input_ratio,
        extra_frame=(None if input_ratio is None
                     else input_ratio > EXTRA_FRAME_RATIO),
        input_ratio_p90=input_ratio_p90,
        deep_frames=(None if input_ratio_p90 is None
                     else input_ratio_p90 > EXTRA_FRAME_RATIO),
        display_delta_p99_ms=_percentile(deltas, 0.99) if deltas else None,
        flip_ms=_mean(rows, "MsFlipDelay"),
        present_api_ms=_mean(rows, "MsInPresentAPI"),
        app_interval_ms=_mean(rows, "MsBetweenAppStart"),
        anim_ms=(sum(errors) / len(errors)) if errors else None,
        anim_p99_ms=_percentile(sorted(errors), 0.99) if errors else None,
    )


def _values(rows: list[dict], key: str) -> list[float]:
    return [v for v in (_number(row, key) for row in rows) if v is not None]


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


def steps(rows: list[dict], count: int = 10) -> list[tuple[float, float | None]]:
    """``(fps, busy %)`` over ``count`` equal slices of one capture window.

    The loop decides once a second, but a second of play is a hundred frames and
    the scene inside it moves: a cap that is right for the first tenth and
    pinned for the last averages to the same second as one that was never
    pinned. Slices are divided by presenting time from the first frame to the
    last, so every one holds its own frames - counted once, never shared - and a
    slice that caught none is left out rather than reported as idle.
    """
    frames: list[tuple[float, float | None, float]] = []
    for row in rows:
        at = _number(row, "TimeInMs")
        took = _number(row, "MsBetweenPresents")
        if at is None or took is None or took <= 0.0:
            continue
        frames.append((at, _number(row, "MsGPUBusy"), took))
    if not frames:
        return []
    first, last = frames[0][0], frames[-1][0]
    span = last - first
    count = max(1, int(count))
    if span <= 0.0:
        count = 1
    buckets: list[list[tuple[float | None, float]]] = [[] for _ in range(count)]
    for at, busy, took in frames:
        index = 0 if span <= 0.0 else min(count - 1, int((at - first) / span * count))
        buckets[index].append((busy, took))
    out: list[tuple[float, float | None]] = []
    for bucket in buckets:
        total = sum(took for _, took in bucket)
        if total <= 0.0:
            continue
        worked = [(busy, took) for busy, took in bucket if busy is not None]
        busy_pct = (100.0 * sum(busy for busy, _ in worked) /
                    sum(took for _, took in worked)) if worked else None
        out.append((len(bucket) / (total / 1000.0), busy_pct))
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


#: Columns a tuning trace leaves out: process ids and swap-chain handles say
#: nothing about a frame and would only widen every row.
_TRACE_SKIP = ("ProcessID", "SwapChainAddress")


def trace_columns(rows: list[dict]) -> list[str]:
    """The capture's own columns, in its order, minus the handles.

    Read from the frames rather than from a list kept here: which columns a
    PresentMon build fills depends on the build and the game, and a trace that
    writes a column the tool never filled is a column of empty cells.
    """
    return [name for name in (rows[0].keys() if rows else ())
            if name not in _TRACE_SKIP]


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
