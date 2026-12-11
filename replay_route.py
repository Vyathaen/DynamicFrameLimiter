"""Replay measured routes through the cap policy, offline.

The bench records the card's own per-second frame rate with the cap out of the
way. That series is the load the loop has to follow, so a policy change can be
scored on it before anything is put in front of the GPU again.

Each second the card does what the route says it can, minus whatever the cap
holds back: busy is cap/rate, frame rate is min(rate, cap). A cap takes effect
on the second after the decision, which is the 0.2-0.4 s the driver needs plus
the rest of the window.

Three 30 s routes below are the sky/ground shapes the loop was built on. Only
comparisons across rows mean anything: the policy decides once a second, as it
does live, so its absolute pinned figures are worse than the driver's. A
session recorded by this build also carries each second on a ten-point grid
(``"grid"``), and then busy and delivered frames are counted per tenth: the
decision is still one per second, but a second that was healthy at its start
and pinned at its end no longer averages into one innocent figure.

  fixed floor  the number a player lands on by trial: just under the route's
               slowest second, so it never pins and never uses the light parts
  fixed avg    the number the loop itself delivered, i.e. hindsight-picked, and
               what `dfl bench` currently compares against

Whole play sessions live in ``routes/*.json``, one file per game, rebuilt from
the newest session log by ``--refresh``. The app keeps only the newest five
session logs next to its settings, so a log worth a regression check is copied
into ``routes/sessions`` and searched from there too:

  python replay_route.py            every policy on every route
  python replay_route.py --check    pass/fail: the shipped config must not lose
                                    ground on either game
  python replay_route.py --refresh  re-derive a route from the newest long
                                    session of that game

A route may name the log it came from (``"session"``). One title can be bound
in two places - Wardogs is engine-bound on high FPS and card-bound on low ones -
and two routes of it would otherwise steal each other's newest log on every
refresh, so a named session is the only log that refresh will read.

A route is the card's natural rate per second, recovered from the logged cap and
busy (cap * 100 / busy) where the cap was binding, and the delivered rate where
the scene was the limit. The same recovery is applied to each tenth of a second
when the log carries it, which is what the grid is. Menus, loads and the panel ceiling are left out: those
seconds say nothing about a cap that is meant to bind in gameplay.

That figure is GPU-bound: it is what the card would reach with every frame to
itself. A title the CPU binds instead delivers less than it and gains nothing
from a higher cap, so the model is honest about which policy moves the cap where
the card is the limit and blind to the rest - it can show frames above a
title's measured rate that no cap would have won. Comparisons run to run on the
same route are what it is for; its absolute gaps are not.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
from dataclasses import replace
from pathlib import Path

from dfl.controller import AdaptiveConfig, AdaptiveController

ROUTES = {
    "sky/ground a": [90.2, 115.2, 107.0, 97.7, 99.1, 91.5, 110.8, 124.0, 93.5,
                     99.8, 101.1, 92.1, 112.0, 123.0, 90.6, 100.1, 100.8, 90.5,
                     114.1, 126.4, 86.1, 99.7, 101.0, 92.0, 108.8, 134.4,
                     104.9, 100.5, 100.0, 88.0],
    "sky/ground b": [89.3, 110.0, 87.6, 88.0, 100.4, 100.2, 88.1, 105.3, 97.2,
                     89.8, 99.9, 99.0, 101.9, 90.8, 110.2, 112.4, 99.6, 98.8,
                     99.8, 101.2, 93.4, 99.0, 82.3, 88.1, 101.7, 100.4, 97.1,
                     93.2, 112.4, 111.3],
    "sky/ground c": [112.0, 123.7, 121.4, 99.2, 102.3, 103.0, 96.3, 121.6,
                     137.7, 95.5, 102.3, 98.3, 100.6, 123.6, 118.9, 102.6,
                     102.1, 104.6, 93.0, 109.1, 99.8, 85.7, 99.2, 102.1, 103.9,
                     92.5, 108.9, 128.9, 99.9, 103.4],
}

# name -> AdaptiveConfig overrides
POLICIES = {
    "smoothed today": {},
    # Consistency-first shapes: aim the cap lower inside the band, and limit how
    # far it may climb in a few seconds. Both are meant to buy 1% low with
    # average frame rate, so the two numbers have to be read together.
    "seek 88": {"target_usage": 88.0},
    "band top 90": {"high_usage": 90.0},
    "rise 8%/5s": {"rise_budget": 0.08},
    "seek 88 + rise 8%": {"target_usage": 88.0, "rise_budget": 0.08},
    "band 90 + rise 8%": {"high_usage": 90.0, "rise_budget": 0.08},
    "up confirm 2": {"up_confirm_windows": 2},
    "up confirm 3": {"up_confirm_windows": 3},
    "fast up": {"up_fast_margin": 8.0},
    "confirm 2 + fast": {"up_confirm_windows": 2, "up_fast_margin": 8.0},
    # Limiting one raise's size moved nothing in the model (90.2 -> 90.1 across
    # 50/35/25/15%), because a raise is already ~10% of the cap: the overshoot
    # into a light second is not a big-step problem, it is that the estimate the
    # step is sized from believes that window. These slow that estimate and
    # shorten the trend's horizon instead.
    "natural 0.4": {"natural_alpha": 0.4},
    "natural 0.25": {"natural_alpha": 0.25},
    "natural 0.2": {"natural_alpha": 0.2},
    "horizon 0.5": {"predict_horizon_s": 0.5},
}

ROUTES_DIR = Path(__file__).with_name("routes")
#: What a session route leaves out: the panel ceiling is the game idling, and
#: a menu below 45 FPS is a load hitch, not a scene to hold a cap against.
GAMEPLAY_FILTER = "tracked windows: not skipped, cap < 137, fps >= 45, busy known"
CEILING = 137
MIN_GAMEPLAY_FPS = 45
#: --check tolerances. The model has one-second resolution, so a policy change
#: has to lose more than this before it counts as a regression.
FPS_TOLERANCE = 0.01
PINNED_TOLERANCE = 1.5
#: Session routes are scored with the panel's ceiling in force, as the engine
#: runs on this machine (144 Hz panel, 138 FPS cap): above it the cap is the
#: panel, not the loop, and a route's light seconds must not hide that.
SESSION_CFG = AdaptiveConfig(display_hz=144.0)


def _score(caps: list[int], busy: list[float], fps: list[float]) -> dict:
    steps = [abs(b - a) for a, b in zip(caps, caps[1:]) if a != b]
    return {
        "fps": statistics.fmean(fps),
        "pinned": 100.0 * sum(1 for b in busy if b >= 97.0) / len(busy),
        "slack": 100.0 * sum(1 for b in busy if b <= 85.0) / len(busy),
        "band": 100.0 * sum(1 for b in busy if 89.0 <= b < 94.0) / len(busy),
        "moves": len(steps),
        "biggest": max(steps, default=0),
        "low": min(caps),
        "high": max(caps),
    }


def simulate(rates: list[float], cfg: AdaptiveConfig,
             grid: list[list[float]] | None = None) -> dict:
    """Score one policy on one route, one decision per second.

    ``grid`` holds each second's rate on the finer grid the log recorded. The
    policy still takes a single decision per second - that is how it runs - but
    the busy and delivered figures it is scored on are then counted per slice,
    so the tenths of a second that the cap was wrong show up as themselves
    instead of being averaged away.
    """
    ctrl = AdaptiveController(cfg, cfg.min_cap, now=0.0)
    ctrl.cap = ctrl.seed_cap(rates[0])
    applied = ctrl.cap
    caps: list[int] = []
    busy: list[float] = []
    fps: list[float] = []
    for second, rate in enumerate(rates):
        slices = (grid[second] if grid and second < len(grid) and grid[second]
                  else [float(rate)])
        seen_busy = 0.0
        seen_fps = 0.0
        for piece in slices:
            piece = max(1.0, float(piece))
            level = min(100.0, 100.0 * applied / piece)
            busy.append(level)
            fps.append(min(piece, float(applied)))
            seen_busy += level
            seen_fps += fps[-1]
        caps.append(applied)
        raised = ctrl.update(None, seen_fps / len(slices), now=float(second),
                             busy=seen_busy / len(slices))
        if raised is not None:
            applied = raised
    out = _score(caps, busy, fps)
    out["caps"], out["busy"], out["fps_series"] = caps, busy, fps
    return out


def simulate_fixed(rates: list[float], target: int) -> dict:
    caps = [target] * len(rates)
    busy = [min(100.0, 100.0 * target / rate) for rate in rates]
    fps = [min(float(rate), float(target)) for rate in rates]
    return _score(caps, busy, fps)


def _row(name: str, row: dict) -> str:
    span = "" if not row["high"] else f"{row['low']}..{row['high']}"
    return (f"{name:<18} {row['fps']:>6.1f} {row['pinned']:>6.0f}% "
            f"{row['slack']:>5.0f}% {row['moves']:>6} {row['biggest']:>5} "
            f"{span:>10}")


# -- session routes --------------------------------------------------------

def session_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "DynamicFrameLimiter"


def session_logs() -> list[Path]:
    """Every session log a route may be derived from.

    The app prunes its own folder to the newest few sessions, so a log that a
    regression check should keep is copied into ``routes/sessions``, which
    nothing prunes. Both places are searched.
    """
    paths = list(session_dir().glob("session-*.jsonl"))
    archived = ROUTES_DIR / "sessions"
    if archived.is_dir():
        paths.extend(archived.glob("session-*.jsonl"))
    return paths


def rate_from_window(window: dict) -> float | None:
    """The card's natural rate for one logged second, or None for a non-gameplay one."""
    cap, fps, busy = window.get("cap"), window.get("fps"), window.get("busy")
    if not fps or not cap or busy is None:
        return None
    if cap >= CEILING or fps < MIN_GAMEPLAY_FPS:
        return None
    if busy >= 99.5:
        return float(fps)          # the card was pinned: the rate is what it gave
    return max(float(fps), cap * 100.0 / min(busy, 99.5))


def grid_from_window(record: dict) -> list[float]:
    """Each tenth's natural rate for one logged second, from its own numbers.

    The log carries (fps, busy) per slice and the cap the second ran under, so
    the rate is recovered the same way it is for a whole second. A slice with
    no frames, or one that reported no GPU time, is dropped rather than filled
    in: a missing measurement is not evidence of headroom.
    """
    cap = record.get("cap")
    out: list[float] = []
    for item in record.get("steps") or ():
        try:
            fps, busy = item
        except (TypeError, ValueError):
            continue
        if not fps or not cap or busy is None:
            continue
        if busy >= 99.5:
            out.append(round(float(fps), 1))
        else:
            out.append(round(max(float(fps), cap * 100.0 / min(float(busy), 99.5)), 1))
    return out


def route_from_log(path: Path, process: str | None) -> tuple[list[float], list[list[float]]] | None:
    rates: list[float] = []
    grid: list[list[float]] = []
    seen = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        event = record.get("event")
        if event == "start":
            seen = str(record.get("process") or "")
            continue
        if event is not None or record.get("skipped") or not record.get("tracked"):
            continue
        # A run can follow a second game after the first closes; its windows
        # carry that game's name and are not this route.
        app = record.get("app")
        if app and process and str(app).lower() != process.lower():
            continue
        rate = rate_from_window(record)
        if rate is not None:
            rates.append(round(rate, 1))
            grid.append(grid_from_window(record))
    if process and seen.lower() != process.lower():
        return None
    return rates, grid


def expected(rates: list[float], grid: list[list[float]] | None = None) -> dict:
    row = simulate(rates, SESSION_CFG, grid)
    return {"fps": round(row["fps"], 1), "pinned": round(row["pinned"], 1),
            "band": round(row["band"], 1)}


def load_session_routes() -> dict[str, dict]:
    routes: dict[str, dict] = {}
    if not ROUTES_DIR.is_dir():
        return routes
    for path in sorted(ROUTES_DIR.glob("*.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        if not meta.get("rates"):
            continue
        meta["path"] = path
        routes[meta.get("game") or path.stem] = meta
    return routes


def write_session_route(meta: dict) -> None:
    body = {k: v for k, v in meta.items() if k != "path"}
    meta["path"].write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")


def refresh(which: list[str]) -> int:
    """Re-derive each named route (all when empty) from its newest long session."""
    routes = load_session_routes()
    if not routes:
        print("no routes/*.json to refresh")
        return 1
    for name, meta in routes.items():
        if which and name not in which and meta["path"].stem not in which:
            continue
        process = meta.get("process")
        pinned = meta.get("session")
        best: tuple[float, Path, list[float], list[list[float]]] | None = None
        for log in session_logs():
            if pinned and log.name != pinned:
                continue
            route = route_from_log(log, process)
            if not route:
                continue
            rates, grid = route
            if len(rates) < 120:
                continue
            stamp = log.stat().st_mtime
            if best is None or stamp > best[0]:
                best = (stamp, log, rates, grid)
        if best is None:
            print(f"{name}: no session log of {process} with 120+ gameplay "
                  f"seconds left — kept as recorded")
            continue
        _, log, rates, grid = best
        meta["rates"] = rates
        # A log from a build that did not record tenths leaves the key out
        # rather than writing a grid of empty seconds the model would fall back
        # from anyway.
        if any(grid):
            meta["grid"] = grid
        else:
            meta.pop("grid", None)
        meta["source"] = log.name
        # The date the session started, from its name, so an archived copy
        # records the play date rather than the day it was copied.
        stamp = log.stem.removeprefix("session-")
        if len(stamp) >= 8 and stamp[:8].isdigit():
            meta["recorded"] = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
        meta["seconds"] = len(rates)
        meta["natural"] = {"min": min(rates), "max": max(rates),
                           "mean": round(statistics.fmean(rates), 1)}
        meta["expected"] = expected(rates, meta.get("grid"))
        write_session_route(meta)
        print(f"{name}: {log.name}, {len(rates)} s, natural "
              f"{min(rates):.0f}..{max(rates):.0f} FPS, expected "
              f"{meta['expected']['fps']} FPS / {meta['expected']['pinned']}% pinned"
              f"{'' if 'grid' in meta else ' (one-second rows)'}")
    return 0


def check() -> int:
    """The shipped config has to hold up on every game's route."""
    routes = load_session_routes()
    if not routes:
        print("no routes/*.json to check")
        return 1
    failed = 0
    print(f"{'game':<22} {'fps':>6} {'want':>6} {'pinned':>7} {'want':>6} "
          f"{'band':>6} {'want':>6}  verdict")
    for name, meta in routes.items():
        row = simulate(meta["rates"], SESSION_CFG, meta.get("grid"))
        want = meta.get("expected") or {}
        ok = row["fps"] >= want.get("fps", 0.0) * (1.0 - FPS_TOLERANCE) and \
            row["pinned"] <= want.get("pinned", 100.0) + PINNED_TOLERANCE
        failed += 0 if ok else 1
        print(f"{name:<22} {row['fps']:>6.1f} {want.get('fps', 0):>6.1f} "
              f"{row['pinned']:>6.1f}% {want.get('pinned', 0):>5.1f}% "
              f"{row['band']:>5.1f}% {want.get('band', 0):>5.1f}%  "
              f"{'ok' if ok else 'REGRESSED'}")
    print("\nscene rates are GPU-bound estimates: on a title the CPU binds, a "
          "higher cap\nbuys none of the frames the model shows above its "
          "measured rate.")
    if failed:
        print(f"\n{failed} route(s) regressed: a change that gains on one game "
              f"may not cost the other.")
        return 1
    print("\nboth games hold")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--check" in argv:
        return check()
    if "--refresh" in argv:
        return refresh([a for a in argv if not a.startswith("--")])

    header = (f"{'run':<18} {'fps':>6} {'pinned':>7} {'slack':>6} {'moves':>6} "
              f"{'step':>5} {'cap range':>10}")

    totals: dict[str, list[dict]] = {name: [] for name in POLICIES}
    floors: list[dict] = []
    avgs: list[dict] = []

    for label, rates in ROUTES.items():
        base = simulate(rates, AdaptiveConfig())
        floor = simulate_fixed(rates, int(min(rates)) - 1)
        avg = simulate_fixed(rates, round(base["fps"]))
        floors.append(floor)
        avgs.append(avg)

        print(f"\n=== {label}: uncapped {min(rates):.0f}..{max(rates):.0f} FPS, "
              f"{statistics.fmean(rates):.1f} average ===")
        print(header)
        print(_row(f"fixed {int(min(rates)) - 1} floor", floor))
        print(_row(f"fixed {round(base['fps'])} avg", avg))
        for name, overrides in POLICIES.items():
            row = simulate(rates, replace(AdaptiveConfig(), **overrides))
            totals[name].append(row)
            print(_row(name, row))

    print("\n=== mean over the three routes ===")
    print(header)
    print(_row("fixed floor", {k: statistics.fmean(r[k] for r in floors)
                               for k in ("fps", "pinned", "slack")} |
                              {"moves": 0, "biggest": 0, "low": 0, "high": 0}))
    print(_row("fixed avg", {k: statistics.fmean(r[k] for r in avgs)
                             for k in ("fps", "pinned", "slack")} |
                            {"moves": 0, "biggest": 0, "low": 0, "high": 0}))
    for name, rows in totals.items():
        print(_row(name, {k: statistics.fmean(r[k] for r in rows)
                          for k in ("fps", "pinned", "slack", "moves",
                                    "biggest", "low", "high")}))

    for name, meta in load_session_routes().items():
        rates = meta["rates"]
        base = simulate(rates, SESSION_CFG, meta.get("grid"))
        grid_note = " (0.1 s grid)" if any(meta.get("grid") or ()) else ""
        print(f"\n=== {name} ({meta.get('process', '?')}): {len(rates)} s of "
              f"gameplay{grid_note}, uncapped {min(rates):.0f}..{max(rates):.0f} FPS, "
              f"{statistics.fmean(rates):.1f} average, from {meta.get('source', '?')} ===")
        print(header)
        print(_row(f"fixed {round(base['fps'])} avg", simulate_fixed(rates, round(base["fps"]))))
        for name_, overrides in POLICIES.items():
            print(_row(name_, simulate(rates, replace(SESSION_CFG, **overrides),
                                       meta.get("grid"))))

    print("\n=== both games, shipped config (python replay_route.py --check) ===")
    return check()


if __name__ == "__main__":
    raise SystemExit(main())
