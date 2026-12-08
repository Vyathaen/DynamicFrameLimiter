"""The over-cap sentence: says what happened, asks for nothing, blames nothing."""
import sys
from types import SimpleNamespace

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dfl.engine import FrameLoop

fails = []


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f": {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def note(cap_enabled):
    fake = SimpleNamespace(
        applied=79,
        process_name="wwm.exe",
        cap=SimpleNamespace(state=lambda: SimpleNamespace(enabled=cap_enabled)),
    )
    return FrameLoop._over_cap_note(fake)


held = note(True)
print(f"\nheld, game above it -> {held}\n")
check("no profile to delete", "profile" not in held.lower())
check("names the menu/load path", "menu" in held and "loading" in held)
check("quotes the cap and the game", "79" in held and "wwm.exe" in held)
check("asks for nothing", not any(w in held for w in
                                 ("remove", "delete", "disable", "enable", "turn off")))
check("one line", "\n" not in held)

print(f"\n{len(fails)} failure(s" + (f": {', '.join(fails)}" if fails else ")"))
sys.exit(1 if fails else 0)
