"""Pick the frame limiter this machine actually has.

The adaptive loop is vendor-blind: it asks for a flat cap and reads a state
back. What changes between machines is the driver call behind that, so this is
the one place that knows there are two of them. AMD first, because it is the
path this project was measured on and its own error message names what is
missing when ADLX is not there; NVIDIA second.
"""
from __future__ import annotations

from .adlx_chill import AdlxError

# One error type for both backends: everything that catches a driver failure -
# the window, the command line, the crash supervisor - was written against this.
DriverError = AdlxError


def open_limiter() -> tuple[object, str]:
    """(limiter, vendor) for this machine, or a driver error naming both tries."""
    amd_error: object = None
    try:
        from .adlx_chill import ChillCap

        return ChillCap(), "amd"
    except Exception as exc:  # noqa: BLE001 - any ADLX failure means try NVIDIA
        amd_error = exc

    try:
        from .nvapi import NvidiaCap

        return NvidiaCap(), "nvidia"
    except Exception as exc:  # noqa: BLE001 - report both, do not pick one
        raise DriverError(
            f"no usable frame limiter on this machine - AMD: {amd_error}; "
            f"NVIDIA: {exc}") from exc
