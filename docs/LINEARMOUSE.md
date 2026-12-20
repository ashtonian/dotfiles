# Mouse buttons (tool.linearmouse)

## Overview

The only custom mapping Logitech G HUB held was the G502 X PLUS's G5 side button opening
Mission Control. Feature `tool.linearmouse` replaces it with
[LinearMouse](https://github.com/linearmouse/linearmouse) and three pieces:

- the cask `linearmouse`;
- a managed copy of `~/Library/Application Support/linearmouse/linearmouse.json`, which maps
  the forward button (button index 4) to Mission Control;
- the LaunchAgent `com.ashtonian.linearmouse`, which opens LinearMouse at login.

The feature is opt-in per Mac (`dotfiles feature enable tool.linearmouse`), for the Macs the
mouse is used with. Keyboards and every other button behave as macOS delivers them.

### Why LinearMouse

- **Synergy.** When another Mac is the Synergy server, a click on its mouse reaches this Mac
  as an event that Synergy's client posts into the window server (`CGEventPost` at
  `kCGHIDEventTap`). Synergy's core is Deskflow, which forwards mouse buttons 4 and 5 as its
  extra buttons and posts them back as the same buttons
  ([`OSXComputer.mm`](https://github.com/deskflow/deskflow/blob/master/src/lib/platform/OSXComputer.mm),
  `mapMacButtonToDeskflow`, `fakeMouseButton`). LinearMouse remaps through an event tap,
  which sees those posted events. Karabiner-Elements, the previous design, remaps HID
  devices below that layer and never sees them. LinearMouse acts on events other apps post
  unless its **Bypass events from other applications** setting is on, which is off by
  default.
- **Keyboards stay on their own drivers.** Karabiner seizes every keyboard through its virtual
  HID keyboard and needed a rule to undo its function-key handling on non-Apple keyboards.
  LinearMouse grabs no device.
- **Install.** The cask is a plain app that sync installs unattended. LinearMouse needs one
  Accessibility grant per Mac. It needs no `.pkg`, no password, no driver extension and no
  privileged daemons.

### Design choices

- **The mapping applies to every mouse.** An event Synergy posts has no HID sender, and
  LinearMouse attributes such an event to the device that last moved locally
  ([`EventDeviceSnapshot.swift`](https://github.com/linearmouse/linearmouse/blob/main/LinearMouse/Device/EventDeviceSnapshot.swift),
  `device(for:)`). A scheme that named the G502 would then match a forwarded click only by
  accident. So the one scheme has no `if`, and any mouse's forward button opens Mission
  Control on these Macs.
- **A managed copy, not a link.** LinearMouse saves by writing a whole new file in its own
  format (sorted keys, `$schema` set to its running version) and replacing the old one. A
  change made in its settings window therefore shows as drift for `dotfiles adopt`. Files
  under `~/Library` are copies on macOS anyway.
- **A LaunchAgent that runs `open`.** LinearMouse's own **Start at login** is a login item
  that only the app can register. The agent declares the same thing in the repository. It
  runs `open -g /Applications/LinearMouse.app` once at load, through LaunchServices, which
  never starts a second copy of a running app. LinearMouse has no single-instance guard, and
  two copies would each act on G5, opening Mission Control and closing it again. That is
  also why the agent has no `KeepAlive` and never runs the binary directly. Leave the in-app
  **Start at login** off, so the agent is the only owner.

G5 sending button 5 (index 4, forward) is inferred, not measured. G HUB assigned G4 its
built-in "mouse button 4" card, which leaves G5 as the mouse's default forward button.
Setup step 4 confirms it.

## Config

The feature has no settings. The configuration is `linearmouse.json`, validated against
LinearMouse's published schema (`https://schema.linearmouse.app/<version>`):

| Key | Type | Value | Description |
|---|---|---|---|
| `$schema` | string | `https://schema.linearmouse.app/0.14.0` | The schema editors validate against. LinearMouse writes its own version here when it saves |
| `schemes[0].if` | absent | | Applies the scheme to every device, so a click Synergy posts matches ([Design choices](#design-choices)) |
| `schemes[0].buttons.mappings[0].trigger.input.button` | number | `4` | The fifth button, forward. Indices: `0` primary, `1` secondary, `2` middle, `3` back, `4` forward |
| `schemes[0].buttons.mappings[0].trigger.modifiers` | absent | | Modifiers must match exactly, so the mapping fires only with none held; with a modifier held, the button passes through unchanged |
| `schemes[0].buttons.mappings[0].outcomes.shortPress` | string | `missionControl` | Runs on release. LinearMouse opens Mission Control through the Dock, so it does not depend on the Mission Control keyboard shortcut |

Every other LinearMouse setting keeps its default, which changes nothing: pointer speed,
acceleration and scrolling stay as macOS has them.

The LaunchAgent template
[`com.ashtonian.linearmouse.plist`](../features/tool.linearmouse/launchagents/com.ashtonian.linearmouse.plist)
sets `RunAtLoad`, `LimitLoadToSessionType` `Aqua` and `StandardErrorPath`
`~/Library/Logs/linearmouse/open.err`. `bin/disk-hygiene` caps that log with the other
LaunchAgent logs (`DISK_HYGIENE_LOG_MAX_BYTES`,
[OPERATIONS.md](OPERATIONS.md#configuration)). The agent installs once
`/Applications/LinearMouse.app` exists.

## Synergy

On a Mac that is a Synergy client, G5 opens that Mac's Mission Control while the pointer is
on its screen, provided all of these hold:

- this feature is on that Mac and LinearMouse is running there;
- the server forwards buttons 4 and 5, as Deskflow-based servers (Synergy 3, Deskflow) do;
- nothing on the server takes G5 first. G HUB, Karabiner or LinearMouse remapping G5 on the
  server turns it into something else before Synergy sees a button.

While the pointer is on the server's own screen, the server's software decides what G5
does. This feature does not run there.

## External Dependencies

- LinearMouse 0.14.0 or later (cask `linearmouse`, MIT). It updates itself, and the cask is
  `auto_updates`, so `brew upgrade` leaves it alone. An update keeps the Accessibility grant,
  since macOS keys the grant on the Developer ID signature, which updates keep.
- Accessibility for LinearMouse (**System Settings > Privacy & Security > Accessibility**),
  granted by hand once per Mac. macOS offers no unattended way to grant it outside MDM.
- Logitech G HUB not installed. Its driver extension and agent handle the G buttons
  themselves.
- Optional: Synergy, for [forwarded clicks](#synergy).

## API / Interfaces

- `~/Library/Application Support/linearmouse/linearmouse.json`: the managed copy. LinearMouse
  watches the file and reloads it when it changes, so `dotfiles apply` takes effect without a
  restart. It also reads `~/.config/linearmouse/linearmouse.json`, but only when the
  `~/Library` file is missing, so leave that path empty.
- LaunchAgent `com.ashtonian.linearmouse`: `launchctl print gui/$(id -u)/com.ashtonian.linearmouse`
  shows its last exit status.
- LinearMouse's settings window (its menu bar icon > **Settings**): **Buttons** lists the
  mapping and can record which button a mouse sends.

## Build / Run / Test

Once per Mac:

1. `dotfiles feature enable tool.linearmouse`. This adds the feature to `machine.toml` and
   applies it: the configuration copy now, the cask at the next sync. To get the app at
   once, run `brew install --cask linearmouse` and then `dotfiles apply`, which loads the
   LaunchAgent and so opens LinearMouse.
2. Allow LinearMouse under **Privacy & Security > Accessibility** when it asks.
3. Remove G HUB, in this order:
   1. Move `/Applications/lghub.app` to the Trash in Finder and confirm with your password.
      Finder is what tells macOS to remove G HUB's two driver extensions at the next restart;
      deleting the app any other way leaves them loaded.
   2. `brew uninstall --cask --zap logitech-g-hub`. This unloads G HUB's launchd jobs and
      removes its preferences and caches.
   3. Remove what the cask leaves behind:
      `sudo rm -rf "/Library/Application Support/Logi" /Users/Shared/logi ~/Library/Application\ Support/LGHUB ~/Library/Application\ Support/LGHUBData "/private/var/root/Library/Application Support/LGHUB"`
   4. Restart, then check that `systemextensionsctl list | grep -i logi` prints nothing.
4. Press G5: Mission Control opens. If it does not, open LinearMouse's settings and go to
   **Buttons**. Add a mapping and press G5. The recorder shows the button the mouse sends.
   Put that index in
   [linearmouse.json](../features/tool.linearmouse/home/Library/Application%20Support/linearmouse/linearmouse.json)
   and run `dotfiles apply`.
5. On a Synergy client, move the pointer onto it from the server and press G5.

Tests:

```sh
python3 -B -m unittest tests.test_dotfiles.LinearMouse \
  tests.test_dotfiles.RealFeatures.test_linearmouse_is_opt_in_and_comes_and_goes_with_its_agent -v
```

The first checks the configuration and the agent's contract: one scheme for every device,
the forward button to Mission Control, and `open` through LaunchServices without
`KeepAlive`. The second turns the feature on and off on a converged desktop.

## Operations

- **Updates.** Sync updates the managed copy, and LinearMouse reloads it. LinearMouse
  updates itself.
- **Health.** The LinearMouse menu bar icon shows it is running. `dotfiles doctor` reports
  the agent as `waiting` until the app is installed. LinearMouse logs under its bundle id:
  `log stream --predicate 'subsystem == "com.lujjjh.LinearMouse"'`.

Troubleshooting:

| Symptom | Check | Fix |
|---|---|---|
| G5 does nothing, and there is no menu bar icon | `pgrep -lf LinearMouse.app`; `dotfiles doctor` | LinearMouse is not running. `waiting com.ashtonian.linearmouse` means the app is missing: `brew install --cask linearmouse`, then `dotfiles apply`. Otherwise `open /Applications/LinearMouse.app`, and read `~/Library/Logs/linearmouse/open.err` |
| G5 does nothing, and LinearMouse is running | **Accessibility** lists LinearMouse switched on? `systemextensionsctl list \| grep -i logi` | Switch Accessibility on (remove and re-add LinearMouse if it is on but ignored). A Logitech line means G HUB's driver is still loaded: step 3 |
| G5 goes back or forward in a browser | The **Buttons** recorder shows a button other than `4` | Put that index in the mapping (step 4) |
| G5 works on the Mac's own mouse but not through Synergy | On the server: is G HUB, Karabiner or LinearMouse remapping G5? On this Mac: `defaults read com.lujjjh.LinearMouse bypassEventsFromOtherApplications` | Remove the server's G5 mapping. If the setting prints `1`, switch **Bypass events from other applications** off in LinearMouse's settings |
| Mission Control opens and closes at once | `pgrep -lf LinearMouse.app` lists two processes | Quit both, then `open /Applications/LinearMouse.app`. Switch the in-app **Start at login** off |
| `dotfiles apply` reports `edited here since dotfiles last wrote it` for `linearmouse.json` | A change was made in LinearMouse's settings | `dotfiles adopt "$HOME/Library/Application Support/linearmouse/linearmouse.json"` to keep it, or delete the file and run `dotfiles apply` |
| `dotfiles apply` reports `linearmouse.json` in the way | LinearMouse started before the copy existed and wrote an empty configuration | Quit LinearMouse, move the file aside, run `dotfiles apply` ([A file is in the way](../README.md#a-file-is-in-the-way)) |

## Security

- With Accessibility, LinearMouse's event tap receives pointer events and key events (it
  reads modifiers for mappings that need them), and it can change or post them. It grabs no
  device, and if its tap stalls, macOS disables the tap instead of holding input. It is open
  source (MIT), signed with its author's Developer ID (team `C5686NKYJ7`) and notarized;
  `spctl -a -vv /Applications/LinearMouse.app` shows both.
- `linearmouse.json` holds no credentials.

## Code Map

| Path | Purpose |
|---|---|
| [features/tool.linearmouse/feature.toml](../features/tool.linearmouse/feature.toml) | Feature: the cask, the configuration as a managed copy, the LaunchAgent |
| [features/tool.linearmouse/home/Library/Application Support/linearmouse/linearmouse.json](../features/tool.linearmouse/home/Library/Application%20Support/linearmouse/linearmouse.json) | The mapping |
| [features/tool.linearmouse/launchagents/com.ashtonian.linearmouse.plist](../features/tool.linearmouse/launchagents/com.ashtonian.linearmouse.plist) | Opens LinearMouse at login |
| [tests/test_dotfiles.py](../tests/test_dotfiles.py) (`LinearMouse`, `RealFeatures`) | Configuration and agent contract; turning the feature on and off |
