"""The updater: what it accepts, what it refuses, and the swap it leaves behind.

The dangerous half of an updater is the decisions rather than the download. A
manifest that offers an older build must be ignored, one naming a host this app
did not come from must be ignored, a zip whose hash differs must never be
unpacked, and the script that performs the swap must keep the old exe until the
copy has worked - a half-applied update leaves nothing to run. None of that needs
a network, a published release or a running app.
"""
import hashlib
import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dfl import preferences, updater  # noqa: E402

GOOD_SHA = hashlib.sha256(b"the next build").hexdigest()


def manifest(**over):
    base = {
        "schema": 1,
        "version": "0.2.1",
        "portable": {
            "name": "DynamicFrameLimiter-0.2.1.zip",
            "url": updater.TRUSTED_PREFIX + "releases/latest/download/DynamicFrameLimiter-0.2.1.zip",
            "size": 1234,
            "sha256": GOOD_SHA,
        },
    }
    base.update(over)
    return json.dumps(base)


def portable(**over):
    asset = {"name": "x.zip", "url": updater.TRUSTED_PREFIX + "x.zip",
             "size": 10, "sha256": GOOD_SHA}
    asset.update(over)
    return manifest(portable=asset)


# -- a version is numbers, not text ---------------------------------------
assert updater.parse_version("0.2.0") == (0, 2, 0)
assert updater.parse_version("v1.10.2") == (1, 10, 2)
assert updater.parse_version("0.3") == (0, 3, 0), "a short version still compares"
assert updater.parse_version("0.2.0-beta") is None, "a channel suffix is not this scheme"
assert updater.parse_version("") is None

assert updater.newer("0.2.1", "0.2.0")
assert updater.newer("0.10.0", "0.9.9"), "10 is after 9, which text comparison gets wrong"
assert not updater.newer("0.2.0", "0.2.0")
assert not updater.newer("0.1.9", "0.2.0"), "an older build is never an update"
assert not updater.newer("junk", "0.2.0"), "a version that cannot be read is not newer"
assert not updater.newer("0.2.1", "not-a-version")

# -- the manifest, field by field -----------------------------------------
release = updater.read_manifest(manifest(), "0.2.0")
assert release is not None and release.version == "0.2.1"
assert release.sha256 == GOOD_SHA and release.size == 1234

assert updater.read_manifest(manifest(), "0.2.1") is None, \
    "the build already running is not an update"
assert updater.read_manifest(manifest(), "0.3.0") is None
assert updater.read_manifest("{", "0.2.0") is None, "malformed json is dropped, not raised"
assert updater.read_manifest("[]", "0.2.0") is None
assert updater.read_manifest(manifest(schema=2), "0.2.0") is None, \
    "a schema this app does not know is not guessed at"
assert updater.read_manifest(manifest(portable=None), "0.2.0") is None
assert updater.read_manifest(manifest(version="0.2.1", portable={}), "0.2.0") is None
assert updater.read_manifest(portable(url="http://example.com/x.zip"), "0.2.0") is None, \
    "the update is fetched over https or not at all"
assert updater.read_manifest(portable(url="https://evil.example/x.zip"), "0.2.0") is None, \
    "a download from anywhere but this repository is not an update"
assert updater.read_manifest(portable(sha256="abc"), "0.2.0") is None
assert updater.read_manifest(portable(sha256="z" * 64), "0.2.0") is None
assert updater.read_manifest(portable(size=0), "0.2.0") is None
assert updater.read_manifest(portable(size="12"), "0.2.0") is None
assert updater.read_manifest(portable(size=10 ** 12), "0.2.0") is None, \
    "a download that cannot be this app is refused before it is fetched"

# -- the download is the manifest's bytes or nothing ----------------------
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    payload = b"portable folder"
    src = root / "build.zip"
    src.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    cache = root / "updates"

    good = updater.Release("0.2.1", src.as_uri(), len(payload), digest)
    got = updater.download(good, cache / "build.zip")
    assert got.read_bytes() == payload
    assert not (cache / "build.zip.part").exists(), "the partial name never survives a success"

    try:
        updater.download(updater.Release("0.2.1", src.as_uri(), len(payload), "0" * 64),
                         cache / "bad.zip")
    except OSError as exc:
        assert "SHA-256" in str(exc), f"the refusal has to name the hash: {exc}"
    else:
        raise AssertionError("a download that does not match its hash must be refused")
    assert not (cache / "bad.zip").exists(), "a refused download leaves no file behind"
    assert not (cache / "bad.zip.part").exists()

    try:
        updater.download(updater.Release("0.2.1", src.as_uri(), len(payload) + 1, digest),
                         cache / "short.zip")
    except OSError:
        pass
    else:
        raise AssertionError("a truncated download must be refused")

    # -- staging -----------------------------------------------------------
    ok = root / "ok.zip"
    with zipfile.ZipFile(ok, "w") as archive:
        archive.writestr("DynamicFrameLimiter.exe", b"new build")
        archive.writestr("README.md", "notes")
    folder = updater.stage(updater.Release("0.2.1", "u", 1, digest), ok, cache)
    assert folder.name == "0.2.1", "the folder is named for what it holds"
    assert (folder / "DynamicFrameLimiter.exe").read_bytes() == b"new build"
    assert (folder / "README.md").read_text() == "notes"

    evil = root / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../escape.txt", b"x")
    try:
        updater.stage(updater.Release("0.2.1", "u", 1, digest), evil, cache)
    except OSError:
        pass
    else:
        raise AssertionError("a zip that writes outside its folder must be refused")
    assert not (root / "escape.txt").exists()

# -- the swap script ------------------------------------------------------
text = updater.install_script(Path(r"C:\Program Files\DFL"), Path(r"C:\Temp\stage"),
                              "DynamicFrameLimiter.exe", "0.2.1")
assert "Get-Process" in text and "WindowsPowerShell" in text, \
    "the wait is one PowerShell call: run detached with no console, find " \
    "hangs on the invalid stdin it inherits and tasklist writes nothing"
assert "find.exe" not in text and "tasklist" not in text, \
    "neither of those survives being started without a console"
assert "ping.exe" not in text and "timeout" not in text, \
    "no other console tool is trusted to behave without one"
assert "\r\r\n" not in text, \
    "one carriage return per line: cmd reads a stray CR as part of the line"
assert "%EXE%.old" in text and ":restore" in text, \
    "the old exe is kept until the copy has worked, or a failed copy leaves nothing to run"
assert 'start "" "%TARGET%\\%EXE%"' in text, "the new build is started after the swap"
assert '%SYS%\\xcopy.exe' in text, "the whole portable folder goes across, not just the exe"
assert "_PYI_PARENT_PROCESS_LEVEL" in text, \
    "the frozen build's private variables are cleared, or the new build reads " \
    "them, looks for the old app as its parent, and refuses to start"
assert 'for /d %%d in ("%UPDATES%\\*") do rmdir /S /Q "%%d"' in text, \
    "every version folder under updates goes, not just the one installed, or " \
    "about 30 MB stays behind for each release"
assert 'if /I not "%UPDATESNAME%"=="updates" goto keepstage' in text, \
    "the sweep runs only inside the updates folder"
assert 'del "%~f0"' not in text, \
    "a batch file that deletes itself stops being readable by cmd mid-run"
assert 'set "TARGET=C:\\Program Files\\DFL"' in text, "a path with spaces has to be quoted"
assert "-lt 240" in text, \
    "the wait caps itself rather than trusting the app to exit"
assert text.startswith("@echo off")

# -- and the whole check never raises -------------------------------------
updater.fetch_manifest = lambda current, timeout=None: None
assert updater.check_and_stage("0.2.0") is None, "nothing newer stages nothing"


def offline(current, timeout=None):
    raise OSError("no route to host")


updater.fetch_manifest = offline
assert updater.check_and_stage("0.2.0") is None, \
    "an updater that can crash a launch is worse than a version behind"

# -- the toggle -----------------------------------------------------------
with tempfile.TemporaryDirectory() as tmp:
    first = preferences.Preferences(Path(tmp) / "preferences.json")
    assert first.startup("auto_update") is True, \
        "a fresh install checks for updates on startup"
    first.set_startup("auto_update", False)
    again = preferences.Preferences(Path(tmp) / "preferences.json")
    assert again.startup("auto_update") is False, \
        "unticking it has to survive a launch"
    assert again.startup("start_cap") is True, "the other defaults are untouched"

print("updater ok")
