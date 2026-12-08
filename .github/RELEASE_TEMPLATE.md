# Release notes template

Copy this into the release body on GitHub, replace the `<...>` placeholders, and
paste the version's section of `CHANGELOG.md` under **What's new**. The order
matters: the first three paragraphs are the questions somebody asks before they
will run an unsigned app that asks for administrator rights, and burying them
below a feature list is how a download gets abandoned.

```markdown
This build isn't code-signed yet, so the first run will probably show
SmartScreen's "Windows protected your PC". Click **More info**, then
**Run anyway**. Updates never show it.

Smart App Control (Windows 11) blocks unsigned apps outright, with no Run anyway.

To check the download arrived whole, compare its SHA-256 with the line for it
below (PowerShell: `Get-FileHash <file>`). These notes aren't signed, so that
doesn't prove who built it. The source: <repo>/tree/v<version>.

## Downloads

| File | What it is | Size | SHA-256 |
|---|---|---|---|
| `DynamicFrameLimiter-<version>-Setup.exe` | Installer; the one to start with | <bytes> | `<sha256>` |
| `DynamicFrameLimiter-<version>-win64.zip` | The same folder, portable | <bytes> | `<sha256>` |
| `update.json` | Version, both addresses and their hashes, for an updater | <bytes> | `<sha256>` |

Unzip the portable file as a whole folder: `DynamicFrameLimiter.exe` and
`PresentMon-2.6.1-x64.exe` cannot be separated. `SHA256SUMS.txt` is inside the
zip, so `sha256sum -c` works on an unzipped copy.

## What's new

<excerpt of this version's section from CHANGELOG.md - the feature list, then
Fixed, then Changed>

## What you need

Windows 10 or 11, 64-bit; an AMD Radeon or NVIDIA card; administrator rights,
because writing the driver's cap and opening the frame trace both need them.
Nothing is injected into a game and no game folder is touched.

Tested on <GPU>, <driver version>, <display Hz>, in <games>. If you try it in
something else, **Report a bug** from the app and that becomes a row in the
README's tested table.
```

## Before you publish

1. `python release.py --zip --installer` on a clean checkout, and confirm the
   three hashes in its output are the ones pasted above.
2. Tag the same commit `v<version>` and push the tag. The tag and
   `dfl/__init__.py` must agree; the tag-built workflow checks that they do, and
   the notes claim the binary came from that tag.
3. Run the Setup once before offering it — installing, launching and
   uninstalling from a folder that is not `release/` — so the first person to
   find a problem with it is not a stranger.
4. Attach the three assets, never the `release/` folder or the zip's contents
   separately.
