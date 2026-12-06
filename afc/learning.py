"""What this title has taught us about this card, kept between runs.

The loop measures one window at a time and each run starts from whatever frame
rate the game happens to be delivering. In a scene the GPU cannot hold, that
means every run re-walks the same descent - measured at 15-20 FPS and about as
many seconds - before the band settles. The settled cap is the one thing a run
knows that the next run could use, so it is remembered.

Two figures are learned per executable, and both only ever adjust a starting
point, never a decision:

* ``settled_cap``: the cap the loop last held for several clean windows in a
  row. Starting there skips the descent; if the scene is heavier today the loop
  steps down from it exactly as it would have.
* ``ceiling_fps``: the best frame rate the GPU actually delivered here. The
  driver cannot exceed it however the cap is set, so a start above it is
  nonsense and is clamped to it. A new best raises it, which is what makes a
  stale (too low) figure self-correcting rather than a permanent ceiling on the
  frame rate: 5% above the old best is needed before it counts, so noise cannot
  inflate it.

Nothing here is trusted blindly: a missing, corrupt or foreign file just means
this session starts from measurement. Power is carried along as a witness (the
board power seen at the best rate) because it is already sampled per window.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .adlx_chill import DATA_DIR

LEARNED_PATH = DATA_DIR / "learned.json"

# A window has to beat the remembered best by this much to raise it.
RAISE_RATIO = 1.05
# Clean windows at one cap before it counts as the settled cap.
SETTLE_WINDOWS = 4
# A start may not sit far above the best rate ever seen here. The margin has to
# clear the gap between a cap and the frame rate it delivers - a cap of 62 shows
# up in the frame stream as 60 - or a correct learned cap would be pushed back
# down below the value the loop had just settled at.
CEILING_MARGIN = 1.05


@dataclass
class TitleEnvelope:
    settled_cap: int | None = None
    ceiling_fps: float | None = None
    power_w: float | None = None
    # GPU busy at a window the loop stepped the cap *down* from, and at one it
    # stepped *up* from. Together they place the usage band where this title and
    # card actually transition, instead of where a desktop default guess put it.
    hot_usage: float | None = None
    cool_usage: float | None = None
    sessions: int = 0
    updated: float = 0.0
    learned: bool = field(default=False, compare=False)


class TitleMemory:
    """The learned figures for one executable, loaded from and saved to disk."""

    def __init__(self, process: str, path: Path | None = None,
                 gpu: str | None = None) -> None:
        self.process = (process or "").strip().lower()
        self.path = path or LEARNED_PATH
        # Which card these figures were measured on. A band learned on a 7900
        # XTX says nothing about a card that saturates at a different busy
        # level, so a different GPU means starting from measurement again.
        self.gpu = (gpu or "").strip().lower()
        self._counted = False
        self.envelope = self._entry()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _entry(self) -> TitleEnvelope:
        entry = self._read().get(self.process)
        if not isinstance(entry, dict):
            return TitleEnvelope()
        stored_gpu = (entry.get("gpu") or "").strip().lower()
        if self.gpu and stored_gpu and stored_gpu != self.gpu:
            return TitleEnvelope()  # learned on another card; do not trust it
        try:
            return TitleEnvelope(
                settled_cap=(None if entry.get("settled_cap") is None
                             else int(entry["settled_cap"])),
                ceiling_fps=(None if entry.get("ceiling_fps") is None
                             else float(entry["ceiling_fps"])),
                power_w=(None if entry.get("power_w") is None
                         else float(entry["power_w"])),
                hot_usage=(None if entry.get("hot_usage") is None
                           else float(entry["hot_usage"])),
                cool_usage=(None if entry.get("cool_usage") is None
                            else float(entry["cool_usage"])),
                sessions=int(entry.get("sessions", 0)),
                updated=float(entry.get("updated", 0.0)),
                learned=True,
            )
        except (TypeError, ValueError):
            return TitleEnvelope()

    def observe(self, fps: float | None, power: float | None) -> bool:
        """Record a window; True when it set a new best frame rate."""
        env = self.envelope
        raised = False
        if fps is not None and fps > 1.0:
            if env.ceiling_fps is None or fps > env.ceiling_fps * RAISE_RATIO:
                env.ceiling_fps = float(fps)
                raised = True
        if power is not None and power > 0:
            env.power_w = max(env.power_w or 0.0, float(power))
        return raised

    def note_settled(self, cap: int) -> bool:
        """Remember the cap that held; True when it is new information."""
        if self.envelope.settled_cap == int(cap):
            return False
        self.envelope.settled_cap = int(cap)
        return True

    def note_hot(self, usage: float | None) -> None:
        """A window the cap was stepped down from: the band sits too high."""
        self._note("hot_usage", usage, floor=90.0, ceiling=None)

    def note_cool(self, usage: float | None) -> None:
        """A window the cap was stepped up from: there was room below the band."""
        self._note("cool_usage", usage, floor=None, ceiling=95.0)

    def _note(self, name: str, usage: float | None, floor: float | None,
              ceiling: float | None) -> None:
        """Record one edge observation, damped so noise cannot walk the band."""
        if usage is None:
            return
        if floor is not None and usage < floor:
            return
        if ceiling is not None and usage > ceiling:
            return
        stored = getattr(self.envelope, name)
        if stored is None or abs(float(usage) - stored) >= 1.5:
            setattr(self.envelope, name, float(usage))

    def band(self, low: float, high: float) -> tuple[float, float]:
        """The usage band for this title, learned from where its steps happened.

        A raise needs to happen at or below the low edge and a lower at or above
        the high one, so those two observations bracket the band directly. Both
        are clamped to a range where a busy band still means something, and the
        low edge stays at least four points under the high one so the band can
        never collapse into a single value it would flip across every window.

        The top is capped at the configured high mark rather than at 97: a point
        or two of extra frame rate is worth much less than the input latency a
        saturated GPU costs, so learning may tighten the band but never loosen
        it above where it was configured.
        """
        env = self.envelope
        new_high = high
        if env.hot_usage is not None:
            new_high = max(90.0, min(float(high), env.hot_usage - 1.0))
        if env.cool_usage is not None:
            new_low = max(new_high - 8.0, min(new_high - 4.0, env.cool_usage + 1.0))
        else:
            new_low = min(low, new_high - 4.0)
        return new_low, new_high

    def save(self) -> None:
        """Write this title's figures back, without disturbing the others."""
        env = self.envelope
        if not env.learned:
            env.learned = True
        if not self._counted:
            env.sessions += 1
            self._counted = True
        env.updated = time.time()
        data = self._read()
        data[self.process] = {
            "settled_cap": env.settled_cap,
            "ceiling_fps": env.ceiling_fps,
            "power_w": env.power_w,
            "hot_usage": env.hot_usage,
            "cool_usage": env.cool_usage,
            "gpu": self.gpu or None,
            "sessions": env.sessions,
            "updated": env.updated,
        }
        try:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2, sort_keys=True),
                                 encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass  # learning is an optimisation, never a reason to fail a run


def start_cap(envelope: TitleEnvelope, low: int, high: int) -> int | None:
    """The cap to start at, from what this title taught us before.

    None means nothing was learned yet and the caller should start from the
    measured rate instead. A learned cap is clamped into the configured band and
    near the best rate ever seen here: starting far above what the card has been
    delivering is what the measurement rules out, and it is also what a stale
    figure from a lighter scene would do.
    """
    cap = envelope.settled_cap
    if cap is None:
        return None
    if envelope.ceiling_fps:
        cap = min(cap, int(round(envelope.ceiling_fps * CEILING_MARGIN)))
    return max(int(low), min(int(high), int(cap)))
