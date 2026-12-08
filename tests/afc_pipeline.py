"""The queue-depth flag from the 7 Dec frame trace, offline.

PresentMon's every metric but the input one counts from the Present() call, so
frame times alone cannot say whether a cap has quietly added a frame of latency.
``MsAllInputToPhotonLatency`` can: one frame of pipeline reads as roughly one
interval, and a frame queued behind the one being shown reads as about two.

The flag is a log line and nothing else - no cap can undo a queue the engine or
the driver put there - so these checks are about the reading, the ratio it is
taken from, and the fact that a window without the column says nothing rather
than "no queue".

No driver, no capture, no game: the frames are built here.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import frametimes  # noqa: E402
from dfl.recorder import SessionRecorder  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + name
          + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def frames(interval: float, input_ms: float | None, count: int = 120) -> list[dict]:
    """``count`` frames at ``interval``, with an input latency column or without."""
    rows = []
    for index in range(count):
        row = {
            "Application": "wardogs.exe",
            "TimeInMs": f"{index * interval:.3f}",
            "MsBetweenPresents": f"{interval:.4f}",
            "MsGPUBusy": f"{interval * 0.89:.4f}",
            "MsUntilDisplayed": f"{interval * 0.75:.4f}",
            "MsInPresentAPI": f"{interval * 0.7:.4f}",
            "MsBetweenDisplayChange": f"{interval:.4f}",
        }
        if input_ms is not None:
            row["MsAllInputToPhotonLatency"] = f"{input_ms:.4f}"
        rows.append(row)
    return rows


# -- 1. one frame of pipeline is not a queue -------------------------------
# The session's own numbers: 14.62 ms interval, 13.70 ms input-to-photon.
sensors = frametimes.sensors(frames(14.62, 13.70))
check("the session's one-frame pipeline reads as one interval",
      sensors.input_ratio is not None and 0.90 <= sensors.input_ratio <= 1.00,
      str(sensors.input_ratio))
check("...and is not flagged", sensors.extra_frame is False, str(sensors.extra_frame))
check("...with the input median carried as before",
      sensors.input_ms is not None and abs(sensors.input_ms - 13.70) < 0.05,
      str(sensors.input_ms))

# -- 2. a frame in the queue is flagged ------------------------------------
queued = frametimes.sensors(frames(14.62, 28.10))
check("a frame waiting behind the one on screen reads as two intervals",
      queued.input_ratio is not None and queued.input_ratio > 1.8,
      str(queued.input_ratio))
check("...and is flagged", queued.extra_frame is True, str(queued.extra_frame))

# The threshold has to sit clear of the pipeline's own offset at every rate the
# session covered, or a fast window trips it for nothing.
for rate_interval, rate_input in ((7.09, 7.41), (12.10, 15.04), (15.29, 15.80),
                                  (17.49, 17.69)):
    row = frametimes.sensors(frames(rate_interval, rate_input))
    check(f"a {1000.0 / rate_interval:.0f} FPS window stays under the threshold",
          row.extra_frame is False, str(row.input_ratio))

# -- 3. no input column is not "no queue" ----------------------------------
silent = frametimes.sensors(frames(14.62, None))
check("a window with no input column reports nothing",
      silent.input_ratio is None and silent.extra_frame is None,
      f"{silent.input_ratio} {silent.extra_frame}")
check("...and still reports the frame times it does have",
      silent.median_ms > 14.0 and silent.input_ms is None, str(silent.median_ms))

# -- 4. it reaches the session log -----------------------------------------
folder = Path(tempfile.mkdtemp(prefix="dfl-pipeline-"))
recorder = SessionRecorder(folder, {"process": "wardogs.exe"})
window = type("W", (), {
    "elapsed": 1.0, "fps": 68.4, "busy": 89.6, "cap": 67, "power": 437.0,
    "stalls": 0, "display_ms": 11.2, "steps": None, "columns": None,
    "note": "", "tracked": True, "skipped": False,
})()

# One flagged window and one that could not be read.
for figures in (queued, silent):
    window.sensors = figures
    recorder.window(window, "wardogs.exe")
recorder.close()

lines = [json.loads(line) for line in
         (recorder.path.read_text(encoding="utf-8")).splitlines() if line.strip()]
rows = [line for line in lines if line.get("event") is None]
check("both windows reached the log", len(rows) == 2, str(len(rows)))
logged = (rows[0].get("sensors") or {}) if rows else {}
check("the flagged window logs the ratio",
      logged.get("input_ratio") is not None and logged["input_ratio"] > 1.8,
      str(logged.get("input_ratio")))
check("...and the flag itself", logged.get("extra_frame") is True,
      str(logged.get("extra_frame")))
unread = (rows[1].get("sensors") or {}) if len(rows) > 1 else {}
check("the silent window logs nothing rather than a zero",
      "extra_frame" in unread and unread["extra_frame"] is None,
      str(unread.get("extra_frame")))
check("...and no p90 either", "input_ratio_p90" in unread and
      unread["input_ratio_p90"] is None, str(unread.get("input_ratio_p90")))

# -- 5. a clean median over a dirty tail -----------------------------------
# Every third frame waits behind the one being shown while the other two are on
# time: the shape a menu, or a scene that hitched and then recovered, leaves.
# The median is one frame, so the flag above stays quiet, and only the p90 sees
# it. Telling these two apart is the whole reason for the second figure.
mixed = frames(14.62, 14.30)
for index in range(0, len(mixed), 3):
    mixed[index]["MsAllInputToPhotonLatency"] = "28.1000"
spiky = frametimes.sensors(mixed)
check("a clean median over a deep tail is not flagged",
      spiky.extra_frame is False, str(spiky.input_ratio))
check("...its p90 ratio shows the every-third-frame queue",
      spiky.input_ratio_p90 is not None and spiky.input_ratio_p90 > 1.8,
      str(spiky.input_ratio_p90))
check("...and that carries its own flag", spiky.deep_frames is True,
      str(spiky.deep_frames))
check("a steady queue is deep at p90 too", queued.deep_frames is True,
      str(queued.input_ratio_p90))
check("one frame of pipeline is not deep at p90 either",
      sensors.deep_frames is False, str(sensors.input_ratio_p90))
check("no input column leaves the p90 unknown too",
      silent.input_ratio_p90 is None and silent.deep_frames is None,
      f"{silent.input_ratio_p90} {silent.deep_frames}")

for path in folder.glob("*"):
    path.unlink()
folder.rmdir()

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all checks passed")
