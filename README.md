# Dynamic Frame Limiter

[![Latest release](https://img.shields.io/github/v/release/Vyathaen/DynamicFrameLimiter?label=release)](https://github.com/Vyathaen/DynamicFrameLimiter/releases/latest)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078d4)](https://github.com/Vyathaen/DynamicFrameLimiter/releases/latest)
[![Licence](https://img.shields.io/badge/licence-free%2C%20source--available-8a2be2)](LICENSE)

A small Windows app that holds your frame rate at the highest your graphics card
can actually keep right now, instead of pinning one fixed number. It watches how
loaded the GPU is and moves the cap with the scene: letting the rate rise towards
your monitor's limit when there is room, and giving back only as much as it must
when the game gets heavier. Frames arriving on time is the point — smooth motion
without the input delay of a fully loaded GPU.

## Download

Two files on the **Releases** page, one app:

- **`DynamicFrameLimiter-0.2.0-Setup.exe`** — the installer, and the one to
  start with. It puts the app and the frame-capture tool in one folder, adds a
  Start menu entry, and uninstalls cleanly.
- **`DynamicFrameLimiter-0.2.0-win64.zip`** — the same folder, portable: unzip it
  anywhere and run the exe. For a USB stick, or a machine you do not install
  software on.

The app is free: nobody should be charging you for it, and a copy sold or bundled
anywhere else is not from here and is not supported. Every release publishes a
`SHA256SUMS.txt` beside the downloads; if a file does not match its line there, do
not run it. The release also carries `update.json` — the version, both download
addresses and their SHA-256 — which is what an updater reads.

Questions, test builds and bug reports live in the
[Vyathaen's Workshop Discord](https://discord.com/invite/g5HzuXYPAs).

DFL is free, with no ads and no paid tier, and nothing in it is held back behind
a payment. If it earned it, there is a [tip page on
Ko-fi](https://ko-fi.com/savitarmedia) — the same heart in the app's top right
corner goes there.

## What you need

- Windows 10 or 11, 64-bit.
- **An AMD Radeon** — the path this has actually been run on.
- Administrator rights for the app (Windows will ask).

**NVIDIA is experimental.** The NVAPI path is written and does the same job, but
it has never been run on NVIDIA hardware: untested, unsupported, no promises. If
you have a GeForce and want to try it, `dfl nvidia-probe` prints what your driver
offers, and **Report a bug** tells us whether it held.

## Install

1. Run `DynamicFrameLimiter-0.2.0-Setup.exe`.
2. Accept the administrator prompt. The installer needs it to write beside
   Program Files; the app needs it for the reasons under "What it does to
   Windows".
3. Leave **Launch Dynamic Frame Limiter** ticked, or start it from the Start
   menu.

It installs `DynamicFrameLimiter.exe` and `PresentMon-2.6.1-x64.exe` into the
same folder, so the two cannot be separated by accident.

## Portable install

1. Unzip the **whole** folder somewhere you will keep it, for example
   `C:\Games\DynamicFrameLimiter`.
2. Keep `DynamicFrameLimiter.exe` and `PresentMon-2.6.1-x64.exe` **in the same
   folder**. The exe looks for the PresentMon beside it first, and it cannot
   measure frames without it. Moving the exe out on its own is the one way to
   break it.
3. Run `DynamicFrameLimiter.exe`.

**The administrator prompt.** Windows asks for elevation every launch, installed
or not. The app needs it to talk to the graphics driver and to start the trace
that reads frame times, so it will not start if you decline. Accept the prompt.
It is not only the hotkey: without administrator the driver will not take the
frame limit and the frame trace cannot start, so the rest of the app would have
nothing to do. If the installer's last step says "Unable to execute file" with
"code 740", DFL is installed already: start it from the Start menu and accept
the prompt.

**SmartScreen.** Neither file is code-signed yet, so the first launch may show
"Windows protected your PC". Click **More info → Run anyway**. Some antivirus
products also flag `PresentMon-2.6.1-x64.exe` because it starts a Windows
tracing session to read frame times; allow it and keep the file, or the app will
report that frame capture is unavailable.

**Smart App Control.** Windows 11's Smart App Control blocks an unsigned app
outright — there is no **Run anyway** — and DFL cannot start until it is off:
Settings → Privacy & security → Windows Security → App & browser control →
Smart App Control. Turning it off is one-way; switching it back on needs a
Windows reset, so decide before you do it. A code-signed build would not need
this, and signing is not in place yet.

## What it does to Windows

DFL works through the driver rather than inside the game, and it is worth knowing
exactly what it touches:

- **One frame cap, written through the graphics driver.** On an AMD card that is
  a single value through ADLX's Radeon Chill interface; on an NVIDIA card the
  same value goes through NVAPI (experimental — see Compatibility). Nothing else
  in the driver is changed, and the settings it found are put back when you stop
  the cap or quit the app.
- **A frame-time trace while a run is going.** It starts
  `PresentMon-2.6.1-x64.exe` beside it, which opens a Windows ETW tracing session
  named `PresentMon` and reads one row per presented frame. The session is closed
  when the run ends.
- **The name of the window in front**, to know which game is being played and
  which profile applies to it.
- **No injection, no overlay, no hooks, and nothing written into a game's
  folder.** The app is not loaded into the game, so there is no DLL for an
  anti-cheat to find. Whether a given game's policy allows a driver-level cap is
  that game's answer, not something an app can promise for it.
- **One request, for updates.** On startup the app asks the release page whether
  a newer build exists, and when there is one it downloads it, checks its SHA-256
  and installs it as part of the next close. Nothing about you or your machine is
  sent. Untick **Update automatically** and it never asks at all; only the release
  script talks to anything else, and only on the machine that builds a release.
- **Administrator**, because writing the driver's settings and opening the
  tracing session are both administrator-only on Windows.

Everything it stores is in `%LOCALAPPDATA%\DynamicFrameLimiter`: your
preferences, what each game has learned, a snapshot of the driver settings taken
when a run starts, and any log you asked for.

## Using it

- **Start DFL** — press it, then switch to your game. The app waits a
  few seconds so you can get back into the game, then begins.

  With **Start the cap when the app opens** ticked — it is on by default — there
  is nothing to press: the cap begins at launch, and begins again by itself for
  the next game you open after closing one. The button is then only ever used to
  stop it, and a stop is respected until you press Start again.
- **Stop** — press it again, or use the hotkey. Your driver settings are put
  back the way they were when you started.
- **Display Hz** — your monitor's rate. The frame limit aims a few percent
  under it, and at the number itself on a 60 Hz screen, so a game locked at 60
  is not held under 60. A game that holds a rate of its own (a 60 FPS lock in
  the game) is left at that rate rather than limited under it. DFL reads vsync
  from the game and FreeSync from the driver: with vsync on and FreeSync off on
  a screen of 60 Hz or less it adds no frame limit at all, because the screen
  already holds the rate. With vsync off there it is free to run above 60, for a
  lower delay.
- **Frame Generation Compatibility** — off by default. Turn it on when your game
  generates frames (FSR or DLSS): the ceiling then halves while frames are being
  generated, because the cap limits the frames the game renders and the driver
  shows twice as many. With it off, the rate on screen is the rate the cap is
  compared with.
- **Hotkey** — `Home` by default, and it starts and stops the frame limit from
  inside the game. Click the Hotkey button and press the key you want to change
  it.
- **Profiles** — the power-saving background limit and Frame Generation
  Compatibility are per game. The panel rate is global: a game runs on the
  display it is played on. A game's own saved values always win over the global
  ones. Click **MANAGE PROFILES**, above the profiles card, and the log card
  becomes the profiles page. It has two lists: **LEARNED**, every app DFL has a
  profile for, and **IGNORED**, the apps you told it to leave alone. A change is
  saved as you make it, so there is no Save button; an ignored app's switches
  are frozen until you press **Stop ignoring**. Click the MANAGE PROFILES
  caption again to put the log back. Nothing opens in a second window.
- **Power-saving background limit** — an optional, independent frame limit for
  when the game is rendering behind another window. It is separate from DFL and
  either works without the other.
- **Record comparison** — measures the same game twice, once as you have it set up
  and once with DFL steering, and draws both as frame-time graphs.
  Each half starts when you press its own button, so whatever you change in
  between is yours to decide.

While the cap runs, AMD Anti-Lag is switched off by the driver, and turning
Anti-Lag back on stops the cap — the two features exclude each other.

## The tray

Closing the window hides it to the tray; the cap keeps running. Minimising can do
the same (see the Startup and tray options). Right-click the tray icon for
**Show window**, **Start/Stop DFL** and **Quit**; left-click it to bring
the window back.

**Quit** is the real exit. It restores your driver settings. Closing the window
is not quitting — that is what keeps the cap running while you play.

## Enable logging

Off by default. With it off, playing writes no log at all.

Tick **Enable logging** in the Adaptive control panel when you want a record
worth sending in with a problem report, or when you are tuning. While it is on,
each run writes:

- a **session log** — one line a second describing what the cap decided,
- a **frame trace** — every frame of the run, compressed,
- and a **crash log**, so a crash in the graphics driver leaves a traceback.

and a recorded comparison keeps the frames behind its numbers as well.

**The cost:** these are real writes — tens of megabytes in an hour of play for
the frame trace — plus a little extra CPU, because the figures they contain have
to be measured. Leave it off for ordinary play and turn it on only while you are
chasing something. It takes effect on the **next** run, not the one in progress.

Everything lands in `%LOCALAPPDATA%\DynamicFrameLimiter`. To send a report, tick
**Enable logging**, reproduce the problem, then press **Report a bug**: it writes
one zip holding the session log, the frame trace, both comparison halves, the
crash log, your preferences, the last lines of the window and a few facts about
your system. Attach that zip and nothing else is needed.

## Where your settings live

`%LOCALAPPDATA%\DynamicFrameLimiter` holds your preferences, what has been
learned per game, a snapshot of the driver settings taken when a run starts, and
any logs you asked for. Delete the folder to reset everything except the driver
settings themselves.

To uninstall: **Quit** from the tray menu first, so your driver settings are put
back. Then, if you used the installer, remove the app from Settings → Apps; if
you used the portable zip, delete the folder. Your settings in
`%LOCALAPPDATA%\DynamicFrameLimiter` are left alone either way — delete that
folder too if you want them gone.

## How the numbers are measured

Every figure in the panel, and every number behind a recorded comparison, comes
from frames rather than from an estimate:

- **Source** — Intel PresentMon 2.6.1, one row per presented frame, for every
  application on the machine. The loop keeps the rows of the process it is
  following and drops the rest.
- **The window** — one second of that process's frames. GPU busy is the mean of
  `MsGPUBusy` over those frames; on a card that does not report it, the driver's
  utilisation sample stands in.
- **The decision** — the cap moves in 2 FPS steps, at most once a second, inside
  a narrow band near the top of the card's busy range, and a tripwire refuses to
  raise it into a scene that has already started stuttering. The band starts at
  89–94% GPU busy and adjusts per title. A window the cap did not actually hold
  is not used as a measurement at all.
- **Latency** — `MsUntilDisplayed`, present to display, averaged over the same
  window.
- **A comparison** — two halves of the same run, each started by its own button,
  drawn against the display's own refresh rate, with the frames behind both
  kept.

Numbers are only comparable within one machine at one moment, which is why the
app records them rather than remembering them. If you report a result, name the
GPU and driver version, the game and its settings, the resolution, and how long
each half ran; that is enough for anyone to reproduce it.

## Compatibility

**What it needs**

| | |
|---|---|
| Windows | 10 or 11, 64-bit |
| GPU | AMD Radeon, through ADLX 1.0.3 — **supported** |
| GPU | NVIDIA, through NVAPI — **experimental, untested** |
| Capture | `PresentMon-2.6.1-x64.exe` beside the exe |
| Rights | Administrator |

**What it handles**

- Exclusive fullscreen, borderless and windowed games — the window in front is the
  one followed, and a windowed game rendering behind another is not.
- Frame generation: with **Frame Generation Compatibility** on, the ceiling
  halves while frames are being generated and goes back when they stop. It is
  off by default: the switch is the player saying the frames are generated.
- A game that holds a rate of its own (a 60 FPS lock) is left at that rate and
  never capped under it.
- Another tool writing a cap at the same time is noticed and repaired: a cap DFL
  did not set is not a measurement of the game.
- VRR: the app aims a few percent under the **Display Hz** you enter, which is
  what keeps frames on time on a variable-rate panel. A 60 Hz screen keeps its
  own rate: a limit three frames under it would repeat a frame.

**Known limits**

- The cap is a driver setting, so it belongs to the machine rather than to a
  game: only one cap can be in force, and DFL puts the driver back when it stops.
- A game that ignores the driver's cap (rare — usually a launcher or a wrapper)
  is reported in the log as a cap that is not in force instead of being believed.
- Anti-cheat: nothing is injected and no game folder is touched — see the
  section below for what that does and does not settle.
- PresentMon cannot start if another copy, or a killed capture, left its ETW
  session running. The app clears that when it can and says so when it cannot.

**Measured so far**

Every figure the app acts on is a real presented frame, and every run keeps the
evidence: a session log of one line a second and a per-frame trace.

| | |
|---|---|
| Card | AMD Radeon RX 7900 XTX, 144 Hz panel |
| Game | Wardogs — `WardogsClient-Win64-Shipping.exe`, Unreal Engine 5 |
| Runs | hundreds of one-second windows from 30 to 138 FPS, including the background cap and a game left running behind the desktop |
| Covered | exclusive fullscreen and windowed, a capped scene and a heavy one, a title that locks its own 60 left alone, and the cap re-aimed from inside a run |
| Measured | frame-time pacing and present-to-display latency, logged every second |

One card and one title so far — the loop is young, and it is measured rather
than guessed. The list grows one report at a time: **Report a bug** writes the
zip that adds the next row, with the game, GPU, driver version, resolution and
session log already in it.

## Anti-cheat

Nothing is loaded into the game. The cap is a single value written through the
graphics driver — the same setting the vendor's own control panel exposes — and
the measurement is a Windows ETW trace of presented frames, a system trace taken
from outside the process. No DLL injection, no API hooks, no overlay, no game
file opened for writing, no memory read, no synthetic input. Its one connection is
the update check, which is about this app rather than the game you are playing.

That is the mechanism, and it is why there is nothing inside the game for an
anti-cheat to find. Whether a given title permits a driver-level cap is still its own
answer, and no tool can promise that for a game it does not control. DFL is new,
so there is no track record to point at: start with a single-player game, and
do not use it in a competitive title you cannot afford to lose.

## If something is wrong

- **"frame capture unavailable"** — `PresentMon-2.6.1-x64.exe` is missing, was
  moved out of the folder, or was quarantined. Restore it beside the exe.
- **No game detected** — start the cap with the game window in front. A menu or a
  loading screen still counts as the game; the desktop does not.
- **The hotkey does nothing in game** — if the game runs at a higher privilege
  level than the app, Windows will not pass the key. Run the app as
  administrator.
- **The cap is a little below your monitor's rate** — that is intended: a few
  percent of headroom is what keeps frames on time. With **Frame Generation
  Compatibility** on, the ceiling halves again while frames are generated.
- **Frame rates look the same as before** — if the game is CPU-bound, no cap can
  raise it. The app only removes the delay a GPU-bound cap would add. A game
  that holds 60 FPS by itself says so in the log: there is nothing to steer
  there, and the cap is left above it.
- **The app closes a few seconds after it starts** — this is 0.3.0 with an
  update already downloaded. It quits to install that update, and the script
  that does the swap never finishes, so nothing is installed and the window
  goes away. Do the update by hand: unzip the 0.3.1 portable folder, copy its
  files over your old folder so `DynamicFrameLimiter.exe` and
  `PresentMon-2.6.1-x64.exe` are replaced, then delete
  `%LOCALAPPDATA%\DynamicFrameLimiter\updates`. The next start is 0.3.1, and
  updates from there install and restart by themselves.

## Licence

All rights reserved. The app is free to download and to run, including on
machines you look after for other people; you may not sell it, redistribute it,
or publish modified builds. The source is public so that what the app does can be
read, not so that it can be reused elsewhere. The full text ships as `LICENSE`.

## Third-party software

`PresentMon-2.6.1-x64.exe` is Intel's PresentMon, © 2017-2024 Intel Corporation,
distributed under the MIT licence. The full licence text ships in
`LICENSE-PresentMon.txt`. It is started by the app, only while frames are being
measured, and it is stopped again afterwards.

The AMD build bundles AMD's ADLX Python binding (`ADLX.pyd`) unmodified, in
object code form, under the ADLX SDK License Agreement. The NVIDIA build uses the
`nvapi64.dll` that the driver already installs and bundles none of it. Both
companies' names and logos are their trademarks; neither has endorsed this
program. `LICENSE` sets out the terms that binding is distributed under.
