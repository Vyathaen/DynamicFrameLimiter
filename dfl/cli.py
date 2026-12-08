"""Command line front end: ``python -m dfl <command>``."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .adlx_chill import (
    DATA_DIR,
    AdlxError,
    ChillCap,
    clamp_fps,
    clear_snapshot,
    load_snapshot,
    save_snapshot,
)
from . import APP_NAME, display, frametimes, ramp
from .controller import (AdaptiveConfig, AdaptiveController, apply_env_target,
                         opening_cap)
from .engine import (
    TRIPWIRE_PERCENT,
    FrameLoop,
    WindowEvent,
    foreground_app as _foreground_app,
    resolve_process,
)

POLL_S = 0.5
REPORT_PATH = DATA_DIR / "verify-report.json"


def _display_hz(explicit: float | None, process: str | None) -> float | None:
    """The refresh rate to build the ceiling from.

    ``--hz`` first, because it is the answer a person typed: a driver that
    reports nothing usable, or a game on a panel Windows will not name, is
    exactly why the flag exists. Otherwise the display the game's own window is
    on, and only then the primary - a run sharing a desk with a second monitor
    has to be capped against the panel the frames are shown on, not the one the
    desktop calls first.
    """
    if explicit:
        return explicit
    return display.game_refresh_hz(process)


def _panel_note(hz: float | None, explicit: float | None) -> str:
    """Which display the ceiling came from, for the line that prints it."""
    if not hz:
        return ""
    if explicit:
        return " (--hz)"
    from dfl import display as _display

    primary = _display.refresh_hz()
    if primary and abs(float(hz) - primary) < 0.6:
        return " (the primary display)"
    return " (the display the game is on)"


def _open() -> ChillCap | None:
    """The frame limiter this machine has: AMD's Chill or NVIDIA's driver."""
    try:
        from .limiter import open_limiter

        return open_limiter()[0]
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None


def _sample(cap: ChillCap, seconds: float) -> tuple[list[float], list[float]]:
    fps: list[float] = []
    usage: list[float] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = cap.read_fps()
        if value:
            fps.append(float(value))
        metric = cap.read_usage()
        if metric is not None:
            usage.append(float(metric))
        time.sleep(0.5)
    return fps, usage


def _stats(values: list[float]) -> dict | None:
    """Median-centred summary: frame rates swing, so a mean is not trustworthy."""
    if not values:
        return None
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    median = (ordered[middle] if count % 2
              else (ordered[middle - 1] + ordered[middle]) / 2)
    return {
        "median": median,
        "p10": ordered[max(0, int(count * 0.1))],
        "min": ordered[0],
        "max": ordered[-1],
        "mean": sum(ordered) / count,
        "n": count,
    }


def _row(name: str, cap_fps: int, stats: dict, usage: list[float]) -> str:
    gpu = sum(usage) / len(usage) if usage else float("nan")
    return (f"{name:<20} {cap_fps:>5} {stats['median']:>7.1f} {stats['min']:>6.1f} "
            f"{stats['max']:>6.1f} {gpu:>5.0f} {stats['n']:>3}")


def _verdict(base: dict, capped: dict | None, reverted: dict | None,
             target: int) -> tuple[str, str]:
    """Judge whether the driver re-capped a running application.

    The judgement is relative: the frame rate must visibly fall when the cap is
    applied and come back when it is raised. Comparing the absolute figure to
    the requested cap is unreliable, because the driver's FPS counter is a
    rolling average that lags a change by a second or two.
    """
    if capped is None:
        return "INCONCLUSIVE", "no FPS samples after the cap was applied"

    base_median = base["median"]
    capped_median = capped["median"]
    revert_median = reverted["median"] if reverted else None

    if target >= base_median * 0.87:
        return (
            "INCONCLUSIVE",
            f"the {target} FPS test cap is too close to the {base_median:.0f} FPS "
            "baseline to show a difference; use a lower --cap or a scene with "
            "more frames",
        )

    drop = 1.0 - capped_median / base_median if base_median else 0.0
    down_ok = drop >= 0.15 or capped["p10"] <= target * 1.15
    recovery = revert_median / base_median if (revert_median and base_median) else None
    up_ok = recovery is not None and recovery >= 0.85

    exact = " and settled at the requested cap" if capped["p10"] <= target * 1.15 else ""
    if down_ok and up_ok:
        return (
            "LIVE",
            f"the driver re-capped the running game: {base_median:.0f} -> "
            f"{capped_median:.0f} FPS with a {target} cap ({drop * 100:.0f}% lower{exact}), "
            f"then back to {revert_median:.0f} FPS when the cap was raised, "
            "all without a restart.",
        )
    if down_ok and not up_ok:
        shown = "no reading" if revert_median is None else f"{revert_median:.0f} FPS"
        return (
            "PARTIAL",
            f"the cap lowered the frame rate to {capped_median:.0f} FPS, but raising it "
            f"again only reached {shown} (baseline {base_median:.0f}): upward changes "
            "do not take effect in this session, so DFL could only "
            "ever step down.",
        )
    return (
        "NOT LIVE",
        f"the frame rate did not follow the cap: {capped_median:.0f} FPS with a "
        f"{target} cap against a {base_median:.0f} baseline "
        f"({drop * 100:.0f}% change). The driver ignored the change in this session. "
        "Check the restart case below to tell 'needs a restart' apart from 'this "
        "title ignores the cap'.",
    )


def _fmt(value, suffix="", precision=0) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{precision}f}{suffix}"


# -- commands -------------------------------------------------------------
def cmd_status(args) -> int:
    cap = _open()
    if cap is None:
        return 1
    try:
        state = cap.state()
        print(f"GPU          {cap.gpu_name}")
        print(f"Driver cap   {'enabled' if state.enabled else 'disabled'}"
              f"  min {state.min_fps}  max {state.max_fps}")
        print(f"Driver range {cap.min_limit}-{cap.max_limit} (step {cap.step})")
        print(f"FPS          {_fmt(cap.read_fps(), '', 1)}")
        print(f"GPU usage    {_fmt(cap.read_usage(), '%', 1)}")
        snapshot = load_snapshot()
        if snapshot is not None:
            print(f"Snapshot     enabled={snapshot.enabled} "
                  f"min={snapshot.min_fps} max={snapshot.max_fps} (run `restore`)")
        return 0
    finally:
        cap.close()


def cmd_set(args) -> int:
    cap = _open()
    if cap is None:
        return 1
    try:
        save_snapshot(cap.state())
        applied = cap.apply_cap(args.fps)
        print(f"cap set to {applied} FPS")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        cap.close()


def cmd_off(args) -> int:
    cap = _open()
    if cap is None:
        return 1
    try:
        cap.disable()
        print("cap removed (driver limiter off)")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        cap.close()


def cmd_restore(args) -> int:
    cap = _open()
    if cap is None:
        return 1
    try:
        snapshot = load_snapshot()
        if snapshot is None:
            print("nothing to restore (no snapshot recorded)")
            return 1
        # Verified: a driver that ignores the write keeps the snapshot, so the
        # command cannot claim a restore that did not happen.
        cap.restore_verified(snapshot)
        clear_snapshot()
        print(f"restored the saved settings: enabled={snapshot.enabled} "
              f"min={snapshot.min_fps} max={snapshot.max_fps}")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        cap.close()


def _cv(values: list[float]) -> float:
    """Coefficient of variation in percent: a frame rate's unsteadiness."""
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    if not mean:
        return 0.0
    variance = sum((value - mean) ** 2 for value in values) / len(values)
    return (variance ** 0.5) / mean * 100.0


def _timed_response(cap: ChillCap, hit, settled, timeout: float):
    """Seconds from a cap write until FPS first passes `hit`, then `settled`.

    The driver refreshes its counter about once a second, so this resolves to
    roughly a second however fast it is polled.
    """
    start = time.monotonic()
    first = None
    while time.monotonic() - start < timeout:
        value = cap.read_fps_now()
        if value is not None:
            elapsed = time.monotonic() - start
            if first is None and hit(value):
                first = elapsed
            if settled(value):
                return first, elapsed
        time.sleep(0.2)
    return first, None


def _require_3d(cap: ChillCap) -> bool:
    probe, _ = _sample(cap, 2.0)
    if _stats(probe) is not None:
        return True
    # The driver's FPS counter is a Chill reading, not a property of the app:
    # with Chill disabled it returns nothing at all, 100% GPU usage included.
    # Every command that probes therefore refused to start from a clean state,
    # which is exactly the state a bench begins in. PresentMon sees the frames
    # either way, so ask it, and keep the message for a genuinely idle desktop.
    presenting = False
    try:
        rows = frametimes.capture(frametimes.find_presentmon(None), None, 2.0)
        presenting = bool(frametimes.dominant_application(rows))
    except frametimes.PresentMonError:
        presenting = False
    if presenting:
        return True
    print("no 3D application is presenting frames right now.\n"
          "Start the game, then re-run this command.")
    return False


def cmd_latency(args) -> int:
    """Measure how quickly the driver applies a cap change.

    This is the honest half of "input lag": true click-to-photon latency needs
    either a hardware latency analyser or a hook inside the game, and this tool
    deliberately does neither. What it can time is the driver's own response,
    which bounds how fast the adaptive loop is allowed to react.
    """
    cap = _open()
    if cap is None:
        return 1
    applied = None
    try:
        if not _require_3d(cap):
            return 2
        if load_snapshot() is None:
            save_snapshot(cap.state())

        ceiling = cap.max_limit
        cap.apply_cap(ceiling)
        applied = ceiling
        time.sleep(2.0)
        base_vals, _ = _sample(cap, 4.0)
        base = _stats(base_vals)
        if base is None:
            print("the game stopped presenting frames; re-run when it is steady")
            return 2

        target = args.cap or max(cap.min_limit, int(round(base["median"] * 0.6)))
        target = clamp_fps(target, cap.min_limit, cap.max_limit)

        print(f"game at about {base['median']:.0f} FPS, testing a jump to {target} FPS")
        print(f"\n{'run':>3} {'write':>8} {'responded':>10} {'reached':>9} "
              f"{'recovered':>10}")
        downs, reacheds, ups, writes = [], [], [], []
        for run in range(1, args.repeats + 1):
            write_start = time.perf_counter()
            cap.apply_cap(target)
            apply_s = time.perf_counter() - write_start
            write_ms = apply_s * 1000.0

            responded, reached = _timed_response(
                cap, lambda v: v <= target * 1.05, lambda v: v <= target * 1.02, 10.0)
            # Report from the moment of the write, not from the end of the call.
            if responded is not None:
                responded += apply_s
            if reached is not None:
                reached += apply_s

            write_start = time.perf_counter()
            cap.apply_cap(ceiling)
            recover_apply = time.perf_counter() - write_start
            recovered, _ = _timed_response(
                cap, lambda v: v >= base["median"] * 0.85,
                lambda v: v >= base["median"] * 0.95, 10.0)
            if recovered is not None:
                recovered += recover_apply
            print(f"{run:>3} {write_ms:>6.1f}ms {_fmt(responded, 's', 2):>10} "
                  f"{_fmt(reached, 's', 2):>9} {_fmt(recovered, 's', 2):>10}")
            writes.append(write_ms)
            for bucket, value in ((downs, responded), (reacheds, reached), (ups, recovered)):
                if value is not None:
                    bucket.append(value)
            time.sleep(1.5)

        def summary(name: str, values: list[float], unit: str) -> None:
            if not values:
                print(f"{name:<22} no reading")
                return
            ordered = sorted(values)
            median = ordered[len(ordered) // 2]
            print(f"{name:<22} median {median:.2f}{unit}   "
                  f"slowest {ordered[-1]:.2f}{unit}")

        print()
        summary("driver write", writes, "ms")
        summary("time to respond", downs, "s")
        summary("time to reach cap", reacheds, "s")
        summary("time to recover", ups, "s")
        print("\nA reaction faster than the frame time is pointless: the counter "
              "only refreshes about once a second, so keep the dwell well above "
              "the response figures above.")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if applied is not None:
            snapshot = load_snapshot()
            if snapshot is not None:
                try:
                    cap.restore(snapshot)
                    clear_snapshot()
                    print("settings restored")
                except AdlxError as exc:
                    print(f"warning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()


def cmd_sweep(args) -> int:
    """Frame-rate steadiness at several caps, to show where the cap belongs."""
    cap = _open()
    if cap is None:
        return 1
    applied = None
    try:
        if not _require_3d(cap):
            return 2
        if load_snapshot() is None:
            save_snapshot(cap.state())

        ceiling = cap.max_limit
        cap.apply_cap(ceiling)
        applied = ceiling
        time.sleep(2.0)
        base_vals, _ = _sample(cap, 4.0)
        base = _stats(base_vals)
        if base is None:
            print("the game stopped presenting frames; re-run when it is steady")
            return 2

        natural = int(round(base["median"]))
        caps = {ceiling}
        for fraction in (0.5, 0.6, 0.7, 0.8, 0.9):
            caps.add(clamp_fps(int(round(natural * fraction)), cap.min_limit, cap.max_limit))

        focus = _foreground_app()
        print(f"game reaches about {natural} FPS; sampling {args.seconds:.0f}s per cap")
        print(f"foreground at start: {focus} (keep the game in front throughout)\n")
        print(f"{'cap':>5} {'fps':>6} {'usage':>7} {'jitter':>8} {'samples':>8}")
        rows = []
        for value in sorted(caps, reverse=True):
            after = focus
            for attempt in (1, 2):
                cap.apply_cap(value)
                time.sleep(2.5)
                fps_vals, use_vals = _sample(cap, args.seconds)
                after = _foreground_app()
                if after == focus or attempt == 2:
                    break
                print(f"  {value} FPS: {after} came to the front, re-sampling once")
            if after != focus:
                print(f"  {value} FPS was sampled with {after} in front - treat with care")
            stats = _stats(fps_vals)
            if stats is None:
                continue
            usage = sum(use_vals) / len(use_vals) if use_vals else float("nan")
            jitter = _cv(fps_vals)
            label = f"{value}" if value != ceiling else f"{value}*"
            print(f"{label:>5} {stats['median']:>6.0f} {usage:>6.0f}% {jitter:>7.1f}% "
                  f"{stats['n']:>8}")
            rows.append((value, stats["median"], usage, jitter))

        print("\n* uncapped (driver ceiling)\n")
        if rows:
            smooth = min(rows, key=lambda row: row[3])
            eased = [row for row in rows if row[2] <= 95.0 and row[0] != ceiling]
            if eased:
                best = max(eased, key=lambda row: row[1])
                print(f"Steadiest measured cap: {smooth[0]} ({smooth[3]:.1f}% jitter).")
                print(f"Highest cap still leaving GPU headroom (<=95%): {best[0]} "
                      f"at {best[2]:.0f}% usage, {best[1]:.0f} FPS.")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if applied is not None:
            snapshot = load_snapshot()
            if snapshot is not None:
                try:
                    cap.restore(snapshot)
                    clear_snapshot()
                    print("settings restored")
                except AdlxError as exc:
                    print(f"warning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()


def _frames_row(label: str, stats, stutter_text: str | None = None) -> None:
    display = (f"{stats.display_median_ms:.1f} / {stats.display_p95_ms:.1f}"
               if stats.display_median_ms is not None and stats.display_p95_ms is not None
               else "n/a")
    busy = f"{stats.gpu_busy_pct:>5.0f}" if stats.gpu_busy_pct is not None else "   n/a"
    stutter = stutter_text or f"{stats.stutter_pct:>6.1f}%"
    print(f"{label:>5} {stats.application[:22]:<22} {stats.frames:>6} {stats.fps:>6.1f} "
          f"{stats.median_ms:>6.2f} {stats.p99_ms:>7.2f} {stats.low_1pct_fps:>7.1f} "
          f"{stutter} {busy}% {display:>15}")


def _frames_header() -> None:
    print(f"{'cap':>5} {'app':<22} {'frames':>6} {'fps':>6} {'p50':>6} {'p99':>7} "
          f"{'1% low':>7} {'stutter':>7} {'gpu':>5} {'display p50/p95':>15}")


def _median_of(values):
    usable = [value for value in values if value is not None]
    if not usable:
        return None
    usable.sort()
    return usable[len(usable) // 2]


def _frames_verdict(target: int, base_s: dict, capped_s: dict) -> list[str]:
    """Compare an uncapped and a capped capture, in lines ready to print."""
    base_fps = 1000.0 / base_s["p50"]
    capped_fps = 1000.0 / capped_s["p50"]
    fps_change = (capped_fps - base_fps) / base_fps * 100.0
    # Pacing must be judged relative to the frame time: a cap deliberately makes
    # every frame longer, so absolute p99 always looks worse by construction.
    spread_base = base_s["p99"] / base_s["p50"]
    spread_capped = capped_s["p99"] / capped_s["p50"]
    spread_change = (spread_capped - spread_base) / spread_base * 100.0
    low_change = ((capped_s["low"] - base_s["low"]) / base_s["low"] * 100.0
                  if base_s["low"] else 0.0)

    lines = [
        f"frame rate       {base_fps:.1f} -> {capped_fps:.1f} FPS ({fps_change:+.1f}%)",
        f"p99 frame time   {base_s['p99']:.2f} -> {capped_s['p99']:.2f} ms",
        f"pacing spread    {spread_base:.3f} -> {spread_capped:.3f} p99/p50 "
        f"({spread_change:+.1f}%)",
        f"1% low           {base_s['low']:.1f} -> {capped_s['low']:.1f} FPS "
        f"({low_change:+.1f}%)",
        f"stutter          {base_s['stutter']:.1f}% -> {capped_s['stutter']:.1f}%",
    ]

    latency_delta = None
    if base_s["display"] is not None and capped_s["display"] is not None:
        latency_delta = capped_s["display"] - base_s["display"]
        lines.append(f"present->display {base_s['display']:.1f} -> {capped_s['display']:.1f} ms "
                     f"({latency_delta:+.1f} ms, p95 {base_s['display_p95']:.1f} -> "
                     f"{capped_s['display_p95']:.1f})")

    busy_text = ""
    if capped_s.get("busy") is not None and base_s.get("busy") is not None:
        busy_text = (f" GPU busy {base_s['busy']:.0f}% -> {capped_s['busy']:.0f}%; the gain "
                     "comes from not saturating it.")
    steadier = spread_change < -3.0
    looser = spread_change > 3.0
    latency_better = latency_delta is not None and latency_delta < -1.0
    latency_worse = latency_delta is not None and latency_delta > 1.0

    if latency_better and not looser:
        verdict = (f"VERDICT: capping to {target} FPS cut present-to-display latency by "
                   f"{-latency_delta:.1f} ms for {fps_change:+.1f}% frame rate, and pacing "
                   f"stayed as tight.{busy_text}")
    elif latency_better and looser:
        verdict = (f"VERDICT: capping to {target} FPS cut latency by {-latency_delta:.1f} ms, "
                   f"but pacing loosened {spread_change:+.1f}%.{busy_text}")
    elif latency_worse and steadier:
        verdict = (f"VERDICT: steadier pacing but {latency_delta:+.1f} ms more display "
                   f"latency - a compromise cap.{busy_text}")
    elif latency_worse:
        verdict = (f"VERDICT: capping to {target} FPS costs {latency_delta:.1f} ms of display "
                   f"latency and {fps_change:.1f}% frame rate.{busy_text}")
    elif looser:
        verdict = (f"VERDICT: capping cost {fps_change:.1f}% frame rate and loosened pacing "
                   f"{spread_change:+.1f}% without a latency gain - the game had headroom, "
                   f"so raise the band or the target.{busy_text}")
    else:
        verdict = f"VERDICT: no measurable difference at {target} FPS.{busy_text}"
    return lines + ["", verdict]


def _summarize_rows(rows, process: str):
    return frametimes.summarize(rows, process)


def _capture_stats(exe, process: str, seconds: float):
    return _summarize_rows(frametimes.capture(exe, process, seconds), process)


def _change_test(cap: ChillCap, exe, process: str, args, ceiling: int) -> int:
    """Does moving the cap itself cause a hitch?

    A steady capture gives the baseline frame pacing; then the cap is moved
    repeatedly underneath a second capture. A profile-reload stall like RTSS's
    shows up as one enormous frame at the moment of the change.
    """
    low = clamp_fps(args.change, cap.min_limit, cap.max_limit)
    interval = max(0.8, args.interval)

    cap.apply_cap(low)
    time.sleep(args.settle)
    control = _capture_stats(exe, process, args.seconds)

    proc, path = frametimes.start_capture(exe, process, args.seconds)
    changes = 0
    try:
        deadline = time.monotonic() + args.seconds - 0.8
        target = low
        while time.monotonic() < deadline:
            target = ceiling if target == low else low
            cap.apply_cap(target)
            changes += 1
            time.sleep(interval)
    finally:
        rows = frametimes.finish_capture(proc, path, args.seconds + 45)

    changing = _summarize_rows(rows, process)
    worst = frametimes.worst_frames(rows, 5)
    stalls = frametimes.count_over(rows, 50.0)

    _frames_header()
    _frames_row(str(low), control)
    # A mixed stream holds two frame rates by design, so a stutter percentage
    # against its own median would be meaningless.
    _frames_row("mix", changing, stutter_text="    n/a")
    print(f"\nsteady row: cap held at {low}. mix row: {changes} changes to {low} and back "
          f"to {ceiling}, every {interval:.1f}s")
    print("worst frames during the changes (time into capture, frame time):")
    for at, took in worst:
        print(f"  {at / 1000.0:6.2f}s  {took:7.2f} ms")

    limit = max(control.p99_ms * 1.5, control.p99_ms + 5.0)
    print()
    if stalls:
        print(f"VERDICT: {stalls} frame(s) over 50 ms during the changes - moving the cap "
              "does stall, the same failure the RTSS route had.")
    elif changing.slowest_ms <= limit:
        print(f"VERDICT: no hitch. Across {changes} cap changes the worst frame was "
              f"{changing.slowest_ms:.1f} ms against {control.slowest_ms:.1f} ms while "
              f"steady (p99 {changing.p99_ms:.1f} vs {control.p99_ms:.1f}). The change "
              "lands inside normal frame pacing.")
    else:
        print(f"VERDICT: worst frame during a change was {changing.slowest_ms:.1f} ms "
              f"against {control.slowest_ms:.1f} ms steady - see the list above.")
    return 0


def cmd_frames(args) -> int:
    """Per-frame smoothness and display latency from PresentMon's ETW capture."""
    try:
        exe = frametimes.find_presentmon(args.presentmon)
    except frametimes.PresentMonError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    # The frames decide which process is the game, not the window in front: a
    # browser in front would otherwise be captured and reported as a 30 FPS
    # "game" with no 3D in it at all.
    try:
        process = resolve_process(exe, args.process)
    except frametimes.PresentMonError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not process:
        print("could not tell which process is rendering; pass --process NAME.exe")
        return 2

    cap = _open()
    if cap is None:
        return 1
    applied = None
    try:
        if load_snapshot() is None:
            save_snapshot(cap.state())
        ceiling = cap.max_limit
        print(f"presentmon: {exe}\ncapturing:  {process}")

        if args.change:
            applied = ceiling  # this path changes the cap, so the restore must run
            return _change_test(cap, exe, process, args, ceiling)

        if not args.compare:
            value = clamp_fps(args.cap, cap.min_limit, cap.max_limit) if args.cap else ceiling
            cap.apply_cap(value)
            applied = value
            time.sleep(args.settle)
            _frames_header()
            _frames_row(f"{value}" + ("" if args.cap else "*"),
                        _capture_stats(exe, process, args.seconds))
            print("\n* uncapped (driver ceiling)")
            return 0

        cap.apply_cap(ceiling)
        applied = ceiling
        time.sleep(args.settle)
        base = _capture_stats(exe, process, args.seconds)
        target = (clamp_fps(args.cap, cap.min_limit, cap.max_limit) if args.cap
                  else max(cap.min_limit, int(round(base.fps * 0.88))))

        uncapped, capped = [], []
        _frames_header()
        for round_index in range(max(1, args.rounds)):
            order = ("uncapped", "capped") if round_index % 2 == 0 else ("capped", "uncapped")
            for condition in order:
                value = ceiling if condition == "uncapped" else target
                cap.apply_cap(value)
                applied = value
                time.sleep(args.settle)
                stats = _capture_stats(exe, process, args.seconds)
                (uncapped if condition == "uncapped" else capped).append(stats)
                _frames_row(f"{value}" + ("*" if condition == "uncapped" else ""), stats)

        print("\n*= uncapped, interleaved so scene drift affects both equally\n")
        summary = {}
        for name, group in (("uncapped", uncapped), ("capped", capped)):
            summary[name] = {
                "p50": _median_of([s.median_ms for s in group]),
                "p99": _median_of([s.p99_ms for s in group]),
                "low": _median_of([s.low_1pct_fps for s in group]),
                "stutter": _median_of([s.stutter_pct for s in group]),
                "display": _median_of([s.display_median_ms for s in group]),
                "display_p95": _median_of([s.display_p95_ms for s in group]),
                "busy": _median_of([s.gpu_busy_pct for s in group]),
            }
        base_s, capped_s = summary["uncapped"], summary["capped"]
        if not (base_s["p99"] and capped_s["p99"] and base_s["p50"] and capped_s["p50"]):
            print("captures were incomplete; re-run when the game is steady")
            return 1

        for line in _frames_verdict(target, base_s, capped_s):
            print(line)
        return 0
    except (frametimes.PresentMonError, AdlxError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if applied is not None:
            snapshot = load_snapshot()
            if snapshot is not None:
                try:
                    cap.restore(snapshot)
                    clear_snapshot()
                    print("settings restored")
                except AdlxError as exc:
                    print(f"warning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()


def cmd_verify(args) -> int:
    """Prove whether the driver re-caps a running game without a restart.

    Three phases in one session: a deliberate high cap, a low cap, then the high
    cap again. The low step proves a change is honoured while the game runs; the
    return step proves the driver keeps honouring changes and that the adaptive
    loop can climb back up rather than ratcheting the frame rate down.
    """
    cap = _open()
    if cap is None:
        return 1
    applied = None
    try:
        # Probe first and write nothing unless a 3D application is presenting,
        # so running this on the desktop cannot disturb the user's settings.
        probe, _ = _sample(cap, 2.5)
        if _stats(probe) is None:
            print("no 3D application is presenting frames right now.\n"
                  "Start the game, get into a repeatable scene, then re-run:\n"
                  "  ./.venv/Scripts/python -m dfl verify")
            return 2

        if load_snapshot() is None:
            save_snapshot(cap.state())

        ceiling = cap.max_limit
        cap.apply_cap(ceiling)
        applied = ceiling
        time.sleep(args.settle)
        base_fps, base_usage = _sample(cap, args.seconds)
        base = _stats(base_fps)
        if base is None:
            print("the 3D application stopped presenting frames during the "
                  "baseline phase; re-run when it is running steadily")
            return 2

        target = args.cap or max(cap.min_limit, int(round(base["median"] * 0.6)))
        target = max(cap.min_limit, min(cap.max_limit, target))
        if base["median"] <= target * 1.15:
            print(f"This scene renders at {base['median']:.0f} FPS, which is too close to "
                  f"the {target} FPS test cap to prove anything.\n"
                  "Pick a spot with more frames (or pass a lower --cap) and re-run.")
            return 2

        cap.apply_cap(target)
        time.sleep(args.settle)
        capped_fps, capped_usage = _sample(cap, args.seconds)
        capped = _stats(capped_fps)

        cap.apply_cap(ceiling)
        time.sleep(args.settle)
        revert_fps, revert_usage = _sample(cap, args.seconds)
        reverted = _stats(revert_fps)

        print(f"\n{'phase':<20} {'cap':>5} {'median':>7} {'min':>6} {'max':>6} "
              f"{'gpu%':>5} {'n':>3}")
        print(_row("baseline", ceiling, base, base_usage))
        if capped is not None:
            print(_row("capped", target, capped, capped_usage))
        if reverted is not None:
            print(_row("reverted", ceiling, reverted, revert_usage))

        verdict, detail = _verdict(base, capped, reverted, target)
        print(f"\nVERDICT: {verdict}\n{detail}")
        if verdict == "NOT LIVE":
            print("\nRestart check (tells the two causes apart):\n"
                  f"  1. close the game entirely\n"
                  f"  2. ./.venv/Scripts/python -m dfl set {target}\n"
                  "  3. start the game again and look at the FPS\n"
                  "  If it is capped now, the driver only honours a cap at launch.")

        report = {
            "gpu": cap.gpu_name,
            "driver_range": [cap.min_limit, cap.max_limit],
            "verdict": verdict,
            "detail": detail,
            "seconds_per_phase": args.seconds,
            "phases": {
                "baseline": {"cap": ceiling, "stats": base, "gpu": base_usage},
                "capped": {"cap": target, "stats": capped, "gpu": capped_usage},
                "reverted": {"cap": ceiling, "stats": reverted, "gpu": revert_usage},
            },
        }
        REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nreport: {REPORT_PATH}")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if applied is not None:
            snapshot = load_snapshot()
            if snapshot is not None:
                try:
                    cap.restore(snapshot)
                    clear_snapshot()
                    print("settings restored")
                except AdlxError as exc:
                    print(f"warning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()


def _watch_frames(cap, controller, snapshot, args) -> int:
    """Adaptive loop steered by per-frame data instead of the 1 Hz counter.

    The loop itself lives in ``dfl.engine``, because the window runs exactly
    this one: each window is a short PresentMon capture, so the loop sees real
    GPU busy and real stutters rather than a sampled utilisation figure and an
    averaged frame rate.
    """
    loop = FrameLoop(cap, controller, window=args.window, tripwire=args.tripwire,
                     process=args.process, presentmon=args.presentmon)

    def show(event: WindowEvent) -> None:
        if event.skipped:
            print(f"  {event.note}")
            return
        print(f"{event.elapsed:6.0f} {event.fps:7.1f} "
              f"{_fmt(event.busy, '', 0):>6} {_fmt(event.power, 'W', 0):>7} "
              f"{_fmt(event.display_ms, 'ms', 1):>8} "
              f"{event.cap:5d} {event.stalls:5d}  {event.note}")

    try:
        try:
            _, process = loop.prepare()
        except frametimes.PresentMonError as exc:
            # The caller already wrote a starting cap, so this path has to hand
            # the driver back as well: bailing out here used to leave the cap
            # applied and a snapshot behind until the next run.
            print(f"error: {exc}", file=sys.stderr)
            return 1
        settled = (loop.memory.envelope.settled_cap
                   if loop.memory is not None else None)
        learned = (f" (learned: this title settled at {settled} FPS in an earlier run)"
                   if loop.learned_cap is not None and settled is not None else "")
        band = (f"; band {loop.controller.cfg.low_usage:.0f}-"
                f"{loop.controller.cfg.high_usage:.0f}%")
        if loop.learned_band:
            band += " (learned from earlier runs of this title)"
        agreed = loop.controller.cfg.display_cap()
        screen = f"; panel ceiling {agreed} FPS" if agreed else ""
        print(f"steering on frame data from {process}, {loop.window:.1f}s windows "
              f"(GPU busy, not the utilisation counter); starting at "
              f"{loop.applied} FPS{learned}{band}{screen}\n")
        print(f"tripwire: {args.tripwire:.0f}% of the previous window's rate"
              if args.tripwire else "tripwire off")
        print(f"{'time':>6} {'fps':>7} {'busy':>6} {'power':>7} {'lat':>8} "
              f"{'cap':>5} {'stall':>5}  event")
        loop.run(show, duration=args.duration)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            cap.restore(snapshot)
            clear_snapshot()
            print("\nsettings restored")
        except AdlxError as exc:
            print(f"\nwarning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()
    return 0


def _cap_at(second: float, marks: list[tuple[float, int]]) -> int | None:
    """The cap that was applied during the second starting at ``second``."""
    chosen = None
    for at, cap in marks:
        if at <= second + 0.5:
            chosen = cap
        else:
            break
    return chosen


def _cap_moves(caps: list[int | None]) -> tuple[int, int, int | None, int | None]:
    """How often the cap changed, its largest step, and the range it covered."""
    seen = [cap for cap in caps if cap]
    if not seen:
        return 0, 0, None, None
    moves = 0
    biggest = 0
    previous = seen[0]
    for cap in seen[1:]:
        if cap != previous:
            moves += 1
            biggest = max(biggest, abs(cap - previous))
            previous = cap
    return moves, biggest, min(seen), max(seen)


def _move_cost(rows: list[dict], marks: list[tuple[float, int]] | None,
               before: float = 0.1, after: float = 0.6) -> dict | None:
    """Frame times around a cap change against frame times elsewhere.

    The loop's 1% low has been the worst of the three limiters in every run, and
    there are two explanations that look identical in the table: the loop spends
    its first seconds finding its level (which a fixed cap never pays), or the
    writes themselves cost frames. Splitting the capture by when the cap moved
    answers the second one; the settled line above answers the first.

    A move happens *because* the scene changed, so a spike near one is not proof
    the write caused it - a heavier scene costs frames on its own. What this can
    show is the opposite: if the seconds around a move are no worse than the
    rest, the writes are not what is costing the 1% low.
    """
    if not marks or len(marks) < 2:
        return None
    frames: list[tuple[float, float]] = []
    for row in rows:
        try:
            at = float(row.get("TimeInMs") or "") / 1000.0
            took = float(row.get("MsBetweenPresents") or "")
        except (TypeError, ValueError):
            continue
        if took > 0.0:
            frames.append((at, took))
    if len(frames) < 300:
        return None
    changes = [at for (at, cap), (_, previous) in zip(marks[1:], marks)
               if cap != previous]
    if not changes:
        return None
    near: list[float] = []
    away: list[float] = []
    for at, took in frames:
        if any(start - before <= at <= start + after for start in changes):
            near.append(took)
        else:
            away.append(took)
    if len(near) < 60 or len(away) < 60:
        return None

    def p99(values: list[float]) -> float:
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, int(round(0.99 * (len(ordered) - 1))))]

    def low(values: list[float]) -> float:
        ordered = sorted(values)
        worst = ordered[max(0, int(len(ordered) * 0.99)):] or ordered[-1:]
        mean_ms = sum(worst) / len(worst)
        return 1000.0 / mean_ms if mean_ms else 0.0

    return {
        "changes": len(changes),
        "near": len(near),
        "away": len(away),
        "near_p99": p99(near),
        "away_p99": p99(away),
        "near_low": low(near),
        "away_low": low(away),
    }


def _bench_metrics(rows: list[dict],
                   marks: list[tuple[float, int]] | None = None,
                   ceiling: int | None = None,
                   fixed_cap: int | None = None) -> dict | None:
    """The comparison's numbers for one run, or None if it captured nothing.

    ``ceiling`` is the panel's own cap. Seconds spent at it are idle on purpose
    - the frames above it would never be shown - so they are not counted as
    headroom the limiter left unused, whichever limiter produced them.
    """
    try:
        stats = frametimes.summarize(rows)
    except frametimes.PresentMonError as exc:
        print(f"  no usable capture: {exc}")
        return None
    slices = frametimes.buckets(rows, 1.0)
    rated = [b for b in slices if b.busy_pct is not None]
    caps = ([_cap_at(b.start_s, marks) for b in rated] if marks
            else [fixed_cap] * len(rated))
    at_panel = [bool(cap and ceiling and cap >= ceiling - 1) for cap in caps]
    pinned = [b for b in rated if b.busy_pct >= 97.0]
    slack = [b for b, bound in zip(rated, at_panel)
             if b.busy_pct <= 85.0 and not bound]
    # The 1% low over the second half only. The loop spends its opening seconds
    # walking down to its level, and a fixed cap never pays that; this is the
    # same figure with the descent out of it, so the two can be compared like
    # for like.
    tail_low = None
    frames = frametimes.frame_series(rows)
    if frames:
        middle = frames[-1][0] / 2.0
        tail = sorted(took for at, took in frames if at >= middle)
        if len(tail) >= 100:
            worst = tail[max(0, int(len(tail) * 0.99)):] or tail[-1:]
            worst_ms = sum(worst) / len(worst)
            tail_low = 1000.0 / worst_ms if worst_ms else None
    return {
        "fps": stats.fps,
        "low": stats.low_1pct_fps,
        "p99": stats.p99_ms,
        "busy": stats.gpu_busy_pct,
        "pinned": stats.pinned_pct,
        "saturated": (100.0 * len(pinned) / len(rated)) if rated else None,
        "slack": (100.0 * len(slack) / len(rated)) if rated else None,
        "display": stats.display_median_ms,
        "slices": [b.busy_pct for b in rated],
        "rates": [b.fps for b in rated],
        "caps": caps if marks else None,
        "tail_low": tail_low,
    }


def _bench_number(value: float | None, spec: str, suffix: str = "") -> str:
    return "n/a" if value is None else f"{value:{spec}}{suffix}"


def _bench_series(prefix: str, what: str, values: list[float | None],
                  spec: str = ".0f") -> None:
    shown = " ".join("-" if value is None else f"{value:{spec}}"
                     for value in values[:60])
    more = " ..." if len(values) > 60 else ""
    print(f"{prefix:<16} {what:<20} {shown}{more}")


def _bench_row(label: str, metrics: dict) -> None:
    print(f"{label:<16} {_bench_number(metrics['fps'], '.1f'):>5} "
          f"{_bench_number(metrics['low'], '.1f'):>7} "
          f"{_bench_number(metrics['p99'], '.2f'):>7} "
          f"{_bench_number(metrics['busy'], '.0f', '%'):>6} "
          f"{_bench_number(metrics['pinned'], '.0f', '%'):>7} "
          f"{_bench_number(metrics['saturated'], '.0f', '%'):>8} "
          f"{_bench_number(metrics['slack'], '.0f', '%'):>7} "
          f"{_bench_number(metrics['display'], '.1f'):>7}")


def cmd_bench(args) -> int:
    """Compare the adaptive loop with the limiters people normally use.

    Nearly every player caps the same way: one number, chosen by hand, enforced
    by the game, by RTSS, or by the driver. Those differ in *where* the number is
    enforced and never in what the number is, so a fixed driver cap stands in for
    all of them - and it stands in strictly, because the adaptive loop steers
    that very limiter, so the only thing that differs between the two runs is the
    number itself. Anti-Lag and Reflex are not caps at all: they trim the CPU
    side of the queue and work with any of these, this one included.

    What is measured is GPU saturation, because that is where input latency
    comes from: a frame the GPU works through for its whole duration has no idle
    time in which to absorb one that runs long, so the queue in front of the GPU
    grows and the player feels it. PresentMon reports it per frame, so the
    headline figure here is measured rather than argued. Present-to-display is
    printed too, as a second witness; it sees the display queue but not the CPU
    side, so it is not the verdict on its own.
    """
    cap = _open()
    if cap is None:
        return 1
    applied = None
    try:
        if not _require_3d(cap):
            return 2
        try:
            exe = frametimes.find_presentmon(args.presentmon)
        except frametimes.PresentMonError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        process = resolve_process(exe, args.process)
        if not process:
            print("could not tell which application is rendering frames; start "
                  "the game and try again")
            return 2
        if load_snapshot() is None:
            save_snapshot(cap.state())

        # The panel's ceiling comes before anything is written: a cap above it
        # would spend part of the run measuring frames nobody can see.
        panel_cfg = AdaptiveConfig()
        game_hz = _display_hz(args.hz or None, process)
        panel = display.resolve_display(panel_cfg, game_hz)
        if args.natural_alpha is not None:
            # One knob at a time: the comparison is only worth running if this
            # is the sole difference between two passes.
            panel_cfg.natural_alpha = max(0.05, min(1.0, args.natural_alpha))

        ceiling = cap.max_limit
        seconds = max(5.0, args.seconds)
        settle = max(1.0, args.settle)
        results: dict[str, dict | None] = {}

        print(f"presentmon: {exe}\ncapturing:  {process}")
        if panel:
            print(f"panel:      {panel_cfg.display_hz:.0f} Hz"
                  f"{_panel_note(game_hz, args.hz or None)}, so no cap goes "
                  f"above {panel} FPS - a frame\n            above that is "
                  "rendered and never shown.")
        else:
            print("panel:      refresh rate not detected, so the driver is the only "
                  "ceiling\n            (set it with --hz).")
        print(f"loop:       natural alpha {panel_cfg.natural_alpha:g}, tripwire "
              f"{args.tripwire:g}%, band {panel_cfg.low_usage:.0f}-"
              f"{panel_cfg.high_usage:.0f}% before per-title learning")
        print(f"{seconds:.0f}s of gameplay per limiter. Keep the game in front and "
              "play the\nsame stretch of it for each run: a steady scene cannot "
              "tell a fixed number\nfrom a tracking one, and that is the whole "
              "comparison.\n")

        print("no cap: the driver ceiling, which is what most players run")
        cap.apply_cap(ceiling)
        applied = ceiling
        time.sleep(settle)
        # Kept as rows as well as metrics: the uncapped frames are the only ones
        # where the frame time is the card's own, so they are what the ramp
        # question has to be asked of.
        uncapped_rows = frametimes.capture(exe, process, seconds)
        results["no cap"] = _bench_metrics(uncapped_rows)

        # The number a player lands on by trial: just under the slowest second
        # of the route, so it can never pin - and never uses the light parts
        # either. The loop is judged against this as well as against the
        # hindsight figure below, because these two are the real choice: one
        # number has to pick a side of the route, and this is the cautious one.
        floor = 0
        floor_label = ""
        floor_metrics: dict | None = None
        uncapped = results["no cap"]
        if uncapped and uncapped["rates"] and min(uncapped["rates"]) > 2:
            floor = clamp_fps(int(min(uncapped["rates"])) - 1,
                              cap.min_limit, cap.max_limit)
            floor_label = f"fixed {floor} floor"
            print(f"{floor_label}: under the route's slowest second, so it never "
                  "pins")
            cap.apply_cap(floor)
            applied = floor
            time.sleep(settle)
            floor_metrics = _bench_metrics(frametimes.capture(exe, process, seconds),
                                           None, panel, floor)
            results[floor_label] = floor_metrics

        print("DFL: the loop finds and holds the cap by itself")
        controller = AdaptiveController(panel_cfg, panel_cfg.min_cap)
        loop = FrameLoop(cap, controller, window=args.window,
                         tripwire=args.tripwire, process=process,
                         presentmon=str(exe))
        loop.prepare()
        applied = loop.applied
        collected: list[dict] = []
        # (seconds into the run, cap applied during that window): the run's
        # own account of what the loop did, so the per-second slices can be
        # read against the cap that produced them.
        marks: list[tuple[float, int]] = []
        cap_now: int | None = None
        clock = frametimes.WindowClock()

        def steered(event) -> None:
            nonlocal cap_now
            if not event.skipped:
                cap_now = event.cap

        def keep(rows: list[dict]) -> None:
            # The loop drains one capture, so its windows arrive on a continuous
            # clock; WindowClock only rebases the first one and lays a window
            # whose clock restarted after the last.
            start_ms = clock.place(rows)
            collected.extend(rows)
            if cap_now is not None:
                marks.append((start_ms / 1000.0, cap_now))

        loop.run(steered, duration=seconds, on_rows=keep)
        applied = loop.applied
        adaptive = _bench_metrics(collected, marks, panel)
        results["DFL"] = adaptive

        # The fixed cap gets the best number a player could have picked by hand:
        # exactly the frame rate the adaptive loop just delivered.
        target = args.cap or (int(round(adaptive["fps"])) if adaptive else 0)
        if target:
            target = clamp_fps(target, cap.min_limit, cap.max_limit)
            label = f"fixed {target}"
            print(f"{label}: one number, chosen as well as it can be chosen")
            cap.apply_cap(target)
            applied = target
            time.sleep(settle)
            results[label] = _bench_metrics(frametimes.capture(exe, process, seconds),
                                            None, panel, target)
        else:
            label = ""

        print()
        print(f"{'limiter':<16} {'fps':>5} {'1% low':>7} {'p99 ms':>7} {'gpu':>6} "
              f"{'pinned':>7} {'saturat':>8} {'slack':>7} {'display':>7}")
        order = [name for name in ("no cap", floor_label, label, "DFL")
                 if name]
        for name in order:
            metrics = results.get(name)
            if metrics:
                _bench_row(name, metrics)
        print("\npinned = frames the GPU spent their whole duration on; saturat = "
              "seconds at 97%+\nbusy; slack = seconds under 85% busy with the cap "
              "short of the panel's ceiling,\ni.e. headroom left unused; display = "
              "present to display, median, which excludes\nthe CPU side and the "
              "panel.\n")
        for name in order:
            metrics = results.get(name)
            if not metrics:
                continue
            if metrics["slices"]:
                _bench_series(name, "gpu busy per second", metrics["slices"])
            if metrics["rates"]:
                _bench_series(name, "fps per second", metrics["rates"], ".1f")
            if metrics["caps"]:
                _bench_series(name, "cap per second", metrics["caps"])

        adaptive = results.get("DFL")
        fixed = results.get(label) if label else None
        no_cap = results.get("no cap")
        print()
        if no_cap and no_cap["saturated"] is not None:
            print(f"no cap    the GPU was pinned for {no_cap['saturated']:.0f}% of the "
                  f"seconds and {_bench_number(no_cap['pinned'], '.0f', '%')} of the "
                  f"frames, at {no_cap['fps']:.1f} FPS.")
        if no_cap and no_cap["rates"] and min(no_cap["rates"]) > 0:
            print(f"route     uncapped the card moved {min(no_cap['rates']):.0f}.."
                  f"{max(no_cap['rates']):.0f} FPS: that is how much the load moved "
                  f"during\n          the run, and it is what a fixed number cannot "
                  f"follow.")
        ramps = [r for r in (ramp.analyse(uncapped_rows, horizon_s=h)
                             for h in (0.5, 1.0, 2.0)) if r is not None]
        for line in ramp.describe(ramps):
            print(line)
        if adaptive and adaptive["caps"]:
            moves, biggest, low, high = _cap_moves(adaptive["caps"])
            share = (100.0 * biggest / high) if high else 0.0
            print(f"stability the cap moved {moves} times over {low}..{high} FPS, "
                  f"largest step\n          {biggest} FPS ({share:.0f}% of the "
                  f"cap); pinned {adaptive['saturated']:.0f}% of seconds, "
                  f"{_bench_number(adaptive['slack'], '.0f', '%')} of seconds "
                  f"under 85% busy.")
        if no_cap and adaptive and no_cap["fps"]:
            band = (panel_cfg.high_usage + panel_cfg.low_usage) / 200.0
            band_fps = no_cap["fps"] * band
            if panel and band_fps > panel:
                print(f"capacity  the band asks for {band_fps:.0f} FPS, past the "
                      f"panel's {panel}, so no cap\n          here can hold more "
                      f"than {panel}; the loop delivered {adaptive['fps']:.1f}.")
            else:
                inside = f", inside the panel's {panel}" if panel else ""
                print(f"capacity  holding the band on this route would average "
                      f"{band_fps:.0f} FPS{inside};\n          the loop delivered "
                      f"{adaptive['fps']:.1f}.")
        if floor_metrics and adaptive and floor_metrics["saturated"] is not None \
                and adaptive["saturated"] is not None:
            took = adaptive["fps"] - floor_metrics["fps"]
            cost = adaptive["saturated"] - floor_metrics["saturated"]
            print(f"floor     a fixed {floor} FPS - under the route's slowest "
                  f"second, so it never\n          pins - gave "
                  f"{floor_metrics['fps']:.1f} FPS at "
                  f"{floor_metrics['saturated']:.0f}% pinned and "
                  f"{_bench_number(floor_metrics['slack'], '.0f', '%')} of "
                  f"seconds under 85% busy.\n          the loop took {took:+.1f} FPS "
                  f"for {cost:+.0f} points of pinned seconds against it.")
        if adaptive and fixed and adaptive["saturated"] is not None \
                and fixed["saturated"] is not None:
            gap = fixed["saturated"] - adaptive["saturated"]
            frames = adaptive["fps"] - fixed["fps"]
            # Pinned seconds decide first, because saturation is what costs
            # input latency. Wasted headroom is the second axis: at the same
            # frame rate a loop that leaves the card idle through a light
            # stretch used it worse, and that is a loss even though nothing
            # else in this table moved.
            waste = None
            if fixed["slack"] is not None and adaptive["slack"] is not None:
                waste = adaptive["slack"] - fixed["slack"]
            print(f"same cap  frame rate {fixed['fps']:.1f} -> {adaptive['fps']:.1f} FPS "
                  f"({frames:+.1f}): the fixed number was set to what the loop "
                  f"delivered,\n          so frame rate cannot decide this one.")
            print(f"          pinned seconds {fixed['saturated']:.0f}% -> "
                  f"{adaptive['saturated']:.0f}%, wasted headroom "
                  f"{_bench_number(fixed['slack'], '.0f', '%')} -> "
                  f"{_bench_number(adaptive['slack'], '.0f', '%')}.")
            settled = [f"{name} {results[name]['tail_low']:.1f}" for name in order
                       if results.get(name) and results[name].get("tail_low")]
            if settled:
                print("settled   1% low over the last half of each run, so the loop's "
                      "opening\n          descent is out of it: " + " | ".join(settled) + ".")
            cost = _move_cost(collected, marks)
            if cost:
                print(f"moves     {cost['changes']} cap changes: the window around "
                      f"one had a p99 frame\n          of {cost['near_p99']:.1f} ms and a "
                      f"1% low of {cost['near_low']:.1f} FPS over {cost['near']} "
                      f"frames; the\n          rest {cost['away_p99']:.1f} ms and "
                      f"{cost['away_low']:.1f} over {cost['away']}. A move happens "
                      f"where\n          the scene changed, so this is correlation, not "
                      f"proof the write\n          costs the frame.")
            if gap >= 5.0:
                print(f"\nVERDICT: a fixed cap at this frame rate spent {gap:.0f} points "
                      "more of the run with the GPU\nsaturated. Same frames, less of "
                      "the saturation that input latency comes from.")
            elif gap <= -5.0:
                moved = ""
                caps = [c for c in (adaptive["caps"] or []) if c]
                if caps:
                    moved = (f"\n          Its cap moved {min(caps)}..{max(caps)} FPS; the "
                             f"seconds it was pinned\n          are the ones it spent "
                             f"above the card's rate.")
                print("\nVERDICT: at the same frame rate the fixed number spent less of "
                      "the route with the\nGPU saturated, so the loop lost this one: it "
                      "got to the band late." + moved)
            elif waste is not None and waste >= 8.0:
                print(f"\nVERDICT: pinned seconds were level, but the loop left "
                      f"{waste:.0f} points more of the\nroute under 85% busy: the same "
                      "frames, with the card idling where the scene\nlightened.")
            elif waste is not None and waste <= -8.0:
                print(f"\nVERDICT: pinned seconds were level, and the loop spent "
                      f"{-waste:.0f} points less of the\nroute under 85% busy: the same "
                      "frames, with the card used where the scene\nlightened.")
            else:
                print("\nVERDICT: no difference beyond noise on this route. A fixed number "
                      "only loses\nto a tracking loop where the load changes; play "
                      "somewhere busier.")
        else:
            print("VERDICT: not enough data - the captures came back empty, so check "
                  "that the game stayed in front.")
        return 0
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except frametimes.PresentMonError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if applied is not None:
            snapshot = load_snapshot()
            if snapshot is not None:
                try:
                    cap.restore(snapshot)
                    clear_snapshot()
                    print("settings restored")
                except AdlxError as exc:
                    print(f"warning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()


def cmd_watch(args) -> int:
    # One step size for both signals, taken from the controller itself so the
    # command line cannot drift from the window. The old per-signal default gave
    # the sampled path 5 FPS, which jumps clean across the five-point band.
    step = args.step if args.step is not None else AdaptiveConfig.step
    # Per-signal dwell defaults: the sampled counter needs longer to be believed
    # than per-frame busy does, and both numbers live in AdaptiveConfig so the
    # command line and the window cannot drift apart.
    if args.dwell is not None:
        dwell = args.dwell
    elif args.signal == "adlx":
        dwell = AdaptiveConfig.sample_dwell_s
    else:
        dwell = AdaptiveConfig.dwell_s
    cfg = AdaptiveConfig(
        min_cap=args.min,
        max_cap=args.max,
        high_usage=args.high,
        low_usage=args.low,
        dwell_s=dwell,
        step=step,
        # A measurement sits in front of the game, so a cap that reacts to the
        # foreground would corrupt any run whose console had focus.
        background_fps=None,
    )
    apply_env_target(cfg)
    # The panel's ceiling, resolved before the bounds are checked, so a --max
    # above the refresh rate is brought down to what the display can show. Which
    # display that is needs the game's process, and asking is a window
    # enumeration - cheap, and never a reason to refuse to run.
    game_process = None
    try:
        game_process = resolve_process(frametimes.find_presentmon(
            args.presentmon), args.process)
    except Exception:  # noqa: BLE001 - no game yet leaves the primary's rate
        game_process = None
    game_hz = _display_hz(args.hz or None, game_process)
    panel = display.resolve_display(cfg, game_hz)
    # Validate before touching ADLX, so a typo cannot leave a snapshot behind.
    if cfg.min_cap >= cfg.max_cap:
        print("error: --min must be below --max", file=sys.stderr)
        return 1
    if cfg.low_usage >= cfg.high_usage:
        print("error: --low must be below --high", file=sys.stderr)
        return 1

    cap = _open()
    if cap is None:
        return 1
    # The driver's own top, not this file's 1000: a cap handed to a Radeon Chill
    # range of 30-300 is refused at the first write, and a run that opens there
    # is a run that opens pinned.
    cfg.max_cap = min(int(cfg.max_cap), int(cap.max_limit))
    if cfg.min_cap >= cfg.max_cap:
        print(f"error: --min must be below this driver's maximum "
              f"({cfg.max_cap})", file=sys.stderr)
        cap.close()
        return 1
    snapshot = load_snapshot()
    if snapshot is None:
        snapshot = cap.state()
        save_snapshot(snapshot)

    start = cap.state()
    # Begin at the frame rate the game is actually reaching, so starting the
    # loop does not itself change anything; from there the loop steps down while
    # the GPU is saturated and back up when it is not.
    probe, _ = _sample(cap, 2.5)
    observed = _stats(probe)
    if args.start:
        start_cap = opening_cap(cfg, args.start, maximum=cap.max_limit)
    else:
        # Measured first, a cap already in force second, the panel's ceiling
        # last - never the driver-wide 1000 the config carries as a default.
        start_cap = opening_cap(
            cfg, observed["median"] if observed is not None else None,
            start.max_fps if start.enabled else None, cap.max_limit)
    controller = AdaptiveController(cfg, start_cap)
    print(f"DFL on {cap.gpu_name}: bounds {cfg.min_cap}-{cfg.max_cap}, "
          f"usage band {cfg.low_usage:.0f}-{cfg.high_usage:.0f}%, "
          f"dwell {cfg.dwell_s:.0f}s, step {cfg.step}")
    if panel:
        print(f"panel: {cfg.display_hz:.0f} Hz"
              f"{_panel_note(game_hz, args.hz or None)}, so the cap stops at "
              f"{panel} FPS (4% under the refresh)")
    else:
        print("panel: refresh rate not detected, so the driver is the only ceiling "
              "(--hz to set it)")
    print("Ctrl+C stops and restores your saved settings.\n")

    applied = cap.apply_cap(controller.cap)
    if args.signal == "frames":
        try:
            return _watch_frames(cap, controller, snapshot, args)
        except BaseException:
            # The cap has already been written by now, so a failure here must
            # still hand the driver back instead of leaving a cap behind.
            try:
                cap.restore(snapshot)
                clear_snapshot()
            except AdlxError:
                pass
            raise
    print(f"{'time':>6} {'fps':>7} {'usage':>7} {'cap':>5}  event")

    started_at = time.monotonic()
    deadline = started_at + args.duration if args.duration else None
    last_line = 0.0
    try:
        while deadline is None or time.monotonic() < deadline:
            fps = cap.read_fps()
            usage = cap.read_usage()
            new_cap = controller.update(usage, fps)
            event = ""
            if new_cap is not None:
                applied = cap.apply_cap(new_cap)
                event = f"cap -> {applied}"
            now = time.monotonic()
            if now - last_line >= 1.0:
                last_line = now
                print(f"{now - started_at:6.0f} {_fmt(fps, '', 1):>7} "
                      f"{_fmt(usage, '', 1):>7} {applied:5d}  {event}")
            time.sleep(POLL_S)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            cap.restore(snapshot)
            clear_snapshot()
            print("\nsettings restored")
        except AdlxError as exc:
            print(f"\nwarning: could not restore settings: {exc}", file=sys.stderr)
        cap.close()
    return 0


def cmd_gui(args) -> int:
    from .gui import run

    return run()


# -- parser ---------------------------------------------------------------
def cmd_nvidia_probe(args) -> int:
    """List the frame-rate settings this NVIDIA driver offers.

    The limiter id has moved between driver generations, so this reports what is
    actually installed rather than trusting a table: id, current value in the
    base profile, and name. `nvidia-probe` is the first thing to run on a
    machine this build has never seen.

    The report is written to a file as well as printed, because that machine is
    one nobody can look at: the packaged build is windowed and asks for
    administrator, so its output can land in a console that closes with the
    process. The file is the half that always survives.

    It ends with a write round-trip on the limiter the adaptive loop would
    steer: a test cap written, read back, then the profile's own value put back.
    One log then proves the cap path works, not just the reads. Only this
    command asks for it - the startup self-test reads and nothing more.
    """
    from .adlx_chill import DATA_DIR
    from .nvapi import probe

    lines: list[str] = []

    def say(text: object) -> None:
        line = str(text)
        lines.append(line)
        print(line)

    def finish() -> int:
        """Write the report; the exit code says only whether that worked.

        "This machine has no NVIDIA driver" is an answer, not a crash: exiting
        non-zero for it made the supervisor restore the user's saved settings
        over a diagnostic and write the failure into crash.log.
        """
        path = DATA_DIR / "nvidia-probe.txt"
        try:
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"could not write {path}: {exc}", file=sys.stderr)
            return 1
        print(f"written to {path}")
        return 0

    try:
        rows = probe(note=say, write=True)
    except AdlxError as exc:
        lines.append(f"error: {exc}")
        print(f"error: {exc}", file=sys.stderr)
        return finish()
    if not rows:
        say("no frame-rate settings found in this driver's base profile")
        return finish()
    say(f"{'id':>10}  {'base value':>10}  name")
    for setting_id, name, value, status in rows:
        shown = "absent" if value is None else str(value)
        suffix = "" if value is not None else f"  ({status})"
        say(f"0x{setting_id:08X}  {shown:>10}  {name}{suffix}")
    return finish()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dfl",
        description=f"{APP_NAME} (DFL): a driver-level frame cap for AMD and "
                    "NVIDIA GPUs, set through the graphics driver.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="show the current cap, FPS and GPU usage")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("set", help="apply a fixed cap now")
    p.add_argument("fps", type=int)
    p.set_defaults(func=cmd_set)

    p = sub.add_parser("off", help="remove the cap")
    p.set_defaults(func=cmd_off)

    p = sub.add_parser("restore", help="restore the settings saved before the first change")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("nvidia-probe",
                       help="list the NVIDIA driver's frame-rate-limiter settings")
    p.set_defaults(func=cmd_nvidia_probe)

    p = sub.add_parser("latency", help="time how fast the driver applies a cap change")
    p.add_argument("--cap", type=int, default=0, help="cap to jump to; default ~60%% of the game's rate")
    p.add_argument("--repeats", type=int, default=3)
    p.set_defaults(func=cmd_latency)

    p = sub.add_parser("sweep", help="compare steadiness at several caps")
    p.add_argument("--seconds", type=float, default=6.0, help="sampling time per cap")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("frames", help="frame times and display latency via PresentMon")
    p.add_argument("--process", help="exe name to capture; default is the app in front")
    p.add_argument("--presentmon", help="path to a PresentMon executable")
    p.add_argument("--cap", type=int, default=0, help="cap to hold; default uncapped")
    p.add_argument("--seconds", type=float, default=8.0, help="capture time per sample")
    p.add_argument("--settle", type=float, default=2.0, help="wait after applying a cap")
    p.add_argument("--compare", action="store_true",
                   help="interleaved A/B of uncapped against the knee cap")
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--change", type=int, default=0,
                   help="toggle the cap to this FPS during a capture, to test for stutter")
    p.add_argument("--interval", type=float, default=1.5,
                   help="seconds between cap changes in --change mode")
    p.set_defaults(func=cmd_frames)

    p = sub.add_parser("verify", help="measure whether a cap change applies without a restart")
    p.add_argument("--cap", type=int, default=0,
                   help="test cap; default is derived from the measured baseline")
    p.add_argument("--seconds", type=float, default=10.0, help="sampling time per phase")
    p.add_argument("--settle", type=float, default=3.0,
                   help="wait after each change, so the driver's averaged FPS catches up")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("bench", help="compare DFL with a fixed cap and with no cap")
    p.add_argument("--process", help="exe to capture; default is the app in front")
    p.add_argument("--presentmon", help="path to a PresentMon executable")
    p.add_argument("--seconds", type=float, default=20.0,
                   help="gameplay measured per limiter")
    p.add_argument("--settle", type=float, default=3.0,
                   help="wait after each cap change, so the driver catches up")
    p.add_argument("--cap", type=int, default=0,
                   help="fixed cap to test; default is the rate the adaptive loop delivers")
    p.add_argument("--window", type=float, default=1.0,
                   help="the adaptive loop's decision window")
    p.add_argument("--tripwire", type=float, default=TRIPWIRE_PERCENT,
                   help=f"drop the cap when the frame rate falls below this "
                        f"percentage of the previous window's; default "
                        f"{TRIPWIRE_PERCENT:.0f}, 0 disables")
    p.add_argument("--hz", type=float, default=0.0,
                   help="display refresh in Hz for the cap's panel ceiling; "
                        "default is the detected mode (0)")
    p.add_argument("--natural-alpha", type=float, default=None,
                   help="how fast the loop believes a lighter scene, 0-1; "
                        "default is AdaptiveConfig.natural_alpha")
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("watch", help="run the adaptive loop in this terminal")
    # The controller's own defaults: one home, so these cannot drift from the
    # window, which builds its settings from the same dataclass.
    p.add_argument("--min", type=int, default=AdaptiveConfig.min_cap)
    p.add_argument("--max", type=int, default=AdaptiveConfig.max_cap)
    p.add_argument("--high", type=float, default=AdaptiveConfig.high_usage,
                   help="lower the cap above this GPU usage")
    p.add_argument("--low", type=float, default=AdaptiveConfig.low_usage,
                   help="raise the cap below this GPU usage")
    p.add_argument("--dwell", type=float, default=None,
                   help=f"seconds a condition must hold; default is "
                        f"{AdaptiveConfig.dwell_s:.0f} for frames and "
                        f"{AdaptiveConfig.sample_dwell_s:.0f} for adlx")
    p.add_argument("--step", type=int, default=None,
                   help="FPS per step; default is AdaptiveConfig.step")
    # Frames is the default so the terminal runs the same loop the window does;
    # the sampled path is kept for machines where PresentMon is not available.
    p.add_argument("--signal", choices=("frames", "adlx"), default="frames",
                   help="frames: per-frame GPU busy, the loop the window runs "
                        "(default); adlx: legacy sampled utilisation and FPS")
    p.add_argument("--window", type=float, default=1.0,
                   help="capture length per decision in frames mode")
    p.add_argument("--process", help="exe to capture in frames mode; default is the app in front")
    p.add_argument("--presentmon", help="path to a PresentMon executable")
    p.add_argument("--tripwire", type=float, default=TRIPWIRE_PERCENT,
                   help=f"drop the cap immediately when the frame rate falls "
                        f"below this percentage of the previous window's; "
                        f"default {TRIPWIRE_PERCENT:.0f}, 0 disables")
    p.add_argument("--hz", type=float, default=0.0,
                   help="display refresh in Hz for the cap's panel ceiling; "
                        "default is the detected mode (0)")
    p.add_argument("--start", type=int, default=0, help="initial cap")
    p.add_argument("--duration", type=float, default=0.0, help="stop after N seconds")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("gui", help="open the window")
    p.set_defaults(func=cmd_gui)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except AdlxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
