"""The band-target A/B: the switch, the header it lands in, and the readout.

``DFL_TARGET_USAGE`` is not a setting - it is a measurement, so these checks are
that it moves nothing but the one figure, that a bad value moves nothing at all,
and that a run's own log says which arm it was. Then that ``ab_band.py`` reads
two logs back and says which trade the numbers describe.

No driver, no capture, no game: the configs and the logs are built here.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl.controller import AdaptiveConfig, AdaptiveController  # noqa: E402
from dfl.controller import TARGET_ENV, apply_env_target  # noqa: E402
from dfl.recorder import SessionRecorder  # noqa: E402
import ab_band  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + name
          + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


@contextlib.contextmanager
def target(value: str | None):
    """Run with the variable set to ``value``, and put the environment back."""
    saved = os.environ.pop(TARGET_ENV, None)
    try:
        if value is not None:
            os.environ[TARGET_ENV] = value
        yield
    finally:
        os.environ.pop(TARGET_ENV, None)
        if saved is not None:
            os.environ[TARGET_ENV] = saved


# -- 1. unset is the shipped behaviour -------------------------------------
with target(None):
    cfg = AdaptiveConfig()
    apply_env_target(cfg)
    check("no variable leaves the target at the band's middle",
          cfg.target_usage is None, str(cfg.target_usage))
    check("...and the loop still aims at 91.5",
          abs(AdaptiveController(cfg, 70). _target_usage() - 91.5) < 0.01,
          str(AdaptiveController(cfg, 70)._target_usage()))

# -- 2. a number aims the band, and nothing else ---------------------------
with target("93"):
    first = AdaptiveConfig()
    applied = apply_env_target(first)
    check("a target reaches the config", first.target_usage == 93.0,
          str(first.target_usage))
    check("...in place, so the object the loop gets is the one logged",
          applied is first)
    check("...and only that figure moves",
          (first.low_usage, first.high_usage, first.step) == (89.0, 94.0, 2),
          f"{first.low_usage} {first.high_usage} {first.step}")
    check("...with the controller aiming where it says",
          abs(AdaptiveController(first, 70)._target_usage() - 93.0) < 0.01,
          str(AdaptiveController(first, 70)._target_usage()))

with target(" 91.5\n"):
    padded = AdaptiveConfig()
    apply_env_target(padded)
    check("whitespace around the number is not a typo",
          padded.target_usage == 91.5, str(padded.target_usage))

# -- 3. a value that is not a band target runs the shipped policy -----------
for bad in ("", "abc", "0", "-5", "150", "93,0"):
    with target(bad):
        untouched = AdaptiveConfig()
        apply_env_target(untouched)
        check(f"{bad!r} is ignored rather than guessed at",
              untouched.target_usage is None, str(untouched.target_usage))

# -- 4. the session header says which arm a log is -------------------------
folder = Path(tempfile.mkdtemp(prefix="dfl-ab-"))


def header_of(cfg: AdaptiveConfig) -> dict:
    recorder = SessionRecorder(folder, {"process": "wardogs.exe",
                                        "config": cfg})
    recorder.close()
    first = (recorder.path.read_text(encoding="utf-8").splitlines() or [""])[0]
    recorder.path.unlink()
    return json.loads(first)


with target("93"):
    logged = header_of(apply_env_target(AdaptiveConfig()))
    check("the header carries the target the run used",
          (logged.get("config") or {}).get("target_usage") == 93.0,
          json.dumps(logged.get("config")))
with target(None):
    plain = header_of(apply_env_target(AdaptiveConfig()))
    check("...and null when the run was the shipped one",
          (plain.get("config") or {}).get("target_usage") is None,
          json.dumps(plain.get("config")))

# -- 5. the readout compares the two ---------------------------------------
def write_log(name: str, target_value: float | None, fps: float,
              missed: int, cap: float = 62) -> Path:
    """A log shaped like a real one: a header, then gameplay windows."""
    path = folder / name
    lines = [{"event": "start", "process": "wardogs.exe",
              "config": {"target_usage": target_value}}]
    for index in range(60):
        late = index < missed
        lines.append({
            "t": float(index), "app": "wardogs.exe", "tracked": True,
            "skipped": False, "fps": fps, "busy": 88.0, "cap": int(cap),
            "display_ms": 21.0 if late else 12.0,
            "sensors": {"input_ratio": 0.95, "input_ratio_p90":
                        1.6 if late else 1.0, "deep_frames": late},
        })
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n",
                    encoding="utf-8")
    return path


shipped = write_log("session-ab-shipped.jsonl", None, 62.0, 2)
raised = write_log("session-ab-raised.jsonl", 93.0, 63.0, 8)

arms = sorted((ab_band.arm(shipped), ab_band.arm(raised)),
              key=lambda a: (a["value"] is not None, a["value"] or 0.0))
check("the shipped arm is recognised without a target",
      arms[0]["target"].startswith("shipped"), arms[0]["target"])
check("the raised arm is recognised by its header",
      arms[1]["target"] == "93.0", arms[1]["target"])
check("windows are counted from the log", arms[0]["windows"] == 60,
      str(arms[0]["windows"]))
check("the missed-frame rate is the share of windows holding one",
      abs(arms[1]["missed"] - 100.0 * 8 / 60) < 0.05, str(arms[1]["missed"]))
check("...and the deep-window share matches it",
      abs(arms[1]["deep"] - 100.0 * 8 / 60) < 0.05, str(arms[1]["deep"]))

out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = ab_band.main(["--logs", str(shipped), str(raised)])
text = out.getvalue()
check("the comparison runs", code == 0, str(code))
check("...printing both arms' measured fps",
      "62.0" in text and "63.0" in text, text[:200])
check("...and calling the trade what it is",
      "paid for in visible late frames" in text, text[-260:])
check("the delta is read high minus low whatever order the files came in",
      "+1.0 FPS" in text, text[-260:])

same = io.StringIO()
with contextlib.redirect_stdout(same):
    ab_band.main(["--logs", str(shipped), str(shipped)])
check("two logs of the same target say there is nothing to compare",
      "nothing to compare" in same.getvalue(), same.getvalue()[-120:])

for path in folder.glob("*"):
    path.unlink()
folder.rmdir()

print()
if fails:
    print(f"{len(fails)} check(s) failed: " + ", ".join(fails))
    raise SystemExit(1)
print("all checks passed")
