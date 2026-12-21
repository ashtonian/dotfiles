# Mouse buttons (bin/g502-onboard)

## Overview

The Logitech G502 X keeps its button setup in its own onboard memory and runs from it
whenever no Logitech software holds the mouse. [`bin/g502-onboard`](../bin/g502-onboard)
programs the active onboard profile once, and from then on every Mac the receiver is
plugged into gets the same buttons with nothing installed:

| Button | Sends | macOS does |
| --- | --- | --- |
| Back (G4, rear thumb button) | Ctrl+Left | Move to the previous Space or full-screen app |
| Forward (G5, front thumb button) | Ctrl+Right | Move to the next Space or full-screen app |
| Front paddle (G6) | Ctrl+Up | Mission Control |

It also sets the profile's report rate to 1000 Hz and disables every other stored profile,
so the profile button behind the wheel (G9) cannot switch to one with different buttons.
The DPI levels stay as the profile stores them (800, 1200, 1600, 2400 and 3200, starting at
1600), and the DPI buttons beside the left button step through them in the mouse.

Pointer speed and acceleration are macOS's own (**System Settings > Mouse**); nothing
overrides them.

### Why the mouse, not an app

- **G HUB** glitched, and runs two driver extensions and a root updater to do this.
- **Karabiner-Elements** seizes every keyboard to remap anything, installs a driver
  extension through a `.pkg` that needs a password, and sees only HID devices, so a click
  Synergy forwards never reaches it.
- **LinearMouse** cannot remap a button the mouse never reports. The G502 X shipped its
  paddle as G-shift, a layer key the firmware keeps to itself, so no app on the Mac sees it.
  It also turns pointer acceleration on for every device at startup unless its configuration
  says otherwise, and its settings window writes a hardware DPI that it writes back on every
  wake and reconnect, overriding the DPI buttons.
- **Keystrokes from the mouse** need no software or permission prompt on any Mac, survive a
  reinstall, and are ordinary keyboard input that Synergy forwards.

### Synergy

With the receiver on the Synergy server, the mouse's keystrokes go to whichever screen the
pointer is on, as any keyboard's do: the paddle opens Mission Control on that Mac, and back
and forward switch its Spaces. With the receiver on a client, the buttons act on that client.

## Config

The settings are constants at the top of `bin/g502-onboard`.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `BINDINGS` | slot to 4-byte binding | back Ctrl+Left, paddle Ctrl+Up, forward Ctrl+Right | What slots 3, 4 and 5 send. A binding is `80 02 <modifiers> <HID usage>` for a key, `80 01 <button mask>` for a mouse button |
| `REPORT_PERIOD_MS` | int | `1` | Report period in milliseconds; 1 is 1000 Hz |
| `BACKUP_ROOT` / `--backup-root` | path | `~/.local/share/g502-onboard` | One directory per `--write`, named for its UTC time |
| `BACKUPS_KEPT` | int | `10` | Older backup directories are deleted on each `--write` |
| `--product-id` | hex | `c547` | USB product id of the Lightspeed receiver |
| `EXPECTED_NAME` | string | `G502 X` | The receiver's device must report a name containing it, or nothing is written |

The macOS shortcuts the bindings rely on are on by default, under **System Settings >
Keyboard > Keyboard Shortcuts > Mission Control**:

| Shortcut | Keys | `com.apple.symbolichotkeys` id |
| --- | --- | --- |
| Mission Control | Ctrl+Up | 32 |
| Move left a space | Ctrl+Left | 79 |
| Move right a space | Ctrl+Right | 81 |

## External Dependencies

- [uv](https://docs.astral.sh/uv/), which runs the script and installs its one dependency
  into its cache on first use.
- [hidapi](https://pypi.org/project/hidapi/) 0.16.0, the Python binding of the hidapi C
  library, pinned in the script's inline metadata.
- A Logitech Lightspeed receiver (USB `046d:c547`) with the G502 X paired. The tool talks to
  the mouse through the receiver; it does not handle the mouse plugged in by cable.

## API / Interfaces

```sh
~/.dotfiles/bin/g502-onboard                      # print the bytes that would change
~/.dotfiles/bin/g502-onboard --write              # back up, write, read back
~/.dotfiles/bin/g502-onboard --restore DIR        # write the sectors backed up in DIR
```

It exits 0 when the profile is already as wanted, after a dry run, and after a write, and
with a message and a nonzero status when it refuses or a write fails.

It uses three HID++ 2.0 features: root (`0x0000`), device name (`0x0005`) and onboard
profiles (`0x8100`: functions 0 info, 3 and 4 set and get the current profile, 5 read, 6, 7
and 8 write). The sector layout is profile format 5 as libratbag reads and writes it
([`src/hidpp20.c`](https://github.com/libratbag/libratbag/blob/master/src/hidpp20.c)): the
report period at byte 0, button bindings from `0x20` at 4 bytes each, and a big-endian
CRC16-CCITT of the rest in the last two bytes of each user sector. Directory entries are 4
bytes: the profile's sector, an enabled flag and a reserved byte.

Before writing it checks that the device name contains `G502 X`, that the memory uses profile
format 5, that the factory profile in ROM has back, DPI shift and forward in slots 3, 4 and 5
(the layout the slot numbers assume), that the active profile is a user profile, and that the
directory and the active profile pass their CRC.

## Build / Run / Test

Once per mouse, and again after a factory reset or after Logitech software wrote its own
onboard profiles:

1. `~/.dotfiles/bin/g502-onboard`. It prints the active profile and each sector's changes.
2. `~/.dotfiles/bin/g502-onboard --write`.
3. Press the paddle: Mission Control opens, and a second press closes it. With two apps full
   screen, forward and back move between them.
4. Run step 1 again: both sectors report `already as wanted`.

There is no automated test, since every path needs the mouse. The CRC check doubles as one:
a wrong checksum routine would reject the mouse's own valid sectors before writing anything.

Removing G HUB from a Mac, in this order:

1. Move `/Applications/lghub.app` to the Trash in Finder and confirm with your password.
   Finder is what tells macOS to remove G HUB's two driver extensions at the next restart;
   deleting the app any other way leaves them loaded.
2. `brew uninstall --cask --zap logitech-g-hub`. This unloads G HUB's launchd jobs and
   removes its preferences and caches.
3. Remove what the cask leaves behind:
   `sudo rm -rf "/Library/Application Support/Logi" /Users/Shared/logi ~/Library/Application\ Support/LGHUB ~/Library/Application\ Support/LGHUBData "/private/var/root/Library/Application Support/LGHUB"`
4. Restart, then check that `systemextensionsctl list | grep -i logi` prints nothing.

## Operations

- **Health.** A dry run reports `already as wanted` for both sectors.
- **Backups.** Each `--write` saves the sectors it is about to change under
  `~/.local/share/g502-onboard/<UTC time>/sector-XXXX.bin` and keeps the newest 10.
- **Interrupted write.** The firmware keeps loading the sector as it was until a complete
  write ends, and a sector that fails its CRC is not loaded (inferred from libratbag's write
  sequence, not tested). Run `--write` again, or `--restore` the last backup.

| Symptom | Check | Fix |
| --- | --- | --- |
| The paddle does nothing, and forward and back act as browser back and forward | `~/.dotfiles/bin/g502-onboard` | It lists changes: the mouse was reset or reprogrammed. Run it with `--write` |
| The buttons do nothing on one Mac only | **Keyboard Shortcuts > Mission Control** on that Mac | Turn on Mission Control, Move left a space and Move right a space |
| The buttons behave differently on a Mac running G HUB | Is G HUB running there? | G HUB takes the mouse out of its onboard profile while it runs. Remove G HUB |
| `no Logitech receiver c547 with a HID++ interface is connected` | `ioreg -p IOUSB -l \| grep -i -A3 receiver` | Plug the receiver in, or pass its id with `--product-id` |
| `open failed` | Is G HUB, Solaar or another run holding the receiver? | hidapi opens it exclusively on macOS. Quit the other program. If nothing else has it, allow the terminal under **Privacy & Security > Input Monitoring** |
| `not a G502 X` or `factory profile slot …` | The paired mouse's model | Nothing was written; the slot numbers fit only the G502 X |
| `fails its CRC` | The sector named | Nothing was written. `--restore` the newest backup |

## Security

- It writes only the mouse's onboard memory: the profile directory and the active profile,
  after the checks above, with a backup first.
- It reads no credentials and opens no network connection; uv fetches hidapi from PyPI the
  first time it runs.
- The mouse's keystrokes are ordinary keyboard input. macOS takes Ctrl+Up, Ctrl+Left and
  Ctrl+Right for Mission Control and Spaces while those shortcuts are on; with one off, the
  keys reach the frontmost app.

## Code Map

| Path | Responsibility |
| --- | --- |
| [bin/g502-onboard](../bin/g502-onboard) | The tool: HID++ requests, sector read and write with read-back, the checks, backups and restore |
| [README.md](../README.md#mouse-buttons) | The short version |
