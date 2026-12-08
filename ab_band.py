"""Compare two sessions that differ only in the band's target, offline.

``DFL_TARGET_USAGE`` sets where inside the band the cap is aimed for one run, so
the same game can be measured twice in one sitting with nothing else changed.
This reads the two most recent session logs that were given a target and puts
the numbers side by side. It is the reading the replay cannot give: the model in
``replay_route.py`` counts frames, and a band that sits two points higher trades
frame rate against the windows that contain a frame the panel missed.

    DFL_TARGET_USAGE=93  DynamicFrameLimiter.exe      (then play)
    DFL_TARGET_USAGE=91.5 DynamicFrameLimiter.exe     (then play)
    python ab_band.py

    python ab_band.py --logs a.jsonl b.jsonl          (name them yourself)

What it reports per arm, over gameplay windows only - the same filter the
routes use, so a menu or a loader cannot flatter either side:

  fps          the median delivered rate
  busy         the median per-frame GPU busy, and the share inside 89..94
  >=20 ms      the share of windows holding at least one frame that missed a
               144 Hz panel by a whole refresh. This is the cost side.
  display      present-to-display p50 / p90 / p99
  queued       input-to-photon over the frame interval, p50 and p90, and the
               share of windows whose p90 says a second frame was in flight

A session's own header carries the config in force, so each arm says which
target it ran at; nothing is inferred from the order of the files.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from replay_route import MIN_GAMEPLAY_FPS, CEILING, session_logs

#: A frame that missed the panel by a whole refresh is the visible kind.
MISSED_MS = 20.0


def read(path: Path) -> tuple[dict, list[dict]]:
    header: dict = {}
    windows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("event") == "start":
            header = record
            continue
        if record.get("event") is not None or record.get("skipped"):
            continue
        if not record.get("tracked"):
            continue
        cap, fps = record.get("cap"), record.get("fps")
        if not fps or not cap or cap >= CEILING or fps < MIN_GAMEPLAY_FPS:
            continue
        windows.append(record)
    return header, windows


def q(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def arm(path: Path) -> dict:
    header, windows = read(path)
    cfg = header.get("config") or {}
    target = cfg.get("target_usage")
    busy = [w["busy"] for w in windows if w.get("busy") is not None]
    display = [w["display_ms"] for w in windows if w.get("display_ms")]
    ratios = [(w.get("sensors") or {}).get("input_ratio") for w in windows]
    ratios = [r for r in ratios if r is not None]
    p90s = [(w.get("sensors") or {}).get("input_ratio_p90") for w in windows]
    p90s = [r for r in p90s if r is not None]
    moves = sum(1 for a, b in zip(windows, windows[1:])
                if a.get("cap") != b.get("cap"))
    return {
        "path": path,
        "process": header.get("process"),
        "value": target if isinstance(target, (int, float)) else None,
        "target": (f"{target:.1f}" if isinstance(target, (int, float))
                   else "shipped 91.5"),
        "windows": len(windows),
        "fps": q([w["fps"] for w in windows], 0.5),
        "busy": q(busy, 0.5),
        "in_band": (100.0 * sum(1 for b in busy if 89.0 <= b < 94.0) / len(busy)
                    if busy else None),
        "missed": (100.0 * sum(1 for d in display if d >= MISSED_MS) / len(display)
                   if display else None),
        "display_p50": q(display, 0.5),
        "display_p90": q(display, 0.9),
        "display_p99": q(display, 0.99),
        "ratio": q(ratios, 0.5),
        "ratio_p90": q(p90s, 0.5),
        "deep": (100.0 * sum(1 for w in windows
                             if (w.get("sensors") or {}).get("deep_frames"))
                 / max(1, len([w for w in windows
                               if (w.get("sensors") or {}).get("deep_frames")
                               is not None]))),
        "moves": moves,
        "moves_per_min": (60.0 * moves / len(windows)) if windows else None,
    }


def cell(value, show) -> str:
    return "-" if value is None else show(value)


def report(arms: list[dict]) -> None:
    rows = [
        ("session", lambda a: a["path"].name, str),
        ("game", lambda a: a["process"] or "?", str),
        ("band target", lambda a: a["target"], str),
        ("gameplay windows", lambda a: a["windows"], lambda v: f"{v:.0f}"),
        ("fps p50", lambda a: a["fps"], lambda v: f"{v:.1f}"),
        ("busy p50", lambda a: a["busy"], lambda v: f"{v:.1f}"),
        ("in band 89-94", lambda a: a["in_band"], lambda v: f"{v:.0f}%"),
        (">=20 ms windows", lambda a: a["missed"], lambda v: f"{v:.1f}%"),
        ("display p50", lambda a: a["display_p50"], lambda v: f"{v:.2f}"),
        ("display p90", lambda a: a["display_p90"], lambda v: f"{v:.2f}"),
        ("display p99", lambda a: a["display_p99"], lambda v: f"{v:.2f}"),
        ("queued p50", lambda a: a["ratio"], lambda v: f"{v:.2f}"),
        ("queued p90", lambda a: a["ratio_p90"], lambda v: f"{v:.2f}"),
        ("deep windows", lambda a: a["deep"], lambda v: f"{v:.0f}%"),
        ("cap moves", lambda a: a["moves"], lambda v: f"{v:.0f}"),
        ("moves / min", lambda a: a["moves_per_min"], lambda v: f"{v:.1f}"),
    ]
    grid = [[cell(get(a), show) for a in arms] for _, get, show in rows]
    width = max(len(name) for name, _, _ in rows) + 2
    # A session file name is longer than any number here, so the columns size
    # themselves to the widest cell rather than to a guess.
    cells = [max([18] + [len(c) + 2 for c in row]) for row in zip(*grid)]
    print(f"{'':<{width}}" + "".join(f"{'arm ' + str(i + 1):>{cells[i]}}"
                                      for i in range(len(arms))))
    for (name, _, _), row in zip(rows, grid):
        line = f"{name:<{width}}"
        for index, text in enumerate(row):
            line += f"{text:>{cells[index]}}"
        print(line)

    print()
    if len(arms) == 2:
        low, high = arms
        if low["target"] == high["target"]:
            print("both arms ran the same target: nothing to compare")
            return
        miss_low, miss_high = low["missed"], high["missed"]
        if miss_low is None or miss_high is None:
            print("one arm logged no display latency: no verdict")
            return
        delta_fps = (high["fps"] or 0.0) - (low["fps"] or 0.0)
        print(f"higher target: {delta_fps:+.1f} FPS median, "
              f"{miss_high - miss_low:+.1f} points of windows holding a "
              f"frame that missed the panel")
        if miss_high - miss_low > 1.0 and delta_fps > 0:
            print("verdict: the extra frames are paid for in visible late "
                  "frames - the shipped target is the better trade")
        elif delta_fps > 0.3:
            print("verdict: higher target gained frames without a visible "
                  "latency cost - worth taking")
        else:
            print("verdict: no gain to take; the shipped target stands")
    print("\nwindows are gameplay only (cap under the panel ceiling, 45 FPS up); "
          "one arm is one session, so read the gap against its window count.")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--logs":
        paths = [Path(name) for name in argv[1:]]
    else:
        logs = sorted(session_logs(), key=lambda p: p.stat().st_mtime)
        paths = logs[-2:]
    if len(paths) != 2:
        print("need two session logs: python ab_band.py --logs a.jsonl b.jsonl")
        return 1
    for path in paths:
        if not path.is_file():
            print(f"no such log: {path}")
            return 1
    arms = [arm(path) for path in paths]
    if any(a["windows"] == 0 for a in arms):
        print("a session has no gameplay windows to compare")
        return 1
    # Ordered by target so the delta reads "higher minus lower" whatever order
    # the files were given in, with the shipped run always first.
    arms.sort(key=lambda a: (a["value"] is not None, a["value"] or 0.0))
    report(arms)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
