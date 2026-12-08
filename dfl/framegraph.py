"""Frame-time graphs for the record comparison.

One PresentMon row is one frame, so a minute of capture is thousands of points
per series. Drawing every one of them as its own canvas item was slow and turned
the graph into a smear; each pixel column is instead a single vertical segment
spanning the smallest and largest value of the frames that land in it, which is
how a frame-time graph is read anyway: a tight band of ordinary frames with the
outliers standing out of it.

Four series are drawn, the same ones CapFrameX shows: frame times, their moving
average, per-frame GPU busy time, and present-to-display latency (the input lag
the cap exists to keep down).
"""
from __future__ import annotations

import math
import tkinter as tk
from dataclasses import dataclass

from . import frametimes

# Dark like the windows that hold these graphs. The frame band is the bright
# blue, the moving average a near-white trend over it, and the latency band sits
# dim behind both - the same reading order as before, on a surface that does not
# glow next to a game at night.
BACKGROUND = "#1b1c1f"
GRID = "#2b2d32"
AXIS = "#454951"
TEXT = "#c9ced6"
MUTED = "#868c95"

FRAME_COLOR = "#4fa3f7"
AVERAGE_COLOR = "#dfe3e8"
BUSY_COLOR = "#f2c200"
LATENCY_COLOR = "#8f959d"
# The cadence error, in red because it is the series that explains a minute that
# graphs flat and still feels rough.
ANIMATION_COLOR = "#ef6b6b"
# The panel's own frame budget, as a dashed reference line.
REFRESH_COLOR = "#7c8590"

FONT_LABEL = ("Segoe UI", 8)
FONT_TITLE = ("Segoe UI", 9, "bold")

# The series a capture can show, in legend order. Named once because the
# comparison window builds a switch per line from this list and the tracks
# themselves carry these labels: a line the player cannot switch off is a line
# that buries the one they are reading.
FRAME_TIMES = "Frame Times"
MOVING_AVERAGE = "Moving Average"
GPU_BUSY = "GPU-Busy Times"
PC_LATENCY = "PC Latency"
ANIMATION_ERROR = "Animation Error"
SERIES_LABELS = (FRAME_TIMES, MOVING_AVERAGE, GPU_BUSY, PC_LATENCY,
                 ANIMATION_ERROR)

# How much of a series a moving average spans, in milliseconds of frames.
AVERAGE_SPAN_MS = 300.0


@dataclass
class Track:
    """One line on the graph."""

    label: str
    points: list[tuple[float, float]]
    color: str
    # Raw frames read as per-column min/max bars; a trend reads as a polyline.
    smooth: bool = False
    width: int = 1
    # Larger is drawn later, so the grey latency band cannot bury the frames.
    z: float = 2.0
    # Whether this series may set the top of the axis. The cadence error is
    # measured in the same milliseconds but is a deviation, not a frame time:
    # one 600 ms hitch would set a 700 ms axis and flatten the frame band the
    # graph exists to show, so its spikes are drawn clipped at the top instead.
    scale: bool = True


def moving_average(points: list[tuple[float, float]],
                   span_ms: float = AVERAGE_SPAN_MS) -> list[tuple[float, float]]:
    """Trailing mean of a time-ordered series over ``span_ms``."""
    smoothed: list[tuple[float, float]] = []
    total = 0.0
    start = 0
    for index, (at, value) in enumerate(points):
        total += value
        while points[start][0] < at - span_ms:
            total -= points[start][1]
            start += 1
        count = index - start + 1
        smoothed.append((at, total / count if count else value))
    return smoothed


def tracks_for(rows: list[dict]) -> list[Track]:
    """The four series for one capture, in legend order."""
    tracks: list[Track] = []
    frames = [(at, value) for at, value in frametimes.series(rows, "MsBetweenPresents")
              if value > 0.0]
    if frames:
        tracks.append(Track(FRAME_TIMES, frames, FRAME_COLOR, z=2.0))
        tracks.append(Track(MOVING_AVERAGE, moving_average(frames), AVERAGE_COLOR,
                            smooth=True, width=2, z=3.0))
    # Legend order matches CapFrameX; the draw order comes from ``z``, so the
    # grey latency band still sits behind the frames regardless.
    busy = [(at, value) for at, value in frametimes.series(rows, "MsGPUBusy")
            if value > 0.0]
    if busy:
        tracks.append(Track(GPU_BUSY, busy, BUSY_COLOR, z=1.0))
    latency = [(at, value) for at, value in frametimes.series(rows, "MsUntilDisplayed")
               if value > 0.0]
    if latency:
        tracks.append(Track(PC_LATENCY, latency, LATENCY_COLOR, z=0.0))
    # Signed error, drawn as magnitude: the graph's axis is milliseconds and its
    # baseline is zero, and a frame that arrived 6 ms early is a stutter just as
    # much as one that arrived 6 ms late. Frames that landed exactly on the
    # panel's cadence are left out, so a clean run reads as an empty red band
    # along the axis instead of a smear of zeros.
    animation = [(at, abs(value))
                 for at, value in frametimes.animation_error(rows) if value != 0.0]
    if animation:
        tracks.append(Track(ANIMATION_ERROR, animation, ANIMATION_COLOR,
                            z=1.5, scale=False))
    return tracks


def peak(tracks: list[Track]) -> float:
    """Top of the graph: the slowest frame on it, rounded up to a whole gridline."""
    top = max((value for track in tracks if track.scale
               for _, value in track.points), default=0.0)
    top = max(top, 8.0) * 1.06
    step = _nice_step(top, 5)
    return step * math.ceil(top / step)


def draw(canvas: tk.Canvas, tracks: list[Track], title: str, subtitle: str = "",
         x_end: float = 0.0, y_max: float | None = None,
         width: int = 0, height: int = 0, refresh_hz: float = 0.0,
         empty_text: str = "no frames captured") -> None:
    """Draw one capture on ``canvas``, filling whatever size it currently has."""
    canvas.delete("all")
    # Draw at the size the widget actually is. The old floor of 640 was a
    # convenience for an unmapped canvas and it clipped the right-hand side of
    # every graph in a window narrower than that - the "graph gets cut off"
    # report - so the widget's own width wins whenever it has one.
    actual_w, actual_h = canvas.winfo_width(), canvas.winfo_height()
    cw = int(width or (actual_w if actual_w > 20 else canvas.winfo_reqwidth()))
    ch = int(height or (actual_h if actual_h > 20 else canvas.winfo_reqheight()))
    cw, ch = max(320, cw), max(170, ch)
    canvas.create_rectangle(0, 0, cw, ch, fill=BACKGROUND, outline="")

    left, right = 56.0, cw - 18.0
    top, bottom = 36.0, ch - 52.0
    plot_w, plot_h = right - left, bottom - top

    canvas.create_text(16, 10, anchor="nw", text=title, font=FONT_TITLE, fill=TEXT)
    if subtitle:
        canvas.create_text(cw - 16, 12, anchor="ne", text=subtitle,
                           font=FONT_LABEL, fill=MUTED)
    # The panel's frame budget, said in the header instead of beside the dashed
    # line. Written at the line it described, it sat on top of the frame-time
    # trace along the right-hand third of every graph - the part of the picture
    # the comparison exists to show.
    refresh_ms = 1000.0 / refresh_hz if refresh_hz >= 20.0 else 0.0
    if refresh_ms:
        canvas.create_text(right, top - 14, anchor="ne",
                           text=f"{refresh_hz:g} Hz panel "
                                f"\u00b7 {refresh_ms:.2f} ms budget",
                           font=FONT_LABEL, fill=MUTED)
    if not tracks or plot_w < 60.0 or plot_h < 40.0:
        # Nothing to draw is not always nothing captured: a capture whose every
        # line was switched off says so, because "no frames" would be a lie.
        canvas.create_text(cw / 2, ch / 2, text=empty_text,
                           fill=MUTED, font=FONT_LABEL)
        return

    if x_end <= 0.0:
        x_end = max((max((p[0] for p in track.points), default=0.0)
                     for track in tracks), default=0.0)
    x_end = max(1000.0, x_end)
    if not y_max or y_max <= 0.0:
        y_max = peak(tracks)

    def sx(at: float) -> float:
        return left + max(0.0, min(1.0, at / x_end)) * plot_w

    def sy(value: float) -> float:
        return bottom - max(0.0, min(1.0, value / y_max)) * plot_h

    step = _nice_step(y_max, 5)
    value = 0.0
    while value <= y_max + step * 0.001:
        y = sy(value)
        canvas.create_line(left, y, right, y, fill=GRID)
        canvas.create_text(left - 8, y, anchor="e", text=f"{value:g}",
                           font=FONT_LABEL, fill=TEXT)
        value += step

    seconds = x_end / 1000.0
    tick = 5.0 if seconds > 25.0 else 2.0
    at = 0.0
    while at <= seconds + 1e-6:
        x = sx(at * 1000.0)
        canvas.create_line(x, top, x, bottom, fill=GRID)
        canvas.create_text(x, bottom + 8, anchor="n", text=f"{at:g}",
                           font=FONT_LABEL, fill=TEXT)
        at += tick

    # The panel's frame budget: a frame at or under this interval is one the
    # display can show in a single refresh, and a band well above it is the
    # limiter doing its job rather than a problem.
    if refresh_ms and refresh_ms <= y_max:
        y = sy(refresh_ms)
        canvas.create_line(left, y, right, y, fill=REFRESH_COLOR, dash=(6, 4))

    canvas.create_line(left, top, left, bottom, fill=AXIS)
    canvas.create_line(left, bottom, right, bottom, fill=AXIS)
    canvas.create_text(left - 8, top - 12, anchor="e", text="ms",
                       font=FONT_LABEL, fill=MUTED)
    canvas.create_text(left + plot_w / 2, ch - 30, anchor="n",
                       text="Recording time [s]", font=FONT_LABEL, fill=MUTED)

    columns = max(1, int(plot_w))
    for track in sorted(tracks, key=lambda item: item.z):
        if not track.points:
            continue
        low, high, total, count = _bucket(track.points, x_end, columns)
        if track.smooth:
            coords: list[float] = []
            for index in range(columns):
                if not count[index]:
                    if len(coords) >= 4:
                        canvas.create_line(*coords, fill=track.color, width=track.width)
                    coords = []
                    continue
                coords.extend((left + index + 0.5, sy(total[index] / count[index])))
            if len(coords) >= 4:
                canvas.create_line(*coords, fill=track.color, width=track.width)
            continue
        for index in range(columns):
            if high[index] is None:
                continue
            x = left + index + 0.5
            y_top = sy(high[index])
            y_bottom = sy(low[index])
            if y_bottom - y_top < 0.8:
                y_bottom = y_top + 0.8
            canvas.create_line(x, y_top, x, y_bottom, fill=track.color,
                               width=track.width)

    _legend(canvas, tracks, left, ch - 11)


def _legend(canvas: tk.Canvas, tracks: list[Track], x_start: float, y: float) -> None:
    x = x_start
    for track in tracks:
        canvas.create_rectangle(x, y - 4, x + 9, y + 4, fill=track.color, outline="")
        label = canvas.create_text(x + 13, y, anchor="w", text=track.label,
                                   font=FONT_LABEL, fill=TEXT)
        box = canvas.bbox(label)
        x = (box[2] if box else x + 90) + 18


def _bucket(points: list[tuple[float, float]], x_end: float,
            columns: int) -> tuple[list, list, list, list]:
    """Lowest, highest, summed and counted values per pixel column."""
    low: list[float | None] = [None] * columns
    high: list[float | None] = [None] * columns
    total = [0.0] * columns
    count = [0] * columns
    span = x_end or 1.0
    for at, value in points:
        index = int(at / span * (columns - 1))
        if index < 0:
            index = 0
        elif index >= columns:
            index = columns - 1
        if low[index] is None or value < low[index]:
            low[index] = value
        if high[index] is None or value > high[index]:
            high[index] = value
        total[index] += value
        count[index] += 1
    return low, high, total, count


def _nice_step(span: float, target_ticks: int) -> float:
    """A gridline spacing that divides ``span`` into about ``target_ticks``."""
    raw = span / max(1, target_ticks)
    for step in (0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 250.0):
        if step >= raw:
            return step
    return 500.0
