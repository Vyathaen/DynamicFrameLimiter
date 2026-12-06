"""Process exit that skips AMD's racy DLL detach.

ADLX's teardown is unsafe on this driver: releasing its service interfaces,
calling ADLXTerminate(), or even just letting ExitProcess detach amdadlx64.dll
can segfault. TerminateProcess ends the process without running
DLL_PROCESS_DETACH for the loaded libraries, so that teardown never runs.
Callers flush their output and restore settings before getting here.
"""
import os


def hard_exit(code: int = 0) -> None:
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.TerminateProcess(kernel32.GetCurrentProcess(), code)
    except Exception:  # noqa: BLE001 - fall back to the plain hard exit
        pass
    os._exit(code)
