"""open_limiter's choice of adapter, with both backends faked.

The real machine has one Radeon, so the hybrid rules are exercised by standing
in for both drivers: each case says what ADLX offered, what NVIDIA reported and
what should come back.
"""
import sys

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import adlx_chill, limiter, nvapi

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}  {detail}")
    else:
        fail += 1
        print(f"FAIL {name}  {detail}")


REAL = {
    "ChillCap": adlx_chill.ChillCap,
    "NvidiaCap": nvapi.NvidiaCap,
    "available_names": nvapi.available_names,
}


class FakeCap:
    def __init__(self, name, discrete=None, error=None):
        if error:
            raise error
        self.gpu_name = name
        self.discrete = discrete
        self.choice = ""
        self.other = ""

    def close(self):
        pass


def setup(amd=None, amd_error=None, nvidia=None, nvidia_error=None, gpus=0):
    def chill():
        if amd_error:
            raise amd_error
        return FakeCap(amd, discrete=getattr(setup, "amd_discrete", None))

    def nvcap():
        if nvidia_error:
            raise nvidia_error
        return FakeCap(nvidia, discrete=True)

    adlx_chill.ChillCap = chill
    nvapi.NvidiaCap = nvcap
    nvapi.available_names = lambda: (
        ([nvidia] if nvidia else ["NVIDIA GPU"]) if gpus else [])
    limiter._KEEP.clear()


def restore():
    adlx_chill.ChillCap = REAL["ChillCap"]
    nvapi.NvidiaCap = REAL["NvidiaCap"]
    nvapi.available_names = REAL["available_names"]


try:
    # The bug: Radeon iGPU first, GeForce in the machine.
    setup(amd="AMD Radeon 780M", gpus=1, nvidia="NVIDIA GeForce RTX 4070")
    setup.amd_discrete = False
    cap, vendor = limiter.open_limiter()
    check("integrated Radeon yields to the GeForce", vendor == "nvidia", vendor)
    check("the choice names the GeForce",
          "RTX 4070" in getattr(cap, "choice", ""), cap.choice)
    check("the choice explains why",
          "integrated" in getattr(cap, "choice", ""), cap.choice)
    check("and the Radeon is named as the card that is not used",
          cap.other == "AMD Radeon 780M", getattr(cap, "other", "-"))

    # A Radeon-only machine: unchanged.
    setup(amd="AMD Radeon RX 7900 XTX", gpus=0)
    setup.amd_discrete = True
    cap, vendor = limiter.open_limiter()
    check("a discrete Radeon keeps the AMD path", vendor == "amd", vendor)
    check("and says which adapter it is", "discrete" in cap.choice, cap.choice)
    check("a Radeon-only machine names no other card", cap.other == "",
          getattr(cap, "other", "-"))

    # A discrete Radeon with a GeForce in the machine: AMD stays, and the
    # GeForce that is present and idle is named rather than passed over.
    setup(amd="AMD Radeon RX 7900 XTX", gpus=1, nvidia="NVIDIA GeForce RTX 4060")
    setup.amd_discrete = True
    cap, vendor = limiter.open_limiter()
    check("a discrete Radeon is still the one that is limited", vendor == "amd",
          vendor)
    check("the idle GeForce is named", "RTX 4060" in getattr(cap, "other", ""),
          getattr(cap, "other", "-"))

    # A Radeon iGPU with no NVIDIA driver: stay on AMD rather than fail.
    setup(amd="AMD Radeon 780M", gpus=0)
    setup.amd_discrete = False
    cap, vendor = limiter.open_limiter()
    check("an integrated Radeon with no GeForce is still used",
          vendor == "amd" and "integrated" in cap.choice, (vendor, cap.choice))

    # Driver will not say what kind the card is: no guessing, AMD stays.
    setup(amd="AMD Radeon Graphics", gpus=1, nvidia="NVIDIA GeForce GTX 1650")
    setup.amd_discrete = None
    cap, vendor = limiter.open_limiter()
    check("an unknown adapter type does not move to NVIDIA", vendor == "amd",
          vendor)
    check("but the GeForce is still named", "GTX 1650" in getattr(cap, "other", ""),
          getattr(cap, "other", "-"))

    # ADLX unusable, NVIDIA present.
    setup(amd_error=ValueError("no ADLX"), gpus=1, nvidia="NVIDIA GeForce RTX 3060")
    cap, vendor = limiter.open_limiter()
    check("no ADLX falls through to NVIDIA", vendor == "nvidia", vendor)
    check("that choice says so",
          "no usable Radeon" in getattr(cap, "choice", ""), cap.choice)
    check("with no Radeon left to name", getattr(cap, "other", None) == "",
          getattr(cap, "other", "-"))

    # Radeon integrated and NVIDIA present but unable to open: keep the Radeon.
    setup(amd="AMD Radeon 780M", gpus=1, nvidia_error=ValueError("nvapi refused"))
    setup.amd_discrete = False
    cap, vendor = limiter.open_limiter()
    check("an unusable NVIDIA path leaves the Radeon in charge", vendor == "amd",
          vendor)

    # Neither works: the error has to name both.
    setup(amd_error=ValueError("no ADLX"), nvidia_error=ValueError("no NVAPI"))
    try:
        limiter.open_limiter()
        check("both failing raises a driver error", False, "no error raised")
    except Exception as exc:
        text = str(exc)
        check("both failing raises a driver error", "AMD" in text and "NVIDIA" in text,
              text)
finally:
    restore()

# The real machine, unpatched: still the AMD path, still exactly one card.
cap, vendor = limiter.open_limiter()
check("this machine still opens the Radeon", vendor == "amd", vendor)
check("and reports it", getattr(cap, "choice", "") != "", cap.choice)
check("no second card to name here", getattr(cap, "other", "") == "",
      getattr(cap, "other", "-"))
print("   real choice:", cap.choice, "| discrete:", getattr(cap, "discrete", None))
cap.close()

print(f"\n{ok}/{ok + fail} passed")
sys.exit(1 if fail else 0)
