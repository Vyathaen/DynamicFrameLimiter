"""The display's own ceiling, so no cap pays for frames the panel never shows.

Every other limit in this project asks what the card can do. This one asks what
the display can show, because on a fast card the two differ by a lot: a scene
running at 250 FPS on a 144 Hz panel costs the GPU 250 frames of work a second
and gives the player 144 of them. The rest are not headroom and not slack -
they are work spent on pictures nobody sees, paid for in power, heat and fan
noise - so the highest useful cap is the lower of the band's rate and the
panel's.

The panel's figure is its current refresh rate less a few percent (4% by
default: 138 FPS on a 144 Hz panel). That margin is the one Reflex recommends,
and it exists because a cap exactly at the refresh rate lands every frame on
the panel's deadline: each one is either a little early (and waits, which is
latency in the queue the cap was supposed to empty) or a little late (and is
shown twice).

``refresh_hz`` reads the current display mode through GDI. That is the primary
display's mode, which is the right answer in the common case - one panel, or
the game on the primary - and the wrong one only when the game runs on a
secondary panel at another rate. ``--hz`` and the window's Display Hz box are
there for that, and for a driver that reports nothing usable.
"""
from __future__ import annotations

import math
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .controller import AdaptiveConfig

# GDI: the refresh rate of the display a device context belongs to, in Hz.
_VREFRESH = 116
# Below this a reading is not a refresh rate: some drivers report 0 or 1 for
# "hardware default", and no panel this loop is for runs slower than this.
_MIN_HZ = 20.0


def refresh_hz() -> float | None:
    """The primary display's current refresh rate in Hz, or None if unknown."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.GetDesktopWindow.restype = ctypes.c_void_p
        user32.GetDC.restype = ctypes.c_void_p
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]

        window = user32.GetDesktopWindow()
        context = user32.GetDC(window)
        if not context:
            return None
        try:
            value = int(gdi32.GetDeviceCaps(context, _VREFRESH))
        finally:
            user32.ReleaseDC(window, context)
    except Exception:  # noqa: BLE001 - a missing display is not a reason to fail
        return None
    return float(value) if value >= _MIN_HZ else None


def ceiling_fps(hz: float | None, share: float = 0.96) -> int | None:
    """The highest cap every frame of which the panel can show, or None.

    ``share`` is the fraction of the refresh rate a cap is allowed to reach.
    0.96 leaves 4%, which is four frames a second on a 144 Hz panel and five on
    a 165 Hz one - enough that the limiter and the panel never race for the same
    instant, small enough that the player cannot see the difference.
    """
    if not hz or hz < _MIN_HZ or not 0.5 <= share <= 1.0:
        return None
    return int(math.floor(float(hz) * float(share)))


def resolve_display(cfg: "AdaptiveConfig", hz: float | None = None) -> int | None:
    """Put the display's figure into ``cfg`` and keep its cap under the panel.

    Called before the first cap is written, so every entry point - the window,
    the command line, the comparison - reaches the same ceiling. The rate comes
    from ``hz`` when given, then from what ``cfg`` already carries, then from a
    fresh detection; a rate at or below ``_MIN_HZ`` turns the ceiling off
    instead of detecting again, which is how the override disables it.

    Returns the ceiling in FPS, or None when the rate is unknown and the cap is
    limited by the driver alone, exactly as it was before this existed.
    """
    if hz is None:
        hz = cfg.display_hz
    if hz is None:
        hz = refresh_hz()
    cfg.display_hz = float(hz) if hz and hz >= _MIN_HZ else None
    limit = cfg.display_cap()
    if limit is not None and limit > cfg.min_cap:
        cfg.max_cap = min(int(cfg.max_cap), limit)
    return limit
