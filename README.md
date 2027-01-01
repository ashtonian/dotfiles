# dotfiles

Personal macOS configuration: modular Zsh, per-machine features installed by
the `dotfiles` engine, Homebrew tooling, signed Git sync, app backups, and local
coding-agent services.

See [Operations](docs/OPERATIONS.md) for configuration, signing, backup restore,
and failure recovery; [Structure](STRUCTURE.md) maps the implementation.

## Quick Start

On a fresh Mac, run `xcode-select --install` and finish the Command Line Tools
installation before using Git to clone the repository.

```sh
git clone https://github.com/ashtonian/dotfiles.git ~/.dotfiles
cd ~/.dotfiles
less install.sh profiles/*.toml
~/.dotfiles/install.sh --profiles base,dev,desktop
```

On first install, choose the [profiles](#profiles-and-machines) for this Mac
with `--profiles` or at the prompt. On a repeat install, the existing
`machine.toml` takes precedence over both `--profiles` and `DOTFILES_PROFILES`.
Review the profiles' package features first.
`desktop` is a broad personal app collection, including paid apps. The
installer requests sudo, offers passwordless sudo, installs Go, builds the
`dotfiles` engine, writes `~/.config/dotfiles/machine.toml`, applies the
enabled features, installs their packages, then applies again to load the
features' LaunchAgents, so the sync job (which runs at load) starts after the
packages are in.

The installer runs as stages (`sudo`, `xcode`, `homebrew`, `dotfiles`,
`profiles`, `themes`, `go`, `features`, `packages`, `tools`, `github-mcp`,
`launch-agents`, `macos-preferences`). A stage that fails is named and the
stages that do not need it still run; one that needed it is listed as not run.
The summary then reads `Installation incomplete` with both lists and the
installer exits 1 (64 for a usage error). Run it again once the cause is fixed:
it leaves what is installed as it is and exits 0 once every stage passes.
Items only you can clear, such as a file in the way of a link, are not
failures: the summary lists the stage as waiting and `dotfiles doctor` says
what each needs.

The `xcode` stage waits `XCODE_INSTALL_TIMEOUT` seconds (an hour) for the
Command Line Tools installer before it fails; the installer's variables are in
the [configuration table](docs/OPERATIONS.md#configuration).

The passwordless-sudo step is optional and asks first. It writes its rule, and
`/etc/sudoers` with the `#includedir` line when the file lacks one, beside
their destinations with mode `0440`, checks each with `visudo -cf`, and renames
them into place only when both pass. A rejected file changes nothing and fails
the stage.

A machine that receives commits needs its
[trusted signers](docs/OPERATIONS.md#trusted-signers) list before sync installs
anything new; the installer says so when the list is missing.

The final prompt offers `config.sh`, which applies broad system/app preferences
(among them a still wallpaper and screen saver in place of the leaking aerial; see
[Aerial wallpaper memory leak](docs/OPERATIONS.md#aerial-wallpaper-memory-leak)),
installs packages again, and may restart apps or offer a reboot. Review it before
accepting; it is optional. Open a new terminal after installation.

## First login

- **Finder tools.** [Finder setup and macOS 27 checks](docs/FINDER.md) cover
  the optional preferences, Zsh commands, Quick Look and the Developer Tools
  Quick Action. Run `~/.dotfiles/bin/configure-desktop finder` to change only
  Finder-related settings. Run `~/.dotfiles/bin/configure-desktop check-finder`
  to inspect saved preferences.
- **Dock and Finder.** The optional macOS setup replaces the current user's Dock
  with the configured apps present on this Mac and adds existing folders to
  Finder Favorites (home, projects, Downloads, Desktop, Documents, Applications
  and Utilities). To repeat just one step, run `~/.dotfiles/bin/configure-desktop dock`
  or `~/.dotfiles/bin/configure-desktop sidebar`. In Finder > Settings > Sidebar,
  select Recents, disks and cloud locations as needed. Add any other project or
  cloud folder with Finder > File > Add to Sidebar.
- **Default apps.** With VS Code installed, common text, markup and source files
  open there. With IINA installed, MKV, MP3, MP4, MOV, M4V and FLAC files open
  in IINA. Run `~/.dotfiles/bin/configure-desktop associations` after installing
  either app later. Check an extension with `duti -x mp4`.
- **Browsers.** In Safari > Settings > Extensions, enable the installed extensions
  you use and review their website access. Follow the [passkey setup](docs/PASSKEYS.md)
  for password-manager prompts. In Brave, open Settings > Sync
  and join your existing sync chain using another device. For StopTheMadness Pro,
  the App Store package supplies the Mac app. Enable its extension separately
  in each browser. [Chromium setup](https://underpassapp.com/StopTheMadness/Pro/Docs/Enable/Chrome/Enable.html)
  · [Firefox setup](https://underpassapp.com/StopTheMadness/Pro/Docs/Enable/Firefox/Enable.html)
- **Apps and permissions.** Open Slack to sign in and MeetingBar to select
  calendars. Approve requested access for the features you use in
  System Settings > Privacy & Security. If you use the Dracula theme in Beyond Compare, import the
  [color settings](https://github.com/dracula/beyond-compare-4) in the app.
  Reduce Motion is in System Settings > Accessibility > Display.
- **GitHub and profiles.** The initial HTTPS clone works anonymously. For pushes
  and signing, follow [Git identity and signing](docs/OPERATIONS.md#git-identity-and-signing).
  If your organization supplied a configuration profile, open its `.mobileconfig`
  and review it in System Settings > General > Device Management.
  [Apple’s profile installation guide](https://support.apple.com/guide/mac-help/mh35561/mac)

## External Dependencies

The installer targets macOS and installs Xcode Command Line Tools and Homebrew
when needed. Keep the checkout at `~/.dotfiles`: the installer and service
templates assume that location. Codex/OpenCode background launchers currently
require Apple Silicon Homebrew paths under `/opt/homebrew`; other scripts also
recognize `/usr/local` Homebrew installations.

| Dependency | Required for |
| ------------ | -------------- |
| Git 2.38 or later, GnuPG, usable signing key | Repository sync and signed commits; checking who signed an incoming commit, which also needs each signer's public key in the keyring ([Trusted signers](docs/OPERATIONS.md#trusted-signers)) |
| Homebrew, Go (version in `go.mod`), Python 3 | Packages, building the `dotfiles` engine, and AWS profile helpers |
| Go modules `github.com/BurntSushi/toml`, `golang.org/x/sys` and `golang.org/x/term` (versions in `go.mod`) | The engine: manifest parsing, and the process groups and terminal modes of feature hooks. A build downloads the ones its module cache lacks; sync's run caches start empty, so each rebuild there needs the network |
| Gitleaks | Scanning dotfiles before automatic publication |
| jq (`/usr/bin/jq` on macOS 15 and later, or the `brew.base` formula) | Sync and the weekly update telling which casks need root, and the update's retries |
| GitHub CLI (gh), authenticated for each destination | Checking GitHub commit verification after a push |
| Mac App Store sign-in | The `brew.mas` feature's App Store apps |
| Zinit and downloaded plugins | Interactive shell; first use downloads plugins |
| Codex / Claude Code, authenticated separately | Their respective launchers and workers |
| Muxy 2.5 or later in `/Applications` or `~/Applications`, or at `DOTFILES_MUXY_APP` (`tool.muxy` installs its cask) | Setting the shared Muxy settings through the `muxy config` inside the app |
| OpenCode and a configured gateway | Optional coordinator; see its package README |

Claude Code, gitstead, and gateway credentials need separate setup when those
integrations are used. Configure signing and GitHub authentication as described
under [Multi-Machine Setup](#multi-machine-setup) before relying on automatic sync.

## What Gets Installed

| Component | Description |
| ----------- | ------------- |
| **Homebrew** | Package manager + the enabled package features' Brewfile entries |
| **Features** | What this machine's profiles enable, linked one file at a time; see [feature inventory](STRUCTURE.md#features) |
| **Zinit** | Zsh plugin manager with deferred loading |
| **Mackup** | Installed, but not run by sync; see [Mackup](#mackup-app-config-backup) |
| **LaunchAgents** | Owned by `dotfiles apply`: sync every 4 hours, Friday updates, daily disk pruning, hourly Go build cache trim, the hourly Muxy server list, gpg-agent, the Codex updater (every 5 minutes), and the Codex, OpenCode, agent dashboard and telemetry services once their setup exists ([list](docs/OPERATIONS.md#launchagents)) |

## Architecture

```text
~/.dotfiles/                    # This repo - synced via git
├── features/<id>/              # One capability each: feature.toml, home/ (files linked into ~), launchagents/
│   ├── shell.env/, shell.zsh/  # Shared environment; zsh modules and entry files
│   ├── git/, ssh/              # Shared git and ssh settings
│   ├── tool.*/, agents.*/      # Tool and coding-agent configs
│   └── brew.*/                 # Package lists, split by role
├── profiles/                   # Named feature sets (Profiles and machines, below)
├── cmd/dotfiles/, internal/    # The feature engine (Go)
├── lib_sh/                     # Shell libraries
├── bin/                        # Scripts
├── install.sh                  # Bootstrap script
├── config.sh                   # macOS preferences
└── sync.sh                     # Sync automation

~/.sync/                        # Auxiliary repos (synced separately)
├── mackup/                     # Earlier Mackup backups (git repo); sync no longer writes here
└── colorls/                    # Colorls theme
```

## Features vs Mackup: When to Use What

| Use a **feature** for: | Use **Mackup** for: |
| ------------------- | --------------------- |
| Dotfiles (`.zshrc`, `.gitconfig`) | App preferences (plists) |
| Config dirs (`~/.config/zsh/`) | App data (`~/Library/...`) |
| Files you edit directly | Files apps manage |
| Text-based configs | Binary/plist configs |
| Cross-platform files | macOS-specific files |

**Examples:**

- `~/.config/zsh/*.zsh` → feature `shell.zsh` (you edit it, want version control)
- `~/.config/git/config` → feature `git` (you edit it)
- `~/.ssh/dotfiles.conf` → feature `ssh` (you edit it)
- Terminal.app preferences → Mackup (macOS manages it)

**Rule of thumb:** If you open the file in an editor, make it part of a feature.
If an app generates or modifies it, use Mackup, or a feature's managed `copy`.
The engine never links a file under `~/Library` (current macOS apps refuse to
read or save a symlinked preference file); it installs a managed copy instead.

## Sync System

### What Gets Synced

| Location | Tool | Frequency |
| ---------- | ------ | ----------- |
| `~/.dotfiles` | git, tracked files only | Every 4 hours |
| `~/.sync/*` repos | git, tracked files only | Every 4 hours |
| This machine's features | `dotfiles apply`, right after the dotfiles merge, and again after the package steps when they installed anything, so a feature's LaunchAgents that wait for its programs load in the same run | Every sync, once the checkout has `features/` |
| The agent telemetry collector | `bin/otel-agent converge`, right after apply: installs the pinned release and restarts the collector when it changed | Every sync, on Macs enrolled with `otel-agent enroll` |
| Missing packages | brew bundle install `--no-upgrade` | Every sync; under the LaunchAgent, casks that install as root and App Store apps wait for a terminal, named in a `WARN` line |
| Claude Code | Anthropic's native installer, when `~/.local/bin/claude` is missing; Claude Code then updates itself | Every sync, on machines with `agents.claude` |

Sync publishes unstaged edits to already committed files after the quiet
window. It skips a repository with staged work (including intent-to-add), an
active Git index lock, or a tracked edit newer than `SYNC_QUIET_MINUTES`.
Commit new files yourself when they are ready.

The dotfiles checkout and each overlay are synced only on their remote's
default branch (`origin/HEAD`). A checkout left on another branch, or on a
detached HEAD, is not committed, merged or pushed, the run fails with the
command that returns it (`git -C <checkout> switch <branch>`), and no features
are applied while any of them is off its branch: an unattended run installs
only what every machine follows. `dotfiles apply` by hand still installs what
is checked out. Repositories under `~/.sync` keep syncing the branch they are
on.

Sync merges an incoming commit into those checkouts, and so builds and runs
its code, only when the keys this machine lists in
`~/.config/dotfiles/trusted-signers` vouch for it. The check comes before
anything reads the incoming tree; a commit that fails it leaves the checkout
where it is and fails the run.
[Trusted signers](docs/OPERATIONS.md#trusted-signers) covers the file and each
refusal.

Once the checkout uses the feature engine (it has `features/`), each sync runs
`dotfiles apply` in the same run as the merge, so a pull that moves tracked
files never leaves links to their old paths. Before it merges an upstream that
uses the engine, sync checks that this machine can install it: the machine has
`~/.config/dotfiles/machine.toml` (otherwise it logs the profiles upstream
offers), and the upstream's own engine builds with this machine's Go and plans
that manifest (`dotfiles check`). If any of that fails, sync neither merges nor
pushes, and the checkout stays as it is.

Each overlay's incoming commits (see [Overlays](#overlays)) are checked the
same way: they merge only if the dotfiles checkout this run leaves on disk
plans the manifest with them. Sync takes the overlays first, then dotfiles,
then the overlays it held back once dotfiles has moved, so every merge is
planned against what `dotfiles apply` will read:

- An overlay commit that enables a feature dotfiles does not have yet waits
  for the dotfiles commit that adds it. Both merge in the run that brings it,
  even when the overlay is published first.
- An overlay commit that removes a feature `machine.toml` enables never merges.
- A feature that only an overlay's incoming commit defines does not hold the
  dotfiles merge back.
- A change made in both checkouts at once, such as a feature renamed in
  dotfiles and in the profile that enables it, merges both in one run.
- A held-back merge fails the run, `logs/sync.log` gives `dotfiles check`'s
  reason, and the next run tries it again. Apply keeps running on what is on
  disk.

When the merged engine names an overlay the earlier one did not, sync brings
that one up to date in the same run.

### Manual Sync Commands

```sh
# Full sync (recommended)
~/.dotfiles/sync.sh sync

# Individual operations
~/.dotfiles/sync.sh dotfiles  # Sync only dotfiles repo
~/.dotfiles/sync.sh overlays  # Sync only the overlays machine.toml lists
~/.dotfiles/sync.sh repos     # Sync only ~/.sync/ repos
~/.dotfiles/sync.sh brewfile  # Install the enabled features' missing packages
~/.dotfiles/sync.sh mise      # Install the tools mise's shared defaults name (the pinned Go, Node LTS)
~/.dotfiles/sync.sh build     # Rebuild ~/.local/bin/dotfiles if its sources changed
~/.dotfiles/sync.sh apply     # Build if needed, then dotfiles apply
~/.dotfiles/sync.sh otel-agent  # Install the pinned telemetry collector; restart it if it changed
~/.dotfiles/sync.sh claude-code  # Install Claude Code natively if agents.claude is on and ~/.local/bin/claude is missing
~/.dotfiles/sync.sh all       # Same as sync
~/.dotfiles/sync.sh check     # Lock availability without syncing
```

| Variable | Type | Default | Description |
| -------- | ---- | ------- | ----------- |
| `DOTFILES_DIR` | path | `~/.dotfiles` | Repository sync and the engine operate on |
| `SYNC_DIR` | path | `~/.sync` | Directory whose Git repositories sync also publishes |
| `SYNC_QUIET_MINUTES` | minutes | `30` | A tracked edit newer than this makes sync skip the repository for this run |
| `DOTFILES_BIN` | path | `~/.local/bin/dotfiles` | The engine binary sync builds and runs |
| `DOTFILES_OVERLAY_DIR` | path | `~/.dotfiles-overlays` | Directory holding one overlay checkout per context, each named for its overlay; the engine reads it, and sync syncs the ones `machine.toml` lists |

Full sync commits and pushes eligible changes. A busy lock or unavailable network
is logged and skipped successfully; other operation failures return nonzero.
Items `dotfiles apply` leaves for you (its exit 1) are not a failed sync: they
go to the attention file and `dotfiles doctor`. A full run records how it
ended under `~/.local/state/dotfiles/`: `sync-completed` holds the time of the
last run that completed, and `sync-failed` the time of the last that failed
and up to 20 of its errors. A new terminal says when the last sync failed and
no run has completed since, and `host-metrics collect` exports both times
([sync outcome](docs/OPERATIONS.md#sync-outcome)).
Check `logs/sync.log` for the detail. Runtime overrides are listed in the
[configuration table](docs/OPERATIONS.md#configuration).

### LaunchAgents

Each LaunchAgent is a template in the feature that declares it
(`features/<id>/launchagents/`), and `dotfiles apply`, which every sync runs,
installs, loads, reloads and removes them as the profiles say. An agent whose
program or setup is missing waits for it: the Codex service for the codex cask,
OpenCode for its local setup, the telemetry collector and the hardware
exporters for `otel-agent enroll`. The full list, the one-time macOS
prompts, and what apply does when a template changes are in
[OPERATIONS.md](docs/OPERATIONS.md#launchagents).

```sh
dotfiles doctor                                    # pending changes, and agents still waiting
launchctl print "gui/$(id -u)/com.dotfiles.sync"   # one agent's state and last exit
launchctl kickstart "gui/$(id -u)/com.dotfiles.sync"   # run a scheduled job now
```

To turn an agent off on one Mac, disable its feature in
`~/.config/dotfiles/machine.toml` (`[features] disable = ["dotfiles.update"]`)
and run `dotfiles apply`.

The opt-in [Gas City fleet guide](features/agents.gascity/README.md) covers shared issue queues, fixed checkouts, cross-repo dependencies, Claude implementation and Astra review across Macs.

## Feature engine

`cmd/dotfiles` is the engine the [machine features design](docs/MACHINE-FEATURES.md)
describes: every capability is a feature under `features/<id>/`, profiles under
`profiles/` turn groups of them on, and the untracked
`~/.config/dotfiles/machine.toml` lists this machine's profiles and overrides.
Sync builds the binary into `~/.local/bin/dotfiles` and runs `dotfiles apply`
after every merge.

On a new machine without a manifest, use `dotfiles init --profiles base,dev,desktop`.
If this machine belongs to an overlay, clone it first and include its
`--overlays` and `--profiles` selections in that same initialization.

On an existing machine, edit `~/.config/dotfiles/machine.toml`, run
`dotfiles check`, and review `dotfiles apply --dry-run` before applying.
Reserve `dotfiles init --force` for deliberately replacing the whole manifest,
including its overlays and local feature, setting and preference overrides.

```sh
dotfiles status            # each checkout's commit, then every feature, enabled or not, and which layer decided
dotfiles apply --dry-run   # what apply would change
dotfiles apply             # converge this machine
dotfiles doctor            # drift and conflicts, changing nothing; exit 1 if any
dotfiles check             # validate the manifests and plan this machine; reads nothing in $HOME
dotfiles overlays          # the checkout directory of each overlay machine.toml lists
dotfiles adopt ~/.config/htop/htoprc   # make a managed copy's local edits the repository's version
dotfiles adopt muxy:appearance.dark_theme   # the same for an app setting changed in the app
dotfiles forget muxy:appearance.dark_theme  # drop the earlier value of a setting whose app is gone for good
```

`apply` links each tracked file into `$HOME` on its own (never a directory),
writes managed copies for files a tool rewrites (gh and htop
settings, and everything under `~/Library` on macOS), renders the generated
outputs in `~/.config/dotfiles/generated/` (the Brewfile, and the env, zsh, git
and ssh fragments), creates one-line stubs for entry points installers
write to, and installs and loads the features' LaunchAgents on macOS. It records what it installed in `~/.local/state/dotfiles/applied.json`,
so disabling a feature removes exactly what it added. It never overwrites a
file it did not create: a file in the way or a locally edited managed copy is
reported and left alone. `dotfiles adopt <path>` copies a managed copy's local
edits into its tracked file, which sync then publishes like any tracked edit. A
second run with nothing changed does nothing.

A `link` or `copy` entry that names a directory installs the files git tracks
under it, staged ones included, and nothing else. A scratch file, an editor's
backup or a gitignored file in the checkout never reaches `$HOME`, and a
checkout and an export of the same commit install the same files. `git add` a
new file to have it installed: until then `dotfiles doctor` lists it as
`waiting` and `dotfiles check` prints a note. An entry git tracks no file
under is a manifest error (exit 2). `--git-timeout` (default `30s`) bounds
each git call that reads a checkout's files.

An enabled feature that cannot run yet is held: one of its required settings
has no value, or a feature it requires is held for that reason. `apply` leaves
what the feature installed in place, installs nothing more for it, runs none
of its hooks, and reports it as a problem until the setting has a value. Only
turning the feature off removes what it installed.

Each command takes the four location flags (`--home`, `--repo`,
`--overlay-dir`, `--machine`) and only the other flags it acts on, before its
arguments; `dotfiles <command> -h` lists them, and a flag the command does not
take is a usage error that changes nothing. `apply`, `adopt` and `forget`
take `apply.lock` before they read the manifests and the state and hold it
until they have saved what they did, waiting up to `--lock-wait` (default
`1m`) for another run. The
[flag table](docs/OPERATIONS.md#configuration) has every flag.

App settings that share a file with one machine's own state, such as Muxy's
theme and Claude Code's `theme` in `~/.claude/settings.json`, are owned key by
key: a feature's prefs file lists them, and `apply` sets each one through the
app (`muxy config set` inside `Muxy.app`; an in-place edit of
`settings.json`), leaving every other key to the machine. A setting changed in
the app after apply set it is reported, never overwritten, and
`dotfiles adopt <store>:<key>` keeps it; a `[prefs]` table in a profile or
`machine.toml` gives one machine its own value (see
[Profiles and machines](#profiles-and-machines)); disabling the feature puts
back the value it replaced. See
[App settings](docs/MACHINE-FEATURES.md#app-settings). `--app-timeout`
(default `15s`) bounds each call to an app's settings tool.
Without `machine.toml` it refuses to run, since no profile would apply and it
would remove everything the profiles install.

Old stow links are converted on the first apply: a directory stow had folded
into one link becomes a real directory, the untracked files tools wrote through
that link (such as gh's `hosts.yml`) move to their place in `$HOME`, and links
to paths no feature installs any more are removed. An untracked file still in
the retired `stow/` tree that `$HOME` links to moves home too; one nothing
links to is reported, never deleted, except Finder's `.DS_Store`, which is
removed.

### Profiles and machines

| Profile | Enables |
| ------- | ------- |
| `base` | Shared environment and zsh, git, ssh, gh/atuin/htop/colorls/mise settings, helm's registry config, command-line packages, Spotlight exclusions and Night Shift all day (macOS) |
| `dev` | Development apps, VS Code extensions, Go tools, Claude Code and MCP configs, the skills Claude Code and Codex share, Claude Code's Dracula theme |
| `desktop` | Desktop and App Store apps (`brew.apps`, `brew.mas`), personal ones (`brew.desktop`: games, media, messaging, VPN; `brew.mas.personal`), OrbStack under its personal licence (`brew.dev-apps.personal`), the home cluster's command-line tools (`brew.homelab`), the RescueTime and WakaTime trackers, OpenCode and the agent telemetry collector (both reach the home cluster), the Mackup config, passkey prompts turned off (`browser.passkeys-off`), the Karabiner mouse mapping (`tool.karabiner`), Muxy with its shared settings (Dracula, FiraCode Nerd Font at 14), its command line tool and the other Macs as its remote servers |
| `server` | Nothing yet; power, remote login and firewall settings arrive with `config.sh`'s migration |
| `work` | A client's own machine, after `base` and `dev`: this repository is receive-only (`sync.publish`), `~/.sync` is left alone (`sync.aux_repos`) and Claude Code and Codex run without remote control (`claude.remote_control`, `codex.remote_control`). It installs no applications: the client's overlay lists them. See [Client machines](docs/OPERATIONS.md#client-machines) |
| `workspace` | A Coder workspace, on its own: zsh, git and gh settings, htop, and Claude Code's rules, settings, delegation policy, MCP launcher, skills and managed-settings drop-in. No packages, schedulers or publishing: the workspace image provides the tools |

No profile here names a machine. One machine's facts, such as the drive its
caches live on, go in its `machine.toml`, or in a host profile in its
context's [overlay](#overlays) (`<overlay>.<host>`) when they should be
versioned. Each overlay's README records which of its machines lists what.

| Machine | Profiles | Overlays |
| ------- | -------- | -------- |
| A desktop Mac | `base, dev, desktop`, then its host profile | `personal` and the clients worked from it |
| A Mac that is also a server | `base, dev, desktop, server` | `personal` and the clients worked from it |
| A client's machine | `base, dev, work` | that client's only |
| A Coder workspace | `workspace` | `personal` |

Override one feature, setting or app setting for one machine in `machine.toml`:

```toml
profiles = ["base", "dev", "desktop", "server"]

[features]
disable = ["tool.colorls"]

[settings]
"paths.playwright_browsers" = "~/Library/Caches/ms-playwright"

[prefs]
"muxy:terminal.font_size" = 14.0   # instead of tool.muxy's shared 16.0
```

| Table | Keys | Overrides | Checked |
| --- | --- | --- | --- |
| `[features]` | `enable`, `disable`: feature ids | the feature's `default`, then each profile in order | an unknown id is an error |
| `[settings]` | setting names, such as `"paths.playwright_browsers"` | the declaring feature's default, then each profile's `[settings]` in order | an unknown name or a value of the wrong type is an error |
| `[prefs]` | app settings, `<store>:<key>` as `dotfiles adopt` names them, such as `"muxy:terminal.font_size"` | the owning feature's prefs file, then each profile's `[prefs]` in order | a key no enabled feature owns, or a value the store cannot take, is a plan error |

A profile's `[prefs]` table works the same way for every machine that lists
the profile. Changing or removing an override takes effect on the next apply
(removing one returns the setting to the shared value); disabling the feature
still puts back the value from before dotfiles. `dotfiles check`, `doctor` and
`status` show each app setting's value and where it comes from; see
[Per-machine overrides](docs/MACHINE-FEATURES.md#per-machine-overrides).

### Overlays

This repository is public, so it names no client, private repository or
internal host. Those facts live in overlays: one private repository per
context (personal work, and each client), cloned at
`~/.dotfiles-overlays/<context>` (`DOTFILES_OVERLAY_DIR`). An overlay has this
repository's layout (`features/`, `profiles/`), and the engine loads the ones
`machine.toml` lists after this repository's:

```toml
overlays = ["personal"]
profiles = ["base", "dev", "desktop", "personal", "personal.laptop"]
```

- Every feature ID and profile name in an overlay is the overlay's name or
  starts with it and a dot (`personal.claude`, `personal.laptop`), and this
  repository's never do. So an ID says which context it comes from, and no
  overlay can replace a feature here or another overlay's.
- An overlay feature with `default = true` is on wherever its overlay is
  listed. An overlay profile can set the settings this repository's features
  declare, which is how a private value (a cache list, a path) reaches a
  public feature.
- A machine lists only the contexts it works in. A client's machine lists that
  client's overlay and nothing else, so it never holds personal facts or
  another client's.
- A listed overlay that is not cloned stops `apply` (exit 2) instead of
  removing what its features installed. Sync pulls and publishes each listed
  overlay, to its own remote, before `apply` reads it, and merges an incoming
  commit only when this machine's dotfiles plan it
  ([Sync System](#sync-system)). An overlay commit can therefore name a
  feature dotfiles is about to gain: until a machine has it, that machine
  keeps the overlay where it was.
- Taking an overlay off the list removes what its features installed on the
  next `apply`.
- An overlay's `denylist.txt` lists the names it keeps private, one per line
  (`#` comments). Before sync publishes this repository it fails if a tracked
  line names one, as a whole word in any case, or if any commit it is about to
  push does, in its files or its message: a push publishes every commit, even
  one a later commit undoes. `bin/check-private-names` runs both checks by
  hand; before pushing a branch, give it the range
  (`bin/check-private-names . origin/master HEAD`). The lists stay
  in the overlays, so public CI never sees them.

| Exit status | Meaning |
| ----------- | ------- |
| 0 | Done; for `doctor`, nothing to fix |
| 1 | Problems left for you (a file in the way, an edited copy, an app setting changed in the app, an app that is not installed, a feature held for a setting with no value, a hook that failed or ran out of time), or for `doctor`, pending changes |
| 2 | The manifests are invalid or contradict each other (unknown key or feature, a requirement disabled on purpose, a conflict, a `link` or `copy` entry git tracks no file under), the machine has no manifest, or a listed overlay is not cloned |
| 64 | Usage: an unknown command or flag, a flag the command does not take, or a target `adopt` or `forget` does not manage |
| 70 | An I/O failure, another run that held `apply.lock` past `--lock-wait`, or a run that was interrupted, Ctrl-C at a hook that holds the terminal included. An `apply` that stops this way says so in the first line of the [attention file](docs/OPERATIONS.md#shell-notice) |

## Shell Configuration

### Structure

```text
~/.config/zsh/
├── 00-init.zsh        # Zinit bootstrap
├── 20-history.zsh     # History settings
├── 30-plugins.zsh     # Zinit plugins (turbo mode)
├── 40-keybindings.zsh # Key bindings + Atuin
├── 50-aliases.zsh     # Aliases
├── 55-finder.zsh      # Finder and clipboard (macOS)
├── 60-functions.zsh   # Functions & external sources
└── 70-greeting.zsh    # Optional terminal greeting
```

PATH and the core environment (Homebrew, Go, language toolchains, editor,
pager, locale) are defined once in `~/.config/shell/env.sh` (feature
`shell.env`), followed by the enabled features' generated `env.sh`.
`~/.zshenv` sources it for every zsh, `~/.bash_profile` for login bash and
`~/.bashrc` for interactive bash, which covers
Claude Code's Bash tool. A nested shell keeps the PATH its parent built.

`~/.zshenv`, `~/.zprofile`, `~/.zshrc` and `~/.zlogin` are one-line local stubs
that source `zshenv.zsh`, `zprofile.zsh`, `zshrc.zsh` and `zlogin.zsh` in
`~/.config/zsh/`, so an installer that appends to `~/.zshrc` changes only this
machine. Local zsh modules go beside the shared ones with a number, such as
`~/.config/zsh/80-local.zsh`; `zshrc.zsh` loads only numbered modules.
`~/.gitconfig` is the machine's own file (an existing one is kept): shared
settings are in `~/.config/git/config`, which includes the generated fragments
and then `~/.gitconfig.local`, and `git config --global` writes to
`~/.gitconfig`, which git reads last. `~/.ssh/config` starts with
`Include dotfiles.conf`, which reads `~/.ssh/config.local` first and applies the
shared defaults last (`Match final`), so hosts installers append to
`~/.ssh/config` keep their own settings.

Real sessions differ from tool shells: `ls`, `du`, `ping` and `top` stay the
real commands everywhere (their replacements take different flags); eza
listings are `ll`, `la` and `lt`, ncdu is `dux`, and `reload` starts a fresh
login shell (`exec "$SHELL" -l`). The git aliases (`gs`, `gc` and the rest) are applied again
after the OMZ git plugin loads, so `gc` stays `git commit`.

### Language versions (mise)

[mise](https://mise.jdx.dev) installs Go, Node, Python and other tools and
selects their versions per directory, from each project's own files:
`.go-version`, `.nvmrc`/`.node-version`/`package.json`, `.python-version`, plus
`mise.toml` and `.tool-versions`. Shared defaults are in
`~/.config/mise/conf.d/dotfiles.toml` (feature `tool.mise`), which mise never
writes; `mise use -g` writes the machine-local `~/.config/mise/config.toml`.

```sh
mise install            # install the versions the current directory asks for
mise ls                 # what is selected here, and from which file
mise trust              # let a project's mise.toml set env vars and run tasks
```

- Real sessions activate mise at each prompt. Agents, LaunchAgents and GUI apps
  get mise's shims from `env.sh`, so they run the same versions.
- **Go** is one pinned release (the `go` line of the
  [shared defaults](features/tool.mise/home/.config/mise/conf.d/dotfiles.toml),
  the official build CI's setup-go installs) for every machine, shell, agent and
  checkout. mise does not read `go.mod` or `go.work`: their `go` and
  `toolchain` lines are the oldest Go a module accepts, and with
  `GOTOOLCHAIN=auto` (setting `go.toolchain`, exported by `env.sh`) the `go`
  command runs the pinned release unless a module needs a newer one, which it
  then downloads once through `GOPROXY`, checked against `GOSUMDB`. A project
  that wants an exact Go commits `.go-version` or a `mise.toml`. `go install`
  writes to `~/go/bin` (`go.set_gobin = false`), so its commands outlive a
  pin bump.
- The weekly update on the canary machine (setting `mise.canary`, a
  LocalHostName the context's overlay profile sets) moves the Go pin to the
  newest patch of its minor and publishes it; each machine's next sync
  installs it. A new minor is a deliberate edit to the pin.
- Node outside any project is the LTS release. Sync installs whatever the
  shared defaults name and the machine lacks.
- A project's `mise.toml` takes effect only after `mise trust`; set
  `trusted_config_paths` in `~/.config/mise/config.toml` to trust your own
  project roots, never everything.

### Local Overrides

Create `~/.zshrc.local` for machine-specific config (not synced):

```sh
# ~/.zshrc.local
export EDITOR=vim
alias work="cd ~/work/projects"
# Optional greeting (disabled by default for faster startup)
SHOW_COWSAY=true
```

## AI CLI Helpers

Interactive launchers from the generated zshrc fragment of the dev features
`agents.claude` (`features/agents.claude/zshrc.zsh`) and `agents.codex`
(`features/agents.codex/zshrc.zsh`, macOS only). `~/.zshrc.local` loads after
them, so a local definition replaces one.

Claude Code itself comes from Anthropic's native installer, never Homebrew,
whose cask trails the releases. On a machine with `agents.claude`, sync runs
the installer when `~/.local/bin/claude` is missing (it checks the binary's
SHA-256 against the release manifest), and from then on Claude Code's own
auto-updater keeps it current; `claude doctor` shows the install method, the
update channel and the last update. A `claude` in `/opt/homebrew/bin` is a
leftover cask: `brew uninstall --cask claude-code`.

| Command | Model | Effort | Behavior |
| --------- | ------- | -------- | ---------- |
| `gptmore [args...]` | GPT-6.2 Sol | `xhigh` | Connects to the local remote-control server in the current directory (`-C "$PWD"`; without it the session runs in the server's `~`) and skips Codex approvals and sandboxing. Leaves out the ChatGPT connectors (`--disable apps`) unless the launch sets `CODEX_CONNECTORS=1`. The server gives the session the delegation policy |
| `gptmax [args...]` | GPT-6.3 Astra | `max` | Same, with Astra |
| `claudemore [args...]` | `opus[1m]`, pinned to Opus 5.6 | `xhigh` | Names the session, enables Remote Control, skips Claude permission checks, and compacts near 300K tokens (`--autocompact 335000`). Leaves out the claude.ai connectors (`ENABLE_CLAUDEAI_MCP_SERVERS=false`) unless the launch sets `CLAUDE_CONNECTORS=1`, artifacts (`CLAUDE_CODE_DISABLE_ARTIFACT=1`) unless it sets `CLAUDE_ARTIFACTS=1`, and the `ScheduleWakeup` tool (`--disallowedTools`) unless it sets `CLAUDE_WAKEUPS=1`. Started on a drive under `/Volumes`, the session keeps its scratch and its commands' caches on that drive (`CLAUDE_CODE_TMPDIR`, `DOTFILES_CACHE_HOME`; docs/OPERATIONS.md). Claude Code's per-user scratch under that base (`/tmp` off the drives), `claude-<uid>`, is a working directory of the session (`--add-dir`), so a `cd` into the session's scratch persists |
| `claudemax [args...]` | `fable[1m]` | `xhigh` | Same behavior with the Fable alias |

The zsh fragment pins the `opus` and `sonnet` aliases
(`ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL`), which covers
the launchers, a plain `claude`, `copus` and `reader`. Unpinned, sessions started
minutes apart on one Claude Code build have run different Opus versions. `fable`
and `haiku` follow Claude Code's own aliases. A machine that needs another
version, or another provider's model ID, exports it in `~/.zshrc.local`.

A new model version is one change to all of these, and `ModelVersions` in
`tests/test_agent_spend.py` fails while they disagree:

- **Launchers:** `features/agents.claude/zshrc.zsh` and `features/agents.codex/zshrc.zsh`.
- **OpenCode delegate:** `MODELS` in `features/agents.opencode/home/.config/opencode/plugins/delegate.ts`.
- **Codex subagents:** `features/agents.delegation/home/.codex/agents/*.toml`.
- **Prices:** `RATES` in `features/agents.delegation/lib/agent_cost.py`, and the
  credit rates in `features/agents.delegation/bin/agent-spend`.

Sessions already running keep their model; `/model` changes it in place.

Started in a gitstead workspace's folder or one of its replicas, each launcher
starts through `gitstead ws run` instead, so the session gets a replica of its
own ([Agent workspaces](#agent-workspaces-and-fleets-gitstead)). So does plain
`claude --resume <id>`, the line Claude Code prints when a session ends; a
session resumed by its ID returns to the replica it was started in.

The model and effort defaults are listed above. The launchers forward additional
arguments. Both GPT launchers require the local Codex app
server to be running on its dedicated Unix socket: the
`com.ashtonian.codex-remote-control` LaunchAgent (see LaunchAgents). Claude's model aliases track the
provider's model mapping; the Codex model strings are pinned in these wrappers.
Availability and supported effort levels depend on the authenticated provider.
See the [official OpenAI CLI reference](https://learn.chatgpt.com/docs/cli/reference)
for Codex flags. Use the underlying CLIs directly when bypassing permissions is
not appropriate.

Every session these launchers start bypasses permissions, so connector content
(mail, calendar, Drive, Docs, and for ChatGPT also GitHub) stays out of it by
default. `CLAUDE_CONNECTORS=1 claudemore` brings the claude.ai connectors back
for that one launch, and `CODEX_CONNECTORS=1 gptmore` the ChatGPT apps.
Artifacts (pages Claude Code publishes to claude.ai) are off in these sessions
too: their tools and instructions are about 8K tokens on every request of a
session and of most of its subagents, and publishing sends content to a hosted
service. The launchers set `CLAUDE_CODE_DISABLE_ARTIFACT=1`, and
`CLAUDE_ARTIFACTS=1 claudemore` leaves it out for that one launch. The switch
is the launcher's and not `enableArtifact = false` in `settings.json`, because
once any settings file says that, no flag or later file turns artifacts back
on. A `permissions.deny` rule for the artifact MCP tools is worse than nothing:
Claude Code then falls back to a built-in `Artifact` tool twice their size.
The launchers also pass `--disallowedTools ScheduleWakeup`: that tool only
paces a `/loop` given no interval, and its description is about 1.6K tokens on
every request. `CLAUDE_WAKEUPS=1 claudemore` keeps it for a launch that will
run one; `/loop` with an interval does not need it. A plain `claude` gets
neither change. Codex
receives `--disable apps` from an attached client as a thread setting, so it
holds for that session only. The server and launchers use
`$CODEX_HOME/dotfiles-app-server.sock` (`CODEX_HOME` defaults to `~/.codex`),
with the endpoint defined by `bin/codex-app-server --print-endpoint`.
Codex reserves its default `unix://` socket for its own managed daemon and
requires explicit feature flags to match that daemon's shared settings.

The `com.ashtonian.codex-update` LaunchAgent (`bin/codex-update`) keeps the
codex cask and that server on the newest release: it checks Homebrew hourly
and upgrades the cask, clears the release's quarantine flag once it passes the
notarization and publisher check Gatekeeper makes (so no launchd job waits on a
Gatekeeper dialog), then restarts the server onto it once no session on it is
running a turn or waiting on an approval or an answer, or 24 hours after the
install regardless.
Attached `gptmore` and `gptmax` clients reconnect on their own.
`~/.dotfiles/bin/codex-update --status` shows the installed and served
versions ([Codex service](docs/OPERATIONS.md#codex-service)).

### Agent rules

Claude Code and Codex follow one set of rules, kept once:

| Source | Owner | Claude Code reads it as | Codex reads it in `~/.codex/AGENTS.md` |
| --- | --- | --- | --- |
| `features/agents.rules/home/.claude/CLAUDE.md`, every agent's rules | `agents.rules` | `~/.claude/CLAUDE.md` | First |
| `features/agents.codex/codex-rules.md`, Codex's own | `agents.codex` | Not at all | Second |
| An overlay's rules file, such as `~/.claude/rules/personal.md` | The overlay's `<context>.claude` | `~/.claude/rules/<context>.md` | After them, in feature order |
| `features/agents.claude/home/.claude/rules/claude-code.md`, Claude Code's own | `agents.claude` | `~/.claude/rules/claude-code.md` | Not at all |

Those files ride on every request of every session and of every subagent that
takes them, so they hold what an agent needs all the time. A guide needed for
only some work is a file under `features/agents.rules/home/.claude/references/`,
linked to `~/.claude/references/` for both harnesses, and the rules keep a
short section saying when to read it:

| Reference | Read before | What stays in the rules |
| --- | --- | --- |
| `~/.claude/references/upstream-writing.md` | Drafting an issue, PR, comment or review reply for a project the user does not own | That each post needs approval, the voice in one line, nothing private, no AI attribution |
| `~/.claude/references/documentation.md` | Writing or restructuring a README, guide, reference page or `CONTRIBUTING.md` | The eight topics and that each has one home, the README as the front door, one purpose per page, direct prose, and the config-table, operations and same-PR rules |

The mechanics of the host gate lock are in its `gate-lock` skill, which the
lock's own installer links for both harnesses; the rules keep which lane each
kind of work takes and what never to do to the lock. The suite holds
`CLAUDE.md` to 50,000 bytes (about 19K tokens, at 375 tokens per 1,000 bytes
measured on first requests) and checks that every reference is linked and
named by a rule. Raise the budget in the change that needs it.

A feature hands its Markdown to Codex with `agent_rules`. `dotfiles apply`
joins the enabled ones in feature order into `generated/AGENTS.md`, each after
an HTML comment naming its feature. `agents.codex` links `~/.codex/AGENTS.md`
there (`link_generated`), because Codex reads that one fixed file and has no
include. So an edit belongs in a source file. The next apply replaces anything
written into `~/.codex/AGENTS.md`, and a hand-written file at that path stays
in place, reported as in the way, until it is removed.

An overlay's rules file is also where its context restricts a repository.
Agents may read, clone and build a restricted repository; the rule names it
and says which changes need the user's explicit permission each time, such as
branches, commits, pushes, pull requests, issues, comments, releases and tags.
Both harnesses load the file in every session on the machines of that context,
and the repository's name stays in the overlay, out of this repository.

Codex includes the whole global file in every session. The separate
`project_doc_max_bytes` budget covers the repository's instruction files
together. The managed system config sets it to 65536 bytes (upstream default
32768). A larger budget admits the end of longer rules and costs more prompt
tokens only when more text is available. It can still run out before a nested
file. In a new session, use `codex debug prompt-input` locally to check for
the last expected rule. Keep the prompt private.

A repository's own rules reach the two harnesses differently. Claude Code
loads each CLAUDE.md from the repository root down to the working directory,
the files their `@path` lines import, and `.claude/rules/*.md`. Codex loads
AGENTS.md from the same directories, and where a directory has none, its
CLAUDE.md: `agents.codex.bash` sets `project_doc_fallback_filenames =
["CLAUDE.md"]` in `/etc/codex/config.toml`. Codex takes one file per
directory, so a CLAUDE.md beside an AGENTS.md is not loaded, and it neither
follows `@path` imports nor reads `.claude/rules`. `codex-rules.md` tells it
to read those itself. To see what a session gets, run
`codex debug prompt-input` in the repository: project files follow the global
rules after a `--- project-doc ---` line.

### Subagents and the delegation policy

`agents.delegation`, which `agents.claude` and `agents.codex` require, gives
both harnesses the same two read-only subagents and the policy for using them:

| Subagent | Claude Code (`~/.claude/agents/`) | Codex role (`~/.codex/agents/`) | Role |
| -------- | --------------------------------- | ------------------------------- | ---- |
| `scout` | Haiku, `medium`; Read, Glob, Grep, Bash | GPT-6 Luna, `medium` | Finds and quotes files, symbols, call sites, config keys and log lines; never judges |
| `reader` | Sonnet, `xhigh`; Read, Glob, Grep, Bash, WebFetch | GPT-6.2 Sol, `xhigh` | Answers one bounded question about named files or output, tagging each claim VERIFIED (cited) or INFERRED |

Claude Code loads user subagents in every session, a bare `claude` and
`claude -p` included; Codex offers user roles to `spawn_agent` as its
`agent_type` in every session. Each pair shares its description and
instructions word for word, and the suite checks that they still do. The
Claude Code subagents set `omitClaudeMd: true`: they start without CLAUDE.md,
the `~/.claude/rules` files and auto-memory, which were most of what each of
their requests carried (a test `scout`'s first request fell from about 31K
tokens to under 4K), and state the few rules their role needs under
`## Standing rules` after the shared instructions. A Codex role always reads
`AGENTS.md`, so its file has no such section. A Codex
role can only take capabilities away, not narrow the tool list, so the roles
turn off apps and plugins and rely on their instructions to stay read-only;
the Claude Code subagents' tool lists include Bash, so the same holds there.
The Codex roles are managed copies, not links: Codex reads a role file without
following a symlink at its last path component, and a linked role fails every
spawn with `agent type is currently not available`. An edit to a role reaches
`~/.codex/agents/` at the next `dotfiles apply`, which sync runs.

`~/.config/agent-delegation/policy.md` says what the session hands them and what
it keeps for itself, how to brief them, and that their reports are leads to
check, not facts. They are the only subagents either harness can start (below).
A `SessionStart` hook in each harness's managed settings, installed by
`dotfiles apply --sudo` (see [Agent shells](#agent-shells)), prints it
into the context of every top-level session, whichever way it starts: the
launchers, a bare `claude` or `codex`, `claude -p` and `codex exec`, a
resume, `/clear`, a fork, or after compaction. Subagents start through
`SubagentStart` instead and never see it. The hook reads the file each time,
so an edit reaches the next session or compaction with no reinstall or
restart.

| Session | Gets the policy |
| ------- | --------------- |
| `claudemore`, `claudemax`, a bare `claude`, `claude -p` | Yes, at start and after each compaction |
| `claude --resume` or `--continue`, `/clear`, a fork | Yes, again |
| `gptmore`, `gptmax`, a bare `codex`, `codex exec` | Yes, at start and after each compaction |
| A `scout`, `reader` or other subagent | No |

`dotfiles doctor` reports a Mac whose managed files predate the hook; until
`dotfiles apply --sudo` runs there, its sessions start without the policy.

In Claude Code, `scout` and `reader` are the only subagents that can work, in
every session, the launchers, a bare `claude` and `claude -p` alike. Claude Code
has no setting that allows some agent types and refuses the rest, and in bypass
mode an allow rule decides nothing, so the same managed file
(`bin/dotfiles-agents`) holds three parts:

- **Gate.** A `PreToolUse` hook on every tool runs a `jq` filter. It refuses an
  `Agent` call for any other type, a call that names none (the general-purpose
  agent), a fork, and `isolation` (a worktree, or a remote cloud agent). It also
  refuses every tool call made by an agent of any other type (`agent_type` in
  the hook input), however that agent started: a skill with `context: fork`
  starts its agent without the `Agent` tool. The refused call gets the reason
  as its result, and the session does the work itself. The gate fails closed:
  without a working `jq` (macOS ships `/usr/bin/jq`; `brew.base` and the Coder
  image install it), or on input that is not JSON, it exits 2, which refuses
  the call. It adds about 11 ms to each tool call.
- **Deny rules.** An `Agent(<type>)` rule for each built-in type
  (`general-purpose`, `Explore`, `Plan`, `claude`, `claude-code-guide`,
  `statusline-setup`, `web-fetch`) and for `fork` takes it out of the Agent
  tool's listing, so the model is offered `scout` and `reader` alone and each
  request carries about 1.2K fewer tokens (Claude Code 2.1.353). With
  `web-fetch` gone the session has `WebFetch` itself, and `reader` fetches pages
  too. A type the list misses, such as a plugin's agent or a newer built-in,
  stays listed and the gate refuses it.
- **No workflows.** `disableWorkflows: true` removes the `Workflow` tool, which
  starts agents of its own. A local `/code-review` runs as a workflow, so it
  refuses to start; Code Review on pull requests and `/ultrareview` run in
  Anthropic's cloud and this setting does not stop them.

A skill that fans out to other agent types gets the gate's refusal for those
calls, and a subagent's `isolation: "worktree"` no longer claims a gitstead
replica (`claude --worktree` still does).

Codex gets the same limit from `/etc/codex/config.toml`, where hooks are
managed: they run without a trust prompt and a user config cannot turn them
off. A `PreToolUse` hook on every tool runs a `jq` filter that refuses a
`spawn_agent` call for any role but `scout` and `reader`, one that names no role
(the `default` role), and any `fork_turns` but `"none"`: the default, `"all"`,
hands the child the parent's whole history. Codex 0.179 names the tool
`collaborationspawn_agent`, while its documentation says `spawn_agent` and a
matcher must name a tool whole, so the hook matches every tool and the filter
picks the spawn out by the end of its name. A Codex hook's input does not say
which agent made a call, so the gate cannot refuse a subagent's own work the way
Claude Code's does. It needs no such check: `spawn_agent` is the only way a
Codex session starts an agent, and a spawned agent cannot spawn another
(`agents.max_depth`, default 1). The gate fails closed the same way.

`claude-subagent-economics [--days N] [--projects DIR]` (default 30 days,
`~/.claude/projects`) prices the recent `scout`, `reader`, Explore and
general-purpose runs from the Claude Code transcripts at Opus rates, and the
break-even size of the main session re-reading what a cheaper subagent cited.

For both clients, [agent-spend](docs/AGENT-SPEND.md) reports where the money
went: main sessions and each kind of subagent, priced by model and effort and
split into re-reading the context, adding to it, writing it again after the
cache expired, and output. It also compares the cost per accepted task of two
ways of working, with explicit quality checks.

`~/.claude/statusline-p10k.sh`, the status line `settings.json` runs, is linked
by `agents.claude`, which also owns the `settings.json` keys every machine
shares ([features/agents.claude/claude.toml](features/agents.claude/claude.toml)):

| Key | Value | Why |
| --- | --- | --- |
| `model` | `opus` | What a plain `claude` starts with; the launchers pass their own |
| `effortLevel` | `xhigh` | The launchers' effort, for a plain `claude` too |
| `autoCompactEnabled`, `autoCompactWindow` | `true`, `335000` | Compact near 300K tokens, long before the 1M window fills (Claude Code starts about 35K below the window). A window saved for one model with `/autocompact` wins over this key, so the launchers pass the same number as `--autocompact`, which subagents inherit |
| `bashOutputMaxChars` | `10000` | Longer command output goes to a file, and the session gets a preview and its path (Claude Code's default is 30000) |
| `statusLine` | `bash ~/.claude/statusline-p10k.sh` | The linked status line: folder, branch, model, and how full the context window, the 5-hour limit and the weekly limit are (yellow from 60%, red from 85%) |
| `outputStyle` | `scannable` | Replies laid out for skimming ([Reply layout](#reply-layout)) |
| `maxProseWidth` | `100` | Prose wraps at 100 columns; tables and code keep the full width |
| `skipDangerousModePermissionPrompt` | `true` | The launchers start in bypass mode |
| `agentPushNotifEnabled` | `true` | Push notifications for agent sessions |
| `skillOverrides` | `name-only` for each claude.ai skill (`anthropic-skills:*`) and for `code-review` | Their descriptions, about 5K tokens, would ride on every request; listed by name, they stay invocable. `/code-review` is started by typing it |

Hooks, `env`, permissions, plugins and MCP approvals stay each machine's own:
they name what that machine runs (the agent dashboard, iTerm, telemetry). A
`[prefs]` entry in `machine.toml` gives one machine its own value, as
`"claude:effortLevel" = "high"`.

The short launchers in `lib_sh/claude.sh` (`c`, `ccont` for `claude --continue`,
`cr`, `cf`, `co` and the rest) exist only in real terminal sessions, as do
zoxide's `cd`, its `z`/`j` aliases and `AUTO_CD`. Agent and tool shells keep the
plain commands, so a model-written `cd build` cannot jump to another tree and
`cc` stays the C compiler.

### Reply layout

These parts make Claude Code's replies quick to skim, and give Codex the same
colors:

- **What Claude writes.** `agents.claude` links the output style
  [scannable.md](features/agents.claude/home/.claude/output-styles/scannable.md):
  the answer first, short titled sections, bullets with a bold lead, little
  narration between tool calls. It keeps Claude Code's own coding instructions.
- **How the terminal draws it.** `agents.claude.theme` installs the mod
  [dracula-stream](https://github.com/ashtonian/dracula-stream). Shell commands,
  code blocks and the diffs of edits have the colors VS Code gives them in its
  Dracula theme, in 69 languages. What you type is yellow, a command's output
  grey (errors red), and a reply white beside a purple bar, with Dracula colors
  for its headings, bold, inline code, links, paths and numbers. A theme file
  can't do this: it has one color for all of that text, and none for code.
- **Tables, charts and diagrams.** The mod hands these to the plugin
  [prismantis](https://github.com/NahumLitvin/prismantis) (MIT), which the
  mod's plugin list pins by SHA-256.
- **Codex.** It has no mods, so `agents.codex.bash` gives it a theme file in the
  same colors, `~/.codex/themes/dracula-stream.tmTheme`, and names it in the
  system config. A theme picked with `/theme` wins. Codex has
  [no setting for some parts](https://github.com/ashtonian/dracula-stream#codex).

The mod only draws: the stored conversation, `/copy` and token use are
unchanged. The output style does add its own text, about 700 tokens, to every
request. The mod's README lists
[what Claude Code keeps drawing itself](https://github.com/ashtonian/dracula-stream#limits).

[plugins.json](features/agents.claude.theme/plugins.json) pins the commit the
plugins come from, their versions and their options. Every apply puts both back
at it, enabled. Any other option set in `/plugin` stays this machine's own. The
pin needs Claude Code 2.1.324 or later. The prismantis options:

| Option | Value | Why |
| --- | --- | --- |
| `theme` | `dracula` | The colors of everything else here |
| `promptStyle`, `replyStyle` | `off` | dracula-stream draws prompts and replies |
| `toolRows` | `false` | dracula-stream draws commands and edits |
| `diagramHints` | `false` | Its note adds about 630 tokens to each prompt; the output style says the same in a line |
| `issueHint` | `false` | Its note has Claude offer to file issues on prismantis |

To move to a new release, read its changes, set `ref` and the versions in
`plugins.json` together, and run `dotfiles apply`. Claude Code fetches a plugin
again only when its version changes, so a change to the mod needs a new version.
Copy `codex/dracula-stream.tmTheme` from the same commit over the one in
`features/agents.codex.bash`.

Colors, symbols and lengths can be changed on one machine in
`~/.claude/dracula-stream.json`, or for one session in `DRACULA_STREAM_`
variables: see [the mod's options](https://github.com/ashtonian/dracula-stream#config).

A new session picks all of this up. To go without the reply layout, set
`"claude:outputStyle" = "default"` under `[prefs]` in `machine.toml`; that
leaves the colors. To go without the colors, disable `agents.claude.theme`,
which removes the theme and both plugins and leaves the reply layout. If
replies lose their colors:

1. Run `dotfiles doctor`. Claude Code turns the mod off while prismantis is
   missing or disabled, and `dotfiles apply` puts it back. When `claude
   plugin` itself fails, doctor reports `agents.claude.theme` with `error:`
   and the call that failed ([Agent troubleshooting](docs/OPERATIONS.md#agent-troubleshooting)).
2. Follow the mod's
   [troubleshooting steps](https://github.com/ashtonian/dracula-stream#troubleshooting).

### Agent shells

Claude Code and Codex run model-written commands in bash, not zsh.
Root-owned system configs set that up, through two features:
`agents.claude.bash` and `agents.codex.bash`, which the dev profile enables.
They stay owned by root on purpose: they turn attribution off, register the
delegation hook and limit each harness's subagents to `scout` and `reader`, so an agent running as
the user cannot rewrite them.

```sh
dotfiles apply --sudo   # install or update the files; sudo asks for your password
dotfiles doctor         # reports a file that is missing or differs from the repository
```

Every apply and doctor compares the installed files with the repository, through
the features' checks (`bin/dotfiles-agents check --json`). Sync never prompts
for a password, so after a pull that changes one of the files it reports
``agents.claude.bash: drift: … differs from the repository; run `dotfiles apply --sudo` `` and
the next shell you open says so too (see
[Shell notice](docs/OPERATIONS.md#shell-notice)). Turning a feature off removes
its files at the next `dotfiles apply --sudo`.
`bin/dotfiles-agents install|check|uninstall [claude|codex]` does the same by
hand.

| File | Effect |
| ---- | ------ |
| `/Library/Application Support/ClaudeCode/managed-settings.d/50-dotfiles.json` (`/etc/claude-code/...` on Linux) | Sets `CLAUDE_CODE_SHELL` to Homebrew bash, `CLAUDE_ENV_FILE` to the tool shell below, and `"attribution": false`, which hides Claude Code's commit trailer, PR line and session link (Claude Code 2.1.281 or later). Managed settings outrank user and project settings, a CLAUDE.md rule cannot override their attribution, and `env` merges per variable. Its `SessionStart` hook prints the delegation policy, and its `PreToolUse` gate, `Agent(<type>)` deny rules and `disableWorkflows` leave `scout` and `reader` the only subagents that can work (see [Subagents and the delegation policy](#subagents-and-the-delegation-policy)); managed hooks and deny rules run beside the user's own, and `disableAllHooks` outside managed settings cannot turn them off |
| `/Library/Application Support/ClaudeCode/dotfiles-tool-shell.sh` (`/etc/claude-code/...` on Linux) | The drop-in's `CLAUDE_ENV_FILE`, which Claude Code runs before every Bash tool command. It holds only `set +m`. The Bash tool's shell snapshot turns job control on ([anthropics/claude-code#97353](https://github.com/anthropics/claude-code/issues/97353), kept on purpose), and then `timeout N cmd \| tail` kills `tail` too and commands print `child setpgid ... Operation not permitted`. It sets nothing else: the Bash tool inherits PATH and the rest of its environment |
| `/etc/codex/config.toml` | Codex's system config layer: turns shell snapshots off and sets `AGENT_SHELL` in every command shell. Codex always starts the passwd login shell (`zsh -lc <command>`), and `~/.zshenv` hands a marked command to bash. It also names the Dracula theme, registers the delegation policy's managed `SessionStart` hook and the `PreToolUse` gate that lets `spawn_agent` start only `scout` and `reader` (see Subagents and the delegation policy, above), sets `project_doc_max_bytes = 65536` and sets `project_doc_fallback_filenames = ["CLAUDE.md"]` so a repository without an AGENTS.md gives Codex its CLAUDE.md (see Agent rules, above) |

`dotfiles-agents` never overwrites a file it did not write (exit 73), and
`~/.codex/config.toml` can still override any Codex key for one user (hooks
excepted: a managed hook stays on).

Codex has no local setting for commit and PR attribution (0.171). The signed-in
ChatGPT account's commit attribution setting decides it: when on, every session
is told to end commits with `Co-authored-by: Codex <noreply@openai.com>`, add a
"Generated with Codex" line to pull requests, and ignore earlier instructions
that disable this, so an AGENTS.md rule cannot outrank it; when off, sessions
are told not to add attribution. Keep that account setting off. A session's
rollout file under `~/.codex/sessions/` records the state it ran with as
`"git_attribution":false` or `true`.

### Agent workspaces and fleets (gitstead)

The `claudefleet` function forwards its arguments to `gitstead fleet open fleet`,
and `gitstead cd <query>` jumps to a repository. The `tool.gitstead` feature
installs [gitstead](https://github.com/ashtonian/gitstead) and runs its sync every
hour under the host gate lock ([gitstead sync](docs/OPERATIONS.md#gitstead-sync)).
It copies the settings every Mac shares to `~/.config/gitstead/config.yaml`:
agent profiles, launchers, the update policy and the default workspace
isolation. Its `launchers.muxy.sync_projects` keeps a Muxy project for every
workspace on the Mac, made, moved and removed with the workspace (never one
with live terminals), so each Mac's sidebar, and every peer's view of it
([Muxy](docs/MUXY.md)), lists them all; the scheduled sync puts back one
deleted in Muxy by hand. That file names no repository and no machine. Each overlay links a
fragment into `~/.config/gitstead/config.d/` with its context's repos,
workspaces and fleets, and with `machines:` sections that say where each Mac
keeps them; gitstead merges the files into one config. Fleet
sessions run `claudemore` or `claudemax`, which leave the claude.ai connectors
out of every launch, so gitstead's agent profiles need no
`ENABLE_CLAUDEAI_MCP_SERVERS` of their own.

Every agent works in a replica of its own. A launcher (`claudemore`,
`claudemax`, `gptmore`, `gptmax`) started in a workspace's folder, as a Muxy
project's terminal is, runs through `gitstead ws run`, which claims the first
free replica with no unfinished work, or makes the next one, up to the shared
`workspace_defaults.max_agents: 12`; past that it refuses and names what holds
each replica. Started in a replica, it runs there under that replica's lease,
and is refused while another session runs in it. A Claude session resumed by its
ID, through a launcher or plain `claude --resume <id>`, runs in the replica it
was started in, whose branch and unfinished work are its own; a busy replica
refuses it. Inside a run, `claudemore`
and `claudemax` pass Claude Code `WorktreeCreate` and `WorktreeRemove` hooks
(`--settings`), so `--worktree` gets a replica claimed from gitstead (the
managed subagent gate refuses a subagent's `isolation`), counted against the same ceiling and released
when the session ends or by `gitstead ws release <path>`. Codex has no such
hooks; its agents claim one with `gitstead ws claim` by rule. Setting
`gitstead.route_agents = false` starts the launchers where they are.

### Coordinator (OpenCode)

An always-on OpenCode server whose default agent runs on a self-hosted model and
delegates work to Claude Code and GPT Astra as background jobs, reporting back as
each finishes. Drive it from the terminal and a browser at once:

| Command | Description |
| --------- | ------------- |
| `oc` | Terminal UI on the running server, in the current directory |
| `ocweb` | Open the web UI (password copied to the clipboard; user `opencode`) |

Setup, configuration, the `delegate_*` tools, operations and security:
[features/agents.opencode/README.md](features/agents.opencode/README.md).

### Shared skills

`agents.skills` (dev profile) installs the skills both Claude Code and Codex
load that name nothing private. Each skill's files link into
`~/.claude/skills/<name>/`; `~/.codex/skills/<name>` is a single link to that
folder, so the two harnesses read one `SKILL.md`. Skills that name a context's
repositories, such as `review`, live in that context's overlay instead.

| Skill | Invoke | What it does |
| ----- | ------ | ------------ |
| `domain-research` | `/domain-research <domain> [focus areas]` in Claude Code, `$domain-research` in Codex | Researches a technical domain across standards, papers and implementations and writes a cited Markdown reference: concepts, the dimensions they vary along, term-by-term mapping matrices, semantic distinctions and open questions |
| `decision-brief` | The agent starts it when it has more than three decisions, or one complex one, to put to you; by name it is `/decision-brief` in Claude Code and `$decision-brief` in Codex | Writes the decisions as one self-contained HTML report you answer in: what each thing is, how it behaves today, the problem, the options with before and after, the trade-offs and a recommendation. Every decision is open until you answer it, an answer collapses it to one line, and each answer is saved as you give it. Its renderer refuses a decision that lacks that context |
| `html-report` | The agent starts it when you ask for an HTML or web report, or for a report served over the LAN; by name it is `/html-report` in Claude Code and `$html-report` in Codex | Writes findings, where work stands or an explanation as one self-contained HTML page: the answer first, then sections of text, examples, today beside after, lists of findings, tables and notes, and what it rests on. Its renderer refuses a report that is only its headings |
| `issue-ops` | The agent starts it when you ask it to tag, label, estimate, organise, line up, prune or review issues, or to set up lanes; by name it is `/issue-ops` in Claude Code and `$issue-ops` in Codex | Keeps a repository's GitHub issues ready for agents: one label standard, issues written so a weaker agent can do them, lanes that do not collide, a design tracked in an issue, and triage of what should close |

`domain-research` runs only when invoked by name. Claude Code keeps its
description out of the model's context (`disable-model-invocation: true`), so
sessions that do not use it carry none of it; Codex never picks it on its own
(`policy.allow_implicit_invocation: false` in `agents/openai.yaml`).
The document goes where the current repository keeps research or design
documents; the skill asks where to save it when there is no such place and
never commits or publishes it unasked.

`decision-brief`, `html-report` and `issue-ops` are the shared skills an agent
starts by itself, so their descriptions ride in the model's context. For
`decision-brief` the agent writes the brief as JSON.
`render.py` turns it into the report, or lists what is missing and exits with
status 2: a decision without its background, an example, two options and a
reasoned recommendation does not render. The report is one file with no
outside assets. `serve.py` serves it at a URL with a random token and keeps
each answer in a file beside the brief as the reader gives it, so the agent
can read them at any time. Each brief is written in a directory of its own,
since sessions can share a scratch directory, and one server keeps an answers
file: a second one on it exits with status 3 and names the first. The agent
serves it on the LAN, with `--bind` and the machine's own address, so any of
your devices can open it; without `--bind` it is on loopback. When the reader
sends, a server started with `--once` exits, which tells the agent they are
done. What the page does for the reader is in the skill's
[`SKILL.md`](features/agents.skills/home/.claude/skills/decision-brief/SKILL.md),
and the server's routes are in the first lines of `serve.py`. The report is
never published unasked; the answers are recorded where the project tracks its
decisions. It serves the rule *Decision prompts carry their own context* in
the shared rules, which covers decisions asked in the conversation.

`html-report` is for what you read and do not answer. The agent writes the
report as JSON; `render.py` turns it into one file with no outside assets, or
lists what is missing and exits with status 2. `serve.py` serves it at a URL
with a random token, on the LAN with `--bind`, takes a corrected report
without a restart and runs until it is stopped. The report's format is in the
skill's
[`SKILL.md`](features/agents.skills/home/.claude/skills/html-report/SKILL.md).

Both reports are built on `reportkit`, in `html-report`'s folder: the text a
field may hold, the checks on a source, the parts both pages draw, the
stylesheet both start from (`base.css`), and the server's link, page and
reading of a changed file. `decision-brief` imports it from the skill
installed beside it, so the two are one feature.

`issue-ops` is for repositories you own. Its label standard is one file,
`labels.json`: the families `priority`, `impact`, `size`, `difficulty`,
`status` and `type`, each value with its colour and meaning, the form of a
lane label, and the spellings it renames. `labels.py plan OWNER/REPO` lists
what holding a repository to it takes and changes nothing, `apply` makes the
changes, and `audit` lists open issues that lack a label a work item needs.
`issue.py check` refuses an issue that is only a title. `board.py OWNER/REPO`
prints an `html-report` source with one card for each open issue, which the
reader groups by lane, status or any label family, filters and searches. All
three read and write through `gh`. How lanes are cut and taken, how a design is tracked in an
issue, and what triage may close without asking are in the skill's
[`SKILL.md`](features/agents.skills/home/.claude/skills/issue-ops/SKILL.md).

If `/domain-research` is missing from Claude Code's `/` menu, check that
`~/.claude/skills/domain-research/SKILL.md` exists and links into the dotfiles
checkout (`dotfiles status` lists `agents.skills`), then start a new session.
In Codex, check that `~/.codex/skills/domain-research` resolves to the same
folder.

### Agent MCP servers

Claude Code, Codex and OpenCode get a global read-only GitHub MCP, including Actions jobs and logs.
Repositories list additional MCP servers in committed `.mcp.json` (Claude
Code) and `.codex/config.toml` (Codex) files; every entry runs
`agent-mcp <server>`, which pins each server's binary and flags in one place.
Servers load only where they are used: Serena in the Go repositories, a code
graph in the application repositories, Kubernetes, Terraform and Grafana in the
infrastructure repositories. See
[docs/AGENT-MCP.md](docs/AGENT-MCP.md).

### Agent telemetry

Claude Code, Codex and OpenCode export OpenTelemetry metrics and events to a
local collector (`bin/otel-agent`, LaunchAgent `com.ashtonian.otel-agent`). It
deletes identities and tool content and forwards the rest to the cluster's OTLP
gateway, where the Coding Agents dashboard shows tokens, cost, tools and latency
per harness and repository. Setup and operations:
[docs/AGENT-TELEMETRY.md](docs/AGENT-TELEMETRY.md).

### Host metrics

Where an overlay profile turns it on, `macos.host-metrics` runs `node_exporter` and `macmon serve` on
loopback and writes thermal pressure, battery and SMART readings for them to
serve (`bin/host-metrics`). The telemetry collector scrapes them every minute
and forwards the samples through their own disk queue to the cluster, where the
Macs dashboard shows power, temperatures, fans, pressure, SSD wear and writes,
and battery health, and Mimir's ruler alerts on SSD and battery health. Setup
and operations: [docs/HOST-METRICS.md](docs/HOST-METRICS.md).

AI-assisted development workflows from `lib_sh/claude.sh`:

| Command | Description |
| --------- | ------------- |
| `cworktree <branch>` | Create worktree + Claude session |
| `cresume` | Resume Claude session |
| `ccontinue` | Continue last session |
| `copus` | Use Claude Opus model |
| `cdoc` | Generate `CLAUDE.md` |
| `creview` | Review branch changes |
| `csecurity` | Security audit |

## Spotlight exclusions

Feature `macos.spotlight` keeps Spotlight out of folders that hold no
documents: app caches and databases under `~/Library/Application Support`,
`~/Library/Logs`, the pnpm store, Go toolchains, `/usr/local` and the Command
Line Tools. `apply` does not run it; after installing the feature, and after
editing the list, run:

```sh
spotlight-exclusions apply    # add the folders in ~/.config/spotlight/exclusions
spotlight-exclusions check    # exit 1 if a folder on the list is not excluded
```

The list, the commands and troubleshooting:
[docs/SPOTLIGHT.md](docs/SPOTLIGHT.md).

## Local Network allow-lists

macOS Local Network privacy blocks each program from the Mac's own subnets
until it is granted, and Homebrew's ad-hoc signed tools lose their grant at
every upgrade (`connect: no route to host`). Feature `macos.local-network`
writes Apple's address allow-lists instead, so every program reaches the listed
networks: an overlay profile enables it and sets `local_network.ethernet` and
`local_network.wifi`, then

```sh
dotfiles apply --sudo     # write the lists; restart the Mac to put them into effect
```

`dotfiles doctor` lists it as waiting until the restart. Details and
troubleshooting: [docs/LOCAL-NETWORK.md](docs/LOCAL-NETWORK.md).

## Night Shift all day

Feature `macos.night-shift` (base profile) keeps Night Shift on around the
clock at `night_shift.kelvin` (3500 K). macOS has no all-day mode: its 00:00
to 23:59 schedule still fades the display to neutral for a few minutes around
midnight. The feature sets that schedule and the temperature on every apply.
Its LaunchAgent puts Night Shift in a forced-on state that skips the fade, at
login and at 23:50 each night. It builds a small CoreBrightness helper on each
Mac; no root, and nothing to approve.

```sh
dotfiles-night-shift status     # temperature, schedule, mode and override now
dotfiles-night-shift check      # exit 1 unless it is on all day at the setting
```

Set `night_shift.kelvin` in `machine.toml` for a warmer or cooler Mac.
Turning the feature off puts back the settings the Mac had before. Details,
the display daemon's behaviour and troubleshooting:
[docs/NIGHT-SHIFT.md](docs/NIGHT-SHIFT.md).

## Passkeys off

Feature `browser.passkeys-off` (desktop profile) stops websites, browsers and 1Password from
offering, creating or auto-filling passkeys; passwords and security keys keep working. It
installs the Passkeys Off extension for Brave and Chrome and the `passkeys-off` command. Once
per Mac:

```sh
passkeys-off apply    # Firefox prefs in every profile's user.js; restart Firefox
passkeys-off check    # exit 1 until each browser profile has the extension loaded
```

Loading the extension, the 1Password and Passwords app settings, and troubleshooting:
[docs/PASSKEYS.md](docs/PASSKEYS.md).

## Mouse buttons

The Logitech G502 X carries its own button setup in onboard memory, so no Mac needs a mouse
app: back and forward switch Spaces, full-screen apps included (Ctrl+Left and Ctrl+Right),
the front paddle opens Mission Control (Ctrl+Up), and the DPI buttons step through 800 to
3200 in the mouse. `bin/g502-onboard` programs it, once per mouse:

```sh
~/.dotfiles/bin/g502-onboard           # prints what would change
~/.dotfiles/bin/g502-onboard --write   # backs up, writes, reads back
```

Why the mouse rather than G HUB, Karabiner or LinearMouse, restoring a backup, removing
G HUB, and troubleshooting: [docs/MOUSE.md](docs/MOUSE.md).

## Muxy remote servers

Feature `tool.muxy` (desktop profile) makes each Mac's Muxy list the other Macs of
every context it works in as remote servers. Each context's overlay names its Macs:
`Host` aliases in an `ssh_config` fragment, and a list linked to
`~/.config/muxy/servers.d/<context>.toml`. `muxy-reconcile`, run by the LaunchAgent
`com.ashtonian.muxy-reconcile` at load, when a list is added or removed, when apply
rewrites its generated files, and hourly,
rewrites only the `[[servers]]` tables of Muxy's `settings.toml`: it leaves out the Mac
it runs on, keeps the ids of entries that already reach the same Mac (Muxy ties tabs to
them), keeps entries added by hand, and writes only what Muxy's own parser accepts. A Mac
whose `machine.toml` sets `muxy.reconcile` to `report` only logs what it would change
([Rollout](docs/MUXY.md#rollout)).
`~/.local/bin/muxy` runs the app's own `muxy`, which is also what Muxy on the other Macs
starts over SSH. While Muxy's own server copy `~/.local/bin/.muxy` exists, apply leaves
`~/.local/bin/muxy` alone (a running server may execute from it); the copy is retired by
hand at a planned server restart only. Neither apply nor `muxy-reconcile` stops, restarts
or upgrades a Muxy server. One Mac leaves out, adds or renames servers, or changes how one
is reached, in files only it has (`muxy.exclude_servers` in `machine.toml`, a local list,
`~/.ssh/config.local`).

At a zsh prompt, `muxy` on its own opens the app with the spinners beside working agents
turning, even while macOS's Reduce Motion is on; `muxy <command>` is the command line tool
([The `muxy` shell function](docs/MUXY.md#the-muxy-shell-function)).

Once per Mac:

```sh
dotfiles doctor            # "waiting ~/.local/bin/muxy": Muxy's own server copy is here; leave it
ssh <alias> true           # once per listed Mac: accept its host key
muxy-reconcile --mode report   # what it would change, checked by Muxy; writes nothing
```

The algorithm, configuration, exit statuses and troubleshooting:
[docs/MUXY.md](docs/MUXY.md).

## Helm OCI charts

Feature `tool.helm` (base profile) gives helm a registry config of its own,
`~/.config/helm/registry/config.json` (setting `helm.registry_config`), which
every shell and agent exports as `HELM_REGISTRY_CONFIG`. When helm's registry
config names no registry, helm looks every registry up in the system credential
store; on macOS that is the keychain, and a lookup for a registry it holds a
login for fails in agent and SSH sessions (`keychain cannot be accessed because
the current session does not allow user interaction`), so
`kustomize build --enable-helm` failed on public OCI charts. `dotfiles apply`
creates the file once, mode 0600, with the placeholder entry
`"registry.invalid": {}`, because an empty `"auths"` still names no registry.
kustomize runs helm with a temporary `HELM_CONFIG_HOME`, so the variable, not
helm's default path, is what reaches it.

apply never links, copies over or changes the file after creating it:
`helm registry login` keeps its credentials there, base64-encoded rather than in
the keychain, and turning the feature off leaves the file and its logins. On
macOS, registries logged in to before, which helm kept in the keychain, need
`helm registry login` again. `dotfiles doctor` reports a file that names no
registry, or that other users can read, for you to fix by hand. For a registry
its own file has no login for, helm still reads Docker's config next; when a
pull still reaches the keychain, see
[Agent troubleshooting](docs/OPERATIONS.md#agent-troubleshooting).

## Multi-Machine Setup

This repo is designed to sync across multiple machines via LaunchAgent (every 4 hours). Each machine converges on the features its profiles enable and installs their missing packages; app settings backup returns with rollout step 8 (see [Mackup](#mackup-app-config-backup)).

A machine set up before the feature engine needs its `machine.toml` and a
current Go before the migration reaches it; see
[Moving an existing machine to the feature engine](docs/OPERATIONS.md#moving-an-existing-machine-to-the-feature-engine).

### After install on a new machine

1. **Git signing and GitHub authentication.** Follow
   [Git identity and signing](docs/OPERATIONS.md#git-identity-and-signing)
   to check the effective name, verified email, signing key and GPG program
   in each synced repository. The public config supplies the name. The
   context overlay or local Git config supplies the email.

   Then write `~/.config/dotfiles/trusted-signers`, the keys whose commits
   this machine installs
   ([Trusted signers](docs/OPERATIONS.md#trusted-signers)). Until it exists,
   sync merges no commit it receives, and says so in `logs/sync.log` and in
   each new terminal.

2. **Machine-specific packages** — create `Brewfile.local` in `~/.dotfiles/` (gitignored; sync installs it after the generated Brewfile):

   ```ruby
   brew "some-package-only-on-this-machine"
   cask "some-app"
   ```

3. **Machine-specific shell config** — create `~/.zshrc.local`

4. **Machine-specific SSH hosts** — create `~/.ssh/config.local`

5. **LaunchAgents**: `dotfiles doctor` lists the ones still waiting for a setup
   step (`otel-agent enroll`, OpenCode's local files);
   apply loads each once its step has run

6. **Agent shells and other root-owned files**: `dotfiles apply --sudo` (see [Agent shells](#agent-shells)
   and [Local Network allow-lists](#local-network-allow-lists)); `dotfiles doctor` and the shell
   notice say when it is needed again. Check `dotfiles doctor` after a restart.

### How multi-machine sync works

- **Packages**: The `brew.*` features hold the curated package lists, split by role; `dotfiles apply` writes the enabled ones into `~/.config/dotfiles/generated/Brewfile`. Sync installs missing packages with `--no-upgrade` and disables Homebrew auto-update for this operation. Weekly updates own upgrades. Use `Brewfile.local` for machine-specific packages.
- **Features**: Sync runs `dotfiles apply` right after the merge. Files are linked one at a time, so no directory in `$HOME` is a link into the repository and a tool writing next to its config never writes into the repository.
- **Git sync**: Repositories with an unfinished merge, rebase, cherry-pick or bisect are skipped. Sync creates signed commits and merges and verifies signatures locally. A repository without a complete signing identity (user.name, user.email, user.signingkey and a working gpg.program) is only fast-forwarded: an overlay that supplies the identity still arrives, and the apply after it installs the identity. Its local edits, local commits or a diverged branch then fail the run until the identity is set. Source conflicts abort the merge; backup repositories retain their local-wins merge policy. Detached HEADs and branches without a matching `origin` tracking branch are skipped.
- **Receiving**: The dotfiles checkout and the overlays take an incoming commit only when a key in this machine's `~/.config/dotfiles/trusted-signers` vouches for it, checked before the engine is built from it or a manifest planned with it ([Trusted signers](docs/OPERATIONS.md#trusted-signers)).
- **Publishing**: Each attempt names its range once, the commit it fetched and the commit it will push, and every check reads those two: the signature of each outgoing commit, the Gitleaks scan (redacted output; auxiliary repos are not scanned), the private-name check over each outgoing commit's files and message, the push of that commit by name, and GitHub's verification of each. A commit made while the checks ran stays local for the next run. Missing tools, scan failures, signing failures and merge failures stop publication. GitHub verification is checked after the push and does not undo publication on failure; bad_email requires correcting the signing identity. The commit sync makes carries the date and names no machine.
- **Locking**: macOS `lockf` holds `logs/sync.flock` open during sync and during the weekly update, so packages never upgrade while a sync runs `brew bundle` or `dotfiles apply` (`lib_sh/sync-lock.sh`). A sync that finds the lock held skips its run; the update waits up to `UPDATE_LOCK_WAIT` seconds (30 minutes) and runs its own sync inside its lock. Outside a terminal's foreground, a sync run is stopped, with everything it started, after `SYNC_RUN_TIMEOUT` seconds (2 hours), each `claude` or `codex` call in it after `SYNC_AGENT_CLI_TIMEOUT` (60 seconds), each `go build` of the engine after `SYNC_BUILD_TIMEOUT` (10 minutes), and an update run after `UPDATE_RUN_TIMEOUT` (4 hours), because launchd starts no new run of a job while one is still running, and a run that never returned would otherwise stop them all and hold the lock. A run in the foreground of a terminal has no deadlines, so sudo can ask there for a password ([Deadlines](docs/OPERATIONS.md#deadlines)). Each run gives the Go, mise and uv it starts caches of its own on the internal disk, so a scheduled run never waits on a macOS prompt for caches kept on an external drive ([Run caches](docs/OPERATIONS.md#run-caches)). The file remains after exit, and its presence does not mean the lock is held. Check availability with `sync.sh check`.
- **Failures**: Sync returns a nonzero status when an operation fails, logs each failure as an `ERROR:` line in `logs/sync.log`, and records the run's end in `sync-failed` (above). A run that finds no network does no work, exits 0 and records nothing, so a machine that stays offline shows as one whose last completed sync grows old.
- **Local overrides**: `machine.toml`, the stubs, `.gitconfig.local`, `.zshrc.local`, `.ssh/config.local`, `Brewfile.local` and `~/.config/spotlight/exclusions.local` are never tracked.

## Mackup: App Config Backup

Sync does not run Mackup. Its configuration here would copy credential files
(`.codex/auth.json`, `.kube/config`, `.npmrc` and others) into the backup
repository, so automatic backups stay off until they return behind the guards
described in [the Mackup design](docs/MACHINE-FEATURES.md#mackup).

Until then:

- Never run `mackup link install`, `mackup link` or `mackup link uninstall`.
  Link mode moves your files into the store and leaves symlinks behind, and
  current macOS apps refuse to read or save symlinked preferences.
- Never run `mackup restore` without naming one app. Restore deletes the
  original before copying, resets every restored file to mode 0600, and
  replaces a dotfiles link with a copy.
- Mackup older than 0.9.0 runs link mode for a plain `mackup backup`; check
  `mackup --version` first.

## Key Bindings

| Key | Action |
| ----- | -------- |
| `Ctrl+R` | History search (Atuin) |
| `Ctrl+F` | Accept autosuggestion |
| `Option+Left/Right` | Word navigation |
| `Ctrl+A/E` | Line start/end |

## Troubleshooting

### Slow Shell Startup

```sh
# Profile startup time
time zsh -i -c exit

# Check plugin load times
zinit times

# Inspect loaded plugins before repairing a specific cache
zinit list
```

### A file is in the way

```sh
dotfiles doctor            # lists each problem with its path
dotfiles apply --dry-run   # what apply would change
```

`apply` never overwrites a file it did not create; it reports it and carries
on with everything else. Compare the file with the tracked one the message
names, keep what you need, move it aside, and run `dotfiles apply`. Editing a
linked file needs no apply. A managed copy edited here (`edited here since
dotfiles last wrote it`) is kept with `dotfiles adopt <path>`, or replaced with
the repository's version by deleting it and running `dotfiles apply`. See
[feature engine troubleshooting](docs/OPERATIONS.md#feature-engine-troubleshooting).

### Sync Issues

```sh
# Check sync log
tail -50 ~/.dotfiles/logs/sync.log

# Run sync manually with verbose output
~/.dotfiles/sync.sh sync 2>&1

# How the last full runs ended: the time, then a failed run's errors
cat ~/.local/state/dotfiles/sync-failed ~/.local/state/dotfiles/sync-completed
```

A line `<checkout> stays at its current commit: ...` means an incoming commit
was refused or held back; [Sync failures](docs/OPERATIONS.md#sync-failures)
lists each message.

## Adding New Dotfiles

### As a feature (recommended for configs you edit)

```sh
# 1. Create the feature; home/ mirrors $HOME
mkdir -p ~/.dotfiles/features/tool.myapp/home/.config/myapp
mv ~/.config/myapp/config.toml ~/.dotfiles/features/tool.myapp/home/.config/myapp/
cat > ~/.dotfiles/features/tool.myapp/feature.toml <<'EOF'
id = "tool.myapp"
description = "myapp settings"
category = "tools"

[provides]
link = [".config/myapp"]   # each file under it, linked one by one
EOF

# 2. Enable it in a profile (or one machine's machine.toml), then link it
$EDITOR ~/.dotfiles/profiles/base.toml
dotfiles apply

# 3. Commit it: sync never publishes new files
git -C ~/.dotfiles add features/tool.myapp profiles && git -C ~/.dotfiles commit -S -m "myapp: add config"
```

Use `copy` instead of `link` for a file the tool rewrites, so its edits show as
drift instead of landing in the repository.

## Package and AWS Helpers

The shared package manifest uses maintained `fastfetch` and `tlrc` clients in
place of removed or disabled clients, and uses Rustup for Rust toolchains. On a
fresh machine, initialize Rust with `rustup default stable`. Disabled or removed
casks are excluded from the shared manifest; existing applications are preserved.

`assume_role` and `rename_aws_profile` respect `AWS_SHARED_CREDENTIALS_FILE` and
`AWS_CONFIG_FILE`. Profile updates validate the response first, lock cooperating
writers, and replace files with mode `600`. Credentials are passed over stdin,
never printed or placed in command arguments. Profile renames reject collisions
before changing either file.

`assume_role ROLE_ARN SESSION_NAME PROFILE_NAME [REGION]` writes the returned
session to the named profile; the region defaults to `us-east-1`.
`rename_aws_profile OLD NEW` renames exact profile sections. See
[the helper map](STRUCTURE.md#shell-libraries) for inventory exporters.

## Resources

- [Zinit](https://github.com/zdharma-continuum/zinit)
- [Mackup](https://github.com/lra/mackup)
- [Atuin](https://atuin.sh/)
- [Dracula Theme](https://draculatheme.com/)

## Validation

Run the local regression suite without updating packages, contacting model APIs,
changing real credentials, or committing/pushing repository changes:

```sh
python3 -B -m unittest discover -s tests -t . -v      # everything
python3 -B -m unittest tests.test_sync -v             # one file
python3 -B -m unittest tests.test_sync.SyncLock -v    # one class
```

`tests/` holds one file per area, named for what it tests, and
[`support.py`](tests/support.py) holds what they share: the fixture every test
starts from (a temporary home, a stub `launchctl` and `sudo`), repositories
that sign with throwaway keys, and the engine's sources. Run from the
repository root, so a file imports it as `tests.support`.

The suite uses temporary files and mock external commands. Git operation guards
use temporary clones. `RealFeatures` builds the engine with the installed Go and
applies the repository's own features to temporary homes. `DotfilesAgents` checks
the system configs and delegation hooks against a temporary system root.
`TestedMerge` runs CI's merge check against canned GitHub API answers and needs
`jq`. Engine unit tests:
`go test -race ./...`. Engine lint: `golangci-lint run ./...` with golangci-lint
2.16.0 and the repository's [`.golangci.yml`](.golangci.yml), whose ruleguard
rules are in `internal/gorules`; `GOOS=linux golangci-lint run ./...` lints the
files only Linux compiles. Kernel-lock checks require macOS `lockf`; the agent
dashboard checks require Node.js; OpenCode worker checks require Bun and the
plugin dependencies OpenCode installs in `~/.config/opencode` (or a directory
holding `node_modules/@opencode-ai/plugin` named by
`DOTFILES_TEST_OPENCODE_DEPS`).

A test whose platform or tool is missing skips itself. That is the right
answer on a developer's machine and hides a test that never runs in CI, so CI
runs the suite through [`run-suite.py`](.github/scripts/run-suite.py), which
fails the run on a skip unless an `--allow-skip REGEX` in the workflow matches
its reason, and on a pattern that loads no test:

```sh
python3 -B .github/scripts/run-suite.py --allow-skip '^Muxy\.app required'
```

Use `git diff --check` to check whitespace. Warm `time zsh -ic exit` measures
configuration loading; it does not exercise every plugin deferred until after
the first prompt.

Script lint is one command, over the files git tracks:

```sh
.github/scripts/lint.py                  # all four kinds
.github/scripts/lint.py shell python     # only these
```

| Kind | Linter | Files |
| --- | --- | --- |
| `shell` | shellcheck 0.12.0 | sh and bash scripts |
| `zsh` | `zsh -n` | zsh scripts |
| `python` | Ruff 0.17.8 with [`ruff.toml`](ruff.toml) | Python scripts and tests |
| `workflows` | actionlint 1.7.12 | `.github/workflows` |

A file's first line names its interpreter, and a file without one goes by its
extension, so a new script is linted without joining a list. `ruff.toml` names
the oldest Python a script here runs on, macOS's own 3.9, and the 120 columns
the scripts are written to. There is no list of accepted findings: fix what a
linter reports, or silence the one line with the linter's own directive and
say why. `lint.py` exits 0 clean, 1 on findings, 64 on a kind it does not
know and 69 when a linter is not installed.

[`install-linters.sh DIR`](.github/scripts/install-linters.sh) installs the
three pinned releases into `DIR` for macOS on Apple silicon, each checked
against its SHA-256 before it is unpacked; on another machine install the same
versions another way. It exits 65 when a download does not match its digest
and 69 when one fails.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LINTERS_CONNECT_TIMEOUT` | `15` | Seconds to wait for a connection |
| `LINTERS_DOWNLOAD_TIMEOUT` | `300` | Seconds one download may take |

Documentation lint requires Node.js/npm:

```sh
npx --yes markdownlint-cli2@0.25.0 \
  "*.md" "docs/*.md" features/agents.opencode/README.md \
  features/agents.opencode/home/.config/opencode/agents/coordinator.md
```

The [Markdown configuration](.markdownlint.json) permits wide command tables and
keyboard markup, and keeps table spacing consistent.

CI ([`ci.yml`](.github/workflows/ci.yml)) runs the engine's lint and tests on
macOS and Linux, this suite and the script lint on macOS and the Finder checks
on macOS 27, for pushes to `master` and pull requests from this repository's
own branches; gofmt runs once, on Linux. The suite's job installs what the
tests skip without (bash 4 or later, fzf, gitleaks, the pinned linters, Bun
and the OpenCode plugin API) and allows two skips: Muxy.app and a Codex
release, which a runner does not have. Every job has a timeout, and every
action is pinned to a commit with its version beside it; a test holds the
workflow to both. A push to `master` skips all of them when it lands exactly a merge
that CI already tested: the pushed commit is a merge whose first parent is the
previous tip, and the latest pull request run for its second parent came from
this repository, passed every job on its first attempt, and tested a merge
commit with the same tree and the same parents in the same order. That is a
"Create a merge commit" merge made while `master` still points where the pull
request run tested it. The push run's `merge` job
([`tested-merge.sh`](.github/scripts/tested-merge.sh)) logs which run it reused,
or why it runs everything. Every other push runs them all: single-parent pushes
such as `auto: sync`, squash and rebase merges, merges made after `master`
moved, and pushes whose pull request run is missing, failed, re-run or
unreadable. Re-running a push run also runs them all. A pull request from a
fork runs nothing, and its skipped jobs count as passing, so check an outside
change by pushing its commits to a branch here.

Dependabot ([`dependabot.yml`](.github/dependabot.yml)) opens one grouped pull
request a month for the actions and one for the Go modules. GitHub signs its
commits with the key it merges with, which a machine trusts for merges only,
so sign them yourself before merging
([What a `merges` key refuses](docs/OPERATIONS.md#what-a-merges-key-refuses)).

## Security

This repository is public and auto-pushed. Keep credentials, keys, private host
details, local overrides, and job output outside tracked source. Ignore rules and
secret scans cannot establish that every file is safe to publish. Review new
files and use private remotes for auxiliary backups. See
[sync recovery](docs/OPERATIONS.md#sync-failures) for signing, scans, conflicts, and
post-push verification failures.

It is also auto-pulled: every machine merges the default branch and runs what
it holds, the engine, its hooks and its LaunchAgents, every four hours. Push
access to the remote is therefore code execution on every machine, so sync
installs an incoming commit only when a key in the machine's own
`~/.config/dotfiles/trusted-signers` vouches for it, and installs nothing from
a checkout left off its default branch
([Trusted signers](docs/OPERATIONS.md#trusted-signers), with its limits). The
installer's optional passwordless-sudo rule is checked with `visudo` before it
is installed, and the sync and update logs are readable by their owner only.

OpenCode listens on loopback by default, with HTTP basic auth and no TLS.
`OPENCODE_HOSTNAME` opts in to another address; configure network protection
before enabling access from other devices; see
[OpenCode security](features/agents.opencode/README.md#security).
