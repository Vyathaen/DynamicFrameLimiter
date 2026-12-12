"""The cap policy behind DFL, independent of ADLX so it can be reasoned about alone.

The signal is GPU utilisation: staying a few percent short of saturation keeps
frame delivery even, because a saturated GPU has no room to absorb a frame that
runs long. When utilisation sits above the high mark the cap steps down; when it
stays below the low mark *and* the cap is actually being reached, it steps up.
Both directions need the condition to hold for `dwell_s`, and a change restarts
the dwell, so the cap cannot oscillate.

The defaults come from measurements on an RX 7900 XTX (game at 81 FPS, GPU at
99%): the driver applies a new target in 0.2-0.4 s, so the dwell is five times
that; and the usage curve turns at 90-94% (94% at 71 FPS, 90% at 65 FPS, 85% at
57 FPS), so the band is set on that knee rather than on the old 88-95% guess.

Three cases shape the rest of the policy:

* The signal can be per-frame GPU busy (``MsGPUBusy / frame time``) rather than
the sampled utilisation counter, because a GPU can be the limit while that
counter still reads well under 100% - a power-limited card is the common case.
* A window containing stutters says nothing about headroom, so it never moves
the cap.
* Halving the cap is safe and raising it is not, so the two directions are not
  symmetrical: a heavier scene is followed on the window that shows it, while a
  lighter one has to hold for two before the cap moves. Below the band the loop
  holds still - the band is five points wide and one second of busy moves by
  five or more - because reacting to every edge crossing is a cap that
  flutters through a scene that never changed.
* A scene change arrives as a ramp (78, 84, 90...) and the loop is always one
  reaction behind it, so the slope of the last few windows is extrapolated one
  horizon ahead. A falling one brings a step up forward, because a scene that
  is lightening is the same lag seen from the other side. A rising one only
  sizes the step down and never takes one by itself: over 33 minutes of Wardogs
  a window at busy 93 with a predicted 97 stepped the cap down two, and the
  creep brought it back five seconds later - 145 direction reversals, and nearly
  every pinned window of the session sat on a cap change. The window that
  follows the prediction is the measurement; the slope is a guess about it.
* Utilisation is frame rate: busy b at cap C means the card works b% of every
  frame, so the rate it would reach with the whole frame to itself is
  C * 100 / b. That figure predicts where the card can be held instead of
  reacting to the window that just went wrong, so it owns every move larger
  than one step, in both directions. It is clamped to a share of the cap so one
  bad window cannot swing it, a heavier scene is believed at once while a
  lighter one has to be confirmed over several windows, and a raise it drives
  is still a probe that is rolled back when the extra frames never arrive.
* Busy readings taken under different caps are not comparable - lowering the cap
  lowers busy on its own - so the trend is only read across windows the cap did
  not change in.
* The card is not the only ceiling. A cap above the panel's refresh is spent on
  frames that are never shown, so the cap stops just under the refresh rate as
  well, and the idle GPU that leaves behind is not headroom the loop failed to
  use: nothing short of a lower refresh rate could show those frames.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass

#: Environment variable that sets the band's target for one run, as a number
#: 0-100. It exists for an A/B measured on the same game in one sitting, and it
#: is read here rather than added to the window because it is not a setting: the
#: point of the exercise is that both arms are otherwise identical, and a box in
#: the panel would be a knob that outlives the experiment. Nothing about it is
#: logged as special - the config in force is already written to every session
#: header, so a log says which arm it came from without being told.
TARGET_ENV = "DFL_TARGET_USAGE"


def env_target_usage() -> float | None:
    """The band target this run was asked for, or None for the shipped one."""
    raw = os.environ.get(TARGET_ENV, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if 0.0 < value <= 100.0 else None


def apply_env_target(cfg: AdaptiveConfig) -> AdaptiveConfig:
    """Aim the band at ``DFL_TARGET_USAGE`` when this run was given one.

    Called where a run's config is built, not from the config itself: a config
    that read the environment as it was constructed would also move the numbers
    ``replay_route.py`` scores with, and a variable left in a shell would then
    quietly change every route check as well as the session being measured.
    """
    target = env_target_usage()
    if target is not None:
        cfg.target_usage = target
    return cfg


#: A panel at or below this rate keeps the panel's own rate as its ceiling, with
#: no margin. 60 Hz screens are read as 59.94 or 60.00 depending on the driver and
#: 50 Hz ones exist, so the reading is compared with a little room either side.
WHOLE_RATE_HZ = 62.0

#: The smallest gap in milliseconds the ceiling leaves under the refresh rate.
#: The 4% margin is a share, so the gap it leaves shrinks as the rate rises - 0.28
#: ms at 144 Hz but 0.17 at 240 - while the frame-time jitter it has to clear does
#: not shrink with the rate. A quarter of a millisecond, but never more than
#: ``MARGIN_MAX_SHARE`` of the frame, or a fast panel would lose the rate it was
#: bought for: with the share alone, 480 Hz gives 460 FPS and a 0.31 ms gap; with
#: the floor it gives 452 and 0.33 ms. Both numbers are a guess at jitter, not a
#: measurement, and a high-refresh run that says otherwise should overrule them.
MARGIN_MS = 0.25
#: The most of one frame the gap may take, whatever ``MARGIN_MS`` asks for.
MARGIN_MAX_SHARE = 0.06


@dataclass
class AdaptiveConfig:
    # The lowest cap the loop may step to. The driver's own floor is 30 FPS, so
    # there is no reason to hold the loop above it: 60 was an assumption about a
    # desktop card playing well above 60, and on a heavy scene it only took away
    # the cap the scene actually needed.
    min_cap: int = 30
    # The top of any driver's range rather than a figure of its own: NVAPI takes
    # 1000 and Chill takes whatever its range reports, so this default has to
    # reach at least as high or the loop is bounded by this file instead of by
    # the driver. Both paths narrow it - ``fit_bounds`` to the driver's own
    # maximum, ``display_cap`` to the panel's - so a 300 FPS Radeon and a 144 Hz
    # panel keep the numbers they had; only a panel faster than 300 Hz gains
    # anything, which is the point: a 480 Hz display was capped at 300.
    max_cap: int = 1000
    # While another application is in front, the game keeps rendering frames
    # nobody is looking at - what NVIDIA's per-profile "background application
    # max frame rate" exists to stop. The cap drops to this until the game is
    # focused again; the driver's floor is 30 FPS, so that is the lowest it can
    # ask for whatever is typed here. None or 0 leaves the cap alone.
    background_fps: int | None = 30
    # The panel's own ceiling: its current mode, and the share of the refresh
    # rate a cap may reach. Above that share the frames exist but are never
    # displayed - 4% is the margin Reflex uses, so 138 FPS on a 144 Hz panel. A
    # cap there keeps every frame a little inside the panel's deadline instead
    # of landing on it and either waiting or being shown twice. None means the
    # rate was not detected, and then the driver is the only limit, as before.
    display_hz: float | None = None
    display_share: float = 0.96
    # Whether that rate is the player's own number rather than a reading. A rate
    # typed in the panel's Display Hz box wins over the display the game is on,
    # because lowering it on purpose is how a 60 FPS limit is tested on a 144 Hz
    # screen; a detected rate only fills the box, and the game's own screen is
    # still the authority on what can be shown. It decides which number is used,
    # never how the ceiling is worked out: 60 typed and 60 read give the same
    # 60, or a player on a 60 Hz screen who typed the rate already in the box
    # would silently get 57.
    display_override: bool = False
    # Whether the game asks the screen to wait for it, as PresentMon's
    # SyncInterval reports it: 1 or more is vsync, 0 shows the frame at once.
    # None until a window has been measured. A whole-rate screen reads this
    # before it reads as a ceiling, because the two cases want opposite things
    # from the loop. With vsync on the screen already holds the rate: a limit
    # under it shows some pictures twice, which is a stutter, so the loop stays
    # out of the way. With vsync off the screen is no ceiling at all - the
    # frames above it are not shown, but the newest one is the lowest delay,
    # and only the pinned card is worth avoiding.
    vsync: bool | None = None
    # Whether the screen varies its own rate (FreeSync), read from the driver
    # once per run; None when it would not say. It overrules vsync in both
    # directions: a screen that follows the frames needs neither the hold that
    # vsync asks for nor the free range that vsync off asks for, and the usual
    # margin under its refresh rate is what the loop was tuned on.
    vrr: bool | None = None
    # Whether the loop watches for frame generation and halves the panel's
    # ceiling while frames are being generated. Off by default, and a switch the
    # player owns: the half ceiling is right only when the game really generates
    # frames, and a run that reads a doubling that is not there costs half the
    # rate. With it off, the number on screen is the number the cap is compared
    # with, which is what every build before 2026-12-09 did.
    fg_compat: bool = False
    high_usage: float = 94.0
    low_usage: float = 89.0
    # One window is one second of real frames, so a move is allowed on every
    # window. The dwell still exists: it is what stops a second decision being
    # taken on frames captured before the last one was applied.
    dwell_s: float = 1.0
    # The sampled utilisation path reads a counter that refreshes about once a
    # second in one-point steps, so it has to wait longer before believing a
    # reading: on this card 2 s limit-cycled 62<->66 through a moving scene where
    # 6 s settled in both runs. The frame path keeps ``dwell_s``, because
    # per-frame busy is already measured over its whole window.
    sample_dwell_s: float = 6.0
    # One step has to land inside the band, which is five busy points wide; a
    # 5 FPS step jumps clean across it and the loop alternates between the two
    # edges (70, 75, 70, 75 in the model) instead of settling.
    step: int = 2
    # Raising the cap is deliberately twice as slow as lowering it: a scene that
    # briefly looks light should not pull the cap up and then have to come back.
    up_dwell_factor: float = 2.0
    # How far one window may move the cap, as a fraction of itself, when a scene
    # proves lighter. Climbing 15% per window is a ladder: from 76 FPS to the 123
    # a sky the card can do at 134 belongs at takes four windows, and a look up
    # at the sky lasts one second. The tripwire reuses this figure for the drop
    # it fires from the sampled rate - unless this title has a cap it settled at
    # before, and then the tripwire lands on that number instead (a menu's 400
    # FPS under a 138 cap comes back to a scene that wanted 65, and six windows
    # of the walk down are six seconds of a pinned card, which is the input
    # latency this project exists to keep down).
    up_seek_fraction: float = 0.15
    # A light scene is followed in one move, to where the measured rate belongs
    # in the band, up to this share of the cap. It is one move because the figure
    # is a measurement - a binding cap at 62% busy *is* the card's rate - and it
    # has already been corroborated by the confirmation below.
    up_max_move: float = 0.5
    # A window well clear of the band does not need the smoothed estimate, so
    # this was tried: busy eight points under the low edge means the card sat
    # idle for a fifth of the frame. Replayed over the 2026-12-03 sky/ground
    # route (30 s, 86..134 FPS, ``replay_route.py``) it bought 1.4 FPS and two
    # more pinned seconds: believing a window far under the band chases the
    # scene's spike and the raised cap lands on the dip that follows, which is
    # the one trade this loop does not take. Off (None) unless a route is
    # measured where it wins.
    up_fast_margin: float | None = None
    # How far above the panel's ceiling the card's own rate has to be before the
    # screen is called the limit. 10% is clear of the noise in the estimate: a
    # card that is 10% faster than the screen cannot have the band's 89-94%
    # busy on it at any cap the screen allows.
    panel_bound_share: float = 1.10
    # The loop holds still while busy is inside the band plus its noise. One
    # second of per-frame busy on a live scene moves five points or more, so an
    # edge-only rule fires on almost every window: the 2026-12-03 bench run moved
    # the cap 24 times in 27 s, five to ten FPS at a time, through seconds where
    # the scene had not changed. Those moves bought no frame - busy was already
    # in the band - and each cost 1% lows.
    hold_margin: float = 4.0
    # A light reading must recur this many windows before the cap follows it.
    # The hold zone keeps the cap still on noise; this filters the switching that
    # survives it. Chosen on the 2026-12-03 Wardogs session, replayed over the
    # route it actually played (1241 s): two windows cut the cap moves 401 -> 248
    # and direction reversals 208 -> 150, took the pinned seconds 6.9% -> 6.0%
    # and left 15.1% -> 19.6% of seconds under 85% busy, for 118.0 -> 117.0 FPS.
    # A percent of average frame rate for a third less churn and fewer saturated
    # seconds is the trade this project takes, because the frame that arrives
    # late is the frame the player feels. Evidence decays rather than resets, so
    # 2 here means "two light windows out of three".
    up_confirm_windows: int = 2
    # Nothing in the loop pulls towards the middle of the band: both edges act,
    # and everything between them holds, so a steady scene parks wherever it
    # happened to last stop - which is where it entered the band, the low edge.
    # Measured on the 2026-12-03 steady route: 25 windows at busy 86-90 against
    # a learned band of 86-94, zero cap moves, 90 FPS delivered where the middle
    # of the band is 97 - seven percent of the frame rate left on the table for
    # as long as the scene stayed still. Sustained busy below the middle is not
    # the noise the hold zone exists for, so it buys one ordinary step; busy
    # then rises towards the middle and the creep stops on its own, while the
    # high edge still steps the cap back down if the scene gets heavier. Two
    # windows rather than the five this shipped with: on the three recorded
    # routes and the WWM session of 2026-12-06 (1210 s on the tenth-second grid)
    # it delivers 67.1/120.1/62.7/66.2 -> 67.4/120.9/62.8/66.5 FPS and spends
    # 9.7/6.0/12.5/10.0 -> 9.9/6.2/13.3/10.8% of its seconds pinned, for 15-37%
    # more cap moves. One window was refused: pinned rose to 10.5 and 11.5% for a
    # tenth of a frame rate, which is the input-latency half of this project's
    # rule being paid for nothing.
    up_creep_windows: int = 2
    # Seconds during which the creep may not climb back to a cap the loop gave
    # up itself. Measured on the 2026-12-03 Wardogs session: 84 raises were
    # given back within eight seconds at a median 4 FPS, and the loop moved the
    # cap 327 times in 33 minutes for a median 4 s between moves. A raise driven
    # by busy clear of the band is not damped - only the creep, which is the
    # half of the limit cycle that steps up on evidence the high edge has
    # already refused once. Zero disables the memory.
    revert_hold_s: float = 10.0
    # A scene change is a ramp, not a step (75, 82, 88, 94...), and the loop has
    # one reaction of lag in it. Extrapolating the slope of the last few windows
    # over that lag moves the cap before the band is crossed instead of after.
    predict_horizon_s: float = 1.5
    trend_min_slope: float = 1.5  # points per second; below this it is noise
    trend_samples: int = 3
    # Utilisation is frame rate, so the natural rate - the frame rate the card
    # would reach with the whole frame to itself - is cap * 100 / busy. Raising
    # the cap on one window's evidence is how a card ends up pinned again, so
    # the figure a raise uses is smoothed: 0.25 still moves a quarter of the way
    # to each window, so a lighter scene is believed over four or five windows
    # rather than two or three. Replayed over the three 30 s routes it costs
    # 0.3 FPS (90.2 -> 89.9), takes 5 points off the seconds spent pinned
    # (27% -> 22%) and cuts the largest single move from 16 to 12 FPS: a third
    # less swing for a third of a percent of frame rate, and the swing is what
    # the worst frames follow. A heavier scene needs no such caution and is
    # believed immediately, which is why this only slows the raise.
    natural_alpha: float = 0.25
    # The most the estimator may move the cap in one window, as a fraction of
    # the cap. 12% at 70 FPS is 8 FPS, which is still enough to leave the
    # ceiling in a single window, while a mis-smoothed estimate cannot swing the
    # cap across half the range.
    natural_max_move: float = 0.12
    # Where inside the band the estimator aims the cap. None is the band's
    # middle (91.5 at 89-94): the knee the band was measured on is the *edge*
    # the card must not cross, so aiming at its middle leaves two or three
    # points of room on both sides. Aiming lower than the middle trades frame
    # rate for room: the cap lands further under the card's rate, which is what
    # a consistency-first setting wants.
    target_usage: float | None = None
    # The most the cap may rise above its lowest value over the last
    # `rise_budget_windows` windows, as a fraction of that value. Every other
    # limit is per window, so a scene that brightens for five seconds walks the
    # cap up five times and comes back down five times, and each bounce costs a
    # second at the bottom. A budget turns that ladder into a climb the scene
    # has to sustain. None disables it, which is the default until a measured
    # route says the climb is cheap enough to give up.
    rise_budget: float | None = None
    rise_budget_windows: int = 5
    # p99 frame time as a multiple of the median, above which the window is too
    # ragged to raise the cap into. Raising never fixes jitter - the cap only
    # decides how much work each frame carries - so a ragged window holds and
    # keeps the dwell reset. Smoothness is a goal in its own right here, not
    # just a by-product of staying under the band.
    max_spread: float = 1.8
    # The sampled utilisation counter is a once-a-second, one-point-quantised
    # figure, and its noise straddles a five-point band: at cap 62 it read 83-86
    # and at 66 it read 92-94, so every window was at an edge and the cap
    # alternated 62<->66 for two minutes. On that path a reading has to clear an
    # edge by this much before it moves the cap. Per-frame busy is measured over
    # the whole window and needs no such help, so the margin applies only when it
    # is unavailable.
    usage_margin: float = 2.0

    def display_cap(self) -> int | None:
        """The highest frame limit every frame of which this panel shows, or None.

        A 60 Hz screen is given its own rate, not 96% of it. The 4% margin is
        three frames there, and such a screen is usually driven at 60 by the
        game's own lock or by vertical sync: a limit of 57 would hold a game
        below the rate it already holds and make the panel show one frame
        twice. Above that rate the margin is worth its frames.

        With vsync off it has no ceiling at all. Frames above 60 are not shown,
        but the newest one is still the lowest delay, so the loop is left free
        to hold the card out of the pinned state at any rate; only a limit the
        screen really holds belongs at its own rate.

        The number is what decides, not where it came from: the same 60 typed in
        the Display Hz box and read from a screen has to give the same ceiling.
        Above that, the gap is a share of the rate and never less than
        ``MARGIN_MS``.
        """
        hz = self.display_hz
        if not hz or hz <= 20.0 or not 0.5 <= self.display_share <= 1.0:
            return None
        hz = float(hz)
        if hz <= WHOLE_RATE_HZ and self.vrr is not True:
            # A 60 Hz screen without VRR, and with vsync off, is no ceiling at
            # all: frames above 60 are not shown, but the newest one is the
            # lowest delay, and only the pinned card is worth avoiding.
            if self.vsync is False and self.vrr is False:
                return None
            return int(math.floor(hz))
        share = int(math.floor(hz * float(self.display_share)))
        # The share of a frame the margin asks for, raised to the floor and
        # capped at MARGIN_MAX_SHARE of the frame, then inverted: the cap that
        # leaves that much room before the panel's own deadline.
        period = 1000.0 / hz
        gap = min(max(period * (1.0 - float(self.display_share)), MARGIN_MS),
                  period * MARGIN_MAX_SHARE)
        timed = int(math.floor(1000.0 / (period + gap)))
        return min(share, timed)



def opening_cap(cfg: AdaptiveConfig, measured: float | None = None,
                existing: int | None = None,
                maximum: int | None = None) -> int:
    """The cap a run opens at: the seeded rate, else the panel's ceiling.

    ``max_cap`` is the top of *any* driver's range (1000) rather than a figure a
    run should open at: on a 144 Hz Radeon that is three times what the panel
    shows and three times what Chill accepts, so the first seconds are spent
    pinned while the loop walks the cap down - the input latency this project
    exists to remove. The rate the game just delivered is the first answer, a cap
    already in force the second, and the panel's ceiling the last: with nothing
    measured, it is the one figure known to be showable.
    """
    ceiling = cfg.display_cap()
    top = int(cfg.max_cap) if ceiling is None else min(int(cfg.max_cap), ceiling)
    if maximum is not None:
        top = min(top, int(maximum))
    top = max(top, int(cfg.min_cap))
    wanted = measured if measured else existing
    if wanted:
        return max(int(cfg.min_cap),
                   min(top, int(round(float(wanted)))))
    return int(top)


# How long a ceiling hint holds before the loop is allowed to try past it, and
# the longest that wait may grow. A hint is a measurement of one scene, not of
# the game: the scene can lighten in a moment, and a hint with no way out held
# a PoE2 session at 60 with the card 40 points idle (2026-12-11: a graphics
# setting change collapsed the rate, the tripwire cut 71 -> 60, one raise was
# judged on the window that straddled the reload, and the rest of the run sat at
# 60). The wait doubles with each raise that buys nothing, so a title that really
# cannot beat its own lock is asked rarely and a scene that has lightened is not
# held down.
CEILING_HINT_WAIT_S = 12.0
CEILING_HINT_MAX_S = 240.0

#: The share of a window's frames the application spent inside Present() above
#: which a frame limit is what holds them, and the GPU busy figure is that wait
#: rather than work: a limiter holds each frame in the call, and a game
#: presenting freely spends a few hundredths of a millisecond there. PoE2 read
#: 1.00 in every window from the one the limit took hold in, down to 30 FPS, and
#: the busy figure stayed at 100% all the way (2026-12-12).
HELD_PRESENT_SHARE = 0.9


class AdaptiveController:
    def __init__(self, cfg: AdaptiveConfig, start_cap: int,
                 now: float | None = None) -> None:
        """``now`` seeds the clock the dwell is measured against.

        Live use leaves it to the wall clock. A replay feeds its own timeline,
        which starts at zero, and a controller left on the wall clock would sit
        a million seconds away from every window it is shown: the dwell never
        elapses and a run that opens pinned never steps down.
        """
        self.cfg = cfg
        self.cap = self._clamp(start_cap)
        self._since = time.monotonic() if now is None else float(now)
        self._hist: list[tuple[float, float, float]] = []
        self.last_prediction: float | None = None
        # The estimated rate at 100% busy for the last window, for reporting.
        self.last_natural: float | None = None
        # A seek upward is a probe: if the extra frames never arrive, the game
        # was not limited by the cap and the cap goes back where it was.
        self._probe: tuple[int, int] | None = None
        self._ceiling_hint: int | None = None
        # When the hint was set, and how long it is allowed to stand: the hint
        # must not outlive the scene it was measured on.
        self._ceiling_hint_at: float | None = None
        self._ceiling_hint_wait = CEILING_HINT_WAIT_S
        # The rate the last raise really reached. It outlives the hint so that
        # the same answer (a scene that still stops there) lengthens the wait
        # instead of starting the count again every time the hint expires.
        self._ceiling_hint_rate: int | None = None
        # Estimate of the frame rate this card would reach here with the cap out
        # of the way: the measured figure and its smoothed twin. They survive
        # cap changes, which is what makes them a prediction rather than a
        # restatement of the last window.
        self._natural_raw: float | None = None
        self._natural: float | None = None
        # Consecutive windows that found the scene lighter than the hold zone.
        self._light = 0
        # Consecutive windows below the band's low edge but inside its noise.
        self._under = 0
        # The cap in force at each window, for the rise budget.
        self._recent: list[tuple[float, int]] = []
        # (when, cap) of the last step down, so the creep does not go straight
        # back to the number the loop has just given up.
        self._abandoned: tuple[float, int] | None = None
        # Whether the card can deliver more than the panel shows, so the band
        # cannot be reached however the cap is set. Read from the last window.
        self.panel_bound = False
        # Whether the last window's frames were held inside Present() by a frame
        # limit: the GPU busy figure then counts that wait as work, so it says
        # nothing about the card. Read from the last window.
        self.limit_hold = False
        # Whether vsync is holding a whole-rate screen, so the ceiling stands
        # as it is and the loop has nothing to add.
        self.vsync_hold = False
        # And whether DFL has taken its limit off the driver altogether for that
        # case: the screen holds the rate, so there is no cap to bring back up.
        self.released = False

    def _target_usage(self) -> float:
        """Busy level the estimator aims the cap at: the middle of the band.

        Aiming at the middle keeps both edges two or three points away, so one
        noisy window cannot cross either and walk the cap back the other way.
        ``target_usage`` overrides it for callers who want the cap kept further
        under the card, at a known cost in frame rate.
        """
        cfg = self.cfg
        if cfg.target_usage is not None:
            return float(cfg.target_usage)
        return (cfg.high_usage + cfg.low_usage) / 2.0

    def _rise_ceiling(self, now: float) -> int | None:
        """Highest cap the rise budget allows now, or None when it is off.

        Measured from the lowest cap in the last few windows, so a scene that
        has genuinely got lighter can climb once the old low has aged out, while
        a five-second bright patch cannot lift the cap and drop it again.
        """
        cfg = self.cfg
        if cfg.rise_budget is None:
            return None
        span = max(1, cfg.rise_budget_windows) * cfg.dwell_s
        floor = self.cap
        for at, cap in self._recent:
            if now - at <= span and cap < floor:
                floor = cap
        return int(round(floor * (1.0 + cfg.rise_budget)))

    def _observe_natural(self, saturation: float,
                         measured_fps: float) -> tuple[float | None, float | None]:
        """(measured, smoothed) estimate of the rate at 100% busy.

        Busy b at cap C means the card spends b% of every frame doing GPU work,
        so with the whole frame to itself it would reach C * 100 / b. That is an
        upper bound, and it is only an estimate because busy is averaged over a
        scene that keeps moving - hence two figures. A scene that has just got
        heavier is believed at once, because the card being pinned is the thing
        this loop exists to prevent; a scene that looks lighter is believed only
        as the smoothed figure creeps up, because one light window is not
        evidence that the headroom is real.
        """
        if saturation <= 1.0:
            return self._natural_raw, self._natural
        # That figure describes the card running *at the cap*. It only holds
        # while the cap is what limits the game: when the card delivers well
        # under it, the scene is the limit and the rate it just delivered is its
        # natural rate outright - a measurement, not an extrapolation, so a
        # scene that suddenly got heavier is followed in one window instead of
        # one clamped step per window.
        binding = measured_fps >= self.cap * 0.97
        raw = (self.cap * 100.0 / saturation) if binding else float(measured_fps)
        # It can never be below what the card actually delivered this window.
        raw = max(raw, float(measured_fps))
        self.last_natural = raw
        alpha = self.cfg.natural_alpha
        self._natural_raw = raw
        if self._natural is None:
            self._natural = raw
        else:
            self._natural = alpha * raw + (1.0 - alpha) * self._natural
        return self._natural_raw, self._natural

    def _target_cap(self, natural: float | None) -> float | None:
        """The cap that would put the card in the band, or the panel's ceiling.

        When the card could deliver more than the panel can show, the band is
        not reachable: asking for it would set a cap above the refresh and pay
        for frames that are dropped. The panel's figure wins there, and the GPU
        reading under that cap is low by construction rather than because the
        loop misjudged the scene - which is why the bench does not count those
        seconds as wasted headroom.
        """
        if not natural:
            return None
        wanted = natural * self._target_usage() / 100.0
        limit = self.cfg.display_cap()
        return wanted if limit is None else min(wanted, float(limit))

    def seed_cap(self, observed_fps: float, busy: float | None = None) -> int:
        """Where a run should start: the observed rate, placed in the band.

        The rate measured before the first write is what the card does with the
        cap out of the way, so a cap set to that number is 100% busy by
        definition and the opening windows of the run are spent pinned - the
        very state the loop exists to leave. The band's target says where that
        rate belongs instead.

        That placement assumes the rate is the *card's*: 91.5% of it is a cap
        the card will fill. A window that measured the card idle says the rate
        came from somewhere else - a 60 FPS lock in the game, a cutscene, a
        scene the CPU is limiting - and 91.5% of it only takes frames away from
        a game that never asked the GPU for them. The ceiling is the honest
        start there: a cap above the game's own rate holds nothing, so the loop
        leaves it alone instead of probing over it. ``busy`` is that window's
        per-frame GPU busy; None (unreported) keeps the old figure.
        """
        cfg = self.cfg
        ceiling = cfg.display_cap()
        # A panel whose ceiling is its own rate leaves no room to place the rate
        # in the band: 91.5% of a 60 FPS lock is 55, and a 60 Hz screen shows 55
        # by repeating a frame. That is a heavier scene than a light one, so the
        # busy test below cannot be trusted to catch it either. A game already
        # delivering the panel's own rate opens at the ceiling, where the limit
        # holds nothing at all.
        at_panel = (ceiling is not None and cfg.display_hz is not None
                    and ceiling >= int(cfg.display_hz)
                    and observed_fps >= ceiling - 1.0)
        if at_panel or (busy is not None
                        and busy < cfg.low_usage - cfg.hold_margin):
            return self._clamp(opening_cap(cfg, maximum=cfg.max_cap))
        wanted = self._target_cap(observed_fps)
        return self._clamp(int(round(observed_fps if wanted is None else wanted)))

    def _trend(self) -> tuple[float, float | None]:
        """Saturation slope in points per second and the one-lag prediction."""
        cfg = self.cfg
        hist = self._hist[-cfg.trend_samples:]
        if len(hist) < 2 or cfg.predict_horizon_s <= 0:
            return 0.0, None
        (t0, s0, _), (t1, s1, _) = hist[0], hist[-1]
        span = t1 - t0
        if span <= 0:
            return 0.0, None
        slope = (s1 - s0) / span
        if abs(slope) < cfg.trend_min_slope:
            return 0.0, None
        return slope, max(0.0, min(100.0, s1 + slope * cfg.predict_horizon_s))

    def step_for(self, cap: int | None = None) -> int:
        """The largest step that still lands inside the band at ``cap``.

        The band is measured in busy points, and busy points are frames: five of
        them are 3.5 FPS at a 70 cap but 12 at a 240 one. A fixed two-frame step
        is therefore half the band at 60 and a twentieth of it at 240, and the
        loop takes that many windows to cross one band. Half the band, in
        frames, is the step - and never less than ``step``, which is the figure
        every route was measured with.
        """
        cfg = self.cfg
        width = max(0.0, float(cfg.high_usage) - float(cfg.low_usage))
        if not cap:
            return int(cfg.step)
        return max(int(cfg.step), int(round(float(cap) * width / 200.0)))

    def _clamp(self, value: int) -> int:
        top = self.cfg.max_cap
        limit = self.cfg.display_cap()
        if limit is not None:
            # A panel slower than the configured floor would otherwise leave a
            # band that cannot be entered; keep at least one step to move in.
            top = min(top, max(limit, self.cfg.min_cap + self.cfg.step))
        return max(self.cfg.min_cap, min(top, int(value)))

    def update(
        self,
        usage: float | None,
        measured_fps: float | None,
        now: float | None = None,
        busy: float | None = None,
        hitches: int = 0,
        stalls: int = 0,
        spread: float | None = None,
        vsync: bool | None = None,
        held: float | None = None,
    ) -> int | None:
        """Return a new cap to apply, or None to leave the driver alone.

        ``busy`` is per-frame GPU busy as a percentage of frame time; when it is
        available it is the better saturation signal. ``hitches`` and ``stalls``
        come from the same frame stream and mark a window as unusable.         ``vsync``
        is this window's SyncInterval reading, and it decides what a slow
        screen's ceiling means (see ``AdaptiveConfig.display_cap``). ``held``
        is the share of the window's frames the game was held inside Present()
        for, which says whether a limit is what set their interval.
        """
        now = time.monotonic() if now is None else now
        cfg = self.cfg
        self.limit_hold = False
        if (self._ceiling_hint is not None and self._ceiling_hint_at is not None
                and now - self._ceiling_hint_at >= self._ceiling_hint_wait):
            # The scene may have lightened since; the raise path tries again.
            self._ceiling_hint = None
            self._ceiling_hint_at = None
        if vsync is not None and vsync != cfg.vsync:
            # A whole-rate screen's ceiling depends on this reading, so it is
            # taken before anything is clamped against that ceiling, and the cap
            # follows it in the same window rather than a step later.
            cfg.vsync = vsync
            self._hist.clear()
            self._probe = None
            self._abandoned = None
            moved = self._clamp(self.cap)
            if moved != self.cap:
                self.cap = moved
                self._since = now
                return moved
        self._recent.append((now, self.cap))
        if len(self._recent) > 32:
            del self._recent[:-32]

        if hitches or stalls:
            # A stutter is not evidence about headroom; hold and restart the dwell.
            self._since = now
            return None

        saturation = busy if busy is not None else usage
        if saturation is None or measured_fps is None:
            self._since = now  # no usable signal this window
            return None
        if busy is not None:
            high_edge, low_edge = cfg.high_usage, cfg.low_usage
        else:
            # Sampled path: the band edges are pulled outwards by the margin so
            # counter noise around an edge cannot move the cap every window.
            high_edge = cfg.high_usage + cfg.usage_margin
            low_edge = cfg.low_usage - cfg.usage_margin
        # A raise needs busy clear of the band, not merely at its edge.
        seek_usage = low_edge - cfg.hold_margin

        # A frame limit holds each frame inside Present(), and the time spent
        # waiting there lands in the frame's own GPU time: PoE2 read 100% busy in
        # every window from the one the limit took hold in, so the walk cut
        # 106 -> 30 in forty seconds while the card drew 150 W of the 463 it drew
        # unpinned (2026-12-12). A wait is not work, so a window the limit holds
        # says nothing about the card, and the cap stays where it is.
        self.limit_hold = bool(held is not None and held >= HELD_PRESENT_SHARE
                               and saturation >= high_edge)
        if self.limit_hold:
            self._since = now
            self._light = 0
            self._under = 0
            return None

        if self._probe is not None:
            from_cap, raised_to = self._probe
            self._probe = None
            # A raise is bought when the rate climbs with it: two percent over
            # the cap it came from, or within 5% of the new one. The 97% test
            # alone called 91 -> 102 delivering 98.8 a raise that bought
            # nothing - eight frames, 3% short of the new cap - so the cap went
            # back to 91 and the hint then held it there for the rest of the
            # run while busy sat at 73% (2026-12-11, Wardogs, 14 minutes).
            bought = measured_fps >= max(float(from_cap) * 1.02,
                                         float(raised_to) * 0.95)
            if self.cap == raised_to and not bought:
                if measured_fps >= from_cap * 0.95:
                    # The raise bought frames up to the rate it delivered, and
                    # nothing past that: the ceiling is there, not at from_cap.
                    # Reading it as from_cap is what pinned PoE2 at 60 while the
                    # raise had already delivered 67 (2026-12-11).
                    delivered = max(int(from_cap),
                                    min(int(raised_to), int(measured_fps)))
                    if (self._ceiling_hint_rate is not None
                            and delivered <= self._ceiling_hint_rate + 1):
                        # The same answer as last time: this scene really does
                        # stop there, so ask less often.
                        self._ceiling_hint_wait = min(
                            CEILING_HINT_MAX_S, self._ceiling_hint_wait * 2.0)
                    else:
                        self._ceiling_hint_wait = CEILING_HINT_WAIT_S
                    self._ceiling_hint_rate = delivered
                    self.cap = self._clamp(from_cap)
                    self._ceiling_hint = delivered
                    self._ceiling_hint_at = now
                    self._since = now
                    return self.cap
        # The hint only lasts while the game still cannot beat it.
        if (self._ceiling_hint is not None
                and measured_fps > self._ceiling_hint * 1.02):
            self._ceiling_hint = None
            self._ceiling_hint_at = None
            self._ceiling_hint_rate = None
            self._ceiling_hint_wait = CEILING_HINT_WAIT_S

        self._hist.append((now, float(saturation), float(measured_fps)))
        del self._hist[:-cfg.trend_samples]
        slope, predicted = self._trend()
        self.last_prediction = predicted
        # The trend is read in both directions, but it only *sizes* a step, and
        # a falling one brings a raise forward: a predicted fall is a scene that
        # is lightening, and holding the cap down through it costs frames for
        # nothing. A predicted rise never takes a step down on its own. It was a
        # second cap write per cycle with nothing measured behind it - over the
        # 2026-12-03 Wardogs session, busy 93 with a predicted 97 stepped the cap
        # down and the creep put it back five seconds later, 145 times in 33
        # minutes - while the seek it should have sized is taken by the measured
        # window that follows.
        # A prediction below the measured figure is a scene that is lightening;
        # a raise it drives gets the base dwell rather than the cautious one.
        lightening = predicted is not None and predicted < saturation
        # Feed the estimator from this window's measured saturation. The
        # measured figure is what a step down is sized from and the smoothed one
        # what a step up is, so a heavier scene is acted on in one window while a
        # lighter one has to hold for two or three.
        raw_natural, smooth_natural = self._observe_natural(saturation, measured_fps)
        # The card, the screen, or both: when the rate at 100% busy is well above
        # what the panel can show, no cap can put busy in the band - the panel
        # takes the frames out of the game's hands before the card is full. The
        # loop holds the ceiling there rather than treating the idle card as
        # headroom it failed to use.
        limit = cfg.display_cap()
        self.panel_bound = bool(
            limit is not None and raw_natural is not None
            and raw_natural > float(limit) * cfg.panel_bound_share)
        # vsync on a whole-rate screen holds the rate itself. The loop has
        # nothing to add: a cap under the screen would show some pictures twice
        # (the stutter this project exists to remove), and a cap at the screen
        # adds no work. A card at 100% busy there is the game missing the
        # screen's beat, and a lower cap cannot mend that - it only takes more
        # of the rate away. So the ceiling stands and nothing else moves.
        self.vsync_hold = bool(
            vsync and limit is not None and cfg.display_hz is not None
            and float(cfg.display_hz) <= WHOLE_RATE_HZ and cfg.vrr is not True)
        if self.vsync_hold:
            self._since = now
            self._light = 0
            self._under = 0
            if self.released or self.cap >= limit:
                return None
            if self.cap < limit:
                self.cap = self._clamp(limit)
                return self.cap
            return None
        base = self.step_for(self.cap)

        if saturation >= high_edge:
            direction = -1
            step = base
            # The estimator says where the card can be held instead of where it
            # is: at 70 FPS and 100% busy the natural rate is 70 and the middle
            # of the band is 91.5, so the cap that belongs there is 64. Sized
            # from the *measured* saturation rather than the trend, so a
            # predicted spike cannot pull a big step down on a card that still
            # has headroom. Walking one 2 FPS step per window is what kept the
            # card pinned at 96-100% through a whole scene change.
            wanted = self._target_cap(raw_natural)
            if wanted is not None:
                step = max(step, int(round(self.cap - wanted)))
                step = min(step, max(base,
                                    int(round(self.cap * cfg.natural_max_move))))
        elif saturation <= seek_usage and measured_fps >= self.cap * 0.97:
            if spread is not None and spread > cfg.max_spread:
                # Ragged frame times with headroom to spare: the scene is
                # stuttering, not capped short. A higher cap makes that worse.
                self._since = now
                self._light = 0
                return None
            self._light += 1
            if self._light < cfg.up_confirm_windows:
                # One light window is a glance at the sky. Let it hold first.
                return None
            # Only raise when the current cap is being reached: if the game is
            # well under the cap it is bound elsewhere (CPU, engine cap) and a
            # higher ceiling would change nothing.
            direction = +1
            step = base
            # Where the rate just measured belongs in the band, in one move. A
            # binding cap at 62% busy is a measurement of the card's rate, not a
            # guess, and the window before this one said the same thing. This is
            # a probe (below): if the frames do not arrive, it comes back.
            wanted = self._target_cap(smooth_natural)
            if (cfg.up_fast_margin is not None
                    and saturation <= low_edge - cfg.up_fast_margin):
                # Far below the band, so this window is the measurement: the
                # smoothed twin would only spread the same evidence over three.
                wanted = self._target_cap(raw_natural)
            if wanted is not None:
                step = max(step, int(round(wanted - self.cap)))
            step = min(step, max(base, int(round(self.cap * cfg.up_max_move))))
            # Busy moves with the cap, so a raise past cap * high_edge/busy sits
            # at the high edge the moment the driver applies it and pins the
            # window that follows. The Wardogs session's two worst latency
            # seconds (18.1 and 15.7 ms present-to-display) were exactly that: 88
            # -> 100 and 100 -> 116, each opening at 100% busy.
            if step > base and saturation > 1.0:
                projected = int(round(self.cap * (high_edge / saturation - 1.0)))
                step = max(base, min(step, projected))
            ceiling = self._rise_ceiling(now)
            if ceiling is not None and self.cap + step > ceiling:
                # The scene may be lighter, but not by enough for long enough.
                step = ceiling - self.cap
                if step <= 0:
                    self._since = now
                    return None
            if (self._ceiling_hint is not None
                    and self.cap + step > self._ceiling_hint):
                # A raise past this rate already bought nothing: the frames did
                # not arrive, so the cap is not what limits the rate there. On
                # 2026-12-11 a desktop that DWM holds at 60 FPS read 3% busy
                # with vsync off, and the light path raised 60 -> 90, the probe
                # rolled it back, and the loop repeated that every two seconds.
                step = self._ceiling_hint - self.cap
                if step <= 0:
                    self._since = now
                    return None
        else:
            # Inside the hold zone: busy is in the band or within its noise.
            # Neither is a reason to move, and moving is what makes the frame
            # rate flutter through a scene that has not changed.
            self._since = now
            # One window that is not light does not erase the one before it: on
            # a scene that alternates, a hard reset never lets the evidence
            # accumulate, and the cap sits at the bottom of the band while the
            # card has headroom. Decaying makes confirmation "two of three".
            self._light = max(0, self._light - 1)
            # Inside the band, but under its middle: the scene is lighter than
            # the rate this loop aims at, yet not by enough to trip either edge.
            # A steady scene can sit here forever - a permanent cap below the
            # band rather than a held one - so sustained evidence buys one
            # ordinary step, and the middle is what stops it.
            middle = self._target_usage()
            self._under = self._under + 1 if saturation < middle else 0
            if (self._under >= cfg.up_creep_windows
                    and measured_fps >= self.cap * 0.97
                    and (spread is None or spread <= cfg.max_spread)):
                self._under = 0
                candidate = self._clamp(self.cap + self.step_for(self.cap))
                ceiling = self._rise_ceiling(now)
                if ceiling is not None:
                    candidate = min(candidate, ceiling)
                if self._ceiling_hint is not None:
                    # The creep stops at a rate a raise already bought nothing at
                    # (see the same guard on the light path).
                    candidate = min(candidate, self._ceiling_hint)
                if (self._abandoned is not None
                        and now - self._abandoned[0] <= cfg.revert_hold_s
                        and candidate >= self._abandoned[1] - 1):
                    # The number the loop has just stepped away from. The creep
                    # and the high edge are the two halves of one limit cycle
                    # (80 -> 84 -> 82 -> 86 -> 84, ten times a minute), so a
                    # creep back into it has to wait until the scene has held
                    # lighter for longer than it took the high edge to refuse
                    # it. Busy clear of the band is a different matter and is
                    # not damped: that path is above, and it is a measurement.
                    self._since = now
                    return None
                if candidate > self.cap:
                    self.cap = candidate
                    self._since = now
                    self._hist.clear()
                    self._light = 0
                    return candidate
            return None

        # A seek is unambiguous (one end of the scale, not a marginal reading),
        # so it only has to wait the base dwell; a marginal raise waits longer.
        if direction > 0 and step == base and not lightening:
            dwell = cfg.dwell_s * cfg.up_dwell_factor
        else:
            dwell = cfg.dwell_s
        if now - self._since < dwell:
            return None

        candidate = self._clamp(self.cap + direction * step)
        self._since = now
        if candidate == self.cap:
            return None
        if direction > 0 and step > base:
            self._probe = (self.cap, candidate)
        if direction < 0:
            self._abandoned = (now, self.cap)
        self.cap = candidate
        # Busy measured at the old cap says nothing about the new one: lowering
        # the cap lowers busy by itself, and reading that as a lightening scene
        # raised the cap straight back (64 -> 66 -> 64 in the model). The trend
        # starts again from the windows that follow the move.
        self._hist.clear()
        self._light = 0
        self._under = 0
        return candidate

    def fit_bounds(self, driver_min: int, driver_max: int, observed_fps: float) -> None:
        """Fit the cap band to this GPU and to the rate it actually delivers.

        The configured floor assumes a desktop card. On an integrated or
        low-power GPU it can sit *above* the rate the
        game reaches, and then the loop could never step down to anything the
        card is not already exceeding whatever the scene does. A floor above the
        observed rate is therefore lowered to well below it; a card already
        playing above the configured floor is left exactly as configured.
        """
        cfg = self.cfg
        cfg.max_cap = min(int(driver_max), int(cfg.max_cap))
        cfg.min_cap = max(int(driver_min), int(cfg.min_cap))
        # The panel bounds the cap from above as surely as the driver does, and
        # this is the one place that knows both limits.
        limit = cfg.display_cap()
        if limit is not None:
            if limit <= cfg.min_cap:
                cfg.min_cap = max(int(driver_min), min(cfg.min_cap, limit - cfg.step))
            cfg.max_cap = min(cfg.max_cap, max(limit, cfg.min_cap + cfg.step))
        if observed_fps and observed_fps < cfg.min_cap:
            cfg.min_cap = max(int(driver_min), int(round(observed_fps * 0.6)))
        cfg.max_cap = min(int(driver_max), max(cfg.max_cap, cfg.min_cap + cfg.step))
        if cfg.min_cap >= cfg.max_cap:
            cfg.min_cap = max(int(driver_min), cfg.max_cap - cfg.step)
        self.cap = self._clamp(self.cap)

    def adopt(self, cfg: AdaptiveConfig) -> int | None:
        """Take new numbers mid-run; returns the cap to write, or None.

        The panel's rate is the one figure that can change while the loop runs,
        and it can fall below the cap in force: every frame above it is work
        spent on a picture the panel never shows, so that cap comes down at once
        instead of on the next step. A ceiling that went *up* is left to the
        loop, which climbs into it at the rate it climbs at - a jump to the new
        top is the pinned card this loop exists to avoid.
        """
        self.cfg = cfg
        # Everything measured so far was measured under the old ceiling.
        self._hist.clear()
        self._probe = None
        self._light = 0
        self._under = 0
        moved = self._clamp(self.cap)
        if moved == self.cap:
            return None
        self.cap = moved
        self._since = time.monotonic()
        return moved

    def note_external_cap(self, cap: int) -> None:
        """Adopt a frame limit set from outside (manual control) without stepping it."""
        self.cap = self._clamp(cap)
        self._since = time.monotonic()
        self._light = 0
        self._under = 0
        self._abandoned = None  # a cap set from outside is not the loop's own
        self._hist.clear()  # those windows were measured under another cap
