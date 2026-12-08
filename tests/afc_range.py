"""Does the loop still settle when the range it walks is 30..1000?

Synthetic card: a scene costs a fixed amount of GPU time, so delivered frames
are min(cap, capacity) and busy is cap/capacity while the cap binds, 100% once
it does not. One window is one second, as on the real loop.
"""
import sys

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl.controller import AdaptiveConfig, AdaptiveController

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


def run(hz, max_cap, start, capacity, windows=60, min_cap=30):
    cfg = AdaptiveConfig(max_cap=max_cap, min_cap=min_cap, display_hz=hz)
    # now=0 with a synthetic timeline: the wall clock would leave the dwell a
    # million seconds away and nothing would ever move.
    ctl = AdaptiveController(cfg, start, now=0.0)
    moves = []
    busy_log = []
    for i in range(windows):
        cap = ctl.cap
        fps = min(float(cap), capacity)
        busy = min(100.0, 100.0 * cap / capacity)
        busy_log.append(busy)
        new = ctl.update(busy, fps, now=float(i), busy=busy)
        if new is not None:
            moves.append((i, new))
    return ctl, moves, busy_log


def settled(moves, after):
    return [m for m in moves if m[0] >= after]


def report(title, hz, max_cap, start, capacity, expect_top, ceiling, tol=0.02):
    ctl, moves, busy = run(hz, max_cap, start, capacity)
    last = settled(moves, 45)
    cap = ctl.cap
    band = expect_top * tol
    check(f"{title}: settles near {expect_top}",
          abs(cap - expect_top) <= max(band, 4), f"cap {cap} after {len(moves)} moves")
    check(f"{title}: never above the panel's ceiling", cap <= ceiling,
          f"cap {cap} <= {ceiling}")
    check(f"{title}: converged inside 20 windows",
          len([m for m in moves if m[0] < 20]) == len(moves),
          f"last move at window {moves[-1][0] if moves else '-'}")
    check(f"{title}: stops moving once settled", not last,
          f"{len(last)} moves in the last 15 windows")
    check(f"{title}: opens in the band, not pinned", busy[-1] <= 95.0,
          f"busy {busy[-1]:.1f}%")
    print(f"     moves: {moves[:8]}{' ...' if len(moves) > 8 else ''}")
    return ctl, moves


# A 480 Hz panel on the NVIDIA path, which is where the 300 ceiling bit.
report("480Hz fast card", 480, 1000, 1000, 900, 460, 460)
# Same panel, card that can just about fill it.
report("480Hz at the panel", 480, 1000, 1000, 520, 460, 460)
# Same panel, card that cannot: the cap has to come all the way down.
report("480Hz slow card", 480, 1000, 1000, 200, 183, 460)
# The old 144 Hz case, unchanged.
report("144Hz", 144, 1000, 1000, 500, 138, 138)
# No display detected: the driver's maximum is the only ceiling.
ctl, moves, busy = run(None, 1000, 1000, 140)
check("no display, 140 capacity: settles at the band", 120 <= ctl.cap <= 132,
      f"cap {ctl.cap} in {len(moves)} moves from 1000")
check("no display: stops moving", not settled(moves, 45), f"{len(settled(moves, 45))}")
print(f"     moves: {moves}")
# A card that really does 1000: the loop may sit at the driver's top.
ctl, moves, busy = run(480, 1000, 1000, 1200)
check("a card faster than the panel stops at the ceiling", ctl.cap == 460,
      f"cap {ctl.cap}")

# fit_bounds has to let the panel through rather than cut it to 300.
cfg = AdaptiveConfig()
ctl = AdaptiveController(cfg, 900, now=0.0)
cfg.display_hz = 480.0
ctl.fit_bounds(30, 1000, 900.0)
check("fit_bounds keeps a 480 Hz ceiling", cfg.max_cap == 460, f"max_cap {cfg.max_cap}")
check("fit_bounds clamps the cap into it", ctl.cap <= 460, f"cap {ctl.cap}")
cfg2 = AdaptiveConfig()
ctl2 = AdaptiveController(cfg2, 900, now=0.0)
cfg2.display_hz = 144.0
ctl2.fit_bounds(30, 1000, 500.0)
check("fit_bounds on 144 Hz is unchanged", cfg2.max_cap == 138, f"max_cap {cfg2.max_cap}")
cfg3 = AdaptiveConfig()
ctl3 = AdaptiveController(cfg3, 300, now=0.0)
cfg3.display_hz = None
ctl3.fit_bounds(30, 300, 280.0)
check("an AMD driver still bounds at its own 300", cfg3.max_cap == 300,
      f"max_cap {cfg3.max_cap}")

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
