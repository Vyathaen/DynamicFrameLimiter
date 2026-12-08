import sys

from . import dpi, supervise
from .cli import main
from .shutdown import hard_exit


def _run() -> None:
    # Both processes draw a window at some point, and awareness only applies to
    # windows created after the call - so it is asked for before either starts.
    dpi.enable()
    if supervise.is_child():
        # The driver only ever lives in the child, so a fault in it is the one
        # worth a traceback: the parent can report the exit code and nothing more.
        supervise.enable_crash_log()
        code = main()
    else:
        # The real work runs in a child process, so a driver crash can be
        # recovered from instead of taking the settings off the table.
        code = supervise.run(sys.argv[1:])
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - flushing must not change the exit code
        pass
    hard_exit(code or 0)


_run()
