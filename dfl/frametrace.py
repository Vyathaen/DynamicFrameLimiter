"""Per-frame trace of one PresentMon session, for tuning only.

The session log keeps one row a second, which is the right size to keep and the
wrong size to tune from: a frame that ran long, a cap that arrived after the
frame it was meant for, the GPU wait behind a stutter - all of it lives inside
the second. This writes every frame PresentMon reported, with every column the
capture filled, gzipped next to the session log, so a run can be read back frame
by frame afterwards.

It is written only when the window's "Enable logging" box is on, which it is
not by default: nothing here is read back by the loop, so a build used for
playing must not pay for the writes. At 120 FPS an hour of play is a few
megabytes compressed - the right trade while tuning, the wrong one daily.

Writing is best effort, like the session log: a full disk or a locked folder
must never be able to stop the loop that is holding the cap.
"""
from __future__ import annotations

import csv
import gzip
import time
from pathlib import Path

from . import frametimes

# Traces kept per prefix on disk, newest first.
KEEP = 2
# Uncompressed CSV before a trace stops. gzip runs about eight to one on this
# data, so this is tens of megabytes per file rather than half a gigabyte.
MAX_BYTES = 512 * 1024 * 1024


class FrameTrace:
    """Append-only gzipped CSV of every frame in a run."""

    def __init__(self, folder: Path, prefix: str = "frames",
                 keep: int = KEEP) -> None:
        self.path: Path | None = None
        self.rows = 0
        self._handle = None
        self._writer = None
        self._fields: list[str] = []
        self._bytes = 0
        self._full = False
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._prune(folder, prefix, keep)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
            self.path = folder / f"{prefix}-{stamp}.csv.gz"
            self._handle = gzip.open(self.path, "at", encoding="utf-8", newline="")
            self._writer = csv.writer(self._handle)
        except OSError:
            self._handle = None
            self.path = None

    @staticmethod
    def _prune(folder: Path, prefix: str = "frames", keep: int = KEEP) -> None:
        """Leave room for this trace plus ``keep``-1 older ones of its kind."""
        try:
            paths = sorted(folder.glob(f"{prefix}-*.csv.gz"))
        except OSError:
            return
        for old in paths[:max(0, len(paths) - (keep - 1))]:
            try:
                old.unlink()
            except OSError:
                continue

    def _disable(self) -> None:
        handle, self._handle = self._handle, None
        self._writer = None
        if handle is not None:
            try:
                handle.close()
            except (OSError, ValueError):
                pass

    def write(self, rows: list[dict]) -> None:
        """Append one window's frames, header first and only once."""
        writer, handle = self._writer, self._handle
        if writer is None or handle is None or not rows or self._full:
            return
        try:
            if not self._fields:
                self._fields = frametimes.trace_columns(rows)
                if not self._fields:
                    return
                writer.writerow(self._fields)
            for row in rows:
                values = [row.get(name, "") for name in self._fields]
                width = sum(len(value) for value in values) + len(values)
                if self._bytes + width > MAX_BYTES:
                    self._full = True
                    break
                writer.writerow(values)
                self._bytes += width
                self.rows += 1
            # One flush a window: a run that is killed mid-capture still leaves
            # a trace that reads to the last completed frame.
            handle.flush()
        except (OSError, ValueError):
            self._disable()

    def close(self) -> None:
        self._disable()
