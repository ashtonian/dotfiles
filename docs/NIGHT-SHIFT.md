# Night Shift all day

## Overview

Feature `macos.night-shift` (base profile, every Mac) keeps Night Shift on
around the clock at one colour temperature, setting `night_shift.kelvin`
(3500 K by default).

macOS has no "always on" choice for Night Shift. The nearest is a custom
schedule from 00:00 to 23:59, and that still turns Night Shift off for the
minute between the two times. A schedule whose two times are equal does not
help: the display daemon reads it as an empty window and turns Night Shift
off. The feature therefore holds two things:

- **The all-day schedule.** Mode custom, 00:00 to 23:59, at the set
  temperature. The display daemon keeps these in its own preferences, so they
  hold through restarts. On its own, this leaves the display neutral for the
  minute after 23:59, with a fade on each side of it (below).
- **The forced-on state.** An override the daemon keeps beside the schedule,
  set with the option that ties it to no scheduled change. While it holds, the daemon arms no
  scheduled change, so nothing happens at 23:59. The daemon drops it after
  the display has been off for 30 minutes, the next time it re-evaluates, and
  the schedule takes over again. The feature's LaunchAgent forces it back at
  login and at 23:50, before the fade is due. launchd runs the 23:50 job at
  wake when the Mac slept through it.

Each sync's `dotfiles apply` runs the feature's check. When the helper is
missing, was built from other sources, or the temperature, schedule or mode
differ, the apply hook builds the helper, sets them, and forces Night Shift on.
The first apply on a Mac records the settings it found, and turning the
feature off puts them back. The temperature can be read and set only while a
display that supports Night Shift is attached; without one the check reports
the feature pending and apply leaves the temperature for the first run after
one is attached (Operations).

### How the display daemon behaves

`corebrightnessd` owns Night Shift. The helper talks to it through
CoreBrightness's `CBBlueLightClient` and `BrightnessSystemClient`, the private
classes System Settings uses. What the feature relies on was read from
`-[NightModeControl …]` in CoreBrightness on macOS 27.2.1 (`dyld_info
-disassemble`) and checked against the daemon:

- **The status.** `BrightnessSystemClient copyPropertyForKey:@"CBBlueReductionStatus"`
  returns the mode (`BlueReductionMode`: 0 off, 1 sunset to sunrise, 2
  custom), whether Night Shift is on now (`BlueReductionEnabled`), the custom
  schedule (`BlueLightReductionSchedule`: `NightStart…` is the start,
  `DayStart…` the end) and the override (`BlueLightReductionAlgoOverride`).
- **The override.** 0: none, the schedule decides. 1 or 2: forced off or on,
  with no expiry. 3 or 4: off or on until the next scheduled change.
  `setEnabled:withOption:` with option 1 sets 1 or 2; with option 0 it sets 3
  or 4, and plain `setEnabled:` passes option 0. The Control Center switch
  ("until tomorrow") is presumably that call.
- **Forced on arms nothing.** In state 2 the daemon cancels its schedule and
  transition timers and sets the full factor. Checked: with the override at 2,
  a schedule ending two minutes later passed its end with Night Shift still on.
- **Fades.** A custom schedule fades over 120 seconds; sunset to sunrise fades
  over 30 minutes. The fade out starts that long before the end time. With
  00:00 to 23:59 and no override, the display warms down from 23:57, is
  neutral from 23:59 to 00:00, and is warm again by 00:02.
- **When the daemon drops forced on.** When the display turns off while the
  override is 1 or 2, the daemon notes the time and arms a check. At its next
  re-evaluation, if more than 30 minutes (1800 s) have passed, it sets the
  override to 0. The override and that time are stored with the status, so a
  restart after a long sleep drops it too. The armed check does not show in
  the status, and a forced-on request itself triggers a re-evaluation, so the
  first request after a long display sleep can be the one that drops it. The
  helper therefore always asks twice, even when the override already reads 2,
  then waits for the status to read 2, for up to three rounds. It sends its
  changes and reads the status over one client connection, so a read comes
  after the changes before it.
  Checked: with no override, a schedule with a one-minute gap turned Night
  Shift off at the gap's first second and on again a minute later.
- **The mode clears the override.** `setMode:` sets the override to 0 only
  when the mode changes. Setting the schedule or the temperature leaves it
  alone.
- **The temperature.** The System Settings slider is a strength from 0 to 1.
  The daemon maps 0 to 0.5 onto 6000 K to 4100 K and 0.5 to 1 onto 4100 K to
  2700 K (`getCCTRange:` reports 2700, 6000 and 4100), so 3500 K is strength
  0.714. `setCCT:commit:` stores a temperature; `getCCT:` reads it back.
- **The temperature needs a display.** `getCCT:` reads the daemon property
  `BlueLightReductionCCTTargetKey` (`BlueLightReductionCCTTargetValue` in it),
  and `getCCTRange:` falls back to `BlueLightReductionCCTRange`. While no
  display that supports Night Shift is attached, the daemon answers neither and
  both calls return NO, though the status still reads available and the
  schedule, mode and override still take. Checked on macOS 27.2.1: a Mac mini
  whose monitor was not attached, so its only display was virtual (vendor
  `756e6b6e`, `unkn`; product `76697274`, `virt`), answered neither, with the
  display awake too; a MacBook Pro and a Mac Studio answered 3500 and
  2700, 4100, 6000.

The preferences live in the root-owned
`/var/root/Library/Preferences/com.apple.CoreBrightness.plist`, keyed by the
user's `GeneratedUID`. Nothing here reads or writes that file: the daemon does,
for the user who asks.

## Config

| Setting | Environment | Type | Default | Description |
| --- | --- | --- | --- | --- |
| `night_shift.kelvin` | `DOTFILES_NIGHT_SHIFT_KELVIN` | Whole kelvin | `3500` | The temperature Night Shift holds all day. It must fall within the range the Mac's display daemon reports, 2700 K to 6000 K on macOS 27, checked whenever a display that supports Night Shift is attached; lower is warmer. Set it per Mac in `machine.toml`, or in a profile |
| — | `NIGHT_SHIFT_DIR` | Directory path | `~/.local/libexec/night-shift` | Where `dotfiles-night-shift` builds the helper and keeps its source hash. The LaunchAgent runs the helper from the default path |
| — | `NIGHT_SHIFT_STATE_DIR` | Directory path | `~/.local/state/night-shift` | Where the first apply records the settings it found (`previous.plist`), for the teardown |
| — | `NIGHT_SHIFT_CC` | Command | `xcrun clang` | The compiler `dotfiles-night-shift install` runs. Tests point it at a stub that builds a helper which never touches the display daemon |

The all-day schedule (00:00 to 23:59) and the LaunchAgent's 23:50 run are fixed:
they are what "all day" means to the daemon, and the run must come before the
fade at 23:57. They change together, in `night-shift.m` and the plist.

Example, a warmer Mac:

```toml
# ~/.config/dotfiles/machine.toml
[settings]
"night_shift.kelvin" = 3000
```

## External Dependencies

- **CoreBrightness** (`/System/Library/PrivateFrameworks/CoreBrightness.framework`),
  a private framework, and `corebrightnessd`. The helper loads the framework at
  run time and checks for each class and method first, so a macOS release that
  changes them fails with `this macOS release changed it`, never a crash.
- **The Command Line Tools**, for `xcrun clang` to build the helper. Homebrew
  needs them, so every Mac with dotfiles has them. Without them the build stops
  with exit status 69 rather than letting `xcrun` open their installer.
- **launchd**, for the LaunchAgent.

No network, no root and no privacy grant: Night Shift is the user's own setting.

## API/Interfaces

`dotfiles-night-shift` (on PATH through the feature):

```sh
dotfiles-night-shift status          # what the display daemon holds now
dotfiles-night-shift check [--json]  # exit 1 unless the helper is current and Night Shift is on all day at the setting
dotfiles-night-shift apply           # build if needed, set temperature and schedule, force on (the apply hook)
dotfiles-night-shift install         # build the helper when its source or flags changed
```

Exit statuses: 0 ok, or `check` found the temperature waiting for a display
(pending); 1 `check` found something to fix (`--json` exits 0 and says so); 64
usage, or a temperature that is not a whole number or is outside the Mac's
range; 69 no Command Line Tools, no helper, or CoreBrightness
changed; 70 the build failed or the daemon refused a change.

The helper, `~/.local/libexec/night-shift/night-shift`:

| Command | Does |
| --- | --- |
| `status` | Prints support, availability, whether it is on now, temperature and range, mode, schedule and override |
| `check --kelvin K` | One feature-check JSON object: `ok`, `drift` (what differs), `pending` (the schedule and mode hold, and the temperature waits for a display that supports Night Shift) or `error`. A Mac without Night Shift is `ok`. The override is not checked: the daemon drops it after every long display sleep, and `hold` puts it back |
| `apply --kelvin K [--record FILE]` | Records the current mode and schedule to FILE if it does not exist, and the temperature the first time it can read one. Sets the temperature while a display that supports Night Shift is attached, then does what `hold` does. Prints each change, and a line when the temperature waits for a display |
| `hold` | Sets the all-day schedule and custom mode if they differ, then forces Night Shift on (always, twice) and confirms it. Prints each change with a timestamp, and nothing when nothing changed |
| `restore FILE` | Puts back a recorded temperature, schedule and mode, and clears the override. A record with no temperature (no apply could read one) puts back the rest. Without a display that supports Night Shift, a recorded temperature cannot go back: it puts back the rest and exits 75, and the teardown keeps the record for the next try |

Hooks: `hooks/check` runs `check --json`, `hooks/apply` runs `apply`, and
`hooks/teardown` runs the built helper's `restore` with the record, then
removes `~/.local/libexec/night-shift` and `~/.local/state/night-shift`.

## Build/Run/Test

The feature builds the helper itself; by hand:

```sh
dotfiles-night-shift install     # prints "built …" when it compiled
dotfiles-night-shift status
```

The source hash covers `features/macos.night-shift/night-shift.m` and the
compiler flags; a change to either rebuilds on the next apply. Tests:

```sh
python3 -B -m unittest tests.test_dotfiles.NightShift -v
```

They stub the compiler, so no test changes this Mac's Night Shift. One test
builds the real helper and runs a check with a temperature of 1 K. With a
display that supports Night Shift that check stops at the range; without one
there is no range to hold 1 K against, and it reports the temperature pending
or the schedule's drift. Either way it changes nothing, but it proves the build
and the CoreBrightness calls on that macOS release.

## Operations

- **Health.** `dotfiles doctor` runs the check. `dotfiles-night-shift status`
  should show `on now yes`, `mode custom`, `schedule 00:00-23:59`, the
  temperature, and usually `override forced on`. `override none` after the
  Mac's display has been asleep is expected; the schedule keeps Night Shift on
  until the next `hold`.
- **Logs.** `~/Library/Logs/night-shift/hold.log` gets one timestamped line per
  change `hold` made, typically `override none (the schedule decides) -> forced on`
  after a long sleep. `hold.err` gets failures. `disk-hygiene` caps both at
  1 MiB, as it does every dotfiles LaunchAgent's logs.
- **Macs without a Night Shift display.** A Mac whose CoreBrightness reports
  no support gets a check of `ok` and nothing else. One that supports it but
  has no display that supports Night Shift attached (a virtual display only,
  or none) reports no temperature. Its check is `pending` (`dotfiles doctor`
  prints `waiting macos.night-shift: …`) once the schedule and mode hold;
  apply sets those and forces Night Shift on, and leaves the temperature.
  The first sync after a capable display is attached (every 4 hours, or
  `dotfiles apply`) reads the temperature, records it if no earlier apply
  could, and sets it. If the daemon refuses the forced-on state, `hold` leaves
  it without an error when the status reads unavailable, and the next run
  after a display is attached forces it on. A teardown without such a display
  puts back the schedule and mode and keeps the record until a run that can
  put back the temperature.
- **Files.** The helper and its source hash, and one record of the previous
  settings. Nothing else grows.
- **Turning it off for a while.** The Control Center switch turns Night Shift
  off until the next `hold` (23:50, or the next login), which forces it on. To keep it off, turn
  the feature off for that Mac (`[features] disable = ["macos.night-shift"]`
  in `machine.toml`). The next apply then puts back the settings it found
  before its first run.
- **Changing the temperature.** Moving the System Settings slider lasts until
  the next apply (every sync); set `night_shift.kelvin` instead.

## Troubleshooting

- **The display goes neutral around midnight.** Run `dotfiles-night-shift status`.
  `override none` at that time means the 23:50 run did not force it on: check
  `launchctl print gui/$(id -u)/com.ashtonian.night-shift` (loaded, last exit 0)
  and `hold.err`. A Mac that slept through 23:50 and woke between 23:57 and
  00:02 gets the job at wake, seconds after the fade began.
- **`doctor` shows `waiting com.ashtonian.night-shift`.** The helper is not
  built yet. Run `dotfiles-night-shift apply` to see why, usually the Command
  Line Tools (exit 69: run `xcode-select --install` at the screen).
- **Check reports `error: … this macOS release changed it`.** Apple renamed or
  removed a CoreBrightness class or method the helper uses. Find the
  replacement with the method list (`class_copyMethodList` on
  `CBBlueLightClient`), update `night-shift.m`, and re-check the behaviour above.
- **`hold.err`: `the override is … after 3 attempts`.** The daemon kept
  dropping the forced-on state. Run `dotfiles-night-shift status`, then
  `~/.local/libexec/night-shift/night-shift hold` by hand. If it still fails, the
  daemon's override handling changed; re-read the behaviour above against the
  release.
- **`doctor` shows `waiting macos.night-shift: 3500 K waits for a display …`.**
  No display that supports Night Shift is attached: the monitor is off,
  unplugged or on another input, and macOS shows a virtual display or none.
  `dotfiles-night-shift status` prints `temperature  none: …`;
  `system_profiler SPDisplaysDataType -json` lists the displays, a virtual one
  with vendor `756e6b6e` and product `76697274`. Attach or wake the monitor;
  the next sync or `dotfiles apply` sets the temperature.
- **Check reports `drift` on every sync.** Something else is setting Night
  Shift: another tool, a configuration profile, or someone using System
  Settings. The detail names what differs.
- **Check reports `error: … outside this Mac's Night Shift range`.** The
  setting is outside the daemon's range; set it within the range the message
  gives.

## Security

The helper runs as the user, changes only that user's Night Shift settings
through the daemon's own client API, and opens no network connection. It is
compiled on each Mac from the reviewed source in this repository, needs no
entitlement or privacy grant, and is not on PATH. The feature reads no secrets.

## Code Map

| Path | Role |
| --- | --- |
| `features/macos.night-shift/feature.toml` | The feature: setting, hooks, check, LaunchAgent, the PATH link |
| `features/macos.night-shift/night-shift.m` | The helper: CoreBrightness calls, status, check, apply, hold, restore |
| `features/macos.night-shift/bin/dotfiles-night-shift` | Builds the helper when its source changes; check and apply for the hooks; status |
| `features/macos.night-shift/hooks/` | `check`, `apply`, and the standalone `teardown` |
| `features/macos.night-shift/launchagents/com.ashtonian.night-shift.plist` | `hold` at load and daily at 23:50 |
| `tests/test_dotfiles.py` (`NightShift`) | The script's tests, with a stub compiler; one read-only test of the real helper |
