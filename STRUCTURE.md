# Dotfiles structure

The [README](README.md) covers installation and interfaces.
[Operations](docs/OPERATIONS.md) covers configuration, restore, and troubleshooting.
This file maps the checked-in implementation.

## Directory layout

```text
~/.dotfiles/
├── install.sh               # Bootstrap: Go, engine build, machine manifest, apply, packages, LaunchAgents
├── config.sh                # Optional system/app preferences
├── sync.sh                  # Signed Git publication, engine build and apply, packages, native Claude Code
├── go.mod                   # The feature engine's Go module
├── .golangci.yml            # golangci-lint configuration for the engine
├── cmd/dotfiles/            # Engine command: init, apply, doctor, status, check, overlays, adopt, forget
├── cmd/drive-exec/          # The launcher the drive jobs run under, so one grant per kind of drive covers them (macOS)
├── internal/manifest/       # Feature, profile and machine manifests from the repository and overlays; strict parsing and validation
├── internal/resolve/        # Defaults, profiles, machine overrides; requirements, conflicts, platforms, settings
├── internal/inventory/      # The files a checkout offers to install: the ones git tracks, or every file of an export
├── internal/plan/           # Links, managed copies, generated outputs, stubs, LaunchAgents and app settings to install; held features
├── internal/apply/          # Converge on a plan; unfold old stow links, retire, adopt, LaunchAgents, app settings, feature hooks and checks in their own process groups, the terminal lent to sudo hooks, state, teardown, locking
├── internal/launchd/        # LaunchAgent plist reading; launchctl print, bootstrap and bootout in gui/<uid>
├── internal/prefs/          # App settings owned key by key: prefs files, and the Muxy and Claude Code stores
├── internal/atomicfile/     # Write beside, then rename into place
├── internal/gorules/        # The ruleguard rules golangci-lint runs
├── internal/driveexec/      # drive-exec: start a job's command, pass stop signals on, start nothing while a drive without a grant is mounted; the grant probe and check (standard library only)
├── features/<id>/           # feature.toml, home/ (mirrors $HOME), fragments such as gitconfig, launchagents/, prefs files
├── profiles/                # Named feature sets, one file each (README.md, Profiles and machines)
├── .github/workflows/ci.yml # Engine lint and tests on macOS and Ubuntu; shell suite and script lint on macOS; Finder checks on macOS 27
├── .github/scripts/tested-merge.sh # Lets a push to master skip the jobs its tested pull request merge already passed
├── .github/scripts/lint.py  # shellcheck, zsh -n, Ruff and actionlint over the scripts git tracks
├── .github/scripts/install-linters.sh # The pinned linters, each checked against its SHA-256
├── .github/scripts/run-suite.py # The Python suite, failing on a skip the workflow does not allow
├── .github/actionlint.yaml  # The runner label actionlint does not know
├── .github/dependabot.yml   # One grouped pull request a month for the actions, one for the Go modules
├── ruff.toml                # The oldest Python the scripts run on, and their line width
├── bin/                     # Executable entry points
├── lib_sh/                  # Libraries sourced by Zsh or config.sh
├── tests/                   # Regression suite: one test_<area>.py per area; support.py holds what they share
├── docs/OPERATIONS.md       # Configuration and operations
├── docs/AGENT-TELEMETRY.md  # Agent OpenTelemetry to the cluster (otel-agent)
├── docs/HOST-METRICS.md     # Hardware metrics to the cluster (macos.host-metrics)
├── docs/AGENT-MCP.md        # Per-repository MCP servers through agent-mcp
├── docs/SPOTLIGHT.md        # Spotlight privacy exclusions (macos.spotlight)
├── docs/LOCAL-NETWORK.md    # Local Network privacy allow-lists (macos.local-network)
├── docs/NIGHT-SHIFT.md      # Night Shift on all day at one temperature (macos.night-shift)
├── docs/PASSKEYS.md         # Passkey prompts off (browser.passkeys-off)
├── docs/MOUSE.md            # The G502 X's buttons, programmed into the mouse (bin/g502-onboard)
└── docs/MUXY.md             # The other Macs as Muxy remote servers (tool.muxy)

~/.sync/                    # Separate repos, outside the dotfiles repo
├── mackup/<LocalHostName>/  # Earlier app backups; sync no longer runs Mackup (rollout step 8)
└── colorls/                 # Theme checkout
```

## Features

Each directory under `features/` is one feature; `home/` mirrors `$HOME`, and
`apply` links every file git tracks under a `link` entry on its own. `retire` lists where
the old stow package linked a file, so `apply` removes the link on a machine
where the feature is off. A `launch_agent` is a plist template under the
feature's `launchagents/`, installed into `~/Library/LaunchAgents` and loaded.
A feature's `hooks/` holds the scripts its `[hooks]` and `[check]` tables name
([MACHINE-FEATURES.md](docs/MACHINE-FEATURES.md#hooks-and-checks)).

| Feature | Profiles | Platforms | Installs |
| ------- | -------- | --------- | -------- |
| `agents.agent-mcp` | dev | darwin, linux | `~/.config/agent-mcp`, `~/.local/bin/agent-mcp`, `~/.config/mise/conf.d/agent-mcp.toml` (mise pins of github-mcp-server and codebase-memory-mcp), the credential helpers in `~/.claude/mcp` (`github-headers.sh`, `context7-headers.sh`, `grafana.sh`) |
| `agents.claude` | dev | all | `~/.claude/rules/claude-code.md`, `~/.claude/statusline-p10k.sh`, `~/.claude/output-styles/scannable.md`, `~/.local/bin/claude-subagent-economics`; zshrc fragment: `claudemore`, `claudemax`, `claudefleet`, `claudeclean`; setting `claude.remote_control`; requires `agents.delegation` and `agents.rules`; sync installs Claude Code natively where it is on |
| `agents.claude.theme` | dev | all | copies `~/.claude/themes/dracula.json`; hooks that install the Claude Code plugins in `plugins.json` at its commit: the mod [dracula-stream](https://github.com/ashtonian/dracula-stream), which colors code, commands, diffs, prompts and replies as VS Code's Dracula does, and prismantis, for tables, charts and diagrams; Claude Code setting `theme` |
| `agents.codex` | dev | darwin | `~/.codex/AGENTS.md` (a link to `generated/AGENTS.md`); `agent_rules` fragment `codex-rules.md`; LaunchAgents `com.ashtonian.codex-remote-control` and `com.ashtonian.codex-update` (with the codex cask); setting `codex.remote_control`; zshrc fragment: `gptmore`, `gptmax`; requires `agents.delegation` and `agents.rules` |
| `agents.claude.bash` | dev | darwin, linux | Root-owned `managed-settings.d/50-dotfiles.json` and the `dotfiles-tool-shell.sh` it names through `bin/dotfiles-agents` hooks (`sudo`): checked by every apply, installed by `dotfiles apply --sudo`, removed when off; bash for agent commands, attribution off, the delegation policy, and `scout` and `reader` as the only subagents that can work |
| `agents.codex.bash` | dev | darwin, linux | Root-owned `/etc/codex/config.toml`, the same way: bash for agent commands, the delegation policy, and `scout` and `reader` as the only roles `spawn_agent` starts; links `~/.codex/themes/dracula-stream.tmTheme`, the theme it names |
| `agents.rules` | dev (required) | all | `~/.claude/CLAUDE.md`, `~/.claude/references/upstream-writing.md` and `documentation.md`; the first `agent_rules` fragment |
| `agents.skills` | dev | all | Skills Claude Code and Codex share, linked once into `~/.claude/skills/<name>` and once as `~/.codex/skills/<name>` pointing at the same folder: `domain-research`, `decision-brief`, `html-report`, `issue-ops` |
| `agents.delegation` | dev (required) | all | `~/.local/bin/agent-spend`, `~/.config/agent-delegation/policy.md`, `~/.claude/agents/{scout,reader}.md`, `~/.codex/agents/{scout,reader}.toml` |
| `agents.gascity` | opt-in | darwin | [Gas City fleet](features/agents.gascity/README.md), its Homebrew dependencies, reviewer and planning prompts, `fleet-slot-check` and `fleet-plan` |
| `agents.opencode` | desktop | all | `~/.config/opencode`; on macOS LaunchAgent `com.ashtonian.opencode` (after its local setup); its teardown hook removes that setup |
| `agents.otel-agent` | desktop | darwin | `~/.config/otel-agent`; LaunchAgent `com.ashtonian.otel-agent` (after `otel-agent enroll`); its teardown hook removes the enrollment, collector and queue |
| `backup.mackup.config` | desktop | darwin, linux | `~/.mackup.cfg` |
| `browser.passkeys-off` | desktop | darwin | `~/.local/share/browser-extensions/passkeys-off` (copy), `~/.local/bin/passkeys-off` |
| `browser.stopthemadness` | opt-in | darwin | [StopTheMadness Pro](features/browser.stopthemadness/README.md) for Firefox (a user policy for the App Store app's signed add-on) and Brave and Chrome (native messaging hosts, `~/.local/bin/stopthemadness-setup`); requires `brew.mas` |
| `brew.activity-trackers` | desktop | darwin | Brewfile: 1 brew, 1 cask, 2 vscode |
| `brew.apps` | desktop | darwin | Brewfile: 27 cask |
| `brew.base` | base | darwin, linux | Brewfile: 5 tap, 90 brew |
| `brew.desktop` | desktop | darwin | Brewfile: 1 tap, 1 brew, 7 cask (personal) |
| `brew.dev-apps` | dev | darwin | Brewfile: 9 cask |
| `brew.dev-apps.personal` | desktop | darwin | Brewfile: 1 cask (OrbStack: personal licence) |
| `brew.go-tools` | dev | darwin, linux | Brewfile: 13 go |
| `brew.homelab` | desktop | darwin, linux | Brewfile: 1 tap, 6 brew (the home cluster's tools) |
| `brew.macos` | base | darwin | Brewfile: 2 brew |
| `brew.mas` | desktop | darwin | Brewfile: 1 brew, 8 mas |
| `brew.mas.personal` | desktop | darwin | Brewfile: 3 mas |
| `brew.vscode` | dev | darwin | Brewfile: 52 vscode |
| `dotfiles.sync` | base | darwin | LaunchAgent `com.dotfiles.sync`; zshrc fragment: the [shell notice](docs/OPERATIONS.md#shell-notice) of the last apply's problems; settings `sync.publish`, `sync.aux_repos` |
| `dotfiles.update` | base | darwin | LaunchAgent `com.dotfiles.update` |
| `git` | base | darwin, linux | `~/.config/git`; stubs `~/.gitconfig` (an existing one is kept) |
| `git.keychain` | base | darwin | gitconfig fragment |
| `macos.disk-hygiene` | base | darwin | LaunchAgent `com.ashtonian.disk-hygiene`, under drive-exec; setting `disk_hygiene.cache_drive`; requires `macos.drive-access` |
| `macos.drive-access` | required by `macos.disk-hygiene`, `tool.go-cache-trim`, `tool.gitstead` | darwin | `~/.local/libexec/drive-exec`, built by `dotfiles-drive-access` hooks when its sources change; `~/.local/bin/dotfiles-drive-access`; the check reports `drift` while a drive the build holds no grant for is mounted ([Drive access](docs/OPERATIONS.md#drive-access)) |
| `macos.host-metrics` | an overlay profile | darwin | Brewfile: `node_exporter`, `macmon`, `smartmontools`; `~/.config/otel-agent/conf.d/host-metrics.yaml`; LaunchAgents `com.ashtonian.node-exporter`, `com.ashtonian.macmon`, `com.ashtonian.host-metrics` (once otel-agent is enrolled); settings `host_metrics.*`; check and apply hooks keep the scrape targets right; requires `agents.otel-agent` |
| `macos.local-network` | an overlay profile | darwin | Root-owned `/Library/Preferences/com.apple.network.local-network.plist` through `bin/dotfiles-local-network` hooks (`sudo`); settings `local_network.ethernet`, `local_network.wifi`; the check reports `pending` until the restart that puts them into effect |
| `macos.night-shift` | base | darwin | `~/.local/libexec/night-shift`, a CoreBrightness helper built by `dotfiles-night-shift` hooks when its source changes; `~/.local/bin/dotfiles-night-shift`; setting `night_shift.kelvin`; LaunchAgent `com.ashtonian.night-shift`; the check reports `drift` while the temperature, schedule or mode differ ([NIGHT-SHIFT.md](docs/NIGHT-SHIFT.md)) |
| `macos.spotlight` | base | darwin | `~/.config/spotlight`, `~/.local/bin/spotlight-exclusions`; check and apply hooks keep the listed folders excluded |
| `shell.env` | base | darwin, linux | `~/.config/shell`; stubs `~/.bashrc`, `~/.bash_profile` |
| `shell.zsh` | base | darwin, linux | `~/.config/zsh`; stubs `~/.zshenv`, `~/.zprofile`, `~/.zshrc`, `~/.zlogin` |
| `ssh` | base | darwin, linux | `~/.ssh/dotfiles.conf`; stubs `~/.ssh/config` (its Include before any `Host` or `Match`) |
| `tool.atuin` | base | all | `~/.config/atuin` |
| `tool.colorls` | base | darwin, linux | `~/.config/colorls` |
| `tool.gh` | base | all | copies `~/.config/gh/config.yml`; gitconfig fragment: gh as the credential helper for `github.com` and `gist.github.com` |
| `tool.gitstead` | dev | darwin | copies `~/.config/gitstead/config.yaml` (settings shared by every Mac; the overlays add `config.d` fragments); zshrc fragment: `_gitstead_route_here`, `_gitstead_run`, which the agent launchers call; setting `gitstead.route_agents`; LaunchAgent `com.ashtonian.gitstead` (with gitstead and the gate lock's `gate-lock`), under drive-exec; Brewfile: 1 cask; requires `macos.drive-access` |
| `tool.go-cache-trim` | base | darwin | LaunchAgent `com.ashtonian.go-cache-trim` (with Homebrew's go), under drive-exec; requires `macos.drive-access` |
| `tool.gpg-agent` | base | darwin | LaunchAgent `com.ashtonian.gpg-agent` (with Homebrew's gnupg) |
| `tool.helm` | base | darwin, linux | `~/.config/helm/registry/config.json`, created once by its apply hook (0600, a placeholder entry) and never linked, copied or changed after, since `helm registry login` writes to it; its check reports one that names no registry or that other users can read; setting `helm.registry_config` (`HELM_REGISTRY_CONFIG`) |
| `tool.htop` | base | darwin, linux | copies `~/.config/htop/htoprc` |
| `tool.mise` | base | all | `~/.config/mise/conf.d/dotfiles.toml` (the pinned Go and default Node); settings `go.toolchain` (`GOTOOLCHAIN`) and `mise.canary` |
| `tool.muxy` | desktop | darwin | `~/.local/bin/muxy` (held while `~/.local/bin/.muxy` exists), `~/.local/bin/muxy-reconcile`; zshrc fragment: `muxy` (on its own, opens the app with its spinners turning); LaunchAgent `com.ashtonian.muxy-reconcile` (with Muxy.app and Homebrew's python3); settings `muxy.reconcile` (`apply`, or `report` per Mac) and `muxy.exclude_servers`; 9 Muxy settings ([muxy.toml](features/tool.muxy/muxy.toml)): Dracula dark and light themes, FiraCode Nerd Font in the terminal and composer, terminal font size 16, copy on select, agent sessions shown, tips hidden, in-app browser on; Brewfile: 2 cask (Muxy, FiraCode Nerd Font), 1 brew |

Edit linked files in place. A feature's prefs file (`[provides.prefs]`) lists
the app settings it owns, one `key = value` line each; apply sets each one
through the app and leaves the rest of the app's settings to the machine. Add,
remove or move files, then run `dotfiles apply`; a file in the way is reported, never overwritten. See
[A file is in the way](README.md#a-file-is-in-the-way).

## Shell loading

| Stage | Behavior |
| ------- | ---------- |
| `env.sh` | Every shell and agent command: Homebrew variables, Go, pager, locale; PATH (system, Homebrew, toolchains, user bins), keeping in front what a parent added since; then the editor and the generated `env.sh` (feature fragments and exported settings); builtins only |
| `zshenv.zsh` | Every Zsh, through the `~/.zshenv` stub: sources `env.sh`; a marked Codex `zsh -c` (`AGENT_SHELL`) runs in bash 4+, or with bash-like globbing and word splitting |
| `zprofile.zsh` | Login shells, through `~/.zprofile`: re-apply `env.sh` after `/etc/zprofile`'s path_helper reorders PATH; OrbStack integration where installed |
| `zlogin.zsh` | Login shells, through `~/.zlogin`: a marked Codex `zsh -lc` hands off to bash here, after the other entry points and the lines installers appended to them |
| `zshrc.zsh` | Interactive shells, through `~/.zshrc`: classify real terminal vs zsh `-ic`; source the numbered modules, the generated `zshrc.zsh` fragments (the Claude and GPT launchers among them), then `~/.zshrc.local`; invoke optional greeting |
| `00-init.zsh` | Bootstrap Zinit, define `_dotfiles_cached_eval` (tool init scripts cached per binary release), set shell options |
| `20-history.zsh` | Shared history, 50,000-entry limits, duplicate/space handling |
| `30-plugins.zsh` | Theme, completions, compinit (one dump per zsh version under `$XDG_CACHE_HOME/zsh`; full security check once a day, `-C` otherwise); deferred autosuggestions, plugins and selected OMZ snippets; syntax highlighting last |
| `40-keybindings.zsh` | Emacs keys, navigation/history keys, then cached Atuin initialization when installed |
| `50-aliases.zsh` | Convenience aliases; command-replacing and safety aliases gated to real sessions; eza listings as `ll`/`la`/`lt`; git aliases re-applied after the OMZ git plugin |
| `55-finder.zsh` | macOS only: Finder navigation, Quick Look, hidden files and clipboard |
| `60-functions.zsh` | Libraries, cached Helm completion, git-extras completion, cached zoxide (real sessions), direnv, mise activation (real sessions, uncached: it embeds the PATH) and gitstead |
| `70-greeting.zsh` | Define optional greeting; called after local overrides |

Zinit's wait plugins run after the first prompt, so `zsh -ic exit` does not
exercise every deferred plugin, and it is not a real session, so it skips zoxide,
mise activation and the command-replacing aliases. Zoxide initializes
synchronously in `60-functions.zsh` in real sessions; FZF, autosuggestions and
syntax highlighting are deferred. Atuin, when installed, initializes after the
base keybindings and sets `FZF_CTRL_R_COMMAND=''` so FZF keeps its `Ctrl+R` binding.
`SHOW_COWSAY=true` enables the greeting only in a real terminal with cowsay,
fortune, and lolcat installed.

Plugin setup prunes dangling completion links and source-less compiled OMZ
snippet caches. The weekly updater fast-forwards Zinit core, then runs
`zinit update --all --quiet`.

## Shell libraries

| Library | Interfaces |
| --------- | ------------ |
| [echos.sh](lib_sh/echos.sh) | ok, bot, running, warn, error, color variables |
| [funcs.sh](lib_sh/funcs.sh) | `gitnr`, `mkd`, `fs`, `server`, `digs`, `whoisport`, `whodat`, `getem`, SSH/GPG helpers, AWS profiles, software exporters, `install_brewfiles` |
| [claude.sh](lib_sh/claude.sh) | Session helpers and prompt wrappers for docs, review, tests, maintenance, and PR preparation |
| [iterm2.sh](lib_sh/iterm2.sh) | Terminal titles, badges, Claude/iTerm helpers |
| [opencode.sh](lib_sh/opencode.sh) | `oc` attaches in $PWD; `ocweb` opens the UI and copies its password |
| [agent-logs.sh](lib_sh/agent-logs.sh) | `agent_logs`, `cap_log`: the stdout and stderr logs of the LaunchAgents `dotfiles apply` installed, and the cut that keeps each under its cap (`sync.sh`) |
| [trusted-signers.sh](lib_sh/trusted-signers.sh) | `commit_trusted`: whether the keys in this machine's `~/.config/dotfiles/trusted-signers` vouch for every commit a merge would bring (`sync.sh`) |
| [rotate-log.sh](lib_sh/rotate-log.sh) | `rotate_log`: move an outgrown log aside and keep its newest archives (`sync.sh`, `dotfiles-update.sh`) |
| [launch-agent.sh](lib_sh/launch-agent.sh) | `start_launch_agent`: restart a loaded LaunchAgent, or have `dotfiles apply` install it once its setup step ran (`bin/otel-agent`) |
| [brew-root.sh](lib_sh/brew-root.sh) | `brew_root_available`, `brew_casks_needing_root`: which Homebrew steps a run without a terminal must leave for one (`sync.sh`, `dotfiles-update.sh`) |
| [machine-setting.sh](lib_sh/machine-setting.sh) | `machine_setting`: a setting's value as `dotfiles apply` generated it into `env.sh`, for scripts LaunchAgents run (`bin/disk-hygiene`, `dotfiles-update.sh`) |
| [private-names.sh](lib_sh/private-names.sh) | `private_names_found`, `private_names_in_commits`: tracked lines, and the files and messages of a range of commits, that name something on an overlay's `denylist.txt` (`sync.sh`, `bin/check-private-names`) |
| [sync-lock.sh](lib_sh/sync-lock.sh) | `sync_lock_take`, `without_sync_lock`: the `logs/sync.flock` lock that makes sync and update runs exclusive, and runs a step without its descriptor (`sync.sh`, `dotfiles-update.sh`) |
| [deadline.sh](lib_sh/deadline.sh) | `supervise_with_deadline`, `run_with_deadline`, `stop_group`, `has_terminal`, `is_deadline`: stop a run outside a terminal's foreground, and every process group it started, at its deadline or when launchd stops the job; run one in a terminal's foreground there (`sync.sh`, `dotfiles-update.sh`, `brew-root.sh`) |
| [run-caches.sh](lib_sh/run-caches.sh) | `run_caches_open`, `closing_run_caches`: Go, mise and uv caches of a run's own under `TMPDIR`, never on an external drive, removed as the run's work ends (`sync.sh`, `dotfiles-update.sh`) |

Exporters write to stdout unless given `-o` FILE:

```sh
vscode_list_md -o /tmp/vscode-extensions.md
brew_list_md --casks -o /tmp/brew-packages.md
mas_list_md -o /tmp/app-store-apps.md
chrome_list_ext_md --browser chrome -o /tmp/chrome-extensions.md
```

`vscode_extensions_list` with no arguments writes `vscode_extensions_list.md` in
the current directory. Browser export reads only the Default profile; pass
`--browser` explicitly (the implementation defaults to Brave). Package exports
include installed dependencies and are snapshots, not installation manifests.
The browser values are `chrome`, `brave` and `vivaldi`. Review output before
publishing: a list of installed extensions or packages can name work tools and
personal services.

`assume_role ROLE_ARN SESSION_NAME PROFILE_NAME [REGION]` obtains an AWS session
and passes JSON over stdin to `bin/aws-profile`. The default region is us-east-1.
`rename_aws_profile OLD NEW` renames exact sections in the AWS config and
credentials files, rejecting destination collisions. Updates validate input,
lock cooperating writers, replace each file atomically, and set mode 600.
The pair of files is not one atomic filesystem transaction. These operations
respect `AWS_SHARED_CREDENTIALS_FILE` and `AWS_CONFIG_FILE`.

## Executables

| Script | Responsibility |
| -------- | ---------------- |
| [bin/aws-profile](bin/aws-profile) | assume PROFILE REGION reads credential JSON on stdin; rename OLD NEW renames sections |
| [bin/dotfiles-update.sh](bin/dotfiles-update.sh) | Weekly stages that each run and report on their own: Homebrew (update, upgrades retried item by item after a failed run, cleanup, advisory doctor), uv tools, the Go pin on the canary, Zinit, full sync; all under the sync lock |
| [bin/dotfiles-agents](bin/dotfiles-agents) | Install, check (`--json` for the `agents.*.bash` feature checks) or uninstall the Claude Code managed-settings drop-in (bash for agent commands with job control off, attribution off, the delegation policy at session start, a `PreToolUse` gate, `Agent(<type>)` deny rules and `disableWorkflows` that leave `scout` and `reader` the only subagents) and the Codex system config (bash for agent commands, the delegation policy as a managed hook, and a `PreToolUse` gate that lets `spawn_agent` start only `scout` and `reader`, without the parent's history) |
| [features/agents.delegation/bin/agent-spend](features/agents.delegation/bin/agent-spend) | [What sessions and subagents cost and why, and matched quality checks](docs/AGENT-SPEND.md) for Claude Code and Codex; `--days`, `--root`, `--json`, `--compare` |
| [features/agents.claude/bin/claude-subagent-economics](features/agents.claude/bin/claude-subagent-economics) | Price recent subagent runs from Claude Code transcripts and the break-even size of re-reading what they cited; `--days`, `--projects` |
| [features/agents.claude/zshrc.zsh](features/agents.claude/zshrc.zsh) | The versions the `opus` and `sonnet` aliases run; `claudemore`, `claudemax`: named Remote Control sessions without claude.ai connectors (unless `CLAUDE_CONNECTORS=1`), without artifacts (unless `CLAUDE_ARTIFACTS=1`) or `ScheduleWakeup` (unless `CLAUDE_WAKEUPS=1`), with drive-local scratch, and with Claude Code's per-user scratch (`<base>/claude-<uid>`) as a working directory; `claudefleet` opens gitstead's `fleet`; `claudeclean` drops session files of exited sessions |
| [features/agents.codex/zshrc.zsh](features/agents.codex/zshrc.zsh) | `gptmore`, `gptmax`: Codex sessions on the local app-server in the current directory, without ChatGPT apps unless `CODEX_CONNECTORS=1` |
| [features/agents.codex/codex-rules.md](features/agents.codex/codex-rules.md) | Codex's own rules: the delegation policy, reading what Codex does not load (a shadowed CLAUDE.md, `@` imports, `.claude/rules`) itself, the shared skills; joined after every agent's rules into `~/.codex/AGENTS.md` |
| [features/agents.rules/home/.claude/CLAUDE.md](features/agents.rules/home/.claude/CLAUDE.md) | The rules every coding agent follows: Claude Code's `~/.claude/CLAUDE.md` and the start of Codex's `~/.codex/AGENTS.md`. The suite holds it to a size budget |
| [features/agents.rules/home/.claude/references/](features/agents.rules/home/.claude/references) | Guides the rules tell an agent to read before one kind of work, linked to `~/.claude/references/` and kept out of every request |
| [features/agents.claude/home/.claude/rules/claude-code.md](features/agents.claude/home/.claude/rules/claude-code.md) | Claude Code's own rules, which Codex doesn't get |
| [bin/stable-exec](bin/stable-exec) | Refresh a verified Homebrew copy under `~/.local/libexec/<tool>-stable` (a cask's through `unquarantine`), then execute it |
| [bin/unquarantine](bin/unquarantine) | Check a cask release as Gatekeeper does (every Mach-O file a notarized Developer ID program, of the team it lists for the tool; a tool with no team listed is refused), then clear the quarantine flag of the programs it checked and their directories so no launchd job waits on a Gatekeeper dialog |
| [features/macos.drive-access/bin/dotfiles-drive-access](features/macos.drive-access/bin/dotfiles-drive-access) | Build drive-exec when its sources change (`install`), say whether its jobs start (`check`, `--json` for the `macos.drive-access` check), raise and record its grants at the screen (`grant`) |
| [features/macos.night-shift/bin/dotfiles-night-shift](features/macos.night-shift/bin/dotfiles-night-shift) | Build the Night Shift helper when its source changes (`install`), say whether Night Shift is on all day at `night_shift.kelvin` (`check`, `--json` for the `macos.night-shift` check), set it (`apply`), show the daemon's state (`status`) |
| [bin/codex-app-server](bin/codex-app-server) | Call `stable-exec codex app-server` on its own socket, with `--remote-control` when setting `codex.remote_control` reads true and without it when it reads false; exits 78 when it cannot read the setting; `--print-endpoint` prints the socket |
| [bin/codex-update](bin/codex-update) | Hourly, upgrade the codex cask when Homebrew has a newer release (under the sync lock); every run, `unquarantine` the installed release, then restart the app-server onto it once no thread on it is active, or after `CODEX_UPDATE_FORCE_HOURS` (24); `--status` reports both versions |
| [bin/opencode-server](bin/opencode-server) | Load local password, then call `stable-exec opencode serve` |
| [features/agents.agent-mcp/home/.local/bin/agent-mcp](features/agents.agent-mcp/home/.local/bin/agent-mcp) | Start an MCP server by name with its pinned binary and flags, per harness (Claude Code, Codex) |
| [bin/otel-agent](bin/otel-agent) | Enroll this Mac with its own gateway token and install the pinned OpenTelemetry Collector (contrib); `serve` forwards agent telemetry, and any `conf.d` fragment's pipelines, to the cluster gateway through disk queues; `converge` (run by sync), `status`, `ping` |
| [bin/host-metrics](bin/host-metrics) | Run `node_exporter` and `macmon serve` on 127.0.0.1 at the `host_metrics.*` ports and publish them as the collector's scrape targets; `collect` writes thermal pressure, battery and SMART textfiles; `status`, `check`, `converge` |
| [bin/go-cache-trim](bin/go-cache-trim) | Keep `go env GOCACHE` and each `GO_EXTRA_BUILD_CACHES` cache under `GO_CACHE_TRIM_MAX_GIB` (400): entries unused for `GO_CACHE_TRIM_HOURS` (24), then least recently used; a cache reached through a link is trimmed where it lives, once; `--dry-run` reports only |
| [bin/disk-hygiene](bin/disk-hygiene) | Delete agent scratch unused for `DISK_HYGIENE_SCRATCH_DAYS` (7) and caches unused for `DISK_HYGIENE_CACHE_DAYS` (14), delete Codex sessions unwritten for `DISK_HYGIENE_TRANSCRIPT_DAYS` (90) through `codex delete`, keep the `DISK_HYGIENE_RELOCATE` caches on `DISK_HYGIENE_CACHE_DRIVE`, prune pnpm stores; `--dry-run` reports only |
| [bin/dotfiles-local-network](bin/dotfiles-local-network) | Write the Local Network privacy allow-lists from `local_network.ethernet` and `local_network.wifi` (`install`, with sudo), compare them (`check`, `pending` until a restart), delete them (`uninstall`) |
| [bin/check-private-names](bin/check-private-names) | Fail when a tracked line, or with `BASE TIP` any commit in that range (files and message), names something an overlay keeps private (its `denylist.txt`); sync runs both checks before publishing |
| [features/macos.spotlight/home/.local/bin/spotlight-exclusions](features/macos.spotlight/home/.local/bin/spotlight-exclusions) | Add the folders in `~/.config/spotlight/exclusions` to Spotlight's Search Privacy list; `check` reports drift, `list`, `remove` |
| [features/browser.passkeys-off/home/.local/bin/passkeys-off](features/browser.passkeys-off/home/.local/bin/passkeys-off) | Write the Firefox passkey prefs into every profile's `user.js`; `check` reports each Firefox and Chromium profile and the by-hand 1Password and Passwords settings |
| [features/browser.stopthemadness/home/.local/bin/stopthemadness-setup](features/browser.stopthemadness/home/.local/bin/stopthemadness-setup) | `stopthemadness-setup brave` or `chrome` (`--check` to verify only): load the App Store app's bundled Chromium extension into the last-used profile through the browser's own installer, and verify it persisted |
| [bin/stopthemadness-firefox](bin/stopthemadness-firefox) | `apply`, `check`, `teardown` hooks for `browser.stopthemadness`: the current user's Firefox policy that installs the App Store app's signed add-on |
| [features/tool.muxy/home/.local/bin/muxy](features/tool.muxy/home/.local/bin/muxy) | Run the `muxy` inside the installed Muxy app (`DOTFILES_MUXY_APP`, else `~/Applications`, else `/Applications`); what Muxy on another Mac starts over SSH |
| [features/tool.muxy/home/.local/bin/muxy-reconcile](features/tool.muxy/home/.local/bin/muxy-reconcile) | Bring Muxy's `[[servers]]` in step with `~/.config/muxy/servers.d/*.toml`, leaving out this Mac; logs the change and writes nothing while `muxy.reconcile` is `report` (`--mode` for one run) |
| [bin/gpg-agent-supervisor](bin/gpg-agent-supervisor) | Start gpg-agent in the GUI login and replace any agent started elsewhere every `GPG_AGENT_SUPERVISOR_SECONDS` (10) |
| [bin/configure-desktop](bin/configure-desktop) | Optional Dock (dockutil), Finder defaults and checks, sidebar and duti associations |
| [bin/finder-tools](bin/finder-tools) | [Developer Tools Quick Action](docs/FINDER.md) for Finder selections |
| [bin/disable-aerials](bin/disable-aerials) | Rewrite the wallpaper store to a still desktop picture and the Floating Message screen saver, then restart WallpaperAgent; `--dry-run` reports only. `config.sh` runs it |
| [bin/g502-onboard](bin/g502-onboard) | Program a Logitech G502 X's active onboard profile: back and forward to Ctrl+Left/Right (Spaces), the front paddle to Ctrl+Up (Mission Control), 1000 Hz, the other stored profiles off; prints the change unless `--write`, backs up each sector it writes (newest 10 kept), `--restore DIR` |

## Automation and data boundaries

| Label | Schedule / service | Logs |
| ------- | -------------------- | ------ |
| com.dotfiles.sync | Every 14,400 seconds and at load; runs `sync.sh` directly, not through a login shell, so the plist's PATH stands and Homebrew's bash is the job's one macOS privacy identity | `logs/sync.log`, `~/Library/Logs/dotfiles/sync.{out,err}` |
| com.dotfiles.update | Friday 09:00 local time; runs `dotfiles-update.sh` directly, as the sync agent does | `logs/update.log`, `~/Library/Logs/dotfiles/update.{out,err}` |
| com.ashtonian.codex-remote-control | Always on; its own Unix socket (`$CODEX_HOME/dotfiles-app-server.sock`); soft file limit 65,536 | `~/Library/Logs/CodexHomebrew/remote-control.{stdout,stderr}.log` |
| com.ashtonian.codex-update | Every 300 seconds and at load, once the codex cask is installed | `~/Library/Logs/CodexHomebrew/update.{log,err}` |
| com.ashtonian.opencode | Always on; HTTP server; default `127.0.0.1:4096` | `~/Library/Logs/opencode/server.{stdout,stderr}.log` |
| com.ashtonian.otel-agent | Always on while enrolled (`otel-agent enroll`); OTLP `127.0.0.1:4318`/`4317` | `~/Library/Logs/otel-agent/collector.{stdout,stderr}.log` |
| com.ashtonian.node-exporter, com.ashtonian.macmon | Always on once installed and otel-agent is enrolled; HTTP `127.0.0.1:9100`/`9101` (settings `host_metrics.*`) | `~/Library/Logs/host-metrics/{node-exporter,macmon}.{log,err}` |
| com.ashtonian.host-metrics | Every 60 seconds and at load, at low I/O priority | `~/Library/Logs/host-metrics/collect.{log,err}` |
| com.ashtonian.gitstead | Every hour and at load, through `gate-lock run`, once gitstead and the gate lock are installed | `~/.local/share/gitstead/gitstead.log` |
| com.ashtonian.go-cache-trim | Every hour and at load, when go is installed | `~/Library/Logs/go-cache-trim/trim.{log,err}` |
| com.ashtonian.disk-hygiene | Daily at 04:15, or at wake after a missed run | `~/Library/Logs/disk-hygiene/disk-hygiene.{log,err}` |
| com.ashtonian.night-shift | At load and daily at 23:50, or at wake after a missed run, once the helper is built; prints only what it changed | `~/Library/Logs/night-shift/hold.{log,err}` |
| com.ashtonian.gpg-agent | Always on in the GUI login, when gnupg is installed | `~/Library/Logs/gpg-agent/supervisor.log` |
| com.ashtonian.muxy-reconcile | At load, when `~/.config/muxy/servers.d` gains or loses a list, when apply rewrites `~/.config/dotfiles/generated`, and hourly, once Muxy.app and Homebrew's python3 exist | `~/Library/Logs/muxy-reconcile/muxy-reconcile.log`, `launchd.{out,err}` |

Templates are rendered copies, not links. `dotfiles apply` (every sync) writes a
changed template and reloads the job, except the job it runs in and a scheduled
job mid-run, which a later apply reloads; restarting a loaded job by hand keeps
its loaded plist settings. Reloading always-on services interrupts attached
sessions.

Sync holds `logs/sync.flock` using macOS lockf (the weekly update holds it for
its whole run too, so the two never overlap), syncs the overlays `machine.toml`
lists (the engine names their checkouts) before the dotfiles merge, whose check
plans the manifest against them, and the overlays it held back again after it.
An overlay commit merges only when the dotfiles on disk plan the manifest with
it (`overlay_ready`; `upstream_ready` for dotfiles). Sync runs `dotfiles apply` right after
the dotfiles merge (refusing to merge an engine layout this machine cannot
install: no `machine.toml`, no Go, or an upstream engine that does not build here
or cannot plan the manifest), then installs the generated Brewfile's missing packages with
`--no-upgrade` and mise's missing tools, and applies again when those steps installed
anything (the LaunchAgents waiting for a new program load in the same run). It does not run Mackup. Git sync is
separate for dotfiles, each listed overlay, and each immediate Git repo under `SYNC_DIR`. It signs
commits and merges, verifies outgoing signatures, and checks GitHub verification
after publishing. Auxiliary merges use `-X ours`, which prefers local conflicting
hunks rather than discarding all remote changes. Only dotfiles gets secret scans.

Authentication, app backups, worker job state, local overrides, generated plugin
dependencies, and logs belong outside tracked source. See
[Operations](docs/OPERATIONS.md) and the [OpenCode feature](features/agents.opencode/README.md)
for configuration and recovery.
