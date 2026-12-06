"""Entry point for the packaged AdaptiveFrameLimiter.exe.

The window is the whole application; the command line stays available through
`python -m afc` for anyone working from a checkout.

``--self-test`` builds the window, reads the GPU through ADLX, writes what it
found to a file and exits without showing anything. A windowed build has no
console, so this is how a packaged binary can be checked for real.
"""
from __future__ import annotations

import os
import sys


def _fake_frames(seconds: float = 30.0, fps: float = 96.0) -> list:
    """A synthetic PresentMon capture, so the graphs can be checked with no game."""
    rows: list[dict] = []
    frame = 1000.0 / fps
    refresh = 1000.0 / 144.0
    at = 0.0
    index = 0
    while at < seconds * 1000.0:
        took = frame + (0.4 if index % 5 == 0 else 0.0)
        if index % 97 == 0:
            took += 7.5  # a hitch now and then, which the graph has to show
        # The panel shows a frame on a whole number of refreshes, so a frame that
        # does not divide the refresh interval exactly lands early or late - the
        # animation error the comparison's cadence row reports.
        shown = round(took / refresh) * refresh
        rows.append({
            "Application": "SelfTest.exe",
            "TimeInMs": f"{at:.3f}",
            "MsBetweenPresents": f"{took:.3f}",
            "MsGPUBusy": f"{took * 0.82:.3f}",
            "MsUntilDisplayed": f"{took + 3.5:.3f}",
            "MsBetweenDisplayChange": f"{shown:.3f}",
            "AnimationTime": f"{at:.3f}",
        })
        at += took
        index += 1
    return rows


def _self_test(path: str) -> int:
    lines: list[str] = []

    def note(text: object) -> None:
        lines.append(str(text))

    try:
        from afc.gui import App

        app = App()
        app.withdraw()
        app.update_idletasks()
        note(f"window: {app.title()}")
        note(f"gpu: {app.gpu_label.cget('text')} (backend {app.backend})")
        # On a machine with the other vendor's card this is the only place the
        # NVIDIA binding gets exercised at all, so it is reported, not asserted.
        try:
            from afc.nvapi import probe as nvapi_probe

            rows = nvapi_probe()
            note(f"nvidia probe: {len(rows)} frame-rate settings found")
        except Exception as exc:  # noqa: BLE001 - no NVIDIA driver is normal here
            note(f"nvidia probe: unavailable ({exc})")
        note(f"buttons: {app.toggle_button.cget('text')} | "
             f"{app.record_button.cget('text')} | {app.profile_save.cget('text')}")
        note(f"settings: {app._settings()}")
        note(f"profile line: {app.profile_var.get()}")
        note("startup toggles: " + ", ".join(
            f"{key}={var.get()}" for key, var in app.startup_vars.items()))
        # The launch-time start was reported twice as doing nothing, so it is
        # exercised here: armed means the loop is waiting out its lead-in.
        if app.prefs.startup("start_cap") and not app.running:
            app._toggle_if_ready()
            note("launch start: " + ("armed" if app._starting else "DID NOT ARM"))
            app._starting = False
            app._auto_start = False

        # The session log is what makes a once-a-session edge case reportable, so
        # the frozen build has to be able to write and close one.
        from pathlib import Path

        from afc.engine import WindowEvent as _Window
        from afc.recorder import SessionRecorder

        probe = SessionRecorder(
            Path(os.environ.get("TEMP", ".")) / "afc-self-test-session",
            {"self_test": True})
        probe.window(_Window(1.0, 96.0, 82.0, 210.0, 90, 0, "cap -> 92", True,
                             False, 7.4))
        probe.close()
        note(f"session log: {probe.path.name}, {probe.rows} row(s), "
             f"{probe.path.stat().st_size} bytes")

        # Preferences: a game's own value has to survive a later global edit, and
        # clearing the profile has to fall back to the global one.
        import tempfile

        from afc import autostart, preferences, screencap

        prefs_path = Path(tempfile.gettempdir()) / "afc-self-test-prefs.json"
        prefs_path.unlink(missing_ok=True)
        prefs = preferences.Preferences(prefs_path)
        prefs.set_game("Game.exe", background_fps=20)
        prefs.data["global"]["background_fps"] = 25
        note(f"preferences: game {prefs.profile('game.exe')['background_fps']} vs "
             f"global {prefs.global_profile()['background_fps']}")
        prefs.clear_game("game.exe")
        note(f"preferences after clear: {prefs.profile('game.exe')['background_fps']}")
        prefs_path.unlink(missing_ok=True)
        note(f"startup command: {autostart.command_line()}")

        # The export is GDI plus a hand-written PNG; the encoder is the part that
        # can be checked with no visible window.
        png_path = Path(tempfile.gettempdir()) / "afc-self-test.png"
        pixel = bytes((0, 0, 255, 255))
        screencap.write_png(png_path, 2, 2, pixel * 4)
        signature = png_path.read_bytes()[:8]
        note(f"png: {png_path.name} {png_path.stat().st_size} bytes, "
             f"signature {'ok' if signature == bytes.fromhex('89504e470d0a1a0a') else 'bad'}")
        png_path.unlink(missing_ok=True)

        # Prove the frozen build can actually drive the GPU, not just display it.
        before = app.cap.state()
        wrote = app.cap.apply_cap(90)
        note(f"wrote cap: {wrote} -> {app.cap.state()}")
        app.cap.restore(app.snapshot)
        note(f"restored: {app.cap.state()} (was {before})")

        # Record comparison: drawing the two graphs and the summary has to work
        # with no game running, or the button fails exactly when it is needed.
        from afc import frametimes
        from afc.frametimes import WindowClock
        from afc.gui import CompareWindow

        # The comparison's clock: a capture that keeps counting across several
        # windows must not be shifted twice - that doubled the graph's axis - and
        # one whose clock started over is laid after the last window.
        clock = WindowClock()
        continued = [{"TimeInMs": "0.0", "MsBetweenPresents": "10.0"},
                     {"TimeInMs": "1000.0", "MsBetweenPresents": "10.0"}]
        later = [{"TimeInMs": "1010.0", "MsBetweenPresents": "10.0"},
                 {"TimeInMs": "2010.0", "MsBetweenPresents": "10.0"}]
        clock.place(continued)
        clock.place(later)
        note(f"clock, one session: {[row['TimeInMs'] for row in continued + later]}")
        replaced = [{"TimeInMs": "0.0", "MsBetweenPresents": "10.0"},
                    {"TimeInMs": "1000.0", "MsBetweenPresents": "10.0"}]
        started = clock.place(replaced)
        note(f"clock, replaced session: starts at {started:.0f} ms, "
             f"{[row['TimeInMs'] for row in replaced]}")

        uncapped = _fake_frames()
        capped = _fake_frames(fps=62.0)
        compare = CompareWindow(app, refresh_hz=144.0)
        compare.withdraw()
        compare.show("SelfTest.exe", uncapped, frametimes.summarize(uncapped),
                     capped, frametimes.summarize(capped), "Capped at 62 FPS")
        compare.update_idletasks()
        note(f"compare graphs: {len(compare.chart_uncapped.find_all())} items uncapped, "
             f"{len(compare.chart_capped.find_all())} items capped")
        note(f"compare stats: {compare.stats_text()}")
        # The export path end to end: GDI read-back of both graphs, composed into
        # one image, written as a PNG. Placed off-screen so nothing flashes.
        try:
            compare.geometry("+4000+4000")
            compare.deiconify()
            compare.update_idletasks()
            compare.update()
            compare.update_idletasks()
            note(f"compare canvas: {compare.chart_uncapped.winfo_width()}"
                 f"x{compare.chart_uncapped.winfo_height()}")
            width, height, pixels = compare._composite()
            shot = Path(tempfile.gettempdir()) / "afc-self-test-compare.png"
            screencap.write_png(shot, width, height, pixels)
            note(f"compare capture: {width}x{height}, {shot.stat().st_size} bytes")
            shot.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001 - report it, do not fail the build
            note(f"compare capture unavailable: {exc}")
        compare.destroy()

        # The tray icon is raw Windows API; prove it can be created and removed
        # without leaving anything behind.
        try:
            from afc.tray import TrayIcon

            seen: list[str] = []
            icon = TrayIcon(seen.append, "Start adaptive cap")
            created = icon.start()
            icon.set_state(True)
            icon.stop()
            note(f"tray icon: {'created' if created else 'unavailable'} "
                 f"({icon.error or 'no error'})")
        except Exception as exc:  # noqa: BLE001 - report, do not fail the build
            note(f"tray icon unavailable: {exc}")

        app.destroy()
        code = 0
    except Exception:  # noqa: BLE001 - report anything that went wrong, then exit
        import traceback

        note(traceback.format_exc())
        code = 1

    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return code


def _cli_streams() -> None:
    """Point the command line at something it can print to.

    A windowed build starts with ``sys.stdout`` and ``sys.stderr`` set to None,
    which turns printing into an error or a block. Borrow the parent console
    when there is one, make one when there is not, and fall back to a log file
    if Windows refuses both - what matters is that a command never hangs.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            # Attach first: from a terminal that keeps the output in place.
            if kernel32.AttachConsole(-1) or kernel32.AllocConsole():
                stream = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        except Exception:  # noqa: BLE001 - a log file is an acceptable fallback
            stream = None
    if stream is None:
        path = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP", "."),
            "AdaptiveFrameLimiter", "cli.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        stream = open(path, "w", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main() -> int:
    if "--restore-snapshot" in sys.argv:
        # One verified restore attempt in its own process, for the supervisor:
        # ADLX initializes once per process, so retries cannot share one.
        from afc.restore_snapshot import main as restore_main

        return restore_main()

    if "--self-test" in sys.argv:
        default = os.path.join(os.environ.get("TEMP", "."), "afc-self-test.txt")
        return _self_test(os.environ.get("AFC_SELF_TEST_OUT") or default)

    if len(sys.argv) > 1:
        # Everything else on the command line is the CLI: a packaged build is
        # windowed, so it needs a console first (``bench --help`` used to fall
        # through to the GUI and sit there, and its help could not print at
        # all). Same parser the checkout runs, so the two cannot drift.
        _cli_streams()
        from afc.cli import main as cli_main

        return cli_main(sys.argv[1:])

    from afc import supervise

    supervise.enable_crash_log()
    if supervise.is_child():
        from afc.gui import run

        return run()
    # The window runs in a child process: if ADLX faults there, the parent puts
    # the user's Chill settings back and opens it again.
    return supervise.run([] if getattr(sys, "frozen", False) else ["gui"])


if __name__ == "__main__":
    from afc.shutdown import hard_exit

    code = main()
    # A command line writes into a redirected handle, which is block-buffered;
    # hard_exit ends the process without unwinding, so anything still buffered
    # would be lost - `status` printed nothing at all that way.
    for _stream in (sys.stdout, sys.stderr):
        try:
            if _stream is not None:
                _stream.flush()
        except Exception:  # noqa: BLE001 - flushing is best effort
            pass
    hard_exit(code)
