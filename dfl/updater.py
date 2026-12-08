"""Fetch a newer release, stage it, and swap it in after this process is gone.

Windows will not let a running exe be replaced - the image is locked and a move
fails - so the swap cannot happen inside the app that is being replaced. What this
module does instead is the only sequence that works without a service or a
signed helper: check the release's manifest, download and verify the portable
folder, unpack it beside the app's data, and leave a small command script that
waits for the last DynamicFrameLimiter.exe to exit, copies the staged folder over
the install folder with the old exe kept as .old until the copy has succeeded,
starts the new build, and deletes itself.

Everything that can be decided without touching the disk - is this version newer,
is this manifest usable - is a pure function here, because those are the parts a
mistake would turn into an app that updates itself backwards.

The app's only network access is the one thing left: the manifest, and the zip it
names. Nothing about the machine is sent, and no other host is contacted.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .adlx_chill import DATA_DIR

# The manifest the release publishes beside the two downloads. `latest` rather
# than a tag, so this address cannot go stale.
MANIFEST_URL = ("https://github.com/Vyathaen/DynamicFrameLimiter/releases/"
                "latest/download/update.json")
# Only this repository, and only over https: a manifest that points somewhere
# else is not the release this app came from.
TRUSTED_PREFIX = "https://github.com/Vyathaen/DynamicFrameLimiter/"
TIMEOUT_S = 8.0
# The portable folder is 12 MB; anything an order of magnitude past that is not
# this app, and is not downloaded to find out.
MAX_BYTES = 128 * 1024 * 1024
UPDATES = DATA_DIR / "updates"
USER_AGENT = "DynamicFrameLimiter-updater"


@dataclass(frozen=True)
class Release:
    """What the manifest says is newer, once it has been checked over."""

    version: str
    url: str
    size: int
    sha256: str


def parse_version(text: str) -> tuple[int, ...] | None:
    """A release version as comparable numbers, or None when it is not one."""
    cleaned = str(text or "").strip().lower().lstrip("v")
    if not cleaned:
        return None
    parts = cleaned.split(".")
    numbers: list[int] = []
    for part in parts:
        if not part.isdigit():
            return None
        numbers.append(int(part))
    # 0.2 and 0.2.0 have to compare, so a short version is padded rather than
    # sorted short-first.
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers)


def newer(remote: str, current: str) -> bool:
    """Is `remote` a later release than `current`? Junk compares as not newer."""
    left, right = parse_version(remote), parse_version(current)
    if left is None or right is None:
        return False
    return left > right


def read_manifest(text: str, current: str) -> Release | None:
    """The portable download from a manifest, when it is newer than `current`.

    Every field is required and checked here rather than at download time: a
    manifest that is malformed, or that names a host this app does not trust, is
    dropped silently - an update that cannot be trusted is not an update.
    """
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    version = data.get("version")
    if not isinstance(version, str) or not newer(version, current):
        return None
    portable = data.get("portable")
    if not isinstance(portable, dict):
        return None
    url = portable.get("url")
    digest = portable.get("sha256")
    size = portable.get("size")
    if not isinstance(url, str) or not url.startswith(TRUSTED_PREFIX):
        return None
    if not isinstance(digest, str) or len(digest) != 64:
        return None
    try:
        int(digest, 16)
    except ValueError:
        return None
    if not isinstance(size, int) or not 0 < size <= MAX_BYTES:
        return None
    return Release(version=version, url=url, size=size, sha256=digest.lower())


def fetch_manifest(current: str, timeout: float = TIMEOUT_S) -> Release | None:
    """Ask the release page what is newest. None for every kind of "nothing".

    Being offline, rate limited or behind a proxy is not an error worth telling a
    player about: the app is the same as it was a second ago.
    """
    request = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(256 * 1024)
    except (OSError, urllib.error.URLError, ValueError):
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return read_manifest(text, current)


def download(release: Release, target: Path, timeout: float = 60.0) -> Path:
    """Download the portable zip and refuse it unless it is the byte-exact one.

    The hash comes from the same manifest as the address, so it proves the
    transfer arrived whole rather than who wrote it; the file is then unpacked by
    a separate step, which is the only thing that reads it.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(release.url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    written = 0
    with urllib.request.urlopen(request, timeout=timeout) as response, \
            partial.open("wb") as handle:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            written += len(chunk)
            if written > MAX_BYTES:
                partial.unlink(missing_ok=True)
                raise OSError("the download is far bigger than this app")
            digest.update(chunk)
            handle.write(chunk)
    if written != release.size:
        partial.unlink(missing_ok=True)
        raise OSError(f"downloaded {written} bytes, expected {release.size}")
    if digest.hexdigest() != release.sha256:
        partial.unlink(missing_ok=True)
        raise OSError("the download does not match its published SHA-256")
    partial.replace(target)
    return target


def stage(release: Release, zip_path: Path, root: Path | None = None) -> Path:
    """Unpack a verified zip into updates/<version>/, ready for the swap."""
    folder = (root or UPDATES) / release.version
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.namelist():
            # A zip that names anything but a plain file in this folder is not
            # this app's portable folder, and is not unpacked.
            if member.startswith("/") or ".." in Path(member).parts:
                raise OSError(f"refusing a zip entry outside the folder: {member}")
        archive.extractall(folder)
    return folder


def _log_spawn(log: Path, note: str) -> None:
    try:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"{note}\n")
    except OSError:
        pass


def exe_name() -> str:
    return Path(sys.executable).name if getattr(sys, "frozen", False) \
        else "DynamicFrameLimiter.exe"


def install_root() -> Path | None:
    """The folder the running exe lives in - what an update replaces."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def script_path(version: str) -> Path:
    return Path(os.environ.get("TEMP", ".")) / f"dfl-update-{version}.cmd"


def script_log(version: str) -> Path:
    """The script's own progress log, next to it in TEMP."""
    return script_path(version).with_suffix(".log")


def alive_path(version: str) -> Path:
    """Written by the script as its first act, so the app knows it really started."""
    return script_path(version).with_suffix(".alive")


def install_script(root: Path, staged: Path, exe: str, version: str) -> str:
    """The command script that swaps the build once nothing is running.

    Written as a file rather than a command line because it has to outlive this
    process: it waits for the last of the app's processes (the onefile bootloader,
    the supervisor and the window) to disappear, keeps the old exe until the copy
    has worked, and only then starts the new one. If the copy fails, the old exe
    goes back and the app starts from it - an update that half-applied would
    otherwise leave nothing to run.

    The wait is the part that had to be measured rather than guessed. This script
    is started detached, with no console, and the obvious checks do not survive
    that: ``find``, reading from a pipe or a redirect, hangs forever on the
    invalid stdin handle it inherits, and ``tasklist`` writes nothing at all - a
    scratch run of the real thing stopped dead at exactly that line. One
    PowerShell call does the waiting instead, because it is the one tool here
    that behaves the same with and without a console, and it caps its own wait
    rather than trusting the app to exit.

    The script also does not delete itself at the end: a batch file that deletes
    its own file stops being readable by cmd, which fails the rest of the run.
    Stale copies are cleaned up by the next update instead.
    """
    return "\r\n".join([
        "@echo off",
        "setlocal",
        f'set "TARGET={root}"',
        f'set "STAGE={staged}"',
        f'set "EXE={exe}"',
        'set "SYS=%SystemRoot%\\System32"',
        'set "PS=%SYS%\\WindowsPowerShell\\v1.0\\powershell.exe"',
        # A frozen onefile build hands its private variables to every child, and
        # since PyInstaller 6.22 they decide what a new build thinks it is. The
        # new exe sits at the same path as the old one, so it would read them as
        # "I am the child of that app", look for the old parent, find it gone,
        # and stop with "invalid originating onefile parent process". Clearing
        # them makes the new build start as a fresh top-level app.
        'for %%v in (_PYI_APPLICATION_HOME_DIR _PYI_ARCHIVE_FILE '
        "_PYI_PARENT_PROCESS_LEVEL _PYI_SPLASH_IPC _PYI_LINUX_PROCESS_NAME) "
        'do set "%%v="',
        # The log is the only record a windowed app can leave of a swap that ran
        # without anybody watching, and the handshake file is what lets the app
        # know the script is really running before it closes itself.
        'set "LOG=%~dpn0.log"',
        'echo [%TIME%] script started >> "%LOG%"',
        f'echo started > "{alive_path(version)}"',
        'echo [%TIME%] waiting for the app to exit >> "%LOG%"',
        f'"%PS%" -NoProfile -NonInteractive -Command "$n=0; while '
        f"((Get-Process -Name '{Path(exe).stem}' -ErrorAction SilentlyContinue) "
        f'-and ($n -lt 240)) {{ Start-Sleep -Milliseconds 500; $n++ }}"',
        'echo [%TIME%] wait finished >> "%LOG%"',
        ":swap",
        'echo [%TIME%] swapping >> "%LOG%"',
        'move /Y "%TARGET%\\%EXE%" "%TARGET%\\%EXE%.old" >nul 2>&1',
        'echo [%TIME%] move errorlevel=%errorlevel% >> "%LOG%"',
        '"%SYS%\\xcopy.exe" /Y /E /Q "%STAGE%\\*" "%TARGET%\\" >nul',
        'echo [%TIME%] xcopy errorlevel=%errorlevel% >> "%LOG%"',
        "if errorlevel 1 goto restore",
        f'echo swapped \"%EXE%\" > "{alive_path(version)}"',
        'start "" "%TARGET%\\%EXE%"',
        'echo [%TIME%] new build started >> "%LOG%"',
        # The script stays after starting the new build instead of vanishing at
        # once. A real run showed why: the frozen build's bootloader is the
        # parent of the app process, and the app refuses to start with "invalid
        # originating onefile parent process" if that parent is gone. Under a
        # job object the helper's exit kills the bootloader, so the helper
        # outlives the check, and it records whether the app came up.
        f'"%PS%" -NoProfile -NonInteractive -Command "Start-Sleep -Seconds 12"',
        f'"%PS%" -NoProfile -NonInteractive -Command "Add-Content -LiteralPath '
        f"'{script_log(version)}' -Value ('[after 12s] running=' + "
        f"[bool](Get-Process -Name '{Path(exe).stem}' -ErrorAction "
        f'SilentlyContinue))"',
        'del "%TARGET%\\%EXE%.old" >nul 2>&1',
        # The unpacked copy has done its work. Its folder is about 30 MB, and one
        # per release would pile up in the app's data folder, so every version
        # folder under updates/ goes, not just the one that was installed. The
        # parent is checked by name first: a sweep that walked a path it did not
        # expect could delete something that is not a download.
        'for %%d in ("%STAGE%\\..") do set "UPDATES=%%~fd"',
        'for %%d in ("%UPDATES%") do set "UPDATESNAME=%%~nxd"',
        'if /I not "%UPDATESNAME%"=="updates" goto keepstage',
        'for /d %%d in ("%UPDATES%\\*") do rmdir /S /Q "%%d" >nul 2>&1',
        'goto cleaned',
        ":keepstage",
        'rmdir /S /Q "%STAGE%" >nul 2>&1',
        ":cleaned",
        "exit /b 0",
        ":restore",
        'move /Y "%TARGET%\\%EXE%.old" "%TARGET%\\%EXE%" >nul 2>&1',
        'echo [%TIME%] restore errorlevel=%errorlevel% >> "%LOG%"',
        "exit /b 1",
        "",
    ])


def apply_on_exit(root: Path, staged: Path, version: str) -> Path:
    """Write the script, start it, and wait until it proves it is running.

    Starting it is not enough to know it will do the work. A process started by
    another on Windows inherits that process's job object, and a launcher that
    uses a kill-on-close job takes the whole tree down when the app exits - the
    script then dies mid-run, and the app has already closed, so nothing updates
    and nothing says why. So the script writes a file as its first act and the
    swap is a second write to the same file; this returns only after the first
    one appears, and the app stays up when it does not.

    CREATE_BREAKAWAY_FROM_JOB is what parts the two, and a job must permit it;
    where it does not, the child is still started and the wait decides.
    """
    script = script_path(version)
    marker = alive_path(version)
    # A script from an earlier update has done its job or given up; the version
    # in the name is what makes it safe to clear them all.
    for stale in script.parent.glob("dfl-update-*"):
        try:
            stale.unlink()
        except OSError:
            pass
    script.write_text(install_script(root, staged, exe_name(), version),
                      encoding="utf-8", newline="")
    command = ["cmd", "/c", str(script)]
    base = getattr(subprocess, "DETACHED_PROCESS", 0) | \
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    log = script.with_suffix(".log")
    try:
        subprocess.Popen(command, close_fds=True, cwd=str(root),
                         creationflags=base | breakaway)
        _log_spawn(log, "spawned with breakaway")
    except OSError as exc:
        # The job this process sits in does not allow breakaway; start it inside
        # it and let the marker decide.
        subprocess.Popen(command, close_fds=True, cwd=str(root),
                         creationflags=base)
        _log_spawn(log, f"breakaway refused ({exc}), spawned inside the job")
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        if marker.exists():
            return script
        time.sleep(0.1)
    raise OSError("the update helper did not start; nothing was changed")


def check_and_stage(current: str, timeout: float = TIMEOUT_S) -> Path | None:
    """The whole update, short of applying it: check, download, verify, unpack.

    Returns the staged folder, or None when there is nothing newer or anything
    about it could not be trusted. Never raises: an updater that can crash the app
    at launch is worse than an app that is a version behind.
    """
    try:
        release = fetch_manifest(current, timeout)
        if release is None:
            return None
        UPDATES.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        archive = UPDATES / f"{release.version}-{stamp}.zip"
        try:
            download(release, archive)
            folder = stage(release, archive)
        finally:
            archive.unlink(missing_ok=True)
        return folder
    except (OSError, urllib.error.URLError, zipfile.BadZipFile, ValueError):
        return None
