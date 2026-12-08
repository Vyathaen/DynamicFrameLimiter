"""Run the real work in a child process so a driver crash cannot end the night.

ADLX lives in amdadlx64.dll, and an access violation inside it cannot be
caught: the whole process dies, and with it the restore-on-exit that hands the
user's Radeon Chill settings back. That is the one failure this app must not
have. So the real command runs in a child process, and the parent waits:

* the child exits normally -> the parent exits with its code and does nothing;
* the child dies abnormally (or exits non-zero while a snapshot is still on
  disk, which means settings were changed and never handed back) -> the parent
  waits for the driver to settle, restores the snapshot, and only then runs the
  command once more;
* it dies twice -> the parent reports it and stops, rather than looping.

The crash happened inside the driver, so the restore neither happens at that
instant nor in that process:

* Each attempt waits out its delay first. A driver that has just faulted needs
  a moment, and the first write after a fault is the least likely to succeed.
* Each attempt runs in a fresh process. ADLX initializes once per process (a
  second ``Initialize()`` answers ``ADLX_ALREADY_INITIALIZED``), so a retry
  inside one process cannot work even if the driver is healthy; and the parent
  is the process closest to the fault, so it never touches ADLX at all.
* The snapshot is cleared only by the attempt that verifies it: the driver has
  to read the settings back. A write that returns OK but changes nothing is a
  failure, never a restore.

What the parent reports is what the restore process said, so a failed restore is
never announced as a success.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass

MARKER = "AFC_SUPERVISED_CHILD"

# Waited out before each restore attempt, in seconds: ~23 s of patience for a
# driver to come back, which is enough for the recoverable case and short enough
# not to stall a night of runs.
RESTORE_DELAYS = (2.0, 6.0, 15.0)

# NTSTATUS values from a native crash. 0xC000013A is Ctrl+C, a deliberate stop.
CRASH_CODES = {
    0xC0000005,  # access violation
    0xC00000FD,  # stack overflow
    0xC0000374,  # heap corruption
    0xC0000409,  # fast fail
}
CTRL_C = 0xC000013A

_log_handle = None


def is_child() -> bool:
    return os.environ.get(MARKER) == "1"


def enable_crash_log() -> None:
    """Leave a traceback when the process dies inside native code.

    faulthandler writes the Python stack of every thread to the file, so a
    native crash in the driver names the call that was running (init, a
    telemetry read, a cap write) instead of just vanishing.
    """
    global _log_handle
    if _log_handle is not None:
        return
    try:
        import faulthandler

        from .adlx_chill import DATA_DIR

        # Nothing is written unless logging is on: this is a write at every
        # launch, and a build used for playing keeps no files at all. Armed
        # again the moment the window's box turns it on.
        from .preferences import Preferences

        if not Preferences().global_profile().get("logging"):
            return

        handle = open(DATA_DIR / "crash.log", "a", buffering=1, encoding="utf-8")
        handle.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} "
                     f"pid {os.getpid()} argv {sys.argv[1:]!r}\n")
        faulthandler.enable(file=handle, all_threads=True)
        _log_handle = handle
    except Exception:  # noqa: BLE001 - logging must never stop the app
        pass


def crashed(code: int) -> bool:
    if code == CTRL_C:
        return False
    return code in CRASH_CODES or code < 0 or code >= 0x80000000


def child_command(argv: list[str]) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *argv]
    return [sys.executable, "-m", "dfl", *argv]


def restore_command() -> list[str]:
    """The command that performs one verified restore, in its own process."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--restore-snapshot"]
    return [sys.executable, "-m", "dfl.restore_snapshot"]


def _snapshot_exists() -> bool:
    try:
        from .adlx_chill import SNAPSHOT_PATH

        return SNAPSHOT_PATH.exists()
    except Exception:  # noqa: BLE001
        return False


@dataclass
class RestoreResult:
    """Whether the snapshot is really back on the driver, and how it went."""

    ok: bool
    message: str


def restore_once() -> RestoreResult:
    """One verified restore attempt, in this process.

    This is what the restore child runs; the parent calls it only through
    ``restore_after_crash`` so a fault here cannot take the supervisor down.
    """
    from .adlx_chill import AdlxError, clear_snapshot, load_snapshot
    from .limiter import open_limiter

    snapshot = load_snapshot()
    if snapshot is None:
        return RestoreResult(True, "nothing to restore (no snapshot was left behind)")

    cap = None
    try:
        cap = open_limiter()[0]
        cap.restore_verified(snapshot)
    except Exception as exc:  # noqa: BLE001 - any failure means "not restored"
        return RestoreResult(
            False,
            f"could not restore the saved frame-limiter settings ({exc}); "
            "the snapshot is kept, so `dfl restore` can try again",
        )
    finally:
        if cap is not None:
            cap.close()

    clear_snapshot()
    return RestoreResult(
        True,
        f"restored the saved settings: enabled={snapshot.enabled} "
        f"min={snapshot.min_fps} max={snapshot.max_fps}",
    )


def restore_after_crash(delays: tuple[float, ...] = RESTORE_DELAYS,
                        sleep=time.sleep,
                        command: list[str] | None = None) -> RestoreResult:
    """Put the snapshot back, tolerating a driver that has just faulted.

    Every attempt is a separate process that waits out its delay first and
    verifies its own write; this function only decides whether to try again and
    reports what the attempt said. The snapshot stays on disk until an attempt
    confirms the driver reads the settings back.
    """
    if not _snapshot_exists():
        return RestoreResult(True, "nothing to restore (no snapshot was left behind)")

    argv = command or restore_command()
    problems: list[str] = []
    for index, delay in enumerate(delays or (0.0,)):
        if delay > 0:
            sleep(delay)  # give the driver room before touching it again
        env = dict(os.environ)
        env[MARKER] = "1"
        try:
            proc = subprocess.run(argv, env=env, capture_output=True, text=True)
        except OSError as exc:
            problems.append(f"attempt {index + 1}: could not start the restore "
                            f"worker ({exc})")
            continue

        spoken = (proc.stdout or "").strip().splitlines()
        note = spoken[-1] if spoken else ""
        if proc.returncode == 0:
            return RestoreResult(True, note or "restored the saved settings")
        if not note:
            note = (f"the restore worker died (exit {proc.returncode:#010x})"
                    if crashed(proc.returncode) else f"exit {proc.returncode}")
        problems.append(f"attempt {index + 1}: {note}")

    return RestoreResult(
        False,
        "could not restore the saved settings (" + "; ".join(problems) +
        "); the snapshot is kept, so `dfl restore` can try again",
    )


def _note(message: str) -> None:
    """Tell the operator, and leave a line in the crash log if there is one."""
    print(message, file=sys.stderr, flush=True)
    if _log_handle is not None:
        try:
            _log_handle.write(message + "\n")
        except Exception:  # noqa: BLE001
            pass


def run(argv: list[str], attempts: int = 2) -> int:
    """Run the command in a child, restoring the driver after an abnormal end."""
    enable_crash_log()
    for attempt in range(1, attempts + 1):
        env = dict(os.environ)
        env[MARKER] = "1"
        try:
            proc = subprocess.run(child_command(argv), env=env)
        except OSError as exc:
            _note(f"error: could not start the worker: {exc}")
            return 1

        code = proc.returncode
        if code == 0:
            return 0
        crash = crashed(code)
        # A non-zero exit with a snapshot on disk means settings were changed
        # and never handed back - a crash, or a process killed from outside.
        # Whatever the restore says is what gets reported; it never claims a
        # success the driver did not confirm.
        if crash or _snapshot_exists():
            _note(f"error: the worker exited {code:#010x}; {restore_after_crash().message}")
        if not crash:
            return code if code >= 0 else 1
        if attempt >= attempts:
            _note("giving up: the worker crashed again, not restarting it")
            return 1
        _note("retrying once")
    return 1
