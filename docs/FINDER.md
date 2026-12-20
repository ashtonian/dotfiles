# Finder on macOS 27

The optional `config.sh` setup calls [configure-desktop](../bin/configure-desktop).
Use these commands separately as your logged-in Mac user. Run only the steps you want.

```sh
# Report stored preferences and the running macOS version. Changes nothing.
~/.dotfiles/bin/configure-desktop check-finder

# Apply Finder preferences, including global extensions and spring-loading.
~/.dotfiles/bin/configure-desktop finder

# Relaunch once after any active copies finish. Log out and back in for SMB.
killall Finder

# Add existing home, projects, Downloads, Desktop, Documents, Applications
# and Utilities folders to Favorites. Requires Xcode command line tools.
~/.dotfiles/bin/configure-desktop sidebar

# Reset source/config and media file associations for installed VS Code and IINA.
# Includes .proto, .tf, .tfvars, .hcl and .zsh. Requires duti.
~/.dotfiles/bin/configure-desktop associations

# Install the optional Developer Tools action for this account.
~/.dotfiles/bin/finder-tools --install
```

The separate `dock` command replaces the current Dock layout using **dockutil**.
Its tile list lives in `dock()`. Running just `finder` leaves the Dock, sidebar
and file associations alone.

## Developer Tools

Select files or directories in Finder, then Control-click → Quick Actions →
Developer Tools. Check Services or Customize if hidden. The workflow calls the
current checkout of [finder-tools](../bin/finder-tools) with the selection as
arguments. It needs Python 3. It never rewrites selected JSON or YAML.
When a tool fails, as on invalid JSON or YAML or a folder it can only partly
read, the preview shows what it printed and its exit status.

| Choose | Result |
| --- | --- |
| Open in VS Code / Open in Terminal | Open the selection in Code or its containing directories in Terminal |
| Copy absolute paths / Copy SHA-256 | Copy paths or file hashes. A single file gives a bare digest |
| Calculate size / Inspect file type | Preview disk usage or file identification |
| Inspect extended attributes / Inspect permissions | Preview xattrs or mode, ownership, flags and ACLs |
| Pretty-print JSON / Validate YAML | Preview formatted JSON with jq or check YAML syntax with Homebrew yq |
| Show Git status | Preview short status with branch for the selected directories |
| Create symbolic link | Create a sibling named `NAME.link` for one item. Existing names are never replaced |
| Extract archive | Hand the selection to Archive Utility using its current preferences |
| Compare in VS Code | Open two files in the diff editor |

Run `~/.dotfiles/bin/finder-tools "$PWD"` to test the picker directly.
Installation is repeatable and refuses to replace a different workflow. Move
`~/Library/Services/Developer Tools.workflow` aside to uninstall or before
reinstalling after moving the repo. If the service isn't listed after sign-in,
create a Quick Action in Automator receiving files or folders in Finder. Add
Run Shell Script with /bin/zsh, pass input **as arguments**, and use
`exec "$HOME/.dotfiles/bin/finder-tools" "$@"`.

## Terminal shortcuts

Open a fresh Zsh session with `shell.zsh` enabled on macOS.

```sh
finder_here                 # Open the current directory
finder_reveal ./go.mod      # Select a path in Finder
finder_preview ./README.md  # Quick Look a file
finder_volumes              # Browse /Volumes without changing its flags
finder_repo                 # Open this Git working tree's root
finder_cd                   # Enter the front Finder folder (may request Automation permission)
copycwd                     # Copy the current path without a newline
showfiles                   # Show hidden files and restart Finder
hidefiles                   # Hide them again and restart Finder
```

## Verify on a Mac

The [Finder guide for macOS 27](https://support.apple.com/guide/mac-help/change-finder-settings-on-mac-mchlp2803/27/mac/27)
documents the UI. Apple can change the underlying preference keys. A successful
`check-finder` verifies the stored values only. Test the following after upgrades.

1. In Finder → Settings → General, check new windows open at ~/projects or
   ~/Projects if present. Without either, the setup preserves your target.
   Command-double-click a folder and check for a new tab.
2. Under Advanced, check extensions, folders first on Desktop and in windows
   sorted by name, current-folder search and confirmation before emptying Trash.
   The extension-change warning stays off as in the old setup.
3. Check a fresh folder for list view, status and path bars, hidden files and
   preview. Saved folder settings can take precedence. Use View → Show View
   Options for icon spacing, grid alignment and item info. The setup no longer
   edits the live Finder plist. Title paths, animations, Get Info panes, USB
   metadata and auto-opening volumes are best effort.
4. Open Syntax Highlight once after installing the desktop casks. Enable its
   Quick Look extension if needed. Select a source file and press Space.
5. Run Developer Tools on a disposable JSON file and check preview and hash.
   Verify `finder_cd` from an ordinary folder, since Recents has no single path.
6. On an SMB share, check browsing after signing out and back in. Skipping
   .DS_Store processing can cost per-folder presentation settings.

This setup no longer suppresses quarantine prompts or disk-image verification,
modifies Dropbox, or requests secure Trash erasure. Removing the old writes
does not undo overrides already saved by an earlier checkout.

[Apple on SMB](https://support.apple.com/en-us/102064) ·
[Syntax Highlight](https://github.com/sbarex/SourceCodeSyntaxHighlight) ·
[Apple on Automator](https://support.apple.com/guide/automator/welcome/mac)
