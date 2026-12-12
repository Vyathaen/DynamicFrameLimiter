# Changelog

Every version, newest first. The notes on each GitHub release are an excerpt of
this file.

Each version is grouped **New**, **Improved**, **Under the hood**, in that order,
with a bullet of one or two sentences each. Write what the player gets, not how
it was measured: no frame rates, no watt figures, no game or machine names.

## 0.4.4

### New

- **NVIDIA support (experimental).** The frame limit now reaches NVIDIA cards.
  DFL writes it on the game's own settings page, and your own settings come back
  when you stop.

### Improved

- **More fps in heavy scenes.** The limit no longer steps down while it is doing
  its job. This had left some games stuck at a low rate for the rest of a run.
- **The limit recovers after a graphics reload.** After a settings change or a
  new area, the limit climbs back instead of staying at 60.
- **A stale limit is dropped at start.** If your card holds a low limit from an
  earlier run, DFL lets it go and starts from the screen's ceiling.

### Under the hood

- Updated AMD's frame-limit library to the current version.
- The portable exe shows its version number in Windows.

## 0.4.1

- **The frame limit no longer stays too low after a raise.** Sometimes DFL raised
  the limit, the game gained some frames but fewer than expected, and DFL put
  the limit back and kept it low for the rest of the run. It now counts the
  frames it did gain and keeps climbing.
- **The note about your driver matches your card.** When a game keeps its own
  frame limit, DFL tells you where that limit lives. On NVIDIA cards it named
  AMD Software. It now names NVIDIA Control Panel.

## 0.4.0

- **Vsync and FreeSync now decide what the frame limit is for.** DFL reads
  vsync from the game's own frames and FreeSync from the driver, and treats the
  three setups differently.
- **Vsync on, a 60 Hz screen, FreeSync off: DFL adds no frame limit.** The
  screen holds the rate itself, so a second limit at the same number is one cap
  too many. DFL writes its limit, then hands the driver back your own settings
  and stays out. It takes the limit up again when vsync goes off.
- **Vsync off on that screen: 60 is no ceiling.** Frames above 60 are not
  shown, but the newest one has the lowest delay, so the loop climbs above 60
  and stops just before the card is pinned.
- **FreeSync on: the vsync state stops mattering.** The limit is the same few
  percent under the refresh rate on every screen, 57 on a 60 Hz one, 138 on a
  144 Hz one. A game locked to 60 on a 144 Hz FreeSync screen is steered
  against the screen's rate, not the game's lock.
- **A run no longer ends itself when it hands the limit back.** The window that
  released the limit kept steering against a limit that was no longer in the
  driver, and the run stopped there - the button went back to **Start DFL** in
  the middle of the game. It now reports that window's frames and carries on.
- **Vsync off opens the frame limit band again.** The run had narrowed its top
  limit to the screen, so after vsync went off the limit stayed at 60 while the
  game ran at 160. The band now opens to the driver's maximum, and the limit is
  taken up from what the game delivers.
- **The vsync sentence uses the number of the window it appears in.** It said
  "stays at 57" in the window that wrote "frame limit -> 60".
- **The session log records why a run ended.** A run that stopped by itself left
  a plain stop line; it now writes the reason, and the panel's message is no
  longer the only copy.
- **One copy at a time.** Starting DFL again brings the window that is already
  open to the front instead of opening a second panel on the same driver
  setting. A command line still runs while the panel is open.
- **A saved Display Hz the screen does not have is dropped at start,** and a
  typed rate is clamped to the screen's own, so an old 144 is not used on a 60 Hz
  panel.
- **The installer's last step starts DFL through the shell,** so a Setup started
  without elevation asks for it instead of showing "Unable to execute file"
  (error 740).

## 0.3.4

- **The panel opens at once from the tray.** The window read what other
  threads sent once every half second, so a click on the tray icon waited for
  that tick before anything moved. A tray click now puts the panel on screen in
  about 80 ms. A hotkey press and every line a run reports use the same queue,
  so they arrive at once too.
- **The profile list is part of the panel.** The list opened a second window
  over everything. Click **MANAGE PROFILES**, above the profiles card, and the
  log card becomes the list of every saved profile. Click the same caption
  again and the log comes back. The page is no taller than the log it replaces,
  so the window keeps its size, and on a short screen it gives way line by
  line, as the log does.
- **The list is two lists.** **LEARNED** holds every app DFL has a profile for,
  saved or found by itself. **IGNORED** holds the apps you told it to leave
  alone. The two words sit in the card's caption row, so they cost the panel no
  height, and the list on screen is the one in colour. An ignored app is never
  mixed into the learned list.
- **A profile saves itself.** The profile form has no Save button: click a
  switch or leave the number's box and the change is written. An ignored app's
  switches are frozen, and **Stop ignoring** is the way back.
- **The profile form names its own switches.** They read **Background frame
  limit**, with the number it sets beside it, and **Frame generation
  compatibility**: the panel's words, each with a capital letter. The list under
  them shows whole rows only, so a short card never leaves a line of text half
  drawn at its bottom edge.
- **Frame Generation Compatibility is per game.** A profile carries the switch
  now, so a game that generates frames starts with the half ceiling and the next
  game starts as it was left.
- **Descriptions are hover hints.** The grey sentence beside a setting is gone:
  rest the pointer on the switch, the box or the button and it says the same
  words. Every control has one now, including the frame generation switch and all
  six start-up toggles. The panel is 56 px shorter for it at 96%. A hint opens
  after 200 ms, and each one is a short sentence that says what the control does.
- **Every word in the app says frame limit, not cap.** The reading is now
  **Active limit**, the switch is **Power-saving background limit**, the line
  beside Display Hz reads "frame limit 138 FPS", and the log and status line
  follow: "144 FPS, busy 40%, frame limit 138", "starting the frame limit",
  "the frame limit is not holding". The session log's own field names are
  unchanged, so older logs still read the same way.
- **A game's background cap no longer reaches the global one.** The panel is
  filled from the profile of the game in front, and closing the window wrote
  those values back into the global profile. Only a value the player changed in
  the panel is written now.
- **No panel rate per profile.** A game runs on the display it is played on, so
  the rate is one fact about the machine: it lives in the panel and in the global
  profile alone. An older profile that carried a rate loads without it.
- **The log keeps its place.** A new line put the log back at its first entry,
  so reading an older message was impossible while a run was writing. The box
  adds the line where it belongs, and still stops at 500.
- **Record comparison gives the cap back.** When DFL was running before Record
  comparison, closing the comparison starts it again; it used to leave it
  stopped.
- **The window no longer flashes white** when it is opened from the tray icon.

## 0.3.2

- **Frame generation is a switch, and it is off.** Watching for generated frames
  and halving the ceiling is now **Frame Generation Compatibility**, off by
  default. Off, the rate on screen is the rate the cap is compared with, which is
  what every build before 0.3.1 did. On, the loop halves the panel's ceiling while
  frames are being generated, as it did while this was being measured. With a
  real FSR capture, the half ceiling measured worse than no cap at all, so the
  behaviour is something the player asks for.
- **A cap that holds nothing is landed in one step.** A cap above the rate the
  game reaches holds nothing, so the walk down bought nothing either: two steps
  that moved neither the rate nor the load now land the cap just under the rate
  instead of walking there two FPS at a time.

## 0.3.1

The update 0.3.0 shipped could replace the files and then leave an error box
where the app should be. This version fixes that, and the reasons behind it.

- **The new build starts.** A frozen build inherits the private variables of the
  app it replaces, finds the new exe at the same path, and stops with "invalid
  originating onefile parent process". The update clears them, so the restarted
  app comes up instead of an error box.
- **The app closes only when the helper is really running.** The helper writes a
  handshake file as its first act, and the app waits for it; a helper that never
  starts leaves the app open with a message instead of closing into nothing.
- **The wait works without a console.** `find` hung forever on the stdin that a
  detached script inherits, and `tasklist` wrote nothing at all; one PowerShell
  wait replaces both, capped at four minutes.
- **A failed restart is visible.** The helper stays twelve seconds past the
  start and writes `running=True` or `running=False` into its log next to the
  step times, so a swap that did not come up can be read afterwards.
- **One carriage return per line.** A second conversion ended every line
  `\r\r\n`; cmd read the stray one as part of the line.
- **Nothing piles up.** The downloaded copy is removed once the swap has
  worked, and every version folder under `updates\` goes with it.

## 0.3.0

- **Updates itself.** At startup the app asks the release page whether a newer
  build exists, downloads the portable folder when there is one, and refuses it
  unless its SHA-256 matches the manifest. A staged update installs as part of
  the next close - the old exe stays on disk until the copy has succeeded, so a
  failed swap leaves something to run - and an update that arrives mid-run waits
  for that close instead of dropping the cap under a player. The new **Update
  automatically** toggle, beside the other startup toggles, turns it off; with it
  off the app makes no network request at all.
- **Says what is supported.** The page and the requirements now state that the
  AMD path is the one that has been run on hardware, and that NVIDIA is
  experimental and untested rather than an equal. Anti-cheat has a section of its
  own that separates what the app does to a game (nothing) from what any given
  title allows, and the test record is reported as the measurement programme it
  is instead of one row of apology.

## 0.2.0

First public release, as **Dynamic Frame Limiter** (it was Adaptive Frame Limiter
while it was being built).

- **A frame cap that follows the scene**, through the graphics driver rather
  than a hook: the rate is steered from per-frame GPU busy time, so it moves with
  the scene instead of sitting at one number, and changing it does not hitch the
  game.
- **Runs without being asked**: the cap begins when the app opens and begins
  again by itself for the next game opened after one closes, so closing a game
  and launching another never needs the button. Stop is the one click that
  means stop.
- **A panel ceiling**: the cap aims a few percent under your monitor's refresh
  rate, so no frames are spent on pictures the panel cannot show. Frame
  generation halves that ceiling again.
- **Per-game profiles** for the panel rate and the power-saving background cap;
  a game's own values always win over the global ones.
- **A system-wide hotkey** (Home by default) that starts and stops the cap from
  inside the game, rebound by pressing the key you want.
- **Record comparison**: the same game measured twice, without the cap and with
  it, drawn as frame-time graphs with the numbers beside them, and savable as a
  PNG or to the clipboard.
- **Tray behaviour**: close or minimise to the tray, with the cap still running;
  Quit restores your driver settings.
- **Enable logging**, off by default, with the disk cost stated next to it.
  Each logged second also carries its input-to-photon latency against its frame
  interval, so a cap that quietly leaves a second frame in flight shows up in the
  log rather than in the feel of the game. The same ratio at the second's 90th
  percentile sits beside it: a steady queue and a scene that spiked read alike on
  a median and nothing alike on the tail.
- **Report a bug**, which writes one zip of the session log, frame trace,
  comparison halves, crash log, preferences and system facts to attach to a
  report.
- **Support and Discord links** in the window: a tip page, and the Discord
  where reports and test builds live.
- **A new look**: near-black cards on black, monospaced numerals and section
  captions, and one accent for what is live - crimson on a Radeon, green on a
  GeForce - so the panel reads as an instrument rather than a form.
- The Anti-Lag warning is only drawn on a Radeon, and `--self-test` draws its
  comparison graphs against the refresh rate of the display it runs on.
- **The startup card fills its column**: its ten toggles reach two rows short
  of the profiles card beside it, and the difference was blank space under the
  last one. A hairline and a line - "the cap keeps running while the window is in
  the tray" - now sit on the card's bottom edge, in the same grammar as the
  other column's hint. The panel is not a pixel taller for it.
- **The profiles hint breaks where the sentence does**: the line about per-game
  values used to wrap between the semicolon and "a", leaving a bare article at
  the end of the first line at 96% and 125%. The break is now part of the text,
  on the same two lines as before, so the panel is no taller anywhere.
- **The header names the card in charge, and the one that is only present**:
  a second, muted line under the adapter's name reads "NVIDIA GeForce RTX 4060
  is here and unused" when the cap is on a Radeon - and the other way round when
  an integrated Radeon has given way to a GeForce - with the same fact in the
  log beside the reason, so a hybrid laptop no longer looks like it is limiting
  a card nobody can see. A machine with one card gets no second line and the
  header keeps its height.
- **The panel follows the window to a monitor at another scale**: with
  per-monitor awareness Windows no longer stretches the window when it is
  dragged between displays, so the fonts, the wrap widths and the window's own
  size are recomputed when the scale changes - and the panel fits the monitor it
  has landed on, giving up the paragraph on a short one and taking it back on a
  roomy one. At 200% on 1080p even one log line is too many, so the whole log
  card goes - caption, padding and all - rather than the cards under it being
  clipped; the lines are still kept in the run's record and come back with the
  card when the screen has room again. A screen shorter still closes the gaps
  between the sections to 2 px rather than cutting the status line. The room is
  measured with the title bar that monitor actually draws, not the system
  one's. Hints built after the wrap widths were
  noted used to keep the old display's wrap for good, which made the panel
  taller than it needed to be after a move.
- **A run says when it could not read the game's display**: if the game's own
  window cannot be asked - it has not mapped one, or Windows will not name its
  monitor - the ceiling falls back to the Display Hz box or the primary panel,
  and a cap set for the wrong screen looks exactly like a cap that works. The
  start notes now say so and name the rate and the source: "could not read the
  game's own display: the ceiling falls back to 144 Hz, the rate in the Display
  Hz box - right only if the game is on that screen". The start notes were also
  being overwritten with the driver's two sentences just before the window read
  them, so the existing "the game is on a 60 Hz display" note never showed; both
  now reach the log.
- **The rate follows the game's display everywhere**: the terminal commands and
  the record-comparison graphs called the game's display rate too, instead of
  the primary panel's. `--hz` still wins where it is given, and both now say
  which display the ceiling came from.
- **A minimized game still answers its own panel**: starting a run while the
  game was minimized read no display at all (a minimized window is parked at
  -32000 with a stub rectangle), so the cap quietly kept the desktop panel's
  rate instead of the one the game is shown on. The window's restored rectangle
  now answers both which window is the game and which display it belongs to.
- **Its own icon**: the window, the taskbar button, Alt-Tab and the notification
  area all wear the app's gothic clock face now, taken from the artwork and cut
  to a rounded square with the painted checkerboard dropped. The window sets the
  256 px image for the large handle, so it stays sharp above 100% scaling.
- **High-refresh panels are no longer capped at 300**: the NVIDIA path and the
  loop's own default ceiling both stopped at 300 FPS, so a 480 Hz panel could
  never be filled. Both now reach the driver's own maximum - NVAPI accepts 1000 -
  and the panel's ceiling, not a number in the app, is what bounds the cap.
  Radeon and 144 Hz machines get exactly the numbers they had.
- **A run opens at a figure it can hold**: the 1000 the loop carries as its
  driver-wide ceiling is a bound, not a starting cap, and three entry points
  were using it as one - `dfl watch` with nothing measured, the window before
  its first cap, and the loop when no frame rate could be read. A run now opens
  at the rate just measured, then at the cap already in force, and otherwise at
  the panel's ceiling, with the driver's own maximum as the floor of last
  resort, so a 144 Hz Radeon still opens exactly where it did. The terminal
  command also narrows its band to the driver's maximum now, instead of asking
  Chill for a cap above 300.
- **The discrete card is preferred on a hybrid laptop**: with a Radeon iGPU and
  a GeForce in the same machine, the cap now goes to the NVIDIA driver instead of
  the integrated Radeon, instead of looking connected while limiting the wrong
  adapter. The log names the adapter it chose and why.
- **The ceiling follows the game's display**: the refresh rate is read from the
  monitor the game's own window is on, so a game on a second panel at another
  rate is capped for the screen it is really shown on. The Display Hz box stays
  as the fallback whenever no game window can be found.
- **Crisp text at 125% and 150%**: the window is DPI-aware - declared in the
  exe's manifest, and set at startup for a checkout run - so Windows no longer
  stretches a 96-DPI drawing. The panel also switches to a compact layout when
  the scaled content would not fit the desktop: the onboarding paragraph and two
  log lines give way, never a control, so it still opens at 976 px on a 1080p
  laptop at 150%.
- **PresentMon 2.6.1** (Intel, MIT) ships in the zip and is used from beside the
  exe, so frame capture works without installing anything else.
- **A background cap no longer fights the foreground**: the foreground read has
  to name the same other application on two windows before the 30 FPS cap drops,
  while a single window naming the game hands the adaptive cap back at once, and
  a cap that was handed back stays handed back for ten seconds. A foreground
  read that fails - nothing in front, or a name that cannot be resolved - is
  neither the game nor another application: it keeps the cap as it is instead of
  counting toward the drop. It is that hold,
  not a second confirmation, that stops a read alternating between a browser and
  the game from writing 30 and 138 on alternate seconds for four minutes
  (2026-12-06). When the driver accepts the background cap and does not
  apply it, the adaptive cap is handed back; after three such episodes the
  feature is left off for the rest of the run rather than rewritten every other
  second.
- **A cap the driver accepts and does not apply is said out loud, once**: a game
  presenting above its cap for eight seconds is no longer explained as a menu and
  left alone. The number is written once more and the log says it was not in
  force, naming how long it has lasted and, when the frames show it, that nothing
  was waiting inside Present - frames that spend under a millisecond there while
  the game runs at twice the cap say so after four seconds instead (2026-12-06:
  0.05 ms in Present against 5.25 ms when the cap was biting). A stale cap is
  also re-seeded from the measured rate once per quiet period rather than on
  every window, so a write that does not take is not repeated 209 times in ten
  minutes.
- **A run stops when its game has been closed for three minutes**, handing the
  cap back to the panel's ceiling and ending the loop, while a replacement game
  still takes the run over inside the wait. The loop used to wait out the rest
  of the session, logging 7,192 empty windows over three hours.
- **The app's own window is recognised under its current name**: the check for
  its own process still listed only the two older names, so the window could be
  adopted as the game to follow.
- **A panel rate left in the box no longer becomes the run's ceiling**: the
  ceiling was only ever lowered, so a Display Hz box still holding 60 cut the
  top to 57 FPS and the game's own 144 Hz display could not raise it back - a
  whole session ran unable to pass 57 while its log said 144. The display the
  game is on now sets the top outright (2026-12-07).
- **Lowering Display Hz lowers the cap in force**, including while the game is
  behind another window: the number the game got back on returning to the front
  was the one taken before the edit.
- **Stop, pressed during the lead-in before a run starts, now stops**: the
  button already said "Stop adaptive cap", but the click was read as a fresh
  start and pushed the lead-in out again.
- **A cap the driver drops again is written again**: one rewrite per episode
  assumed it would be lost once, so a game that lost it twenty seconds later ran
  free for the rest of the session with only the first sentence in the log. The
  rewrite is now retried at most every thirty seconds while the cap is ignored,
  and an episode that ends starts the count again.
- **The window opens where it was left**, not at the top left of the desktop,
  and a saved place that is no longer on a screen (a monitor unplugged since) is
  dropped rather than opening an invisible panel.
- **The log keeps a session's worth of lines and scrolls**: it kept six and
  rebuilt them every time, so a taller window still showed the last two entries
  and dragging back was undone by the next line. The buffer now holds 500, a
  scrollbar sits beside it, and a note arriving while you are reading an older
  entry no longer jumps you to the bottom.
- **A capture that goes quiet is now restarted instead of believed**: a
  PresentMon session that stops delivering frames while the followed game is
  alive and in front looked exactly like a game that had quit, so the loop
  stacked empty windows and then handed the cap back and stopped (2026-12-07,
  wwm: 118 windows over 187 s, no frames, while the game was in front). Eight
  empty windows in a row with the game in front replace the session, and the
  log says so.
- **Starting in the tray no longer flashes the panel on screen**: the window
  was withdrawn at the end of the build, after measuring the layout had already
  mapped it, so it appeared for a frame and vanished. It is hidden first now,
  before the driver is even opened, and is shown again only if the tray refuses
  to take it.
- **A game that holds its own rate is left alone**: a title locked to 60 FPS by
  design (Elden Ring) opened at 55, because the run placed the cap at 91.5% of
  the rate it measured and then probed above the lock for the rest of the
  session - five frames short of the game's own limit, with a cap write every
  few seconds. A window that measured the GPU idle no longer places the cap in
  the band: the run opens at the ceiling, where the cap holds nothing, and the
  log says the game is holding the rate by itself. The rate is never learned as
  a ceiling, so a cutscene locked to 60 cannot leave the rest of the game capped
  when it ends.
- **Every profile in one place, editable before its game is started**: the
  panel's profile box is about the game in front and nothing else, so a profile
  could only be read while that game was running. **manage profiles** in the
  Profiles caption opens a list of every profile, each row naming what it sets,
  and the values are edited there with no game needed. Saving replaces that
  game's entry rather than merging into it, so a value set back to the global
  one is dropped instead of staying behind.
- **An app the loop followed by accident can be ignored**: every executable the
  cap follows gets learned figures of its own, which is how a launcher, a video
  player, or whatever was in front when Start was pressed ends up in the list.
  **Ignore this app** drops its saved profile and its learned figures and
  remembers the decision, so the next run does not write the app back in. An
  ignored app is still capped - only what is written down about it stops.
- **The status line wraps instead of running off the panel**: the lines that
  reach it are the ones worth reading - a PresentMon failure names its own
  remedy in the same sentence - and the label had no wrap width, so the part
  that ran past the window edge was the part that said what to do. It wraps to
  the footer's width on every resize now, and the footer is packed ahead of the
  log so a second line is never taken from it.
- **The log's scrollbar belongs to the log**: it was a classic Tk bar, painted in
  Windows' colours with arrow buttons brighter than anything else in the window.
  It is the theme's clam bar now - the log's own trough, and a thumb the colour
  of the card's border. A bar with nothing to scroll is disabled by Tk, and clam
  draws a disabled thumb in its own light grey, so the bar turned white as soon
  as the log's lines fitted and went back to the theme as soon as they did not;
  every state of it is named now.
- **The button says Stop while a start waits for a game**: started at launch with
  no game in front, the run is over but the cap is not - it is held at the
  ceiling and another attempt is booked - and the button still offered "Start
  adaptive cap", so a click began a second attempt instead of ending the wait.
  It now reads "Stop adaptive cap" for the whole wait, and pressing it cancels
  the retry and gives your driver settings back.
- **Frame generation is detected from the frames themselves**: DLSS 3, FSR 3 and
  the drivers' own interpolation present one frame and show two, so the capture
  sees twice as many display changes as presents. The ceiling then follows half
  the panel's rate by itself - 69 FPS on a 144 Hz panel, exactly the figure the
  Display Hz box used to be halved to by hand - and goes back to the panel's
  rate when the doubling stops.
- The app is unsigned; Windows SmartScreen will warn on first launch.
