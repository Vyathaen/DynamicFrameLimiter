"""Run every standing afc_*.py suite, one command, one exit status.

Each suite is a plain script that prints its own checks and exits nonzero when
one fails, so this is only a loop around them: it runs each in its own process,
says which ones failed, and exits 1 if any did. A suite is still runnable on
its own - ``python tests/afc_bgoff.py`` works exactly as before.

    ./.venv/Scripts/python.exe tests/run_tests.py

A suite that hangs is a failure too: the loop would otherwise never return.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# A suite that starts a real PresentMon capture takes a few seconds; this is
# only here to stop a deadlock from holding the whole run open.
SUITE_TIMEOUT_S = 300


def summary(output: str) -> str:
    """The last line a suite printed, which is what it says about itself.

    Clipped: one suite ends on a whole frame dictionary, and a summary that long
    pushes the suites that matter off the screen.
    """
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    last = lines[-1] if lines else "(no output)"
    return last if len(last) <= 80 else last[:77] + "..."


def main() -> int:
    suites = sorted(HERE.glob("afc_*.py"))
    if not suites:
        print(f"no afc_*.py suites in {HERE}")
        return 1
    failed: list[str] = []
    started = time.monotonic()
    for suite in suites:
        began = time.monotonic()
        try:
            run = subprocess.run(
                [sys.executable, str(suite)],
                cwd=str(ROOT), capture_output=True, text=True,
                timeout=SUITE_TIMEOUT_S,
            )
            output = run.stdout + run.stderr
            code = run.returncode
        except subprocess.TimeoutExpired as expired:
            output = "".join(part or "" for part in
                             (expired.stdout, expired.stderr)
                             if not isinstance(part, bytes)) or ""
            output += f"\n(no result after {SUITE_TIMEOUT_S} s)"
            code = -1
        spent = time.monotonic() - began
        if code == 0:
            print(f"ok   {suite.name:<24} {spent:5.1f} s  {summary(output)}")
            continue
        failed.append(suite.name)
        print(f"FAIL {suite.name:<24} {spent:5.1f} s  exit {code}")
        # The whole point of a failure is the lines that say what went wrong.
        for line in output.splitlines():
            print(f"     {line}")
    print()
    total = time.monotonic() - started
    if failed:
        print(f"{len(failed)} of {len(suites)} suites failed "
              f"({total:.1f} s): " + ", ".join(failed))
        return 1
    print(f"all {len(suites)} suites passed ({total:.1f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
