"""Pick the frame limiter this machine actually has.

The adaptive loop is vendor-blind: it asks for one number and reads a state
back. What changes between machines is the driver call behind that, so this is
the one place that knows there are two of them.

The discrete adapter wins. A laptop can carry a Radeon iGPU and a GeForce: ADLX
answers happily on the integrated card, so the app looked connected, wrote a cap
and never limited the game the GeForce was drawing. When the Radeon adapter is
integrated and an NVIDIA card is present, the NVIDIA limiter is used instead. A
machine with only a Radeon is untouched - AMD first, exactly as before - and so
is a Radeon whose type this driver will not report.

Whichever is chosen, ``cap.choice`` says which adapter it is and why: a driver
that answered on the wrong card is the hardest kind of bug to read off a
screenshot.
"""
from __future__ import annotations

from .adlx_chill import AdlxError

# One error type for both backends: everything that catches a driver failure -
# the window, the command line, the crash supervisor - was written against this.
DriverError = AdlxError

# Driver services kept until the process ends. A wrapper released while the
# driver still holds its slot segfaults this driver, so a Radeon cap that has
# been stepped away from is parked here rather than left to the collector.
_KEEP: list[object] = []


def _nvidia_names() -> list[str]:
    """NVIDIA cards this machine has, by name; [] when NVAPI is missing.

    The names are asked for, not just the count: on a machine that limits on
    the Radeon, the NVIDIA card that is present and unused is the fact a reader
    needs in front of them, and a number cannot say it.
    """
    try:
        from .nvapi import available_names

        return list(available_names())
    except Exception:  # noqa: BLE001 - no NVIDIA driver is not a failure
        return []


def open_limiter() -> tuple[object, str]:
    """(limiter, vendor) for this machine, or a driver error naming both tries."""
    amd_error: Exception | None = None
    nvidia_error: Exception | None = None
    amd = None
    try:
        from .adlx_chill import ChillCap

        amd = ChillCap()
    except Exception as exc:  # noqa: BLE001 - any ADLX failure means try NVIDIA
        amd_error = exc

    if amd is not None:
        nvidia = _nvidia_names()
        if getattr(amd, "discrete", None) is False and nvidia:
            try:
                from .nvapi import NvidiaCap

                cap = NvidiaCap()
            except Exception as exc:  # noqa: BLE001 - an unusable NVIDIA path
                nvidia_error = exc  # leaves the Radeon in charge
            else:
                cap.choice = (f"{cap.gpu_name} - the Radeon adapter is "
                              "integrated, so the game runs on the NVIDIA card")
                # The Radeon is still in the machine, drawing the desktop: the
                # panel names it rather than leaving its owner to wonder why the
                # app they installed for their Radeon talks about a GeForce.
                cap.other = getattr(amd, "gpu_name", "")
                _KEEP.append(amd)
                return cap, "nvidia"
        kind = getattr(amd, "discrete", None)
        label = ("discrete adapter" if kind else
                 "integrated adapter" if kind is False else "adapter")
        amd.choice = f"{amd.gpu_name} - {label}"
        # Present and not used: an NVIDIA card in a laptop whose Radeon is the
        # adapter the game draws on is idle, and saying so is what turns "it is
        # connected but my frame rate never held" into a five-second answer.
        amd.other = nvidia[0] if nvidia else ""
        return amd, "amd"

    try:
        from .nvapi import NvidiaCap

        cap = NvidiaCap()
    except Exception as exc:  # noqa: BLE001 - report both, do not pick one
        nvidia_error = exc
    else:
        cap.choice = f"{cap.gpu_name} - no usable Radeon adapter was found"
        cap.other = ""
        return cap, "nvidia"

    raise DriverError(
        f"no usable frame limiter on this machine - AMD: {amd_error}; "
        f"NVIDIA: {nvidia_error}") from nvidia_error
