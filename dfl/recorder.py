"""A rolling record of what the loop did, one line per window.

The failures worth catching take hours to show up: a title that pins for two
seconds once a session, a tripwire that fires on a loading screen, a cap that
climbs to the panel's ceiling in one corner of the map. None of that survives in
the window, whose log pane holds eight lines, so a session is written next to the
settings as JSON Lines - one object per second, carrying that second on a
ten-point grid, plus an opening object that describes the run and its
configuration.

Two bounds keep the cost predictable: a file stops at ``MAX_BYTES`` and only the
newest ``KEEP`` sessions are retained, so a weekend of play costs tens of
megabytes at most. Writing is best effort throughout - a locked file or a full
disk must never be able to stop the loop that is holding the cap.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

# One second of play is now roughly 600 bytes - a row, its ten-point grid and
# the tuning sensors - so this is about seven hours of play.
MAX_BYTES = 16 * 1024 * 1024
# Sessions kept on disk, including the one being written.
KEEP = 5


def _num(value: Any, digits: int) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _steps(value: Any) -> list[list[float | None]] | None:
    """Sub-second ``(fps, busy)`` for one window, rounded for the log."""
    if not value:
        return None
    out: list[list[float | None]] = []
    for item in value:
        try:
            fps, busy = item
            out.append([round(float(fps), 1),
                        None if busy is None else round(float(busy), 1)])
        except (TypeError, ValueError):
            continue
    return out or None


def _sensors(value: Any) -> dict[str, Any] | None:
    """One window's tuning figures, rounded so the log stays readable."""
    if value is None:
        return None
    out: dict[str, Any] = {}
    for name, item in asdict(value).items():
        if item is None or isinstance(item, int):
            out[name] = item
            continue
        try:
            out[name] = round(float(item), 2)
        except (TypeError, ValueError):
            continue
    return out or None


def _plain(value: Any) -> Any:
    """JSON-safe form of a config object or a nested mapping."""
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


class SessionRecorder:
    """Append-only JSONL log of one adaptive run.

    ``header`` describes the run (process, GPU, window length, the config in
    force). Every write is guarded: if anything goes wrong the recorder disables
    itself and the loop carries on untouched.
    """

    def __init__(self, folder: Path, header: dict[str, Any] | None = None) -> None:
        self.path: Path | None = None
        self.rows = 0
        self._handle: Any = None
        self._bytes = 0
        self._full = False
        self._started = time.monotonic()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._prune(folder)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
            self.path = folder / f"session-{stamp}.jsonl"
            self._handle = open(self.path, "a", encoding="utf-8", buffering=1)
        except OSError:
            self._handle = None
            self.path = None
            return
        if header:
            self.event("start", **{key: _plain(value) for key, value in header.items()})

    @staticmethod
    def _prune(folder: Path) -> None:
        """Leave room for this session plus KEEP-1 older ones."""
        try:
            paths = sorted(folder.glob("session-*.jsonl"))
        except OSError:
            return
        for old in paths[:max(0, len(paths) - (KEEP - 1))]:
            try:
                old.unlink()
            except OSError:
                continue

    def _write(self, row: dict[str, Any]) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            line = json.dumps(row, separators=(",", ":"), default=str) + "\n"
            if self._bytes + len(line) > MAX_BYTES:
                if not self._full:
                    self._full = True
                    handle.write(json.dumps({"t": self._elapsed(),
                                             "event": "full"}) + "\n")
                    handle.flush()
                return
            handle.write(line)
            self._bytes += len(line)
            if row.get("event") is None:
                self.rows += 1
        except (OSError, ValueError):
            self._handle = None

    def _elapsed(self) -> float:
        return round(time.monotonic() - self._started, 3)

    def event(self, kind: str, **fields: Any) -> None:
        """Record something that happened once, rather than once a second."""
        self._write({"t": self._elapsed(), "event": kind,
                     **{key: _plain(value) for key, value in fields.items()}})

    def window(self, window: Any, application: str | None = None) -> None:
        """Record one loop window (anything carrying the WindowEvent fields).

        ``application`` names the game the window actually came from: a run can
        follow a different one after the first closes, and a route rebuilt from
        the log must not mix two games' frames.
        """
        self._write({
            "app": application,
            "t": _num(getattr(window, "elapsed", None), 3),
            "fps": _num(getattr(window, "fps", None), 1),
            "busy": _num(getattr(window, "busy", None), 1),
            "cap": getattr(window, "cap", None),
            "power": _num(getattr(window, "power", None), 0),
            "stalls": getattr(window, "stalls", None),
            "display_ms": _num(getattr(window, "display_ms", None), 2),
            # The window at a tenth of its length, so a route rebuilt from a
            # log does not have to believe one average per second.
            "steps": _steps(getattr(window, "steps", None)),
            # The capture's own columns, on the first window that knows them:
            # which sensors this PresentMon build fills is a property of the
            # build and the game, not of this program.
            "cols": getattr(window, "columns", None) or None,
            "sensors": _sensors(getattr(window, "sensors", None)),
            "note": getattr(window, "note", ""),
            "tracked": bool(getattr(window, "tracked", False)),
            "skipped": bool(getattr(window, "skipped", False)),
        })

    def close(self) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            handle.write(json.dumps({"t": self._elapsed(), "event": "stop",
                                     "rows": self.rows}) + "\n")
            handle.flush()
            handle.close()
        except (OSError, ValueError):
            pass
        self._handle = None
