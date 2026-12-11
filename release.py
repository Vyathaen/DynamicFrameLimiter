"""Package the app the way it ships: one folder, one zip, nothing else needed.

``release/`` is the thing to run and test: the window, the PresentMon build it
ships with, Intel's licence for it, the README and a checksum file - exactly
what a player gets after unzipping, so the shipped-PresentMon lookup and its
UTF-16 output are what gets exercised rather than the fallback to whatever is
installed on this machine.

    python release.py                    build and stage release/
    python release.py --zip              the same, then write the zip beside it
    python release.py --zip --installer  the same, plus the Setup.exe an installer
                                         user runs and the update.json an updater
                                         reads
    python release.py --zip --no-build   re-package the exe already staged (for
                                         when the app is running from release/)

The installer is Inno Setup's job (``build/DynamicFrameLimiter.iss``, compiled
by ``--installer`` when Inno Setup is installed); it wraps the same staged
folder the zip is cut from, so the two cannot drift apart. The manifest sits
beside both as a release asset and names the version, the two downloads and
their hashes - the thing an updater or a mirror reads instead of scraping the
release page.

The PresentMon binary is pinned by version and hash and cached in ``vendor/``, so
a release is reproducible and a bad download is refused rather than shipped.
Neither ``release/`` nor ``vendor/`` belongs in version control.

Before anything is built, ``launcher.py --self-test`` is run: it walks the same
window code the exe does, so a method it still calls by an old name is caught
here instead of on a player's machine.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from dfl import __version__

ROOT = Path(__file__).resolve().parent
RELEASE = ROOT / "release"
VENDOR = ROOT / "vendor"
BUILD = ROOT / "build"
SPEC = BUILD / "DynamicFrameLimiter.spec"
PYINSTALLER = ROOT / ".venv" / "Scripts" / "pyinstaller.exe"
LAUNCHER = ROOT / "launcher.py"

# The console build of Intel's PresentMon, pinned: the columns the loop reads are
# the ones this build writes, and the hash is what makes "pinned" mean something.
PRESENTMON_VERSION = "2.6.1"
PRESENTMON = f"PresentMon-{PRESENTMON_VERSION}-x64.exe"
PRESENTMON_URL = ("https://github.com/GameTechDev/PresentMon/releases/download/"
                  f"v{PRESENTMON_VERSION}/{PRESENTMON}")
PRESENTMON_SHA256 = "809c339627136cb618b1c702a330045614d90bed42a9a4c74f0d817d8142845a"
# MIT requires the notice to travel with the binary.
LICENSE_URL = (f"https://raw.githubusercontent.com/GameTechDev/PresentMon/"
               f"v{PRESENTMON_VERSION}/LICENSE.txt")
LICENSE = "LICENSE-PresentMon.txt"

ZIP_NAME = f"DynamicFrameLimiter-{__version__}-win64.zip"
CHECKSUMS = "SHA256SUMS.txt"

# The installer and the manifest that sit beside the zip: two more ways into the
# same staged folder. Inno Setup is a build dependency, not a bundled tool - the
# script finds it or says how to get it - and the manifest is what an updater or
# a mirror reads instead of scraping the release page.
SETUP_SCRIPT = BUILD / "DynamicFrameLimiter.iss"
SETUP = f"DynamicFrameLimiter-{__version__}-Setup"
UPDATE = "update.json"
# Only used when the checkout has no origin remote: the manifest's URLs have to
# point somewhere, and naming this repository is better than guessing a fork's.
DEFAULT_REPO = "https://github.com/Vyathaen/DynamicFrameLimiter"


def say(text: object = "") -> None:
    print(text, flush=True)


def die(text: str) -> int:
    say(f"release: {text}")
    return 1


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def version_numbers(text: str) -> tuple[int, int, int, int]:
    """A dotted version as the four numbers a Windows resource holds."""
    numbers = [int(part) for part in str(text).split(".") if part.isdigit()][:4]
    numbers += [0] * (4 - len(numbers))
    return tuple(numbers)  # type: ignore[return-value]


def exe_version(path: Path) -> tuple[int, int, int, int] | None:
    """What File Properties reads from an exe, or None when it says nothing.

    The resource lives in the binary, so it cannot be checked from the spec or
    from the version string that went into it: a build with no resource still
    succeeds and still ships. Read back the fixed version numbers Windows itself
    reports, which is the same pair File Properties shows.
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    version = ctypes.WinDLL("version")
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                            wintypes.DWORD, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                       ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(wintypes.UINT)]
    version.VerQueryValueW.restype = wintypes.BOOL

    ignored = wintypes.DWORD(0)
    size = version.GetFileVersionInfoSizeW(str(path), ctypes.byref(ignored))
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, data):
        return None
    # The root block, not the string table: the numbers are there whatever
    # language the strings were written in.
    pointer = ctypes.c_void_p()
    length = wintypes.UINT()
    if not version.VerQueryValueW(data, "\\", ctypes.byref(pointer),
                                  ctypes.byref(length)):
        return None
    fields = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))
    if fields[0] != 0xFEEF04BD:  # VS_FIXEDFILEINFO signature
        return None
    high, low = fields[2], fields[3]
    return (high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF)


def check_exe_version(exe: Path,
                      source: str = "build/DynamicFrameLimiter.spec") -> None:
    """Refuse a release whose exe does not report the version being built.

    Two builds in one folder look alike without it, and the number in the exe is
    also what a player reads before replacing the app by hand. The Setup and the
    portable exe are two separate programs, each with its own resource, so each
    one is read back and compared with the same number.
    """
    if os.name != "nt":
        return
    found = exe_version(exe)
    wanted = version_numbers(__version__)
    if found is None:
        raise SystemExit(die(
            f"{exe.name} carries no version resource, so File Properties shows "
            f"nothing - the resource comes from {source}"))
    if found != wanted:
        shown = ".".join(str(number) for number in found)
        raise SystemExit(die(
            f"{exe.name} reports version {shown} but dfl/__init__.py says "
            f"{__version__} - the build did not pick the number up"))
    say(f"version resource: {exe.name} reports "
        f"{'.'.join(str(number) for number in found)}")


def check_manifest(manifest: Path) -> None:
    """Refuse a manifest that points an updater at the wrong version or files.

    The exe and the Setup are checked by reading their own resources; the
    manifest is text this script writes, so the only way to know it agrees is to
    read it back. A manifest naming a version or a download that is not here is
    worse than no manifest: an updater follows it and installs the wrong thing.
    """
    if not manifest.exists():
        raise SystemExit(die(f"no {manifest.name} to check"))
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(die(f"{manifest.name} cannot be read: {exc}"))
    shown = str(data.get("version", ""))
    if shown != __version__:
        raise SystemExit(die(
            f"{manifest.name} says version {shown or 'nothing'} but "
            f"dfl/__init__.py says {__version__}"))
    wanted = {"portable": ZIP_NAME, "installer": f"{SETUP}.exe"}
    for key, name in wanted.items():
        entry = data.get(key)
        here = (RELEASE / name).exists()
        if not isinstance(entry, dict):
            if here:
                raise SystemExit(die(
                    f"{manifest.name} leaves the {key} out but {name} is in "
                    "release/"))
            continue
        if entry.get("name") != name:
            raise SystemExit(die(
                f"{manifest.name} names {entry.get('name') or 'nothing'} as the "
                f"{key} but this build is {name}"))
    say(f"manifest: {manifest.name} names {__version__} and its downloads")


def fetch(url: str, target: Path, expected: str | None = None) -> Path:
    """Keep a verified copy in vendor/, downloading only what is missing."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if expected is None or sha256(target) == expected:
            return target
        say(f"  {target.name} is not the pinned file; fetching it again")
        target.unlink()
    partial = target.with_suffix(target.suffix + ".part")
    say(f"  downloading {url}")
    try:
        with urllib.request.urlopen(url) as response, partial.open("wb") as handle:
            shutil.copyfileobj(response, handle)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise SystemExit(die(f"could not download {url}: {exc}"))
    actual = sha256(partial)
    if expected is not None and actual != expected:
        partial.unlink()
        raise SystemExit(die(f"{target.name} downloaded with sha256 {actual}, "
                             f"expected {expected}; refusing to ship it"))
    partial.replace(target)
    return target


def place(src: Path, dest: Path) -> None:
    """Copy unless the destination already holds exactly these bytes.

    Worth skipping rather than overwriting: a running release has its PresentMon
    open whenever it is capturing frames, and rewriting an identical file would
    fail on a lock for no reason at all.
    """
    try:
        if (dest.exists() and dest.stat().st_size == src.stat().st_size
                and sha256(dest) == sha256(src)):
            say(f"  {dest.name} already current")
            return
        shutil.copy2(src, dest)
    except PermissionError as exc:
        raise SystemExit(die(f"{dest.name} is in use ({exc}) - close the app "
                             "if it is running from release/ and try again"))


def repo_url() -> str:
    """The repository the manifest and the installer point at.

    Read from the checkout's origin when there is one, so a fork's manifest
    points at the fork; the ssh form git hands back is turned into https, which
    is what a download URL has to be.
    """
    try:
        result = subprocess.run(["git", "remote", "get-url", "origin"],
                                cwd=str(ROOT), capture_output=True, text=True)
    except OSError:
        return DEFAULT_REPO
    url = (result.stdout or "").strip()
    if result.returncode != 0 or not url:
        return DEFAULT_REPO
    for prefix in ("git@github.com:", "ssh://git@github.com/"):
        if url.startswith(prefix):
            url = "https://github.com/" + url[len(prefix):]
    if url.startswith("https://") and url.endswith(".git"):
        url = url[:-4]
    return url


def find_iscc() -> Path | None:
    """Inno Setup's compiler, if this machine has one.

    Three places, in order: an ISCC environment variable, PATH, and the folders
    Inno Setup installs itself into - machine-wide and per-user, because the
    per-user one is what ``winget install --scope user`` produces.
    """
    candidate = os.environ.get("ISCC")
    if candidate and Path(candidate).is_file():
        return Path(candidate)
    found = shutil.which("iscc")
    if found:
        return Path(found)
    for base, tail in ((os.environ.get("ProgramFiles(x86)"), "Inno Setup 6"),
                       (os.environ.get("ProgramFiles"), "Inno Setup 6"),
                       (os.environ.get("LOCALAPPDATA"),
                        r"Programs\Inno Setup 6")):
        if base:
            path = Path(base) / tail / "ISCC.exe"
            if path.is_file():
                return path
    return None


def clean() -> None:
    """A stale file in release/ is a file somebody downloads, so start empty."""
    if RELEASE.exists():
        try:
            shutil.rmtree(RELEASE)
        except PermissionError:
            raise SystemExit(die("release/ is in use - close the app if it is "
                                 "running from there, then try again"))
    RELEASE.mkdir(parents=True)


def self_test() -> None:
    """Refuse to build a release the shipped self-test cannot get through.

    It exercises the panel the exe draws: a renamed widget or method behind it
    used to compile, pass PyInstaller and fail only when somebody ran the
    self-test afterwards, which meant a broken build could ship quietly. The
    run prints nothing of its own - it writes its report, and a failure with
    the traceback in it, to %TEMP%\\dfl-self-test.txt - so stdout and stderr are
    left attached and the exit code is what decides.
    """
    if not LAUNCHER.exists():
        raise SystemExit(die(f"no {LAUNCHER.name} to self-test with"))
    say("self-test")
    result = subprocess.run([sys.executable, str(LAUNCHER), "--self-test"],
                            cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(die(f"launcher.py --self-test exited "
                             f"{result.returncode} - not building a release "
                             "the window itself cannot pass; its report is in "
                             r"%TEMP%\dfl-self-test.txt"))


def pyinstaller() -> list[str]:
    """How to run PyInstaller here: this checkout's venv, or this interpreter.

    The venv is what a release is built with on the machine that owns the
    project. A CI runner has no .venv and installs PyInstaller into the
    interpreter running this script, where `-m PyInstaller` is the same build -
    the executable path simply would not exist there, which is what the tag job
    failed on for its first four runs.
    """
    if PYINSTALLER.is_file():
        return [str(PYINSTALLER)]
    return [sys.executable, "-m", "PyInstaller"]


def build() -> None:
    if not SPEC.exists():
        raise SystemExit(die(f"no build spec at {SPEC.relative_to(ROOT)}"))
    say(f"building {__version__} with PyInstaller")
    result = subprocess.run([*pyinstaller(), str(SPEC),
                             "--distpath", str(RELEASE),
                             "--workpath", str(BUILD), "--noconfirm"])
    if result.returncode != 0:
        raise SystemExit(die(f"PyInstaller exited {result.returncode} - close "
                             "the running app if the exe was locked"))
    exe = RELEASE / "DynamicFrameLimiter.exe"
    if not exe.exists() or exe.stat().st_size == 0:
        raise SystemExit(die("PyInstaller reported success but wrote no exe"))
    check_exe_version(exe)


def portable_files() -> list[Path]:
    """What the zip holds - and so what SHA256SUMS.txt is allowed to describe.

    The installer and the manifest are release assets beside the zip, not files
    inside it: a checksum line for something the archive does not contain is a
    ``sha256sum -c`` failure for everyone who runs it after unzipping. The
    checksum file itself is in the archive, and leaves itself out of the list.
    """
    return sorted(p for p in RELEASE.iterdir()
                  if p.is_file() and p.name != UPDATE
                  and not p.name.startswith(SETUP))


def write_checksums() -> Path:
    """The last portable file written, so it describes the files that ship.

    Written with LF endings on purpose: ``sha256sum -c`` reads the line as it is
    stored, and a CRLF file makes it look for ``file.exe\\r`` - every line then
    fails to open on a machine that is doing exactly the right thing.
    """
    # Never list this file itself: a checksum of it can only be stale the
    # moment it is written, so `sha256sum -c` would always fail on it.
    files = [path for path in portable_files() if path.name != CHECKSUMS]
    lines = [f"{sha256(path)}  {path.name}" for path in files]
    target = RELEASE / CHECKSUMS
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


def stage(rebuild: bool = True) -> None:
    """Assemble release/ from the build, or only re-package what is there.

    ``rebuild=False`` is for a release that is running from its own folder: the
    exe cannot be replaced while it is in use, and re-running PyInstaller over it
    fails at the last step with a permission error. Everything else about the
    folder - the pinned PresentMon, the licence, the README, the checksums, the
    zip - is refreshed either way.
    """
    if rebuild:
        clean()
        build()
    else:
        exe = RELEASE / "DynamicFrameLimiter.exe"
        if not exe.exists():
            raise SystemExit(die("no exe in release/ to re-package - run without "
                                 "--no-build to build one"))
        say(f"re-packaging the exe already in release/ ({exe.stat().st_size:,} bytes)")
    say("pinned pieces")
    fetch(PRESENTMON_URL, VENDOR / PRESENTMON, PRESENTMON_SHA256)
    fetch(LICENSE_URL, VENDOR / LICENSE)
    place(VENDOR / PRESENTMON, RELEASE / PRESENTMON)
    place(VENDOR / LICENSE, RELEASE / LICENSE)
    # The zip is the unit, so the papers travel in it: a player who unzipped a
    # release somewhere and lost the download still has the licence and the
    # version history beside the exe.
    for name in ("README.md", "CHANGELOG.md", "LICENSE"):
        document = ROOT / name
        if document.exists():
            place(document, RELEASE / name)
        else:
            say(f"  no {name} in the project yet: the zip will ship without one")
    write_checksums()
    say()
    say(f"release/ ({__version__})")
    for path in sorted(RELEASE.iterdir()):
        say(f"  {path.stat().st_size:>10,}  {path.name}")


def build_installer() -> Path:
    """Wrap the staged folder in an installer, if Inno Setup is here to do it.

    The script packages ``release/``, so an installed app and an unzipped one
    are the same bytes; only the folder they land in differs.
    """
    iscc = find_iscc()
    if iscc is None:
        raise SystemExit(die("Inno Setup is not installed: get Inno Setup 6 from "
                             "https://jrsoftware.org/isdl.php, or set ISCC to "
                             "its ISCC.exe, then run --installer again"))
    if not SETUP_SCRIPT.exists():
        raise SystemExit(die(f"no installer script at "
                             f"{SETUP_SCRIPT.relative_to(ROOT)}"))
    say(f"installer: {SETUP}.exe with Inno Setup")
    result = subprocess.run([str(iscc),
                             f"/DMyAppVersion={__version__}",
                             f"/DMyRepo={repo_url()}",
                             f"/DMyPresentMon={PRESENTMON}",
                             str(SETUP_SCRIPT)],
                            cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(die(f"Inno Setup exited {result.returncode} - fix what "
                             "its output complains about and run again"))
    target = RELEASE / f"{SETUP}.exe"
    if not target.exists() or target.stat().st_size == 0:
        raise SystemExit(die("Inno Setup reported success but wrote no installer"))
    # Inno Setup writes this resource from AppVersion, which comes from the
    # /DMyAppVersion above - so the file itself is what proves the number
    # arrived, not the argument that was passed.
    check_exe_version(target,
                      source="build/DynamicFrameLimiter.iss (AppVersion)")
    return target


def zip_release() -> Path:
    target = ROOT / ZIP_NAME
    target.unlink(missing_ok=True)
    # Deflated, no extra folder level: unzipping drops the files beside each
    # other, which is what the shipped-PresentMon lookup expects.
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in portable_files():
            archive.write(path, arcname=path.name)
    return target


def write_update_manifest(portable: Path) -> Path:
    """What an updater reads: which version is newest, where it is, its hash.

    The URLs use the releases page's ``latest`` alias rather than a tag, so a
    manifest cannot go stale by having been built for a tag that was never
    pushed. The hashes are here so an updater - or a mirror - can refuse a bad
    download without having to trust the download itself.
    """
    base = f"{repo_url()}/releases/latest/download"

    def asset(path: Path) -> dict:
        return {"name": path.name, "url": f"{base}/{path.name}",
                "size": path.stat().st_size, "sha256": sha256(path)}

    setup = RELEASE / f"{SETUP}.exe"
    manifest = {
        "schema": 1,
        "version": __version__,
        "published": time.strftime("%Y-%m-%d"),
        "installer": asset(setup) if setup.exists() else None,
        "portable": asset(portable),
        "changelog": f"{repo_url()}/blob/main/CHANGELOG.md",
    }
    target = RELEASE / UPDATE
    target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8",
                      newline="\n")
    return target


def main(argv: list[str]) -> int:
    wanted = set(argv)
    allowed = {"--zip", "--no-build", "--installer", "--skip-self-test"}
    if wanted - allowed:
        return die("usage: python release.py [--zip] [--no-build] [--installer] "
                   "[--skip-self-test]")
    setup: Path | None = None
    target: Path | None = None
    try:
        # Before stage(), not inside it: a failing self-test must leave the
        # release/ folder it would have wiped exactly as it is.
        if "--skip-self-test" in wanted:
            # A CI runner has no GPU and no display, so the window self-test - which
            # builds the real panel and reads the driver through ADLX - cannot pass
            # there, and says nothing about the build when it doesn't. The tag job
            # exists to prove the source compiles and packages; a release cut on a
            # real machine still goes through the self-test, because there it means
            # something.
            say("self-test skipped (--skip-self-test): no GPU or display here")
        else:
            self_test()
        stage(rebuild="--no-build" not in wanted)
        if "--installer" in wanted:
            setup = build_installer()
    except SystemExit as exc:
        return int(exc.code or 0)
    if "--zip" in wanted:
        target = zip_release()
        say()
        say(f"zip: {target.relative_to(ROOT)} "
            f"({target.stat().st_size:,} bytes, sha256 {sha256(target)})")
        manifest = write_update_manifest(target)
        say(f"manifest: {manifest.relative_to(ROOT)}")
        check_manifest(manifest)
    if setup is not None:
        say(f"installer: {setup.relative_to(ROOT)} "
            f"({setup.stat().st_size:,} bytes, sha256 {sha256(setup)})")
    assets = [path for path in (target, setup, RELEASE / UPDATE)
              if path is not None and path.exists()]
    if assets:
        say()
        say("release assets:")
        for path in assets:
            say(f"  {path.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
