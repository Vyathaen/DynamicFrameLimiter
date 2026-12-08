"""One verified restore of the saved Chill settings, in this process.

Run by ``dfl.supervise`` after a driver crash: ADLX initializes only once per
process, so the retries the supervisor makes have to be separate processes, and
this is the body of one such attempt. Exit code 0 means the driver was read back
holding the snapshot; anything else means it was not, and the snapshot remains.
"""
from __future__ import annotations

import sys

from .shutdown import hard_exit
from .supervise import restore_once


def main() -> int:
    result = restore_once()
    print(result.message, flush=True)
    return 0 if result.ok else 1


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - flushing must not change the exit code
        pass
    hard_exit(code)
