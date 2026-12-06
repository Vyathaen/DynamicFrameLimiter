"""How much of a scene change is already visible before the next window.

The loop reacts to a whole window: it measures one second of frames, decides,
and the driver applies the new cap 0.2-0.4 s after that. A scene change arrives
as a ramp - 10 ms, 9 ms, 8 ms - so in principle the direction and the size of
the next second are already in the last quarter second of frames, and the loop
could move before the band is crossed rather than after it.

That is a claim about the data, not a design, so it is measured before anything
steers on it. An uncapped run is the honest place to look: with no cap binding,
each frame's time *is* the card's own frame time, so the frame rate is the
natural rate with nothing holding it still. Under a cap the same information
arrives as GPU busy instead - the frame time is the cap, and busy falls when the
scene lightens - which is the signal a capped loop would have to read.

Each point in the capture asks the same question three ways, and the answer is
the mean frame rate over the horizon that follows it:

* carry the last second forward (what the loop does now),
* carry the last quarter forward (a faster read of the same scene),
* extrapolate the last quarter's slope across the horizon.

Errors are in FPS, and each predictor is also scored on direction: when the
scene actually moved, did it say up or down? A slope that predicts the value
well but the direction badly is not worth wiring in, and a quarter-second read
that is no better than the whole second is what makes three windows of history
the right amount.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass

# Prediction grid. A quarter second gives ~100 points from a 30 s capture while
# keeping neighbouring windows distinct enough to count as separate questions.
_STEP_S = 0.25
# A quarter second at 60 FPS is 15 frames; below this there is no slope to fit.
_MIN_LOOKBACK_FRAMES = 8
# The next window needs enough frames to have a rate worth comparing against.
_MIN_ACTUAL_FRAMES = 10
# Movement smaller than this is the scene's own frame-to-frame noise, so a
# direction is not counted either way for it.
_DEADBAND_FPS = 1.0


@dataclass
class Ramp:
    """How well one lookback predicts the mean rate over one horizon."""

    horizon_s: float
    points: int
    lookback_frames: float
    # Mean absolute error, in FPS, of each predictor against the rate that
    # actually followed: the last second, the last quarter, the quarter's slope.
    error_second: float
    error_quarter: float
    error_slope: float
    # Share of movements the predictor called in the right direction (0-1), over
    # the points where the scene moved by more than the deadband.
    direction_flat: float
    direction_slope: float
    moved_points: int
    # Mean size of the movement it had to predict, in FPS.
    typical_change: float


def frame_rates(rows: list[dict]) -> list[tuple[float, float]]:
    """``(seconds, FPS)`` for every frame with a usable frame time."""
    out: list[tuple[float, float]] = []
    for row in rows:
        try:
            at = float(row.get("TimeInMs") or "")
            took = float(row.get("MsBetweenPresents") or "")
        except (TypeError, ValueError):
            continue
        if took > 0.0:
            out.append((at / 1000.0, 1000.0 / took))
    out.sort(key=lambda item: item[0])
    return out


def analyse(rows: list[dict], horizon_s: float = 1.0,
            lookback_s: float = 0.25) -> Ramp | None:
    """Score the three predictors over every point of one capture.

    None when the capture is too short or too sparse to say anything: a run that
    lost the game in the middle says nothing about ramps.
    """
    frames = frame_rates(rows)
    if len(frames) < 100:
        return None
    times = [at for at, _ in frames]

    def window(start: float, end: float) -> list[tuple[float, float]]:
        return frames[bisect_left(times, start):bisect_left(times, end)]

    start = times[0] + max(1.0, lookback_s + 0.25)
    end = times[-1] - horizon_s
    points = 0
    lookback_frames = 0
    error_second = error_quarter = error_slope = 0.0
    change_total = 0.0
    counted = right_flat = right_slope = 0
    while start <= end:
        actual_window = window(start, start + horizon_s)
        history = window(start - 1.0, start)
        quarter = window(start - lookback_s, start)
        start += _STEP_S
        if len(actual_window) < _MIN_ACTUAL_FRAMES:
            continue
        if len(history) < _MIN_ACTUAL_FRAMES or len(quarter) < _MIN_LOOKBACK_FRAMES:
            continue

        actual = sum(rate for _, rate in actual_window) / len(actual_window)
        flat = sum(rate for _, rate in history) / len(history)
        recent = sum(rate for _, rate in quarter) / len(quarter)
        sample = len(quarter)
        mean_offset = sum(at - start for at, _ in quarter) / sample
        variance = sum((at - start - mean_offset) ** 2 for at, _ in quarter)
        slope = 0.0
        if variance > 1e-9:
            slope = (sum((at - start - mean_offset) * (rate - recent)
                         for at, rate in quarter) / variance)
        # The mean of the fitted line across the horizon that follows: the value
        # at its midpoint. No allowance for the driver's own delay, so this is
        # the best a slope could do, never the best it will do.
        predicted = recent + slope * (horizon_s / 2.0 - mean_offset)

        error_second += abs(actual - flat)
        error_quarter += abs(actual - recent)
        error_slope += abs(actual - predicted)
        change_total += abs(actual - flat)
        moved = actual - recent
        if abs(moved) >= _DEADBAND_FPS:
            counted += 1
            if (flat - recent) * moved > 0:
                right_flat += 1
            if (predicted - recent) * moved > 0:
                right_slope += 1
        points += 1
        lookback_frames += sample

    if points < 10:
        return None
    return Ramp(
        horizon_s=horizon_s,
        points=points,
        lookback_frames=lookback_frames / points,
        error_second=error_second / points,
        error_quarter=error_quarter / points,
        error_slope=error_slope / points,
        direction_flat=(right_flat / counted) if counted else 0.0,
        direction_slope=(right_slope / counted) if counted else 0.0,
        moved_points=counted,
        typical_change=change_total / points,
    )


def describe(results: list[Ramp]) -> list[str]:
    """The lines the comparison prints for a sweep of horizons."""
    if not results:
        return []
    one = next((r for r in results if abs(r.horizon_s - 1.0) < 1e-6), results[0])
    lines = [
        f"ramp      {one.points} predictions of the next second's rate from the "
        f"uncapped frames, {one.lookback_frames:.0f} frames",
        f"          per quarter-second lookback: carrying the last second forward is "
        f"off by {one.error_second:.1f} FPS,",
        f"          the last quarter by {one.error_quarter:.1f}, and extrapolating that "
        f"quarter's slope by {one.error_slope:.1f}.",
        f"          Direction was right {100.0 * one.direction_slope:.0f}% with the "
        f"slope and {100.0 * one.direction_flat:.0f}% flat, over the "
        f"{one.moved_points} points",
        f"          that moved; the scene moved {one.typical_change:.1f} FPS per "
        f"second on average.",
    ]
    sweep = " | ".join(f"{r.horizon_s:g}s {r.error_slope:.1f} / {r.error_second:.1f}"
                       for r in results)
    lines.append(f"          by horizon, slope / last second: {sweep}")
    return lines
