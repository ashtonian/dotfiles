# Dotfiles operations

## Configuration

The bootstrap installer fixes its checkout at `~/.dotfiles` and backup root at
`~/.sync`. Runtime overrides below apply only to the listed scripts; they do not
relocate the installer or rewrite LaunchAgent templates.

| Variable | Type | Default | Scope / effect |
| ---------- | ------ | --------- | ---------------- |
| `DOTFILES_DIR` | Directory path | `~/.dotfiles` | Sync, updater, and the `dotfiles` engine's repository (`--repo`); sync resolves the physical path |
| `SYNC_DIR` | Directory path | `~/.sync` | Sync's auxiliary repos |
| `DOTFILES_SYNC_PUBLISH` | `true` or `false` | setting `sync.publish`: `true`; the `work` profile sets `false` | Sync commits and pushes this repository's tracked edits. `false` receives only: the checkout fast-forwards, and a local edit or commit fails the run until it is published from another machine or dropped |
| `DOTFILES_SYNC_AUX_REPOS` | `true` or `false` | setting `sync.aux_repos`: `true`; the `work` profile sets `false` | Sync pulls and publishes the repositories under `SYNC_DIR`; `false` leaves them alone |
| `DOTFILES_OVERLAY_DIR` | Directory path | `~/.dotfiles-overlays` | The engine's `--overlay-dir`: one overlay checkout per context, at `<dir>/<overlay>`. Sync asks the engine (`dotfiles overlays`) which to sync, so it never needs this itself |
| `DOTFILES_BIN` | File path | `~/.local/bin/dotfiles` | The engine binary sync builds from the checkout (when `go.mod`, `go.sum`, `cmd/` or `internal/` is newer than it) and runs as `dotfiles apply`; `install.sh` and `bin/otel-agent` run the same path |
| `DOTFILES_LAUNCHCTL` | File path | `/bin/launchctl` | The launchctl the engine runs to load and unload LaunchAgents; tests point it at a stand-in |
| `DRIVE_EXEC_DIR` | Directory path | `~/.local/libexec/drive-exec` | `dotfiles-drive-access`: where drive-exec, the hash of the sources it was built from (`source.sha256`) and its grant record (`granted`, one line per kind) live, each one file replaced in place. A build that a KILL stops leaves its `.drive-exec.*` temporary file, which the next build removes. The drive jobs' LaunchAgent templates name the default ([Drive access](#drive-access)) |
| `DRIVE_EXEC_DRIVES` | Colon-separated directory paths | unset: drive-exec asks the system | drive-exec: the mounted drives, as physical removable volumes, instead of the volumes under `/Volumes` it would find. Tests set it. A drive-exec that launchd started (a job's, or the grant job's, main program) ignores it, so nothing in a job's environment can start a job beside a drive without its grant, or record a grant |
| `DOTFILES_MUXY_APP` | Directory path | unset: `~/Applications/Muxy.app` if it holds the tool, else `/Applications/Muxy.app` | The Muxy app whose `Contents/MacOS/muxy` the engine runs to read and set Muxy settings; when set, the only one tried |
| `XPC_SERVICE_NAME` | launchd label | set by launchd in a job's processes | The job a `dotfiles apply` runs in. apply never reloads or unloads that job, which would stop the run; a later apply outside it does ([LaunchAgents](#launchagents)). drive-exec's `--probe` reads drives and records a grant only when it names `com.ashtonian.drive-access-grant` and launchd is its parent ([Drive access](#drive-access)) |
| `DOTFILES_PROFILES` | Comma-separated names | unset | `install.sh`: first-install profiles, as for `--profiles`. An existing manifest takes precedence |
| `XCODE_INSTALL_TIMEOUT` | Whole seconds | `3600` | `install.sh`: how long the `xcode` stage waits for the Command Line Tools installer before it fails; run `install.sh` again once the tools are in |
| `SUDOERS_FILE` | File path | `/etc/sudoers` | `install.sh`: the file the optional passwordless-sudo step adds its `#includedir` line to; tests point it at a stand-in |
| `SUDOERS_DIR` | Directory path | `/private/etc/sudoers.d` | `install.sh`: where that step installs its rule, as `<user>`; tests point it at a stand-in |
| `SYNC_QUIET_MINUTES` | Minutes | `30` | Sync skips a repository whose newest tracked edit is younger than this, so half-finished work is not committed |
| `SYNC_CONNECTIVITY_URL` | URL | `https://github.com` | Sync's reachability check, a HEAD request before any network step; set it in the `dotfiles.sync` template's `EnvironmentVariables` to probe another host |
| `SYNC_CONNECTIVITY_TIMEOUT` | Seconds | `15` | How long that HEAD request may take (connecting is capped at 5 s) before sync logs "No network connectivity" and skips the run |
| `SYNC_AGENT_LOG_MAX_BYTES` | Whole bytes, at least 1 | `1048576` | `sync.sh`: at the start of every full sync, each LaunchAgent `dotfiles apply` installed has its stdout and stderr log cut to its newest half once larger than this |
| `CLAUDE_CODE_INSTALLER_URL` | URL | `https://claude.ai/install.sh` | Anthropic's native Claude Code installer, which sync downloads and runs on a machine with `agents.claude` when `~/.local/bin/claude` is missing; set it in the `dotfiles.sync` template's `EnvironmentVariables` |
| `CLAUDE_CODE_INSTALL_TIMEOUT` | Whole seconds | `900` | How long that installer may run before sync stops it, with everything it started, and fails the step; its own downloads have no timeout. Like every sync and update deadline, it bounds a run outside a terminal's foreground (launchd's); a run in the foreground of a terminal has none ([Deadlines](#deadlines)) |
| `SYNC_RUN_TIMEOUT` | Whole seconds | `7200` | How long one sync run outside a terminal's foreground may take before sync stops it, with everything it started, and releases the sync lock; the next run starts over. launchd starts no second sync while one is running, so without this bound a run that never returned would stop every later sync. Keep it below the job's 4-hour interval |
| `SYNC_AGENT_CLI_TIMEOUT` | Whole seconds | `60` | How long each `claude` or `codex` call in the `github-mcp` step may take before sync stops it and fails the step; the rest of the run carries on |
| `SYNC_BUILD_TIMEOUT` | Whole seconds | `600` | How long one `go build` of the engine (the installed `dotfiles`, or the check build of an incoming dotfiles commit) may take before sync stops it and fails the step. A build that sits at 0% CPU until then is waiting on a module download, or on a macOS privacy prompt for Go caches the environment put on an external drive ([Sync never finishes](#locks-and-connectivity)) |
| `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL` | Claude model ID | `claude-opus-5-6`, `claude-sonnet-5-6`, exported by the `agents.claude` zsh fragment | The version the `opus` and `sonnet` aliases run in every Claude Code session a zsh starts, its subagents included. The fragment replaces an inherited value; `~/.zshrc.local` overrides it on one machine ([AI CLI Helpers](../README.md#ai-cli-helpers)) |
| `DOTFILES_CLAUDE_REMOTE_CONTROL` | `true` or `false` | setting `claude.remote_control`: `true`; the `work` profile sets `false` | `claudemore` and `claudemax` start each session with `--remote-control` under its name when this reads `true`; `false` starts them without it, for a Claude Code policy that disallows remote control. A shell that has no value, or one that is neither, also starts them without it and says so on stderr |
| `DOTFILES_GITSTEAD_ROUTE_AGENTS` | `true` or `false` | setting `gitstead.route_agents`: `true` | `claudemore`, `claudemax`, `gptmore` and `gptmax` started in a gitstead workspace's folder or replica start through `gitstead ws run`, in a replica of their own under its lease; `false` starts them where they are |
| `GITSTEAD_RUN` | The run's pid | set by `gitstead ws run` for the agent command it starts, not for the shell it leaves after | The launchers start inside a run as they are, and `claudemore`/`claudemax` then add the worktree hooks that claim subagents' replicas from gitstead; without it, in a workspace, they route through `ws run` |
| `DOTFILES_CODEX_REMOTE_CONTROL` | `true` or `false` | setting `codex.remote_control`: `true`; the `work` profile sets `false` | `bin/codex-app-server` serves its sessions with `--remote-control` when this reads `true`; `false` serves them on its local socket only. Read from the generated `env.sh`, which launchd does not load. When that file cannot be read, does not set the variable, or holds a value that is neither, the server does not start (exit 78) |
| `UPDATE_LOCK_WAIT` | Whole seconds | `1800` | How long `dotfiles-update.sh` waits for a sync (or another update) in progress to release the sync lock, `logs/sync.flock`, before it fails without updating anything. `0` fails at once. A scheduled sync never waits: one that finds the lock held skips its run |
| `UPDATE_RUN_TIMEOUT` | Whole seconds | `14400` | How long one `dotfiles-update.sh` run outside a terminal's foreground may take, its own sync included, before it stops the run with everything it started and releases the sync lock. Without it, a stage that never returned would hold the lock, and stop every scheduled sync, until someone ended it |
| `GOCACHE`, `GOMODCACHE`, `GOTMPDIR`, `MISE_CACHE_DIR`, `UV_CACHE_DIR` | Directory paths | unset in a sync or update run: a directory of the run's own, `$TMPDIR/dotfiles-run-caches.<lock>.XXXXXX` | Where the Go, mise and uv that sync and update start cache. A run makes the directory once it holds the sync lock, passes it to the sync an update starts (`DOTFILES_RUN_CACHES`), and removes it as its work ends; the next run under the same lock removes one a KILL left. So no run reads caches `go env -w` or `bin/disk-hygiene` put on an external drive, which launchd's jobs cannot read until someone allows it on the screen ([Run caches](#run-caches)). A value set in the environment is kept |
| `XDG_STATE_HOME` | Directory path | `~/.local/state` | `dotfiles/applied.json` is what `dotfiles apply` installed, LaunchAgents included (`sync.sh` reads their log paths from it, and `host-metrics collect` their labels), plus a copy of each enabled feature's `teardown` hook; `dotfiles/apply.lock` serialises runs; `dotfiles/attention` holds the problems the last apply reported, for the [shell notice](#shell-notice); `dotfiles/sync-completed` and `dotfiles/sync-failed` record how full sync runs ended ([Sync outcome](#sync-outcome)) |
| `XDG_CONFIG_HOME` | Directory path | `~/.config` | Not followed: the engine, sync and the installer always use `~/.config` (the stubs and the shared git and ssh configs name it), with `~/.config/dotfiles/machine.toml` as this machine's manifest and `~/.config/dotfiles/generated/` for the generated outputs. `zshrc.zsh` loads its modules from its own directory. git reads `$XDG_CONFIG_HOME/git/config`, so `dotfiles doctor` reports a value other than `~/.config` |
| `DOTFILES` | Directory path | `~/.dotfiles` | Zsh's shell-library source directory |
| `XDG_DATA_HOME` | Directory path | `~/.local/share` | Zinit installation and weekly update lookup; mise's tools and shims (`mise/`) |
| `MISE_DATA_DIR` | Directory path | `$XDG_DATA_HOME/mise` | mise's installed tools and `shims/`, which `env.sh` puts on PATH |
| `XDG_CACHE_HOME` | Directory path | `~/.cache`; in a drive session's shells, `DOTFILES_CACHE_HOME` | Cached Helm completion and tool init scripts (`zsh/init-*.zsh`); delete one to force regeneration. Every XDG-aware tool caches here, and `bin/disk-hygiene` deletes a tool's directory once nothing in it was used for `DISK_HYGIENE_CACHE_DAYS` |
| `CLAUDE_CODE_TMPDIR` | Directory path | unset (`/tmp`); `claudemore`/`claudemax` set `<drive>/tmp` for a session whose working directory is on a drive under `/Volumes` | Base of Claude Code's per-session scratch, `claude-<uid>/<project>/<session>`, and scratchpads, `claude-<uid>/s/<id>/scratchpad`. `bin/disk-hygiene` deletes either unused for `DISK_HYGIENE_SCRATCH_DAYS`. `claudemore`/`claudemax` pass `<base>/claude-<uid>`, resolved (`/private/tmp/claude-<uid>` on macOS when unset), as `--add-dir`, so a `cd` into the session's scratch outlasts the command instead of being reset. Not the whole base: Claude Code loads skills and subagents from an added directory's `.claude`, and anyone can write to `/tmp`. The launchers create the directory with mode 0700, as Claude Code does, and leave the flag out unless it is a directory, not a link, owned by the user with no group or other write bit. On a drive mounted `noowners` (`mount \| grep noowners`), ownership and mode bits keep no other local account out of it |
| `DOTFILES_CACHE_HOME` | Directory path | unset; `claudemore`/`claudemax` set `<drive>/cache/xdg` alongside `CLAUDE_CODE_TMPDIR` | `env.sh` exports it as `XDG_CACHE_HOME` in that session's shells, so the commands an agent runs cache on the drive it works on. The `claude` process keeps `~/.cache`: it stages its own updates there. Ignored unless the directory exists |
| `GITSTEAD_CACHE` | Directory path | `$XDG_CACHE_HOME/gitstead` as it was before `DOTFILES_CACHE_HOME` moved it | gitstead's workspace records. `env.sh` pins it when it moves `XDG_CACHE_HOME`, so every shell uses the same records |
| `HISTFILE` | File path | `~/.zsh_history` | Shared shell history |
| `GOPATH` | Directory path | `~/go` | Go workspace and its bin path |
| `UV_PYTHON_PREFERENCE` | `only-managed`, `managed`, `system`, `only-system` | `system` where Homebrew is installed | uv prefers an installed interpreter (Homebrew's `python3` comes first on PATH) over its own downloads, so `uvx` and `uv run` inherit Homebrew Python's Local Network grant; a project or `--python` request Homebrew cannot meet still gets a uv build, which cannot reach the LAN ([Agent troubleshooting](#agent-troubleshooting)) |
| `GOTOOLCHAIN` | Go toolchain selection | `auto` | Run the Go on PATH (mise's pinned release, or a project's `.go-version`) unless the module's `go.mod`/`go.work` needs a newer one, which the `go` command downloads through `GOPROXY`, checked against `GOSUMDB`; `local` never switches. Setting `go.toolchain` (feature `tool.mise`), exported by the generated `env.sh` for every shell and agent; a value already in the environment wins |
| `DOTFILES_MISE_CANARY` | LocalHostName | empty; a context's overlay profile names its one machine | `dotfiles-update.sh`: the one machine whose weekly run moves the Go pin in `conf.d/dotfiles.toml` to its minor's newest patch and commits it. Setting `mise.canary` (feature `tool.mise`), exported by the generated `env.sh` |
| `PLAYWRIGHT_BROWSERS_PATH` | Directory path | unset (Playwright's own default); a host profile or `machine.toml` sets it, such as `/Volumes/Cache/ms-playwright` | Browser builds Playwright downloads. Setting `paths.playwright_browsers` (feature `shell.env`), exported by the generated `env.sh`; a value already in the environment wins |
| `HELM_REGISTRY_CONFIG` | File path | setting `helm.registry_config`: `~/.config/helm/registry/config.json` | The registry config helm reads and `helm registry login` writes, in every shell and agent and in the helm `kustomize build --enable-helm` runs, which gets a temporary `HELM_CONFIG_HOME`. Feature `tool.helm` creates the file once with a placeholder entry, so helm's own config never sends it to the keychain ([Helm OCI charts](../README.md#helm-oci-charts)). Exported by the generated `env.sh`; a value already in the environment wins |
| `GO_CACHE_TRIM_HOURS` | Whole hours, at least 2 | `24` | `bin/go-cache-trim`: delete Go build cache entries unused this long; set in the `tool.go-cache-trim` feature's template |
| `GO_CACHE_TRIM_MAX_GIB` | GiB above 0, decimals allowed | `400` | `bin/go-cache-trim`: the size cap for each cache; once entries past `GO_CACHE_TRIM_HOURS` are gone, it deletes the least recently used of the rest until the cache fits, never one used in the last two hours; set in the `tool.go-cache-trim` feature's template |
| `GO_EXTRA_BUILD_CACHES` | Colon-separated directory paths | unset (only `go env GOCACHE`); a host profile or `machine.toml` sets it, such as `/Volumes/Cache/go/build` | `bin/go-cache-trim`: Go build caches to trim besides `go env GOCACHE`, such as one a checkout's `mise.toml` points `GOCACHE` at. Setting `paths.go_extra_build_caches` (feature `shell.env`), exported by the generated `env.sh`, which the job reads itself because launchd starts it without a shell |
| `DISK_HYGIENE_SCRATCH_DAYS` | Whole days, at least 1 | `7` | `bin/disk-hygiene`: delete a Claude Code session's scratch once nothing in it was used this long; set in the `macos.disk-hygiene` feature's template |
| `DISK_HYGIENE_CACHE_DAYS` | Whole days, at least 1 | `14` | `bin/disk-hygiene`: delete a tool's cache directory, a key of a keyed cache, or a goimports or pnpm cache file once unused this long; set in the template |
| `DISK_HYGIENE_TRANSCRIPT_DAYS` | Whole days, at least 1 | `90` | `bin/disk-hygiene`: delete a Codex session under `CODEX_HOME` (`~/.codex`) through `codex delete` once its transcript has not been written this long, a longer window than the 30 days Claude Code's `cleanupPeriodDays` default keeps its own transcripts; set in the template |
| `DISK_HYGIENE_KEYED` | Space-separated names | setting `disk_hygiene.keyed`, empty unless a profile sets it | Cache directories holding one subdirectory per branch, agent or tool version; `bin/disk-hygiene` prunes these a subdirectory at a time instead of whole. They are repository names, so an overlay's profile sets them; the environment wins over the setting. Empty: none |
| `DISK_HYGIENE_KEEP` | Space-separated names | empty | Cache directories `bin/disk-hygiene` never deletes, for a cache that is expensive to rebuild and used less often than the window |
| `DISK_HYGIENE_CACHE_DRIVE` | Directory path (a drive under `/Volumes`) | setting `disk_hygiene.cache_drive`: unset; a host profile or `machine.toml` sets it, such as `/Volumes/Cache` | `bin/disk-hygiene` moves each cache in `DISK_HYGIENE_RELOCATE` to `<drive>/cache/xdg/<name>` and leaves a link in its usual place, while this drive is mounted. Unset: caches stay where their tools put them; the environment wins over the setting |
| `DISK_HYGIENE_RELOCATE` | Space-separated `<path under HOME>[=<name>]` | `Library/Caches/{go-build,gopls,goimports,golangci-lint,staticcheck,grype,mise}`, `.cache/{uv,puppeteer,zig,codebase-memory-mcp}`, `.npm/_cacache=npm`, `.terraform.d/plugin-cache=terraform-plugin-cache` | The caches `DISK_HYGIENE_CACHE_DRIVE` takes. `<name>` defaults to the path's last part; caches with the same name share one directory, as they should when one tool caches under both `~/Library/Caches` and `XDG_CACHE_HOME`. Only caches that rebuild on their own belong here |
| `DISK_HYGIENE_TMP` | Directory path | `/private/tmp` | Where sessions started without `CLAUDE_CODE_TMPDIR` keep their scratch |
| `DISK_HYGIENE_VOLUMES` | Directory path | `/Volumes` | Its directories are the drives whose `tmp`, `cache/xdg` and `.pnpm-store` `bin/disk-hygiene` prunes |
| `GPG_AGENT_SUPERVISOR_SECONDS` | Whole seconds, at least 1 | `10` | `bin/gpg-agent-supervisor`: how often it checks that the running gpg-agent is the one it started in the GUI login, and replaces it if not; set in the `tool.gpg-agent` feature's template |
| `EDITOR` / `VISUAL` | Command | nvim if it is on the composed PATH, else vim / `$EDITOR` | Core editor defaults from `env.sh`, chosen after PATH is composed |
| `PAGER` | Command | less | Core pager default |
| `LANG` | Locale string | en_US.UTF-8 | Existing value is preserved |
| `SHOW_COWSAY` | String | false | Set exactly true in `~/.zshrc.local` to enable the greeting |
| `AWS_SHARED_CREDENTIALS_FILE` | File path | `~/.aws/credentials` | AWS helper credential destination |
| `AWS_CONFIG_FILE` | File path | `~/.aws/config` | AWS helper region/profile config |
| `AGENT_SHELL` | Marker | unset; Codex sets it through `[shell_environment_policy] set` in `/etc/codex/config.toml` (`bin/dotfiles-agents`) | A marked `zsh -lc` hands off in `zlogin.zsh`, after the other entry points ran; a marked plain `zsh -c` in `zshenv.zsh`. Either unsets it and runs the command in Homebrew bash (or `/usr/bin/bash` 4+); with neither, it turns off `NOMATCH`, `BAD_PATTERN`, `EQUALS` and turns on `SH_WORD_SPLIT` instead. `env.sh` unsets it in any other shell, so a zsh a bash command starts stays zsh |
| `CLAUDE_CODE_SHELL` | File path | Homebrew bash, from `bin/dotfiles-agents`'s managed-settings drop-in | Shell Claude Code's Bash tool runs |
| `CLAUDE_ENV_FILE` | File path | `/Library/Application Support/ClaudeCode/dotfiles-tool-shell.sh` (`/etc/claude-code/dotfiles-tool-shell.sh` on Linux), from the same drop-in | Script Claude Code runs before every Bash tool command. It holds only `set +m`, which turns job control off again, so a pipeline stays in the shell's process group and `timeout` kills only its own command. SessionStart hooks get a per-session file of their own in this variable, so they never write to it |
| `CLAUDE_CONNECTORS` | `1` or unset | unset | `claudemore`/`claudemax`: `1` keeps the claude.ai connectors (Gmail, Calendar, Drive, Docs) for that launch. Otherwise the launcher sets `ENABLE_CLAUDEAI_MCP_SERVERS=false` |
| `ENABLE_CLAUDEAI_MCP_SERVERS` | `false` or unset | `false` in every session `claudemore`/`claudemax` start without `CLAUDE_CONNECTORS=1` | Claude Code fetches no claude.ai connectors. A running session keeps what it started with |
| `CLAUDE_ARTIFACTS` | `1` or unset | unset | `claudemore`/`claudemax`: `1` keeps artifacts (pages published to claude.ai) for that launch. Otherwise the launcher sets `CLAUDE_CODE_DISABLE_ARTIFACT=1` |
| `CLAUDE_CODE_DISABLE_ARTIFACT` | `1` or unset | `1` in every session `claudemore`/`claudemax` start without `CLAUDE_ARTIFACTS=1` | Claude Code loads no artifact tools, in the session or its subagents. A running session keeps what it started with |
| `CLAUDE_WAKEUPS` | `1` or unset | unset | `claudemore`/`claudemax`: `1` keeps the `ScheduleWakeup` tool, which paces a `/loop` given no interval. Otherwise the launcher passes `--disallowedTools ScheduleWakeup` |
| `CODEX_CONNECTORS` | `1` or unset | unset | `gptmore`/`gptmax`: `1` keeps the ChatGPT apps (connectors) for that launch. Otherwise the launcher passes `--disable apps`, which the app-server applies to that session |
| `CODEX_HOME` | Directory path | `~/.codex` | Codex's config and state directory. `bin/codex-app-server` and the GPT launchers use its `dotfiles-app-server.sock`; a custom value must match in the service and client environments |
| `CODEX_UPDATE_RUN_TIMEOUT` | Whole seconds, at least 1 | `1800` | `bin/codex-update`: the bound on a whole run, `--status` included. At it the command running is stopped with its process group and the run exits 124; launchd starts no other run of the job while one runs. Each timeout below fits inside it |
| `CODEX_UPDATE_CHECK_SECONDS` | Whole seconds | `3600` | `bin/codex-update`: how often it reads the codex cask's version from Homebrew's API; a failed read or upgrade waits this long too |
| `CODEX_UPDATE_FORCE_HOURS` | Hours, 0 or more, decimals allowed | `24` | `bin/codex-update`: how long after a codex release is installed the app-server restart waits for its threads to go idle; after it, the restart cuts active turns. `0` restarts at once |
| `CODEX_UPDATE_RESTART_WAIT` | Whole seconds | `120` | `bin/codex-update`: how long the restarted app-server has to answer on the installed release before the run fails |
| `CODEX_UPDATE_TIMEOUT` | Whole seconds, at least 1 | `30` | `bin/codex-update`: the API request, each request to the app-server with its answer, `launchctl kickstart` and `codex-app-server --print-endpoint` |
| `CODEX_UPDATE_VERIFY_TIMEOUT` | Whole seconds, at least 1 | `600` | `bin/codex-update`: `bin/unquarantine`'s check of a flagged release; after an upgrade it runs under the sync lock |
| `CODEX_UPDATE_BREW_TIMEOUT` | Whole seconds, at least 1 | `900` | `bin/codex-update`: `brew update` and the cask upgrade together. With `CODEX_UPDATE_VERIFY_TIMEOUT`, it bounds how long a run holds the sync lock: keep the two under the weekly update's `UPDATE_LOCK_WAIT` (1800), which gives up on a held lock after that long |
| `CODEX_UPDATE_API_URL` | URL | `https://formulae.brew.sh/api/cask/codex.json` | `bin/codex-update`: the cask document it reads `version` from |
| `CODEX_UPDATE_STAMP` | File path | `$XDG_STATE_HOME/codex-update/checked` (`~/.local/state/…` when unset, as under the LaunchAgent and in shells) | `bin/codex-update`: its mtime records the last check; one file |
| `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` | `1` | `1` in interactive zsh (feature `agents.claude`'s fragment) | Turns on Claude Code's agent teams for sessions started from a terminal |
| `DOTFILES_ENV_PATH` | PATH value | set by `env.sh` | The PATH `env.sh` last composed. A nested shell whose PATH still ends with it keeps PATH unchanged, so directories a command put first stay first; do not set it by hand |
| `DOTFILES_SYSTEM_ROOT` | Directory path | empty (`/`) | Prefix for every path `bin/dotfiles-agents` and `bin/dotfiles-local-network` read and write, so the `agents.*.bash` and `macos.local-network` checks and hooks run against it too; for testing and packaging |
| `DOTFILES_NIGHT_SHIFT_KELVIN` | Whole kelvin | setting `night_shift.kelvin`: `3500` | The colour temperature `macos.night-shift` holds Night Shift at, all day; within the Mac's range, 2700 to 6000 on macOS 27 ([NIGHT-SHIFT.md](NIGHT-SHIFT.md)). Exported by the generated `env.sh`, which the feature's hooks receive from apply |
| `DOTFILES_LOCAL_NETWORK_ETHERNET` / `DOTFILES_LOCAL_NETWORK_WIFI` | Space-separated CIDR networks | settings `local_network.ethernet` / `local_network.wifi`, empty unless an overlay profile sets them | The networks `bin/dotfiles-local-network` writes as `AllowedEthernetLocalNetworkAddresses` / `AllowedWiFiLocalNetworkAddresses`, which every program reaches without a Local Network grant ([LOCAL-NETWORK.md](LOCAL-NETWORK.md)); the environment wins over the setting |
| `DOTFILES_BOOT_TIME` / `DOTFILES_MACOS_VERSION` | Epoch seconds / version string | `kern.boottime` / `sw_vers -productVersion` | What `bin/dotfiles-local-network` takes as the last boot and the macOS version; for tests |
| `SPOTLIGHT_EXCLUSIONS_STORE` | File path | unset: Spotlight's own list | A JSON list `spotlight-exclusions` (and so the `macos.spotlight` hooks) uses in place of Spotlight's exclusion list; for tests, which must not change this Mac's index |

The `dotfiles` engine's flags:

| Flag | Type | Default | Scope / effect |
| ---- | ---- | ------- | -------------- |
| `--home` | Directory path | `$HOME` | All commands: the home directory to manage |
| `--repo` | Directory path | `$DOTFILES_DIR`, else `~/.dotfiles` | All commands: the checkout whose `features/` and `profiles/` are read |
| `--machine` | File path | `~/.config/dotfiles/machine.toml` | All commands: this machine's manifest |
| `--overlay-dir` | Directory path | `$DOTFILES_OVERLAY_DIR`, else `~/.dotfiles-overlays` | All commands: where the overlays `machine.toml` lists are cloned, each at `<dir>/<overlay>` |
| `--overlays` | Comma-separated names | none | `init`: the overlays this machine belongs to; each must be cloned |
| `--profiles` | Comma-separated names | none (required) | `init`: the profiles to write, in order |
| `--force` | Boolean | `false` | `init`: replace an existing manifest |
| `--dry-run` | Boolean | `false` | `apply`: report what would change, change nothing (`doctor` always does this) |
| `--sudo` | Boolean | `false` | `apply`: also run the hooks of features marked `sudo = true` (the root-owned agent configs). Started in a terminal, apply lends it to each such hook as the foreground job, so `sudo` can ask for the password and Ctrl-C reaches the hook, and takes it back with its modes when the hook ends ([limits](MACHINE-FEATURES.md#hooks-and-checks)); with no terminal the hooks read apply's standard input. Without `--sudo` apply reports those hooks as problems. Not with `--dry-run` |
| `--lock-wait` | Duration | `1m` | `apply`, `adopt`, `forget`: how long to wait for another run's `apply.lock`. Past it the command changes nothing and exits 70. `apply --dry-run` and `doctor` change nothing and take no lock |
| `--git-timeout` | Duration | `30s` | `apply`, `doctor`, `status`, `check`, `adopt`, `forget`: how long each git call per checkout may take. The engine reads the files git tracks in each checkout: a `link` or `copy` entry that names a directory installs only those, and unfolding never moves one |
| `--launchctl-timeout` | Duration | `30s` | `apply`, `doctor`: how long one launchctl call may take; a bootstrap is tried five times, 0.25 s to 1 s apart |
| `--app-timeout` | Duration | `15s` | `apply`, `doctor`, `adopt`: how long one call to an app's settings tool (`muxy config`) may take |
| `--hook-grace` | Duration | `5s` | `apply`, `doctor`: how long a hook or check that ran out of time has, after `SIGTERM`, before everything it started is killed; also how long apply waits for the output of a script that has exited. More than zero |
| `--launch-agents` | Boolean | `true` | `apply`: install, load and remove LaunchAgents. `false` leaves them, and their records, as they are; `install.sh` applies so before installing packages |
| `--json` | Boolean | `false` | `status`: print JSON, an object with `roots` (name, directory, commit, uncommitted changes) and `features` |

OpenCode's [config tables](../features/agents.opencode/README.md#config) cover its bind
address, port, gateway files, worker binaries, concurrency, and retention. The
agent telemetry collector's are in [AGENT-TELEMETRY.md](AGENT-TELEMETRY.md#config),
and `muxy-reconcile`'s in [MUXY.md](MUXY.md#config).
LaunchAgents do not read `~/.zshrc.local`. Set shared non-secret service defaults in the
template's `EnvironmentVariables` (`features/<id>/launchagents/`); the next
`dotfiles apply` writes the plist and reloads the job. apply never overwrites an
installed plist edited by hand: it reports it every run and leaves it loaded.

## Git identity and signing

The shared Git config names the owner and sets `user.useConfigOnly`. The email
is each context's: an overlay's git fragment sets it, so a client's machine
never commits as the personal identity, and without one Git refuses to commit.
Override it intentionally for another user or a work-specific repository. The
installer does not create a signing key or register one with GitHub.

Use [the local template](../features/git/gitconfig.local.example), merging settings
into an existing `~/.gitconfig.local` rather than overwriting it:

```ini
[user]
    name = Your Name
    email = YOUR_VERIFIED_SIGNING_EMAIL
    signingkey = YOUR_GPG_KEY_ID
[commit]
    gpgsign = true
[gpg]
    program = /opt/homebrew/bin/gpg
```

Use the actual GPG path from `command -v gpg`; Intel Homebrew typically uses
`/usr/local/bin/gpg`. Inspect effective configuration in each synced repo:

```sh
git -C ~/.dotfiles config --show-origin --get-regexp \
  '^(user\.(name|email|signingkey)|gpg\.program|commit\.gpgsign)$'
gpg --list-secret-keys --keyid-format long
gh auth status
```

Authenticate Git transport for the remote, make the signing key usable by the
background job, and register its public key with GitHub. On macOS the key's
passphrase comes from pinentry-mac: tick "Save in Keychain" in its dialog once
and it reads the passphrase from the login keychain from then on. pinentry-mac
can do that only for a gpg-agent running in the GUI login, so the
`com.ashtonian.gpg-agent` LaunchAgent keeps one there for SSH sessions, agents
and launchd jobs to sign through ([GPG agent](#gpg-agent)). The commit email must
match an email on the signing key that is verified on the GitHub account.
For deliberate manual commits, use `git commit -S` and `git verify-commit HEAD`.
After a GitHub push, inspect its Verified badge or API status too.

Git uses gh for `github.com` and `gist.github.com` credentials, so one gh login
covers both. The `tool.gh` feature's fragment of the generated git config sets
the helpers (`features/tool.gh/gitconfig`). It comes after `git.keychain`'s
`osxkeychain` and clears it for those two hosts, so no `gh auth setup-git` is
needed. Besides gh's defaults (`repo`, `read:org`, `gist`, `workflow`), this
setup uses `project` for GitHub Projects, `write:gpg_key` for registering the
signing key, and `admin:public_key` and `admin:ssh_signing_key` for the SSH key
upload helper. Log in once with all of them:

```sh
gh auth login -h github.com --insecure-storage \
  -s project,write:gpg_key,admin:public_key,admin:ssh_signing_key
```

`--insecure-storage` keeps the token in `~/.config/gh/hosts.yml` (mode 0600,
outside this repo; the engine installs gh's settings file by file, so
`~/.config/gh` is a real directory) instead of the login keychain, which SSH
sessions can't read while it is locked. To add a scope later, run
`gh auth refresh -h github.com -s <scope>`, which keeps the existing ones.
Running `gh auth login` again issues a token with only the defaults.

## Trusted signers

Sync merges an incoming commit into the dotfiles checkout or an overlay, and
so builds the engine from it and runs its hooks and scripts on this machine.
Before it does, the keys this machine lists in
`~/.config/dotfiles/trusted-signers` must vouch for every commit the merge
would bring. The check runs before anything reads the incoming tree: no engine
is built from it and no manifest is planned with it. A commit that fails
leaves the checkout at its current commit, nothing is merged or pushed, the
run fails, and `dotfiles apply` goes on with what is on disk.

| | |
| --- | --- |
| File | `~/.config/dotfiles/trusted-signers`, this machine's own, like `machine.toml` beside it. Never tracked, and it has to be a regular file: a link into a checkout would let an incoming commit choose who is trusted |
| Default | Absent. A machine without the file, or with one that lists no key, installs no commit it receives |
| Checked | The dotfiles checkout and each overlay `machine.toml` lists, on both paths that receive: a machine that only receives, and the fetch and merge a publishing machine makes before it pushes. A checkout with nothing new to receive needs no list |
| Not checked | Repositories under `~/.sync`: nothing is built or run from them |
| Needs | Git 2.38 or later (`git merge-tree --write-tree`). For an OpenPGP signature, the signer's public key in this machine's keyring. For an SSH signature, `gpg.ssh.allowedSignersFile` in Git's configuration |
| Cost | One signature check when a publisher signed the incoming tip. For merges a `merges` key signed, one signature check and one `git merge-tree` per merge, and the walk stops at what the checkout already has, so it grows with the merges since the last sync and not with the history |

### The list

One key per line: its fingerprint, optionally followed by the word `merges`.
Blank lines and `#` comments are skipped.

```text
# ~/.config/dotfiles/trusted-signers
0123 4567 89AB CDEF 0123  4567 89AB CDEF 0123 4567           # the laptop's key
89ABCDEF0123456789ABCDEF0123456789ABCDEF                     # the desktop's key
SHA256:AbCdEf0123+/xyzAbCdEf0123+/xyzAbCdEf0123+/x           # an SSH signing key
9684 79A1 AFF9 27E3 7D1A  566B B569 0EEE BB95 2194  merges   # GitHub, for pull requests merged there
```

- **A fingerprint** is an OpenPGP key's 40 hex digits (64 for a version 5 or 6
  key), the signing key's or its primary key's, with or without spaces, in
  either case; or an SSH key's `SHA256:...`. A 16-digit key ID is refused: it
  names a key without identifying it. A line that holds anything else stops
  the check and is named in the log, so a slip never shortens the list in
  silence.
- **A key listed alone** vouches for a commit it signed and for every commit
  behind that one. List the keys you sign and publish with, one per machine
  that publishes.
- **A key listed with `merges`** vouches only for a merge that adds nothing of
  its own: a merge of exactly two commits whose tree is what `git merge-tree`
  makes of them, each of the two vouched for in turn. This is the level for
  the key a Git host signs with when a pull request is merged there. The host
  joins what your keys signed; whoever controls the account there still
  publishes nothing of their own.

GitHub signs the merges it makes with its `web-flow` key and publishes it at
`https://github.com/web-flow.gpg`; the fingerprint above is the current key
there as of 2026-12-23. The same file still carries the key it replaced, which
expired in January 2024; list only the current one. Check the fingerprint
yourself before listing it (`gpg --show-keys --fingerprint`), and expect it to
change again.

### Setting a machine up

On each machine that publishes, print the fingerprint of the key it signs
with:

```sh
gpg --fingerprint "$(git -C ~/.dotfiles config user.signingkey)"
```

On every machine, import the public keys and write the list:

```sh
# The keys your account has registered, and the key GitHub merges with
curl -fsS https://github.com/<account>.gpg | gpg --import
curl -fsS https://github.com/web-flow.gpg | gpg --import
gpg --fingerprint                      # compare with what each machine printed

$EDITOR ~/.config/dotfiles/trusted-signers
~/.dotfiles/sync.sh dotfiles           # the log says which key is still missing
```

Compare each fingerprint with the one its own machine printed before listing
it. The account's page is a convenient way to fetch a key, not evidence of
whose it is: someone who controlled the account could add a key there.

A machine that only receives (`sync.publish` false, the `work` profile) needs
the list as much as one that publishes; it needs no secret key.

### What a `merges` key refuses

With GitHub's key listed as `merges`, merge pull requests with **Create a
merge commit**. These are signed by the same key and refused, because each is
content the host wrote:

- a squash merge or a rebase merge;
- a file edited or a commit made in GitHub's web editor;
- a merge whose conflicts were resolved on GitHub;
- a commit Dependabot made, and so the merge of its pull request.

To take one in deliberately, review it on a machine that publishes, merge it
there by hand and put a commit of your own on top. Your key, listed alone,
vouches for everything behind it, so every other machine then takes it:

```sh
git -C ~/.dotfiles fetch origin
git -C ~/.dotfiles log -p --show-signature HEAD..origin/master    # read what it is
git -C ~/.dotfiles merge --ff-only origin/master
git -C ~/.dotfiles commit --allow-empty -S -m "Vouch for $(git -C ~/.dotfiles rev-parse --short HEAD)"
git -C ~/.dotfiles push origin master
```

Until that commit is pushed, every machine that syncs refuses the merge and
notifies. A Dependabot pull request avoids that when you sign its commits
before merging it: read the change, sign each commit with your own key from a
clone that is not a deployed checkout, then merge it with **Create a merge
commit**.

```sh
gh pr checkout <number>
git log -p origin/master..HEAD                                      # read what it is
git rebase --exec 'git commit --amend --no-edit -S' origin/master
git push --force-with-lease
```

### Limits

- **A signature says who made a commit, not where it was meant to go.** A
  commit one of your keys signed on another branch of the same repository
  passes if someone with push access puts it on the default branch. Unsigned
  commits and other people's never pass.
- **A key listed alone is trusted completely.** Whoever holds it can publish
  anything to every machine that lists it. Give `merges` to any key a service
  holds.
- **The check is part of what it guards.** `sync.sh` and
  `lib_sh/trusted-signers.sh` live in the checkout, so they change only
  through commits that passed the check on this machine.
- **Expired and revoked keys are refused**, good signature or not. Extend a
  key's expiry before it lapses and import the updated public key on every
  machine.

### When a commit is refused

`logs/sync.log` has `ERROR: <checkout> stays at its current commit:
origin/<branch> (<commit>) <reason>; skipping merge and push`, the terminal
notice repeats it, and `sync-failed` records it. `git -C <checkout> log
--show-signature HEAD..origin/<branch>` shows what is waiting.

| Reason | Meaning | Then |
| --- | --- | --- |
| `cannot be trusted: this machine has no <file>` | The list does not exist | Write it ([Setting a machine up](#setting-a-machine-up)) |
| `cannot be trusted: <file> is a link` | The list is a symbolic link | Replace it with a regular file holding the same lines |
| `cannot be trusted: <file> lists no key` | Only comments and blank lines | Add the fingerprints |
| `cannot be trusted: <file> line N holds '...', which is not a key's fingerprint` | A key ID, an email, a truncated fingerprint | `gpg --fingerprint <key id>` prints the full fingerprint; replace the line |
| `is not signed` | The commit has no signature | If it is yours, sign and push from a machine that publishes ([What a `merges` key refuses](#what-a-merges-key-refuses) has the commands). If you do not recognise it, treat the remote as compromised: do not merge, and check the account's sessions and tokens |
| `is signed with <key>, and this machine cannot check that signature: the key is not in its keyring` | An OpenPGP signature by a key this machine has no public key for; only the key ID is known | Import the public key (`gpg --import`), then list its fingerprint |
| `has a signature Git could not check: an SSH signature needs gpg.ssh.allowedSignersFile` | An SSH signature, and Git has no allowed-signers file | Set `gpg.ssh.allowedSignersFile` in `~/.gitconfig.local`, and list the key's `SHA256:` fingerprint (`ssh-keygen -lf <key>.pub`) |
| `is signed with <fingerprint>, a key <file> does not list` | A good signature by a key that is not on the list | Yours from another machine: add the fingerprint. GitHub's: add it with `merges`, after checking it. Anyone else's: do not add it |
| `is signed with <key>, a key that has expired` or `that is revoked`, `has a signature that has expired`, `has a bad signature` | Git's verdict on the signature | For your own expired key, extend it and import the updated public key here. A bad signature is a corrupted or forged commit: do not merge |
| `is signed with a key <file> trusts for merges only, and is not a merge of two commits` | A squash or rebase merge, or a commit made on the host | [What a `merges` key refuses](#what-a-merges-key-refuses) |
| `is a merge signed with a key <file> trusts for merges only, and is not the plain merge of the two commits it joins` | The merge holds changes neither side has: conflicts resolved on the host, or a Git older than 2.38 here (`git --version`) | The same section; upgrade Git if that is the cause |
| `brings <commit>, which <reason>` | The tip is a host's merge, and the commit it names, one of those the merge joins, fails for the reason given | Read the reason as above, for that commit |
| `cannot be read`, `cannot be compared with what the checkout has`, `cannot tell what ... would bring` | Git could not read the commit or the checkout's history | `git -C <checkout> fsck`, then `git -C <checkout> fetch origin` |

## LaunchAgents

`dotfiles apply` installs, loads, reloads and removes this repository's
LaunchAgents. Each is a template in the feature that declares it
(`[[provides.launch_agent]]`, see
[MACHINE-FEATURES.md](MACHINE-FEATURES.md#launchagents)); apply replaces `$HOME`
in it, writes `~/Library/LaunchAgents/<label>.plist`, creates the directories of
its `StandardOutPath` and `StandardErrorPath` under `$HOME` (launchd does not),
and bootstraps it into `gui/<uid>`. Every sync runs apply, so a pulled template
change reaches each Mac within one sync, and a Mac gets every agent its
profiles enable without running an installer.

| Label | Feature (profile) | Runs | Installed once these exist |
| ----- | ----------------- | ---- | -------------------------- |
| `com.dotfiles.sync` | `dotfiles.sync` (base) | Every 4 hours and at load | |
| `com.dotfiles.update` | `dotfiles.update` (base) | Fridays 09:00, or at wake | |
| `com.ashtonian.disk-hygiene` | `macos.disk-hygiene` (base) | Daily 04:15, or at wake, under [drive-exec](#drive-access) | `~/.local/libexec/drive-exec/drive-exec` |
| `com.ashtonian.night-shift` | `macos.night-shift` (base) | At load and daily at 23:50, or at wake after a missed run: forces Night Shift on before the schedule's fade ([Night Shift](NIGHT-SHIFT.md)) | `~/.local/libexec/night-shift/night-shift` |
| `com.ashtonian.gitstead` | `tool.gitstead` (dev) | Every hour and at load, through `gate-lock run` ([gitstead sync](#gitstead-sync)), under [drive-exec](#drive-access) | `/opt/homebrew/bin/gitstead`, `~/.local/bin/gate-lock`, `~/.local/libexec/drive-exec/drive-exec` |
| `com.ashtonian.go-cache-trim` | `tool.go-cache-trim` (base) | Hourly and at load, under [drive-exec](#drive-access) | `/opt/homebrew/bin/go`, `~/.local/libexec/drive-exec/drive-exec` |
| `com.ashtonian.gpg-agent` | `tool.gpg-agent` (base) | Service, GUI login only | `/opt/homebrew/bin/gpgconf` |
| `com.ashtonian.muxy-reconcile` | `tool.muxy` (desktop) | At load, when a server list is added or removed, when apply rewrites its generated files (`muxy.reconcile`, `muxy.exclude_servers`), and hourly | `/Applications/Muxy.app`, `/opt/homebrew/bin/python3` |
| `com.ashtonian.codex-remote-control` | `agents.codex` (dev) | Service | `/opt/homebrew/bin/codex` |
| `com.ashtonian.codex-update` | `agents.codex` (dev) | Every 5 minutes and at load ([Codex service](#codex-service)) | `/opt/homebrew/bin/codex` |
| `com.ashtonian.opencode` | `agents.opencode` (desktop) | Service | opencode, and its `server-password` ([setup](../features/agents.opencode/README.md)) |
| `com.ashtonian.otel-agent` | `agents.otel-agent` (desktop) | Service, while enrolled | `otel-agent enroll`'s endpoint, token and host |
| `com.ashtonian.node-exporter` | `macos.host-metrics` (an overlay profile) | Service ([host metrics](HOST-METRICS.md)) | `/opt/homebrew/bin/node_exporter`, `otel-agent enroll`'s host |
| `com.ashtonian.macmon` | `macos.host-metrics` (an overlay profile) | Service | `/opt/homebrew/bin/macmon`, `otel-agent enroll`'s host |
| `com.ashtonian.host-metrics` | `macos.host-metrics` (an overlay profile) | Every 60 seconds and at load | `/opt/homebrew/bin/node_exporter`, `/opt/homebrew/bin/smartctl`, `otel-agent enroll`'s host |

On each run, for each agent its features declare:

- **Waiting for a path.** Until every `when_exists` path exists, apply leaves the
  agent out, and unloads and removes one it installed before. `dotfiles doctor`
  lists it: `waiting <label>: installs once <path> exists`. A sync whose package
  steps installed anything applies again after them, so an agent waiting for a
  program its feature's packages provide loads in the run that installs them.
- **Not loaded.** apply loads it. An agent booted out by hand is loaded again at
  the next apply: to stop one, turn its feature off (below).
- **Template changed.** apply writes the new plist and reloads the job, which
  restarts a service. A change to comments or layout only (no key or value
  changed) rewrites the file without a reload. Two reloads wait for a later apply, and `dotfiles doctor`
  lists both: the job the run executes in (`XPC_SERVICE_NAME`), so a change to
  the sync job's own plist takes effect at the weekly update's sync or at a
  `dotfiles apply` from a terminal; and a scheduled job in the middle of a run,
  which reloads once the run ends. Neither is a problem.
- **Feature off.** apply unloads and removes the agent; a scheduled job in the
  middle of a run finishes first.
- **Edited by hand.** An installed plist that differs from what apply last
  wrote is a problem: apply leaves it in place and loaded, and reports it on
  every run until the change moves into the template or the file is deleted.

The retired `bin/dotfiles-install-launchagents.sh` wrote the same paths. The
first apply on a Mac it set up takes its plists over: one defining the
template's job is recorded as loaded (rewritten if its comments differ), one
that differs in a key or value is rewritten and reloaded, and
one whose feature is off here, or whose `when_exists` path is missing, is
unloaded and removed. `applied.json` keeps, per label, the plist's path, the hash
apply wrote and a fingerprint of the job launchd last loaded, so its size is bounded by the
agents the features declare.

macOS asks once for some of these jobs; answer on the Mac's screen:

| Agent | Prompt or grant |
| ----- | --------------- |
| `com.dotfiles.sync`, `com.dotfiles.update` | Nothing for their own steps, which cache on the internal disk ([Run caches](#run-caches)). Where `go env` puts Go's caches on a drive, Homebrew's install of a Brewfile `go` entry asks whether `go` may access files on a removable volume |
| `com.ashtonian.disk-hygiene`, `com.ashtonian.go-cache-trim`, `com.ashtonian.gitstead` | Allow `drive-exec` to access files on a removable volume, and on a network volume where a share is mounted, once per build of it: run `dotfiles-drive-access grant` at the Mac's screen ([Drive access](#drive-access)). The programs it starts (`bash`, `gitstead`, `git`, `go`) need nothing of their own |
| `com.ashtonian.codex-remote-control` | Full Disk Access for `~/.local/libexec/codex-stable/bin/codex` ([Codex service](#codex-service)). No Gatekeeper dialog: `bin/unquarantine` checks the notarization itself and clears the quarantine flag ([Quarantine](#quarantine)) |
| `com.ashtonian.opencode` | Full Disk Access for `~/.local/libexec/opencode-stable/bin/opencode` |
| `com.ashtonian.otel-agent` | Allow `otelcol-contrib` to find devices on the local network, once per release |

`com.ashtonian.go-cache-trim` runs `bin/go-cache-trim` every hour over
`go env GOCACHE` and each directory in `GO_EXTRA_BUILD_CACHES`. Go trims its
build cache only of entries unused for five days, and has no size cap. Agent
builds write hundreds of GiB a day, most of it never read again: in a
sample of the shared cache, 83% of the bytes were never reused more than an
hour after they were written. Cache keys also include the toolchain
version, so after a Go upgrade the old toolchain's entries are never used
again. Each run therefore deletes, per cache, the entries unused for
`GO_CACHE_TRIM_HOURS`, then the least recently used of the rest until the
cache is under `GO_CACHE_TRIM_MAX_GIB`. It never deletes an entry used in the
last two hours, and it reads each entry's mtime again as it deletes it, so an
entry a build picked up after the listing stays. A deleted entry costs one
recompile the next time a build needs it. A cache named through a symbolic
link, as one moved to another volume is, is trimmed where it lives, and two
names for one directory trim it once.

Each run logs one line per cache to `~/Library/Logs/go-cache-trim/trim.log`:
the entries and GiB deleted, how many were past the age window and how many
went for the cap, and about how much is left. `bin/go-cache-trim --dry-run`
reports what a run would delete. Troubleshooting:

- A line ending `still over the cap, with entries used in the last 2 h`: builds
  used more than the cap within two hours. Raise `GO_CACHE_TRIM_MAX_GIB`, or
  find the package that compiles to such large archives.
- `cache ... absent (volume not mounted?)`: the volume holding that cache is
  not mounted; the next run after it mounts trims it.
- `go-cache-trim: cannot enter <cache>` in `trim.err`, exit 1: the directory
  exists and cannot be entered (permissions, or `drive-exec` lacks access to
  its volume: `dotfiles-drive-access status`). The other caches are still
  trimmed.
- `cache ... empty (no build has used it yet)`: nothing to do; Go writes the
  cache's README on the first build that uses it.
- `... is not a Go build cache` in `trim.err` and exit status 1: a configured
  directory has no Go README. Check `GO_EXTRA_BUILD_CACHES` (`echo
  $GO_EXTRA_BUILD_CACHES` in a shell, or the setting in the machine's
  profiles); the other caches are still trimmed.

The job runs at low I/O priority (`LowPriorityIO` in the plist), so its
deletes wait whenever builds keep the volume busy, and a run can then take
hours. Meanwhile `launchctl print "gui/$(id -u)/com.ashtonian.go-cache-trim"`
shows `state = running`, and launchd starts no second run until it exits.
Errors go to `~/Library/Logs/go-cache-trim/trim.err`. A long run is
progressing if `pgrep -f 'go-cache-trim /'` shows a new batch PID every few
minutes. Entries a run could not reach, for example because the volume dropped,
stay until the next run deletes them.

The cache's location and build flags are Go's own settings (`go env -w`, stored
in `$(go env GOENV)`): `GOCACHE`, `GOMODCACHE` and `GOTMPDIR`, which a machine
with a cache drive points under `<drive>/cache/go/`, and `GOFLAGS=-trimpath`.
Without `-trimpath`, Go keys
every compiled package by its checkout's absolute directory, so each agent
checkout of the same commit filled the cache with its own copy; with it, they
share one entry. A test that locates files from `runtime.Caller` sees a
module-relative path under `-trimpath`; resolve such files from the working
directory instead. Check with `go env GOFLAGS`; run one build without it with
`GOFLAGS= go build ...`.

`com.ashtonian.disk-hygiene` runs `bin/disk-hygiene` every day at 04:15, or at
wake when the Mac slept through it. Nothing else removes what agent sessions
and repository scripts leave behind, so each run deletes:

- a Claude Code session's scratch (`<tmp>/claude-<uid>/<project>/<session id>`)
  and its scratchpad (`<tmp>/claude-<uid>/s/<12-digit id>`, one per session and
  subagent) unused for `DISK_HYGIENE_SCRATCH_DAYS` (7), in `/private/tmp` and in
  each drive's `tmp`. Other entries there, such as Claude Code's bundled skills,
  stay.
- a tool's cache directory in `~/.cache` and in each drive's `cache/xdg` unused
  for `DISK_HYGIENE_CACHE_DAYS` (14), whole, because one entry can depend on
  another. A keyed cache (`DISK_HYGIENE_KEYED`: one directory per branch, agent
  or tool version) loses only its unused keys. Symlinks and the names in
  `DISK_HYGIENE_KEEP` stay.
- goimports index files and pnpm metadata files unused for the same window,
  followed through a link to wherever the cache lives.
- a Codex session whose transcript (`<CODEX_HOME>/sessions/<date>/rollout-*.jsonl`,
  or under `archived_sessions`) nothing wrote for `DISK_HYGIENE_TRANSCRIPT_DAYS`
  (90). Codex keeps every session until someone deletes it, while Claude Code
  deletes its own transcripts after `cleanupPeriodDays` (30). The run calls
  `codex delete --force <id>`, so Codex's index and thread history lose the
  session too, then removes the date directories that emptied. Only the write
  time counts, because listing sessions to resume one reads every transcript.
  Without `codex` on the job's PATH the sessions stay and the run says so; a
  session `codex delete` cannot remove is logged as `could not delete Codex
  session` and fails the run.
- with `DISK_HYGIENE_CACHE_DRIVE` naming a mounted drive, each cache in
  `DISK_HYGIENE_RELOCATE` found as a real directory: it is renamed aside, a
  link to `<drive>/cache/xdg/<name>` takes its place, and the internal copy is
  deleted rather than copied (a cache rebuilds; a copy of one a tool is writing
  can be torn). A cache a running process has open, such as an MCP server's
  index database, is left for a later run (`lsof +D`), which logs `is open in a
  running process`. Go tools ignore `XDG_CACHE_HOME` on macOS, so the link is how
  their caches leave the internal disk. Living under `cache/xdg`, the moved
  caches are pruned like the drive sessions' caches; when that pruning removes
  one whole, the run recreates its directory so the link never dangles. Links
  it did not make stay as they are, and a cache its tool never created is not
  linked. While the drive is not mounted the run says so and moves nothing; the
  links then dangle and the tools fail to open their caches until the drive is
  back (see Troubleshooting).
- packages no project links any more, through `pnpm store prune` on
  `~/Library/pnpm/store` and each drive's `.pnpm-store`, unless a pnpm is
  running. It uses the pnpm on PATH or the newest one corepack has cached, and
  skips the stores when neither runs. The plist's PATH ends with mise's shims,
  which supply pnpm and the node corepack's pnpm needs. A log line `no pnpm on
  PATH or in a corepack cache` means none of them runs outside a project:
  check `cd / && ~/.local/share/mise/shims/pnpm --version`.

Unused means no file was read or written and no directory gained or lost an
entry in the window; the internal disk and the external drives record access
times, so a cache that is only read stays. A directory holding a socket stays,
and so does one the job cannot read all of.

Each run logs what it removed and a total line to
`~/Library/Logs/disk-hygiene/disk-hygiene.log`; `bin/disk-hygiene --dry-run`
reports what a run would remove. A run that could not remove something exits 1
and logs `could not remove`: usually a file another user owns, or a drive that
dropped mid-run; `launchctl print "gui/$(id -u)/com.ashtonian.disk-hygiene"`
shows the last exit code. If a tool rebuilds a large cache every few weeks,
add its directory name to `DISK_HYGIENE_KEEP` in the template
(`features/macos.disk-hygiene/launchagents/`); the next apply reloads the job.
macOS asks once for bash to read
removable volumes; until that is allowed, the drives' entries are skipped.

A tool that fails to create or open its cache under `/Volumes/<drive>/cache/xdg`
(gopls, golangci-lint, uv and the rest of `DISK_HYGIENE_RELOCATE`) means the
cache drive is not mounted: `mount | grep /Volumes/<drive>`. Mount it, or, to run
without it, delete that tool's link (`rm ~/Library/Caches/<tool>`) and the tool
starts a cache on the internal disk, which the next run with the drive mounted
moves again. A log line `cache drive ... is not mounted` says the same.

A `claudemore` or `claudemax` session started in a directory on a drive under
`/Volumes` (a `~/workgroups` that links to one counts) keeps its scratch in `<drive>/tmp`
(`CLAUDE_CODE_TMPDIR`) and its commands' caches in `<drive>/cache/xdg`
(`DOTFILES_CACHE_HOME`, which `env.sh` exports as `XDG_CACHE_HOME` in the
session's shells). A session already running keeps what it started with until
it restarts. Tools that ignore `XDG_CACHE_HOME` on macOS, such as Go's
`os.UserCacheDir` users (gopls, goimports, golangci-lint), keep using
`~/Library/Caches`.

Turn an agent off on one Mac by disabling its feature in
`~/.config/dotfiles/machine.toml`, then apply; remove the line to turn it back on
(the sync job's RunAtLoad starts a sync as it loads):

```toml
[features]
disable = ["dotfiles.sync"]
```

Inspect or trigger a loaded job:

```sh
dotfiles doctor                                   # pending changes and waiting agents
launchctl print "gui/$(id -u)/com.dotfiles.sync"
launchctl kickstart "gui/$(id -u)/com.dotfiles.sync"
tail -50 ~/.dotfiles/logs/sync.log
```

Idle scheduled jobs usually have no PID; check their last exit status and log.
`sync.sh check` tests the lock, but also creates runtime directories and may
rotate an oversized sync log. Busy locks and failed connectivity checks return
success; operation errors return nonzero. Other repositories may still sync
when one fails. The sync and update logs (`logs/sync.log`, `logs/update.log`,
both mode 0600) rotate above 1 MiB and keep three archives each
(`lib_sh/rotate-log.sh`). launchd's own capture of the two jobs goes to
`~/Library/Logs/dotfiles/{sync,update}.{out,err}`.

Every full sync starts by cutting the stdout and stderr log of each
LaunchAgent `dotfiles apply` installed (the agents in `applied.json`, at the
paths in their installed plists) to its newest half once over
`SYNC_AGENT_LOG_MAX_BYTES` (1 MiB), with or without a network and before
anything that can fail (`lib_sh/agent-logs.sh`). launchd holds those files
open for appending, so the cut rewrites the file in place; moving it aside
would leave the agent writing to the moved file. Each log is therefore bounded
by the cap plus what its job writes in the four hours between syncs. An
`applied.json` the cap cannot read fails the run instead of capping nothing.

### Sync outcome

A full sync (`sync.sh`, `sync.sh sync` or `all`) records how it ended in the
engine's state directory, `~/.local/state/dotfiles/`:

| File | Written when | Holds |
| --- | --- | --- |
| `sync-completed` | The run ended with nothing failed | One line: the time, in seconds since the epoch |
| `sync-failed` | The run failed | The time, then up to 20 of the `ERROR:` lines the run logged, each cut to 500 bytes |

Each file is replaced whole, so neither grows. Three kinds of run record
nothing: one that finds the sync lock held, one that finds no network (it does
no work and exits 0), and a single step such as `sync.sh apply`. A machine
that stays off the network therefore shows as one whose last completed sync
grows old, not as one that fails.

Items `dotfiles apply` leaves for the owner (its exit 1: a file in the way, a
root-owned copy waiting for `--sudo`) are not a failed sync. They go to the
attention file, and the run completes. An apply that could not finish (any
other status) fails the run.

Three things read the records:

- **A new terminal.** The `dotfiles.sync` zshrc fragment prints, when the last
  failed run is newer than the last completed one, `dotfiles: the last sync
  failed (<when>); its first error: <error>` and where the log is
  ([Shell notice](#shell-notice)).
- **The host's metrics.** `host-metrics collect` exports
  `dotfiles_sync_last_completed_timestamp_seconds`,
  `dotfiles_sync_last_failed_timestamp_seconds`, `dotfiles_attention_items`
  and `dotfiles_launch_agent_last_exit_status{label}` on machines with the
  `macos.host-metrics` feature
  ([the dotfiles series](HOST-METRICS.md#dotfiles-series), with the rules to
  alert on them).
- **You.** `cat ~/.local/state/dotfiles/sync-failed`, then
  `date -r "$(head -1 ~/.local/state/dotfiles/sync-failed)"` for the time.

### Deadlines

A sync or update run outside a terminal's foreground, as launchd starts them,
runs under deadlines (`lib_sh/deadline.sh`): the whole sync run
(`SYNC_RUN_TIMEOUT`, 2 hours), the whole update run with its sync
(`UPDATE_RUN_TIMEOUT`, 4 hours), and the sync steps known to hang
(`SYNC_BUILD_TIMEOUT`, `SYNC_AGENT_CLI_TIMEOUT`, `CLAUDE_CODE_INSTALL_TIMEOUT`).
Each runs in a process group of its own, which the deadline stops: TERM, then
KILL 10 seconds later to that group and to every group started under it, so a
deadline nested in another one never outlives it. launchd starts no second run
of a job while one is running, so a run that never returned would stop every
later run of its job, and hold the sync lock against the other, without a line
in the log.

The script's main shell supervises the run itself. launchd stops a job by
signalling that process alone, and never stops the run's group, which is not
the job's; on TERM, HUP or INT the main shell stops the run the same way and
exits 143 (130 for INT), and only then releases the lock.

A run in the foreground of a terminal has no deadlines and stays there. In a
process group of its own it would be in the background, which the terminal
stops the moment it reads, so sudo could never ask for the password a cask or
App Store install needs. Ctrl-C stops it. A run started with `&` is not in the
foreground and keeps its deadlines. The same test decides whether Homebrew may
ask for root ([brew-root.sh](../lib_sh/brew-root.sh)).

### Run caches

Each sync and update run gives the Go, mise and uv it starts caches of its own
(`lib_sh/run-caches.sh`). Once it holds the sync lock, a run exports
`GOCACHE`, `GOMODCACHE`, `GOTMPDIR`, `MISE_CACHE_DIR` and `UV_CACHE_DIR` under
`$TMPDIR/dotfiles-run-caches.<lock>.XXXXXX`, named by `DOTFILES_RUN_CACHES`,
where `<lock>` is the device and inode of the checkout's `logs` directory. The
run's work removes that directory as it ends, also when a deadline or a TERM
stops it. The sync an update starts uses the update's. A run killed outright
leaves its directory, and the next run under the same lock removes it before
making its own, so at most one is left per checkout. A cache the environment
already names is kept.

`go env -w` can put Go's caches on an external drive, and `bin/disk-hygiene`
moves mise's and uv's there behind a link. macOS lets a program launchd started
read such a drive only once someone has allowed it on the Mac's screen: until
then Go waits on the prompt at 0% CPU, and a command like `ls` is refused. A
scheduled sync that built the engine with those caches waited for an answer
that nobody watching the machine gave, until its deadline stopped it.

The run's caches start empty. An engine build then takes a few seconds and
downloads the engine's few modules from `GOPROXY`, so building the engine
needs the network, from a terminal too; offline, build it from the checkout
with your own caches: `go build -o ~/.local/bin/dotfiles ./cmd/dotfiles`. mise
downloads the Go release it installs, as it would on a cache miss anyway; uv
fetches index metadata and the wheels of the tools that changed. Homebrew runs commands with only its own variables, so
the `go install` it runs for a Brewfile's `go` entries (feature
`brew.go-tools`) still uses `go env`'s caches: on a machine whose Go caches are
on a drive, a sync that installs a missing Go tool can wait on the prompt for
`go`. Allow it once on the screen, or install the tool from a terminal with
`brew bundle install --file ~/.config/dotfiles/generated/Brewfile`.

### Drive access

`com.ashtonian.disk-hygiene`, `com.ashtonian.go-cache-trim` and
`com.ashtonian.gitstead` read drives: the caches `bin/disk-hygiene` moves
there, a `GOCACHE` there, and the repositories gitstead keeps there. macOS lets
a launchd job read a removable or network volume only once the program launchd
started holds that kind's grant, and judges the programs it starts (`bash`,
`git`, `gitstead`, `go`) as that one. Homebrew's programs are signed ad hoc, so
each upgrade is a new program to macOS, and the job's next read raises a prompt
on the screen. While that prompt waits, every privacy check on the Mac waits
behind it: any program's first read of a drive fails after about 20 seconds
with `Interrupted system call`, over SSH and in agents' `git` too, and the
kernel logs `(Sandbox) watchdog expired for approval entry`. Stopping the
program that asked does not take the prompt away; only an answer does.

So those jobs start `drive-exec` (`cmd/drive-exec`), which starts the job's
command as its child, passes launchd's TERM on to it, and exits with the
command's status. Feature `macos.drive-access` builds it into
`~/.local/libexec/drive-exec` with `dotfiles-drive-access`, which it links into
`~/.local/bin`, signed ad hoc as `com.ashtonian.drive-exec`. It rebuilds it
only when its own sources (`cmd/drive-exec`, `internal/driveexec`) change,
never for a Go or Homebrew upgrade, and the build needs no network. Its grants
last until those sources change.

drive-exec starts nothing while a drive it holds no grant for is mounted. It
exits 77 and says why in the job's log, and the feature's check reports
`drift` (`hooks.apply ran, and the check still reports drift: …`) on every
apply and in the [shell notice](#shell-notice) until someone grants it. A drive
is a volume under `/Volumes` that macOS asks about: a network share (the
network-volume grant), or a local volume on removable media or an external
device as Disk Arbitration reports it (`diskutil info`'s
`RemovableMediaOrExternalDevice`), read-only volumes and disk images included
(the removable-volume grant). A local volume `diskutil` cannot classify counts
as removable, and the check says why. Internal volumes need no grant. With no
drive mounted drive-exec starts its jobs, so a Mac without drives needs
nothing. A disk image mounted on a Mac whose drive-exec has no removable-volume
grant holds the jobs until it is ejected, or a drive is attached and granted
(the grant then covers the image too). A non-local mount other than an SMB,
AFP, NFS or WebDAV share, such as a FUSE one, holds them the same way until
the network-volume grant is shown on a real share.

To grant it, at the Mac's screen, or over SSH while someone watches the screen
(Screen Sharing works):

```sh
dotfiles-drive-access grant
```

It starts `drive-exec --probe` on every mounted drive as the launchd job
`com.ashtonian.drive-access-grant`, the way the jobs run, and macOS asks
whether "drive-exec" may access files on a removable volume (and on a network
volume, when one is mounted). Click Allow: the probe reads each drive, records
the build's SHA-256 and the kinds granted in
`~/.local/libexec/drive-exec/granted`, and the command prints `granted`. A
kind read before a refusal of another stays granted, and a kind macOS refuses
(`Operation not permitted`) leaves the record, so its jobs wait for a grant
instead of failing on every read. A directory whose own permissions keep you
out (`Permission denied`) shows nothing about the grant: name one you can read.
Only a physical drive or
a network share can show a grant: macOS may not protect a disk image or a
volume `diskutil` cannot classify, so reading one proves nothing, and grant
leaves them out. They are covered once the removable-volume grant is. A probe
runs only as that job's main program, whose parent is launchd; run any other
way, such as from a terminal, it refuses, since macOS would judge the
terminal's grant, not drive-exec's. The command waits 300 seconds
(`--timeout`); a prompt nobody answered by then stays on the screen and holds
every privacy check until someone does. A drive that does not respond also
runs out the time. macOS remembers Don't Allow: turn
`drive-exec` on under System Settings > Privacy & Security > Files & Folders,
then grant again. `dotfiles-drive-access check` says whether the jobs start.

The grants are for drives, not Full Disk Access, and they cover whatever runs
under drive-exec: a program that can start a launchd job as you can read your
drives through it, as it could through Homebrew's `bash` while `bash` held the
grant. `com.dotfiles.sync` and `com.dotfiles.update` do not run under
drive-exec, so a missing grant never stops them, and they cache on the internal
disk ([Run caches](#run-caches)).

### Codex service

The service runs `bin/codex-app-server`, which starts codex `app-server
--remote-control` on `$CODEX_HOME/dotfiles-app-server.sock` (`CODEX_HOME`
defaults to `~/.codex`). With setting `codex.remote_control` false (the `work`
profile) it leaves out `--remote-control` and serves the local socket only.
It starts only once it has read the setting: a generated `env.sh` that is
missing, unreadable or lacks the variable, or a value that is neither `true`
nor `false`, exits 78 with the reason in
`~/Library/Logs/CodexHomebrew/remote-control.stderr.log`, so a machine whose
profile turns remote control off never serves with it because a file was
missing. Its sessions get the delegation policy from the
managed `SessionStart` hook, like every other Codex session.
`bin/codex-app-server --print-endpoint` prints the endpoint
without starting the server. `gptmore` and `gptmax` use it to attach to the
same socket. Their `-C "$PWD"`
selects the project directory instead of the service's home working directory.
A policy edit reaches the next session or compaction without a restart.

The dedicated socket keeps this launchd-managed service separate from
Codex's managed background daemon. On Codex's default `unix://` endpoint,
explicit feature overrides such as `--disable apps` must match the daemon's
shared settings. On this service's endpoint, the client sends them as thread
settings, preserving the per-launch `CODEX_CONNECTORS` choice.

The stable launcher copies the installed Homebrew release into
`~/.local/libexec/codex-stable/`, verifies its signature, and executes the fixed
path. It refreshes the copy when the service starts on a release the copy does
not match. Grant Full Disk Access to `~/.local/libexec/codex-stable/bin/codex`
in System Settings → Privacy & Security when protected directories or external
volumes require it. Releases from the same team keep matching the grant.

#### Quarantine

Homebrew flags every file of a cask as downloaded from the Internet (the
`com.apple.quarantine` attribute). The first launch of a flagged program by a
launchd job opens a Gatekeeper dialog on the Mac, and every launch of that
release, a terminal's `codex` included, waits until someone answers it. Three
launchd jobs run codex: this service, `bin/disk-hygiene`'s daily
`codex delete`, and sync's github-mcp step (`codex mcp list`).
`bin/unquarantine` makes the check Gatekeeper makes and then
removes the flag: every Mach-O file of the release must carry a Developer ID
Application signature with a notarization ticket, from the one team the script
lists for the tool (`2DC432GLL2`, OpenAI's, for codex; `5NZ4Q7NXJ4`, Anomaly
Innovations', for opencode). A tool with no team listed is refused before
anything is examined (exit 64): without a team, any notarized Developer ID
program would pass. It clears exactly what it checked: the programs that were
flagged before the check and the directories that hold them, never through a
link. A flagged file of another kind keeps its flag, which costs nothing, as
macOS assesses programs and not the data they read; a release with no flagged
program is left alone without going online. A release that fails keeps every
flag (exit 77). So does a release in which
any of those entries was replaced or changed while the check ran, such as a
reinstall of the same version (exit 75); the next run checks it again. A
command-line program cannot carry a stapled ticket, so the check goes online
(about 2 seconds for a codex release).

- `bin/codex-update` runs it on the installed cask release every run, before it
  considers a restart, so a release installed by any path is cleared within 5
  minutes (offline, once the network is back). A release that fails
  is logged as an error each run and the service is never restarted onto it.
- `stable-exec` runs it on its copy before it swaps the copy in, covering a
  service start inside that window. A release that fails is not copied or run
  (exit 77; the service's stderr names the file). Offline, a start inside the
  window fails the same way until the network is back, when launchd's next
  restart passes; codex has nothing to serve offline anyway.

Homebrew re-flags a release it reinstalls; the next run clears it again.

#### Updates

The `com.ashtonian.codex-update` LaunchAgent runs `bin/codex-update` every 5
minutes and at load:

1. **Upgrade.** At most every `CODEX_UPDATE_CHECK_SECONDS` (an hour) it reads
   the codex cask's version from Homebrew's API, a ~4 KB document. When it is
   newer than the installed release, it runs `brew update --quiet` and
   `brew upgrade --cask codex` while holding the sync lock, so no sync or
   weekly update runs Homebrew or `dotfiles apply` beside it; a run that finds
   the lock held leaves the upgrade to the next run, five minutes later. The
   cask follows OpenAI's releases by a few hours (Homebrew's automatic bump).
2. **Release check.** It runs `bin/unquarantine` on the installed release
   ([Quarantine](#quarantine)); a release with nothing flagged costs one
   directory scan. After an upgrade it keeps the sync lock until this check
   is done, so the next sync's `codex mcp list` never starts the new release
   while it is still flagged.
3. **Restart.** It asks the app-server on its socket which version it serves
   and which loaded threads are active: running a turn, or waiting on an
   approval or the user's input. When it serves another release than the
   installed cask, it restarts the service (`launchctl kickstart -k`) once no
   thread is active. Restarting cuts any active turn; attached clients
   reconnect on their own, and idle sessions lose nothing. While threads stay
   active it waits, checking every run, until `CODEX_UPDATE_FORCE_HOURS` (24)
   after the cask release was installed, then restarts anyway. It then waits up
   to `CODEX_UPDATE_RESTART_WAIT` (120 s) for the installed release to answer.

The restart follows whatever installed codex: this agent, the weekly update,
Codex's own update prompt (`brew upgrade --cask codex`) or a hand upgrade. A
run with nothing to do logs nothing; each action, deferral or problem is one
line in `~/Library/Logs/CodexHomebrew/update.log`, which sync
caps with the other LaunchAgent logs. Each command it runs (brew,
`bin/unquarantine`, launchctl) runs in a process group of its own: when the
command's timeout passes, launchd stops the job, or the run reaches
`CODEX_UPDATE_RUN_TIMEOUT` (30 minutes), the whole group gets TERM and, 10
seconds later, KILL, before the run gives the sync lock back, so no `git` or
`curl` that brew started goes on beside the next sync. Exit status: 0 nothing
to do, done or deferred, or the server not answering; 1 brew, launchctl or
`codex-app-server --print-endpoint` failed, the installed release failed the
check, or the restarted server did not come back on it; 2 a bad setting; 69
codex is not the Homebrew cask; 124 the run reached `CODEX_UPDATE_RUN_TIMEOUT`;
128 plus the signal's number (143 for TERM) when a signal stopped the run. A server that answers but whose thread states
cannot be read (`reading the app-server state` in the log) is not restarted
until they can.

```sh
~/.dotfiles/bin/codex-update --status             # installed and served versions, active threads; changes nothing
tail -20 ~/Library/Logs/CodexHomebrew/update.log
launchctl kickstart "gui/$(id -u)/com.ashtonian.codex-update"  # one run now

launchctl print "gui/$(id -u)/com.ashtonian.codex-remote-control"
tail -50 ~/Library/Logs/CodexHomebrew/remote-control.stderr.log

# Interrupts sessions served by this process.
launchctl kickstart -k "gui/$(id -u)/com.ashtonian.codex-remote-control"
```

After updating the socket configuration, run `dotfiles apply`, restart the
service once, and open a new shell (or source
`~/.config/dotfiles/generated/zshrc.zsh`). Use `gptmore resume <id>` or
`gptmax resume <id>` to reconnect a saved session to this service.

For Too many open files errors, inspect the loaded job's maxfiles value. The
template sets a soft limit of 65,536. `dotfiles apply` reloads the job when the
template changes; `kickstart -k` alone keeps the previously loaded settings. If sessions repeatedly
drop, inspect the log and `launchctl list` for duplicate jobs before removing a
specific stale job. OpenCode has separate [operations instructions](../features/agents.opencode/README.md#operations),
and so does the [telemetry collector](AGENT-TELEMETRY.md#operations).

### gitstead sync

`com.ashtonian.gitstead` runs `gitstead sync --quiet` every hour and at
load: it fetches and fast-forwards the repositories gitstead tracks, backs up
uncommitted work, and keeps workspaces and archives in shape (gitstead's
[operations guide](https://github.com/ashtonian/gitstead/blob/master/docs/OPERATIONS.md)).
The job runs it as `gate-lock run gitstead-sync -- gitstead sync --quiet` with
`GATE_LOCK_WAIT=1`, at default priority: it takes its turn in the heavy lane
beside builds and tests, holds the default share for the half minute to two
minutes a run takes, and queues behind benchmarks; launchd starts no second run
while one waits. It is not run at background priority. On a loaded host with
its repositories on an external disk, background QoS (launchd's
`ProcessType` Background with `LowPriorityIO`, or the check lane's clamp on a host
that gives checks its efficiency cores) starved its git I/O: a `git status` that
took 2 to 9 s took 5 s to 5 minutes, runs stretched to an hour, and backups of
uncommitted work hit their timeout. The hourly interval keeps its share of the
heavy lane to a minute or two an hour. `sync.backup_timeout` is 10m in the shared
config, above gitstead's 2m default, so a large worktree's snapshot finishes under
load. `GATE_LOCK_COMMAND_TIMEOUT=3600` ends a run that hangs past
gitstead's own per-repository timeouts (exit 124); the next interval starts a
fresh one.

The job is held until both `/opt/homebrew/bin/gitstead` (this feature's cask)
and `~/.local/bin/gate-lock` exist. The gate lock's own installer (`install.sh` in
its repository, which `gate-lock` names when no version is installed) puts the
shim there, once per Mac; a Mac without it shows `waiting com.ashtonian.gitstead`
in `dotfiles doctor` rather than syncing outside the lock.

The label is the one `gitstead install-agent` gives its default schedule, so a
Mac runs one or the other, never both. On a Mac where gitstead installed its own
schedule, remove it before the first apply with this feature, so gitstead's
state stops recording a job it no longer owns. First check that no sync is
running, since uninstalling ends one mid-run:

```sh
pgrep -fl 'gitstead sync'
```

When that prints nothing:

```sh
gitstead install-agent --uninstall
dotfiles apply
launchctl print "gui/$(id -u)/com.ashtonian.gitstead" | grep -E 'state|program|last exit'
```

gitstead reads `~/.config/gitstead/config.yaml`, a managed copy of
`features/tool.gitstead/home/.config/gitstead/config.yaml` with the settings
every Mac shares, and merges in each file in `~/.config/gitstead/config.d/`.
The overlays link those fragments: each holds its own context's repos,
workspaces and fleets, with `machines:` sections keyed by the Mac's
LocalHostName (`scutil --get LocalHostName`) for where that Mac keeps them. A
key set in two files is a config error naming both. `gitstead config` prints
the files it read, the machine section it took and the merged result;
`gitstead --machine <name> plan` previews another Mac.

On a Mac where `~/.config/gitstead/config.yaml` was written by hand, apply
leaves the file alone and reports it as in the way. Move its repos and
workspaces into the overlays' fragments first, then:

```sh
mv ~/.config/gitstead/config.yaml ~/.config/gitstead/config.yaml.before-dotfiles
dotfiles apply
gitstead plan
```

`gitstead plan` should show nothing to clone, move or retire that the old file
did not. A config file that is the wrong one for this Mac makes gitstead mark
repos stale; with the default `cleanup.policy: mark_stale` it deletes nothing.

Output and errors go to `~/.local/share/gitstead/gitstead.log`, gitstead's
usual scheduled-sync log; with `--quiet` it holds only problems. Sync
caps it with the other LaunchAgent logs.

| Symptom | Check | Then |
| ------- | ----- | ---- |
| `dotfiles doctor` lists `waiting com.ashtonian.gitstead` | `ls -l ~/.local/bin/gate-lock /opt/homebrew/bin/gitstead` | Run the gate lock's `./install.sh` from its checkout, or `brew install --cask ashtonian/tap/gitstead`; the next apply loads the job |
| Repos stop moving; no new lines in the log | `gate-lock status` | A `gitstead-sync` waiter behind a long holder is expected; a holder making no progress is the problem: see the gate-lock skill's recovery |
| Log ends in `exit 124` lines | `gitstead doctor`, then `gitstead sync -v` from a terminal | Find the repository that stalls (network, a huge fetch) and fix or exclude it |
| `dotfiles doctor`: `~/.config/gitstead/config.yaml` edited here since dotfiles last wrote it | `diff ~/.dotfiles/features/tool.gitstead/home/.config/gitstead/config.yaml ~/.config/gitstead/config.yaml` | A `gitstead setup` or `clone --save` wrote to it. Never `dotfiles adopt` it: this repository is public. Move a repo or workspace into its overlay's fragment, then remove the file and run `dotfiles apply` to copy the shared one back |
| `gitstead config` fails on a key set in two files | The two paths in the message | Keep the key in one fragment: machine facts (`base_dir`, roots, transport, archives) in the fragment that owns the Mac's layout, a context's repos and workspaces in that context's |
| A run never finishes after a drive reconnects | `log show --last 1h --predicate 'subsystem == "com.apple.TCC"' \| grep -i prompting` | Answer the removable-volume prompt on the Mac's screen ([pending prompts](#launchagents)) |

### GPG agent

`com.ashtonian.gpg-agent` runs `bin/gpg-agent-supervisor` in the GUI login
whenever gnupg is installed. pinentry-mac reaches the login keychain and shows
its dialog only for a gpg-agent started in that login. One started from an SSH
session can do neither, and every signature through it fails with
`gpg: signing failed: No pinentry`. gpg, git and the zsh gpg-agent plugin
(which queries the agent before every command) start an agent from whichever
shell needs one first, which on a host reached over SSH is usually an SSH
session.

At load, the supervisor replaces the running agent with one it starts, then
every `GPG_AGENT_SUPERVISOR_SECONDS` (10) checks the PID answering on gpg's
socket and replaces any other agent. An agent started elsewhere can therefore
fail signatures for at most that long. Each replacement drops the agent's
cached passphrases; pinentry-mac reads them back from the keychain on the next
signature, or asks on the Mac's screen if the passphrase was never saved.
Reloading the LaunchAgent (apply does when its template changes) replaces the
agent the same way. Stopping the supervisor leaves its agent running.

The LaunchAgent runs only while someone is logged in at the Mac's screen.
After a restart, log in there (unlocking FileVault does) before signing from
an SSH session.

```sh
launchctl print "gui/$(id -u)/com.ashtonian.gpg-agent"   # state = running
tail -20 ~/Library/Logs/gpg-agent/supervisor.log         # starts and replacements
gpg-connect-agent 'getinfo pid' /bye                     # the PID the log last started
```

Replacements logged again and again (`is gone; starting another`, or `was
started outside this login`) mean something keeps stopping the agent: look for
`gpgconf --kill gpg-agent` in scripts and scheduled jobs.
`gpg-agent did not start` means the agent cannot listen on its socket: run
`gpgconf --list-dirs agent-socket` and check that `~/.gnupg` exists with mode
0700.

### Muxy remote servers

`com.ashtonian.muxy-reconcile` runs `muxy-reconcile`, which keeps the
`[[servers]]` tables of Muxy's `settings.toml` in step with the lists in
`~/.config/muxy/servers.d/` (each context's overlay links one). A run makes
the change it computes. While the setting `muxy.reconcile` is `report` in a
Mac's `machine.toml`, a run there only logs what it would change (`diff:`
lines, then `report: would change ...`) and writes nothing
([Rollout](MUXY.md#rollout)). A run that finds nothing to change writes nothing
and does not start Muxy. Its exit status: 0 in step, changed or reported, 1 Muxy
refused the file or a command failed, 2 a bad list, `muxy.reconcile` or
`muxy.exclude_servers` value, or the lists directory missing while entries are
managed (nothing written), 3 Muxy saved during the run (the next run retries), 69
Muxy.app missing. It never stops, restarts or upgrades a Muxy
server, and the only command it sends a running app is `muxy config reload`
([what that does](MUXY.md#what-muxys-commands-do-to-a-running-muxy)).

One Mac changes what it gets in files only it has: `muxy.exclude_servers` in
`machine.toml` leaves declared servers out, a local list in
`~/.config/muxy/servers.d/` adds its own (and, with an exclusion, renames one),
and `~/.ssh/config.local` changes how one is reached
([Per-machine changes](MUXY.md#per-machine-changes)).

On a Mac where Muxy's own **Install muxy-server** ran, `~/.local/bin/.muxy`
holds the server copy that a running `muxy-server` may execute from. apply
leaves `~/.local/bin/muxy` alone while it exists (`dotfiles doctor`: `waiting
... left alone while ~/.local/bin/.muxy exists`). Never remove or move either
path while a `muxy-server` runs from it (`ps -axo pid,command | grep
'[m]uxy-server'`): that waits for a planned server restart
([Replacing Muxy's own server copy](MUXY.md#replacing-muxys-own-server-copy)).

```sh
muxy-reconcile --mode report                               # decisions and the diff it would make; writes nothing
tail -30 ~/Library/Logs/muxy-reconcile/muxy-reconcile.log  # one line per decision per run
launchctl print "gui/$(id -u)/com.ashtonian.muxy-reconcile"   # last exit status
ssh -G <alias> | grep -E '^(user|hostname|port) '          # where a listed server leads from this Mac
```

At 2am, a server Muxy shows offline is almost always one of three things:
`~/.ssh/config.local` has its own `Host <alias>` block, which ssh reads first;
known_hosts has no key under the HostName the alias leads to (the log says
`no host key`; Muxy connects with `StrictHostKeyChecking=ask` and `BatchMode=yes`, so
it refuses instead of asking; `ssh <alias> true` once fixes it); or the far
side's `~/.local/bin/muxy` is missing or is Muxy's own copy, not the app's
(held for a planned restart there; see above).
The full table, and what each exit status asks for, is in
[MUXY.md](MUXY.md#operations).

## App backups

Sync does not run Mackup. The shared `.mackup.cfg` selects every detected app
except an ignore list, which would copy credential files such as
`.codex/auth.json`, `.kube/config` and `.npmrc` into the backup repository.
Automatic backups return behind the guards in
[the Mackup design](MACHINE-FEATURES.md#mackup).

Existing backups in `~/.sync/mackup` stay where they are, and sync still
publishes that repository like any other repository under `SYNC_DIR`.

Do not run Mackup by hand in a way that changes original files:

| Command | Why not |
| ------- | ------- |
| `mackup link install`, `mackup link`, `mackup link uninstall` | Moves files into the store and leaves symlinks behind; current macOS apps refuse to read or save symlinked preferences, so settings reset |
| `mackup restore` without an app name | Restores every app at once; each restore deletes the original before copying, so a copy that fails partway (macOS often refuses access to app containers) loses the original |
| `mackup backup` on Mackup older than 0.9.0 | Older versions run link mode for `backup`; check `mackup --version` |

To restore one app's settings from an existing backup by hand: quit the app,
copy its current files somewhere safe, then run
`mackup --config-file=<config naming the source host> restore <app>`. Restored
files come back as mode 0600, so re-apply the modes of anything executable,
such as scripts under `~/Library/Scripts`.

## Client machines

A client's own machine lists the profiles `base, dev, work` and that client's
overlay, nothing else. The `work` profile makes this repository receive-only,
leaves `~/.sync` alone, runs Claude Code and Codex without remote control and
enables no application feature. Before the first apply on such a machine:

1. **Take the identity out of `~/.gitconfig`.** Remove `user.email`,
   `user.signingkey` and `commit.gpgsign` there. The client overlay's git
   feature sets them with `includeIf "hasconfig:remote.*.url:..."` for the
   client's remotes only, so every other repository has no email and Git
   refuses to commit in it (`user.useConfigOnly`).
2. **Move `~/.sync` aside.** Sync no longer touches it, but its personal
   backups stay on disk until moved. Remove `~/.mackup` and `~/.mackup.cfg`
   when they link into it.
3. **List the client's applications in its overlay.** An overlay feature's
   `provides` takes `tap`, `brew`, `cask` and `mas` like any other. Leave out
   the apps the client's IT installs: a cask over an app Homebrew did not
   install fails on every sync.
4. **Remove the activity trackers.** WakaTime and RescueTime report to
   personal accounts. Uninstall the apps and editor extensions, and remove
   `~/.wakatime*` with its queued heartbeats; dotfiles never uninstalls a
   package.
5. **Check, then apply.** Run `dotfiles check` and `dotfiles apply --dry-run`,
   resolve each file in the way, then `dotfiles apply`. `sync.sh dotfiles`
   then logs `publishes nothing from this machine (sync.publish is false);
   receiving only`.

## Moving an existing machine to the feature engine

A machine set up before the engine has stow's links in `$HOME`, some of them
whole directories folded into the repository. The first `dotfiles apply`
converts them; nothing needs removing by hand.

Before the migration reaches the machine:

1. Write its manifest with the profiles from the README's machine table, for
   example on a Mac that is also a server:

   ```sh
   mkdir -p ~/.config/dotfiles
   printf 'profiles = ["base", "dev", "desktop", "server"]\n' > ~/.config/dotfiles/machine.toml
   ```

2. Check `go version` is at least the `go` line in `go.mod`; `brew install go`
   or `brew upgrade go` otherwise. Sync builds the engine with `GOTOOLCHAIN=local`
   and refuses to merge the migration until both are in place, so the machine
   keeps working on the old layout until then.

3. Where fnm provided Node, install mise's default Node now (`brew install mise`,
   then `mise install`): `env.sh` puts mise's shims on PATH instead of fnm's
   Node, so agents and LaunchAgents that run `node` or `npx` need it. Sync runs
   `mise install` from then on.

Then, on a machine with the sync LaunchAgent, the next sync merges, builds and
applies in one run. On a machine without it, run the same steps by hand:

```sh
git -C ~/.dotfiles pull --ff-only
~/.dotfiles/sync.sh apply      # builds ~/.local/bin/dotfiles, then dotfiles apply
dotfiles doctor                # exit 0 when nothing is left
```

The first apply prints `unfold` for each folded directory, `move-home` for each
untracked file a tool wrote through one (gh's `hosts.yml`, opencode's
`node_modules`), `relink` and `retire` for stow's file links, and `stub` for the
entry points (`~/.zlogin` is new). Then check what the old links carried:

```sh
git -C ~/.dotfiles status --short --ignored   # nothing left under stow/
git config --show-origin --get user.signingkey  # from ~/.gitconfig.local
ssh -G github.com >/dev/null && echo ssh ok
zsh -lic 'echo shell ok'
```

The first `dotfiles apply` takes over the sync and update agents' plists and
reloads any that differ from the templates ([LaunchAgents](#launchagents)):
plists from before the rollout run `bash -l`, whose `path_helper` puts Apple's
bash 3.2 and git ahead of Homebrew's. Sync and update cache Go, mise and uv on
the internal disk ([Run caches](#run-caches)), so caches `go env` keeps on an
external volume ask nothing of them; `com.ashtonian.disk-hygiene`, which cleans
the drives, asks once whether `bash` may access files on a removable volume.
Allow it on the machine's screen (System Settings > Privacy & Security > Files
and Folders lists it afterwards). macOS ties the grant to that build of bash, so
a `brew upgrade bash` can ask again.

## Sync failures

Start with `git -C ~/.dotfiles status` and `logs/sync.log`. Preserve Git state files and signing checks while diagnosing a failure.

### Locks and connectivity

- **Another sync or update is already running.** The sync lock, `logs/sync.flock`, is held by a sync or by the weekly update, which holds it for its whole run so no sync runs while packages upgrade; the scheduled sync skips its run and the next one proceeds. Run `sync.sh check` to test it. `logs/sync.flock` normally persists after exit. Removing it does not release a live lock and can allow overlap. If it persists across runs, `lsof ~/.dotfiles/logs/sync.flock` names the holder: a run in progress is `sync.sh` or `dotfiles-update.sh` under launchd; anything else (such as `op daemon`) is a leftover from before the scripts stopped handing the lock to their steps, so end it and the next run proceeds.

- **`Another sync or update still held .../sync.flock after ...s; nothing was updated`.** The update waited `UPDATE_LOCK_WAIT` seconds (30 minutes) for the lock and gave up before any stage ran. `lsof ~/.dotfiles/logs/sync.flock` names the holder; a sync that runs this long is usually stuck on a network or signing step, so check `logs/sync.log`. A sync outside a terminal's foreground holds the lock for at most `SYNC_RUN_TIMEOUT` (2 hours), and an update for at most `UPDATE_RUN_TIMEOUT` (4 hours), so a launchd holder older than that predates the bound: `ps -o lstart,command -p <pid>` shows when it started, and ending its stuck child lets it finish. Rerun with `launchctl kickstart gui/$(id -u)/com.dotfiles.update` once it is free.

- **`the run did not finish within ...s and was stopped with everything it started; the next sync starts over`.** A step ran past `SYNC_RUN_TIMEOUT`, and sync stopped it so the lock and the 4-hourly job come back. The lines above it in `logs/sync.log` show which step. The next scheduled run starts over. A run that needs longer, such as a first install of many large casks, can be finished from a terminal, where a run has no deadline: `~/.dotfiles/sync.sh sync`.

- **`SYNC_RUN_TIMEOUT must be a whole number of seconds, at least 1, not '...'`** (or `SYNC_AGENT_CLI_TIMEOUT`, `SYNC_BUILD_TIMEOUT`, `CLAUDE_CODE_INSTALL_TIMEOUT`, or `UPDATE_RUN_TIMEOUT` from `dotfiles-update.sh`). The script refuses to run with a deadline it cannot enforce. Fix the value in the `dotfiles.sync` or `dotfiles.update` template's `EnvironmentVariables` or in the environment of the command.

- **`Cannot make this run's tool caches under ...`.** The run could not create its cache directory in `TMPDIR` ([Run caches](#run-caches)), usually because the disk is full: `df -h "$TMPDIR"`. Nothing ran; the next run retries. `ls -ld "$TMPDIR"/dotfiles-run-caches.*` lists the directories runs left; each run removes them before making its own.

- **`No network connectivity (... did not answer within ...s), skipping sync`.** The HEAD request to `SYNC_CONNECTIVITY_URL` failed. Check `curl -sfI https://github.com` from a terminal; if it answers only slowly, raise `SYNC_CONNECTIVITY_TIMEOUT` in the `dotfiles.sync` template. The next run retries.

- **Sync never finishes; `ps` shows a Go command at 0% CPU under it** (or `go build did not finish within ...s and was stopped; at 0% CPU it waits on ...`, once `SYNC_BUILD_TIMEOUT` stops it). `log show --last 1h --predicate 'subsystem == "com.apple.TCC"' | grep AUTHREQ_PROMPTING` names any program macOS is asking about. Sync's own builds cache on the internal disk ([Run caches](#run-caches)), so a prompt for `go` comes from a cache the job's environment names on a drive (`GOCACHE` or `GOMODCACHE` in the template's `EnvironmentVariables`), or from Homebrew installing a Brewfile `go` entry with `go env`'s caches. Answer it on the machine's screen. A prompt holds every later removable-volume check behind it until someone answers, whichever program asked, so a sync can stall on another tool's prompt (an agent runtime, `python3`). Without a prompt, the build is waiting on a module download: check `curl -sfI https://proxy.golang.org` from the machine.

- **`The update did not finish within ...s and was stopped with everything it started, which frees the sync lock`.** A stage of `dotfiles-update.sh` ran past `UPDATE_RUN_TIMEOUT` (4 hours). The last `=== ... ===` line in `logs/update.log` names the stage; the lines after it show where it stopped. Run the update from a terminal, where it has no deadline and sudo can ask for a password: `~/.dotfiles/bin/dotfiles-update.sh`.

### Git and signing

- **Git operation in progress.** Finish or deliberately abort the merge, rebase, cherry-pick, revert, or bisect; then rerun sync.

- **`<checkout> is on branch <name>, and sync follows only <default>, its remote's default branch, so it changes nothing in <checkout>`** (or `on no branch (a detached HEAD)`). The dotfiles checkout or an overlay was left off its default branch, usually after working on a task branch in place. Sync commits, merges and pushes nothing there, the run fails, and `Not applying this machine's features` follows: an unattended run installs only what every machine follows. Return with the command the line gives (`git -C <checkout> switch <default>`); do task work in a separate worktree or clone. `dotfiles apply` by hand still installs what is checked out. `sync.sh dotfiles` alone exits 77 for this.

- **`Cannot tell which branch <checkout>'s remote calls its default`.** The clone has no `origin/HEAD` and asking the remote failed. Record it with the command the line gives (`git -C <checkout> remote set-head origin --auto`), which needs the network once.

- **`<checkout> stays at its current commit: origin/<branch> (<commit>) ...; skipping merge and push`.** The keys in `~/.config/dotfiles/trusted-signers` do not vouch for an incoming commit, so it was not merged, built or planned. [When a commit is refused](#when-a-commit-is-refused) has each reason.

- **Missing tracking branch.** In a repository under `~/.sync`, check out the intended branch and set its same-named origin upstream after fetching.

- **Gitleaks fails.** Review the tracked edits or the outgoing commit identified by the scan. Rotate/revoke an exposed secret; deleting the current file does not remove Git history.

- **Signing fails.** Check effective Git config, key availability, GPG/pinentry, and background unlock behavior. Diagnose with a deliberate signed commit interactively; never disable signing.

- **`gpg: signing failed: No pinentry`.** The gpg-agent that answered runs outside the GUI login, where pinentry-mac cannot reach the keychain or show a dialog. Check `launchctl print "gui/$(id -u)/com.ashtonian.gpg-agent"`: not found means `dotfiles doctor` shows why apply has not loaded it (gnupg missing, or the `tool.gpg-agent` feature off); running means the supervisor replaces that agent within `GPG_AGENT_SUPERVISOR_SECONDS`, so retry. If nobody is logged in at the Mac's screen, log in there. If pinentry-mac asks on every signature, tick "Save in Keychain" in its dialog ([GPG agent](#gpg-agent)).

- **`has no signing identity ...; receiving only`.** The repository's effective Git config lacks `user.name`, `user.email`, `user.signingkey` or a working `gpg.program`. Sync still fast-forwards it, so an overlay that supplies the email arrives and the apply after it installs it; the next run publishes. If the warning persists, check `git -C <repo> config --show-origin --get user.email` and that `machine.toml` lists the overlay that sets it. The `... needs a signing identity` errors name what waits for it: local edits, local commits or a branch that diverged, all left as they are.

- **GitHub reports bad_email.** Correct the affected commit to a signing-key email verified on GitHub. Keep a backup ref before any authorized history repair.

- **GitHub verification fails after push.** Publication already occurred. Inspect the reason and GitHub status; repair only affected commits within authorized history scope.

- **Merge conflict.** Automation aborts the merge. Resolve and sign the integration deliberately. Dotfiles has no conflict preference; auxiliary repos use local-preferred conflicting hunks (`-X ours`).

- **Push rejected.** Check permissions and remote changes. Sync tries at most three times with fetch and signed merge; it never force-pushes.

- **Excluded tracked changes remain.** Review tracked `*.local`, `.env*` or `*.secret*` paths in any directory. Sync skips merge/push while excluded tracked changes remain.

- **Sync leaves a repository alone.** Check `git status` and `git diff --cached`. Sync waits while a Git index lock exists, the index contains staged work (including intent-to-add), or a tracked edit is inside `SYNC_QUIET_MINUTES`. Finish the Git operation or commit your staged work when ready.

- **A new file is missing on the remote.** Stage and commit it when ready. The next eligible sync publishes the signed commit.

- **Theme repo cannot push.** Installer theme clones point at upstream projects. Use an owned fork as origin before publishing local changes. All immediate Git repos under `SYNC_DIR` participate.

### Feature and overlay convergence

- **`installs machine features and this machine has no .../machine.toml`.** Upstream uses the feature engine and this machine has no manifest, so sync neither merges nor pushes (merging would leave the old stow links pointing at moved files). Write `~/.config/dotfiles/machine.toml` with this machine's profiles from the list in the message, such as `profiles = ["base", "dev", "desktop"]`, then run `sync.sh`: the same run merges and applies.

- **`installs machine features and Go is not installed to build its engine`.** Sync builds the upstream engine before merging it and found no `go` on its PATH, so it neither merges nor pushes. Install Go (`brew install go`; the LaunchAgent's PATH includes `/opt/homebrew/bin`), then run `sync.sh`.

- **`engine does not build with this machine's Go`.** The lines above it are the build error. It usually means Go is older than `go.mod` (sync uses `GOTOOLCHAIN=local`): upgrade Go. Nothing was merged; rerun `sync.sh`.

- **`engine cannot plan ...machine.toml with this machine's overlays`.** The lines above it are `dotfiles check`'s message (exit 2). It names the profile, feature or setting in `machine.toml` that upstream no longer accepts, or a feature no overlay defines. Fix the manifest, or list the overlay that defines the feature in `machine.toml`. Sync brings the listed overlays up to date before this check, so a feature their incoming commits add is already seen. Nothing was merged; rerun `sync.sh`.

- **`<overlay>'s incoming commits cannot be planned with this checkout of dotfiles; holding them back` (INFO), then `Overlay <overlay> stays at its current commit` (ERROR).** The lines above are `dotfiles check`'s message, planned with the overlay's incoming tree. Usually the overlay enables a feature this checkout of dotfiles lacks, such as one added by a dotfiles commit that has not merged here yet. Sync takes both in the run where dotfiles merges, so check why dotfiles did not: an earlier line in the same run says, for example `changed in the last 30 minutes` or `Git operation in progress`. If the overlay removes or renames a feature `machine.toml` enables, edit the manifest. The overlay and apply stay as they were; rerun `sync.sh` once the cause is fixed. Only the ERROR line fails the run: the INFO alone means dotfiles merged and the overlay followed in the same run.

- **`Building ~/.local/bin/dotfiles failed` / `Go is not installed`.** Sync builds the engine with the installed Go and `GOTOOLCHAIN=local`, so it never downloads a toolchain. Install or upgrade Go to the version in `go.mod` (`brew install go`), then rerun `sync.sh apply`.

- **`WARN: dotfiles apply left problems only you can resolve`.** The log above lists them, and so does `dotfiles doctor`; see [Feature engine troubleshooting](#feature-engine-troubleshooting). This is not a failed sync: the items go to the attention file and the [shell notice](#shell-notice), and the run carries on with packages and the other repositories.

- **`dotfiles apply failed (exit <n>)`.** Apply could not finish (exit 2 is a manifest it cannot plan, 70 an internal failure); its own message is above the line. The run fails and the next sync applies again.

- **`Not applying this machine's features: <checkout> is not on its default branch`.** See the off-branch entry under [Git and signing](#git-and-signing).

- **`Cannot read the installed LaunchAgents from .../applied.json (jq), so their logs are not capped`.** The engine's state is unreadable, or `jq` is missing from the job's PATH. `~/.local/bin/dotfiles apply` writes the state again; `brew install jq` restores the tool. The run fails until then, so the logs are never left uncapped in silence.

- **`Cannot cap the LaunchAgent log <file>`.** The log could not be rewritten in place: check its owner and mode, and `df -h ~/Library/Logs`.

- **`Cannot record this run in .../sync-completed`** (or `sync-failed`). The state directory is not writable or the disk is full: `ls -ld ~/.local/state/dotfiles`, `df -h ~`. The run fails, since a run nothing records would read as a machine that stopped syncing.

- **`SYNC_AGENT_LOG_MAX_BYTES must be a whole number of bytes, at least 1`.** Fix the value in the `dotfiles.sync` template's `EnvironmentVariables` or the environment the run was started with.

- **`the telemetry collector did not converge`.** The line above it is `otel-agent converge`'s reason: `no host name configured` means the Mac was enrolled before per-host tokens, so enroll the affected Mac with its assigned source name; a download or checksum error is retried by the next sync. See [Agent telemetry](AGENT-TELEMETRY.md#operations). Sync carries on with the other steps.

### Packages and updates

- **`downloading the Claude Code installer ... failed` / `the Claude Code installer failed (exit N)`.** Sync could not install Claude Code on a machine with `agents.claude`; the lines above are the installer's output. Check `curl -fsSL https://claude.ai/install.sh -o /dev/null` and the network; the next sync retries, or run `~/.dotfiles/sync.sh claude-code` from a terminal. Sync carries on with the other steps.

- **`the Claude Code installer did not finish within ...s and was stopped`.** A download stalled past `CLAUDE_CODE_INSTALL_TIMEOUT`. The next sync retries; on a slow link raise the timeout in the `dotfiles.sync` template.

- **`codex mcp list did not answer within ...s and was stopped`** (or `codex mcp add`, `claude mcp add-json`). The agent CLI hung in the `github-mcp` step, usually because Homebrew or the CLI's own updater was replacing its binary as sync started it; such a launch can stop in the loader and never return. Run the same command from a terminal: if it answers, the next sync registers the server. Sync carries on with the other steps.

- **`jq is not installed, so sync cannot tell whether this machine wants Claude Code`.** `jq` comes from `brew.base`; install it (`brew install jq`) or let the Brewfile step install it, and the next sync goes on.

- **`claude` is old, or `type -a claude` lists `/opt/homebrew/bin/claude`.** That is the Homebrew cask, which dotfiles no longer installs. `brew uninstall --cask claude-code`; the native `~/.local/bin/claude` comes first on PATH and updates itself (`claude doctor`).

- **Package install fails.** Run the check below. Check App Store sign-in and tapped/private package access; sync does not upgrade existing packages.

- **`Refusing to load formula ... from untrusted tap`.** Homebrew loads third-party tap items only once trusted. The generated Brewfile trusts every `brew` or `cask` a feature names in full (`user/repo/name`); an item listed by its short name cannot be trusted that way, so name it in full in its feature. Trusted entries are in `~/.homebrew/trust.json` (`brew trust --json=v1` lists them).

- **`WARN: Left cask <name>, mas <app> (<id>) for a terminal`.** Expected under the LaunchAgent, which has no terminal for sudo to ask a password in: a cask whose install runs a `.pkg`, a keyboard layout or a `sudo` installer step, and every App Store app (mas 7 installs as root), wait instead of failing the run, and sync still exits 0. Run the command the line ends with from a terminal (`brew bundle install --file=...`); later syncs find them installed. A run with passwordless sudo, or from a terminal, installs them itself.

- **`Installing <cask> has failed!` with `sudo is disabled by HOMEBREW_NO_SUDO`.** The cask needs root for a step the pkg/installer check above does not see. Install it from a terminal (`brew install --cask <cask>`).

- **`Could not tell which of Brewfile's missing casks need root`.** `brew info --json=v2 --cask` failed for a missing cask, usually one renamed or removed upstream; the lines above name it. Fix the feature's entry. Root-needing casks then fail with `HOMEBREW_NO_SUDO` instead of waiting, and sync reports an error until then.

- **`Could not symlink ...` / `is a symlink belonging to <formula>`.** Another installed formula owns the same files, usually the one a feature's entry replaced (`tldr` for `tlrc`). `brew uninstall <old formula>`, then `brew link <new formula>`.

- **`mise could not install every tool`.** Sync installs what `conf.d/dotfiles.toml` and `~/.config/mise/config.toml` name after the Brewfile. Run `mise -C ~ install` from a terminal for the full error: usually no network, or a pin (such as a Go release) that does not exist. The next sync retries.

- **`go: downloading go1.X.Y` in a build.** A module's `go.mod` or `go.work` needs a newer Go than the pin, and `GOTOOLCHAIN=auto` fetched it (once per release, into the module cache). Expected for a module ahead of the fleet; to run it everywhere, raise the pin's minor. With `GOTOOLCHAIN=local` the same module fails with `requires go >= ...`.

- **`go version` is not the pin in a checkout.** `mise ls go` names the file that selected it: a `.go-version` or `mise.toml` there pins its own, or the module needs a newer Go (row above). A session started before an update keeps the `GOTOOLCHAIN` it inherited until it restarts.

- **`The Go pin moves on the canary machine only`.** Expected everywhere but the canary (`mise.canary`). On the canary, the update log names why a newer patch was left: the checkout is off its tracking branch, `conf.d/dotfiles.toml` has uncommitted edits, or the release would not install or run. Fix that and run `dotfiles-update.sh --go`.

- **`Full update finished; failed stages: ...`.** Every stage (Homebrew, uv tools, the Go pin, Zinit, sync) runs whatever the others did; the run exits 1 when any failed, and `logs/update.log` has each one's `ERROR:` lines. Within Homebrew, update, the formula and cask upgrades, and cleanup each run regardless. Rerun one stage with `dotfiles-update.sh --brew`, `--uv`, `--go`, `--zinit` or `--sync`.

- **`brew upgrade --formula failed for <name>`.** When one run of `brew upgrade` fails, each item still outdated is retried alone, so the others upgrade. The item's own output is above the line: `Your Xcode (...) is too outdated` means a formula that builds from source needs a newer Xcode or Command Line Tools (update Xcode from the App Store, or `sudo rm -rf /Library/Developer/CommandLineTools && sudo xcode-select --install`); anything else is the item's own error.

- **`uv tool upgrade --all failed`.** The update upgrades every tool installed with `uv tool install` (`uv tool list`) within the version constraints it was installed with. The failing tool's own error is above the line in `logs/update.log`; run `uv tool upgrade <tool>` from a terminal to see it again. A tool whose environment lost its Python (a uv-managed or Homebrew interpreter that was removed) needs `uv tool install --reinstall <tool>`.

- **`WARN: Left <casks> for a terminal: upgrading them needs root`.** Run unattended, upgrades run with `HOMEBREW_NO_SUDO`; an item that fails on it or on a permission error (an app installed root-owned) waits. Run the command the line names from a terminal. Not a failure.

- **`WARN: brew doctor reported problems`.** Advisory: `brew doctor` exits 1 for any warning. Read its output above the line and fix what matters by hand (an outdated Xcode, deprecated casks); it never fails the update.

```sh
HOMEBREW_NO_AUTO_UPDATE=1 brew bundle check --no-upgrade \
  --file="$HOME/.config/dotfiles/generated/Brewfile"
```

## Aerial wallpaper memory leak

Since macOS 14 the default wallpaper is an aerial video, and the screen saver
and lock screen play the same aerial. While it plays,
`WallpaperAerialsExtension` sits at 100%+ CPU and the `VTDecoderXPCService` it
drives grows by gigabytes until the Mac swaps. It plays whenever the screen
saver starts, which on a Mac kept awake (Caffeine, `caffeinate`) can mean hours,
and whenever the lock screen shows, which includes every Screen Sharing
connection. Reproduced on macOS 27.2.1.

`config.sh` runs `bin/disable-aerials`, which replaces each aerial: an aerial
desktop and lock screen get a still picture, an aerial screen saver Floating
Message. A picture, picture folder, colour, dynamic wallpaper or screen saver
someone chose is left as it is. It leaves the screen saver on: on a Mac whose
display never sleeps, the screen saver is what locks the screen. The script
reads every entry in
`~/Library/Application Support/com.apple.wallpaper/Store/Index.plist` (all
spaces and displays, the system default, any per-display or per-space entry);
a slot is an aerial when its provider is `default` (a linked entry with no
choice of its own shows the system default, an aerial since macOS 14) or names
an aerial. When it changed something, it restarts WallpaperAgent and stops the
aerial extension, which ends its decoder. A run that finds no aerial changes
nothing. It refuses an entry layout it does not know and leaves the store
untouched.

| Flag | Type | Default | Effect |
| ---- | ---- | ------- | ------ |
| `--picture` | File path | `/System/Library/Desktop Pictures/Solid Colors/Space Gray.png` | Picture for an aerial desktop and lock screen; must be a still image |
| `--saver` | `.saver` bundle path | `/System/Library/Screen Savers/FloatingMessage.saver` | Screen saver in place of an aerial one |
| `--store` | File path | the logged-in user's store | Store to rewrite; WallpaperAgent is restarted only for the default |
| `--dry-run` | Boolean | `false` | Report the entries that would change, write nothing |

Each write first copies the store to
`$XDG_STATE_HOME/dotfiles/wallpaper/Index-<UTC time>.plist`.

Confirm the leak before blaming it, and check that the fix held:

```sh
top -l 2 -s 15 -o mem -n 8 -stats pid,command,mem,cpu   # leak: VTDecoderXPCService at GiB and growing
pgrep -lf 'VTDecoderXPCService|WallpaperAerialsExtension'
plutil -p ~/Library/Application\ Support/com.apple.wallpaper/Store/Index.plist | grep -E '"(Type|Provider)"'
```

After the fix no entry is `linked` to `default` and no `Provider` names an
aerial; a chosen picture, folder, colour or dynamic wallpaper keeps its own
provider.
WallpaperAgent may start `WallpaperAerialsExtension` again; idle at 0% CPU with
no `VTDecoderXPCService` beside it, it is not playing anything. To free a
running leak without the script, kill both processes: the decoder alone is
restarted by the extension and leaks again within a minute. `kernel_task`
showing a large MEM is compressor accounting, not the leak.

| Symptom | Check and recovery |
| --------- | -------------------- |
| `WallpaperAgent reverted …` | The agent rejected the store, usually because a macOS update changed its layout. Restore the newest backup (below) and pick a still wallpaper and screen saver in System Settings. Then compare the store with `plutil -p` and update the script to match. |
| `unknown entry type …` | The store has a layout the script does not know; nothing was written. Set the wallpaper in System Settings, then teach the script the new `Type`. |
| Leak is back after a macOS update | Updates can reset the wallpaper. Run `~/.dotfiles/bin/disable-aerials`. |
| Undo | `cp ~/.local/state/dotfiles/wallpaper/Index-<time>.plist ~/Library/Application\ Support/com.apple.wallpaper/Store/Index.plist && killall WallpaperAgent` |

Don't start the screen saver to test the change: it locks the screen of
whoever is at the Mac.

## Shell notice

Sync applies unattended, so a problem it hits (a root-owned file to update with
`dotfiles apply --sudo`, a hook that failed) would otherwise sit in
`logs/sync.log`. Every apply that is not a dry run writes its problems to
`~/.local/state/dotfiles/attention` (mode 0600), one `<path>: <detail>` per
line, and removes the file when there are none. An apply that stops before it
finishes (an I/O failure, an interrupt) puts `apply did not finish: <error>`
on the first line, above the problems it had found by then. The file holds
only the last apply's problems, so its size is bounded by the number of
things the plan installs. The `dotfiles.sync` feature's
zshrc fragment reads it when an interactive shell starts and prints, on
standard error:

```text
dotfiles: 2 problem(s) need you; the first: agents.claude.bash: drift: … run `dotfiles apply --sudo`
dotfiles: see all with: dotfiles doctor
```

The same fragment reports a failed sync. When `sync-failed` holds a later time
than `sync-completed` ([Sync outcome](#sync-outcome)), it prints:

```text
dotfiles: the last sync failed (2026-03-02 09:14); its first error: Push failed after three attempts
dotfiles: see the rest in: ~/.dotfiles/logs/sync.log
```

It reads at most three small files with shell builtins and runs nothing, so it
adds no measurable startup time. The first notice stops once an apply reports
no problems, and the second once a sync completes; deleting a file silences
its notice until the next run writes it.

## Feature engine troubleshooting

Run `dotfiles doctor`; it changes nothing and lists each problem with its path.

| Symptom | Check and recovery |
| ------- | ------------------ |
| `problem macos.drive-access: hooks.apply ran, and the check still reports drift: … holds no grant for /Volumes/<drive> (removable)`, or a drive job's log says `drive-exec: not starting …` and its last exit is 77 | drive-exec has no grant for that kind of drive yet: on its first install, after a change to its sources, or the first time a network share is mounted. The drive jobs start nothing while it is mounted. At the Mac's screen run `dotfiles-drive-access grant` and click Allow ([Drive access](#drive-access)). `(…; its kind is unknown: …)` means `diskutil` could not classify the volume, which then counts as removable. |
| Every program's first read of an external drive waits about 20 seconds and fails with `Interrupted system call`, over SSH too | A macOS privacy prompt waits on the Mac's screen, and every privacy check waits behind it. Answer it there (Screen Sharing works); stopping the program that asked does not withdraw it. `/usr/bin/log show --last 2h --info --predicate 'eventMessage CONTAINS "by TCC for" OR eventMessage CONTAINS "CFUserNotification response"'` shows what was asked and answered. drive-exec starts no job while a drive it holds no grant for is mounted, so the drive jobs ask only if a grant was reset (`tccutil reset`) after `dotfiles-drive-access grant` recorded it: grant it again. |
| `a file is in the way` | A real file sits where a link goes. Compare it with the tracked file the message names, keep what you need (in the repository if it should be shared), move the file aside, and run `dotfiles apply`. |
| `edited here since dotfiles last wrote it` | A managed copy was changed locally, by hand or by the app that rewrites it. Keep it with `dotfiles adopt <path>`, which writes it into the tracked file (sync publishes it like any tracked edit), or delete the local file and run `dotfiles apply` to take the repository's version. |
| `not a managed copy or app setting on this machine` (exit 64) | `dotfiles adopt` names only files an enabled feature installs as a copy, and app settings an enabled feature owns, as `<store>:<key>` (`muxy:appearance.dark_theme`); linked files are edited in place and need no adopt. Flags go before the targets. |
| `pref muxy:<key> -> <value> (was <other>)` on a machine's first apply | Expected: apply sets each shared key a feature owns, after saving the value it replaced, which disabling the feature puts back. A value set by hand in the app is replaced like any other. `dotfiles doctor` lists what the first apply would change, and `app-setting` lines say where each value comes from. To keep this machine's own value, add it to `machine.toml` before the first apply: `[prefs]` then `"muxy:<key>" = <value>` (see [Per-machine overrides](MACHINE-FEATURES.md#per-machine-overrides)). To make this machine's value the shared one instead, run `dotfiles adopt muxy:<key>` here before the first apply: it rewrites that line of the prefs file, sync publishes it, and the other machines take it. |
| `update-pref muxy:<key> -> <value> (was <other>)` | The planned value moved: the prefs file changed, or a profile's or `machine.toml`'s `[prefs]` override was added, changed or removed (removing one returns to the shared value). Expected; `dotfiles status` shows which layer sets it now. |
| `... -> <value> (was <other>); the app stored <close value>` | The app keeps the value less precisely than written (Muxy keeps a float as 32 bits: `1.3` is stored as `1.2999999523162842`). apply records what the app stored, so later runs see no change. Nothing to do. |
| `waiting muxy:<key>: app not available: ..., so its value from before dotfiles, <value>, waits to be put back` (doctor) | The feature that owned the setting was turned off while the app was not there: uninstalled, or its bundle being replaced by an update. apply keeps the record, the only copy of the earlier value, and puts it back on a later run once the app is there; it is no failure. If the app is gone for good, run `dotfiles forget muxy:<key>`: it drops the record and prints the earlier value (`forget-pref muxy:<key> -> before dotfiles set it, it was <value>`), to set by hand with `muxy config set -- <key> <value>` should the app return. |
| `dotfiles: not an app setting waiting to be put back: ...` from `dotfiles forget` (exit 64) | `forget` names only settings the state holds a record of and no enabled feature owns. For an owned one, disable its feature and let apply put the value back. |
| `note: muxy:<key>: ... [prefs] sets it, but <feature>, which owns it, is off here, so it is ignored` (check), `ignored ...` (doctor) | A `machine.toml` override for a feature turned off on this machine. It changes nothing and fails nothing; delete the line, or enable the feature. |
| `... [prefs] "muxy:<key>": no feature owns this setting` (exit 2) | An override in `machine.toml` or a profile names a setting no feature owns: a typo, or a key removed from the feature's prefs file. Fix or delete the line. |
| `... is a dotted key, which TOML reads as a table` (exit 2) | A prefs file or `[prefs]` line names a key with an unquoted dot, such as `permissions.defaultMode = ...`, which TOML reads as a whole `permissions` table. Quote the key (`"terminal.font_size" = 14.0`). The `claude` store owns only top-level keys of `settings.json`, so a key inside an object is refused even when quoted. |
| `muxy:<key>: changed here since dotfiles set it` (or `claude:<key>`) | The setting was changed in the app (Muxy's settings or theme picker, Claude Code's `/config` or `/theme`) after apply set it, so apply leaves it. Keep it for every machine with `dotfiles adopt muxy:<key>`, which rewrites that line of the feature's prefs file (sync publishes it); keep it for this machine only by adding it to `machine.toml`'s `[prefs]` table first, after which adopt rewrites that line instead; or set it back to the value the message names. |
| `muxy:<key>: reading it: Muxy is not installed` | The engine runs the `muxy` inside `$DOTFILES_MUXY_APP` when it is set, else `~/Applications/Muxy.app` or `/Applications/Muxy.app`, never the one on `PATH` (a Muxy client installs its own build there on machines it connects to). Install the app (`tool.muxy` adds its cask; sync installs it after apply, so the next sync sets the settings), or disable `tool.muxy` on this machine. |
| `muxy:<key>: saved, but the running app did not apply it` | Muxy saved the value (or the unset), but the running app could not reload its settings, usually because it is older than the installed app (an update is waiting for a relaunch). Nothing is lost: the app reads the file when it next starts, and the next apply finds the value saved and reports nothing. Leave it for the next relaunch. Never use **Restart Server** or **Stop Server** for this: they end that server's terminals. Quitting the app keeps terminals only while the server setting **Keep terminals running after quitting** is on, so check it before quitting a Muxy whose terminals must survive, and never use **End All Sessions and Quit**. |
| `muxy:<key>: setting it: ...` | Muxy refused the value; the message is Muxy's own (an unknown key, or the wrong type). Fix the line in `features/<id>/muxy.toml`; `muxy config list` shows every key and its current value. |
| `muxy config list: no answer within 15s` | The Muxy tool hung. Check that the app opens; raise `--app-timeout` only for a machine that is known to be slow. |
| `claude:<key>: reading it: ... not a JSON object` | `~/.claude/settings.json` does not parse. Fix it (`jq . ~/.claude/settings.json` shows where), or let Claude Code rewrite it with `/config`; the engine never writes a file it cannot read. |
| `no longer managed, but changed since dotfiles set it` | A feature that owned an app setting was disabled, or the key was removed from its prefs file, and the setting had changed in the app since apply set it, so apply left it as it is rather than putting back the earlier value. Nothing to do unless you want the old value back. |
| `move this line before the first Host or Match line` | `~/.ssh/config` existed before the stub and its `Include dotfiles.conf` comes after a `Host` or `Match` line, where it applies only inside that block. Move it above the first one. |
| `left in the retired stow tree and not installed any more` | An untracked file is still under `stow/` and nothing in `$HOME` links to it. It is yours: move it where it belongs (often the same path under `$HOME`), or delete it. `/stow/` is gitignored, so it is never published. |
| `XDG_CONFIG_HOME: it is ..., but dotfiles installs into ~/.config` | git and other tools read their config from `$XDG_CONFIG_HOME`, so they miss the shared files. Unset it (usually in `~/.zshrc.local`) or set it to `~/.config`. |
| `add this line so it loads the shared configuration` | An entry point that existed before the stub. Add the named line; the engine never edits a stub once it exists. |
| `.bashrc: add this line` on Linux | The distribution's `~/.bashrc` from `/etc/skel` existed first. Add the line at the top, above its `case $- in` (or `[ -z "$PS1" ] && return`) guard, which returns early in non-interactive shells. Login bash loads `env.sh` through `~/.bash_profile` either way. |
| `<feature>: left as it is until these settings have values: ...` | A required setting of an enabled feature has no value, so apply holds the feature: it installs nothing more for it and removes nothing it installed, and its hooks do not run. Set the value in a profile or `machine.toml`; secrets are `{ secret = "op://..." }` references. The next apply converges it again. To remove what it installed instead, turn the feature off. |
| `<feature>: left as it is until <other>, which it requires, can run` | A feature this one requires is held (the row above), so this one is held with it. Fix the other feature's setting. |
| `no machine manifest at ...` (exit 2) | This machine has no `~/.config/dotfiles/machine.toml`. Run `dotfiles init --profiles <names>` with this machine's profiles (see the README's machine table); apply refuses to guess, since no profiles would remove everything they install. |
| `Tracked files name what an overlay keeps private` in `logs/sync.log` | A tracked line in dotfiles names something on an overlay's `denylist.txt`; the lines follow the message. Reword it generically or move it into that overlay (a feature, profile setting or `docs/` there), commit, and let the next sync publish. Nothing was committed or pushed. `bin/check-private-names` runs the same check by hand. |
| `Outgoing commits name what an overlay keeps private; nothing is pushed` in `logs/sync.log` | A commit sync was about to push names something on an overlay's `denylist.txt`, in a file or in its message; each line that follows starts with the commit, and one marked `message` is that commit's message. The working tree can be clean: pushing publishes every commit, the ones a later commit undid included. Reword the commits (`git rebase -i origin/master`, signing each), or move what they name to that overlay. Nothing was pushed. `bin/check-private-names . origin/master HEAD` runs the same check by hand. |
| `The private-name check could not run` in `logs/sync.log` | The engine could not list this machine's overlays, or git could not read the checkout. `~/.local/bin/dotfiles check` shows the engine's reason. Nothing was committed or pushed. |
| `overlay not cloned: <name> is not at ...` (exit 2) | `machine.toml` lists an overlay that has no checkout. Clone that context's overlay repository to the path named, or remove the overlay from `overlays` if this machine left the context. Apply stops rather than run without it, which would remove what its features install. Sync logs the same as `lists overlay <name>, which is not cloned`. |
| `... is in overlay <name>, so its name must be ...` or `... in the repository starts with the name of overlay <name>` (exit 2) | A feature or profile is in the wrong checkout. An overlay's feature IDs and profile names start with the overlay's name and a dot (or are the name), and the repository's never do. Rename the directory and its `id`. |
| `a link to ... is in the way` | A link that points outside the repository sits where a link, copy or stub goes. Check what it points at, remove it if it is stale, and run `dotfiles apply`. |
| `unfold` and `move-home` in the output | Expected once per machine: a directory the old stow layout had linked into the repository becomes a real directory, and the untracked files tools wrote through it (such as gh's `hosts.yml`) move into it. Tracked files are never moved. A leftover `<dir>.dotfiles-unfold-<pid>` directory means a run died mid-unfold: compare it with `<dir>`, move any missing file into `<dir>`, then delete it. |
| Exit status 2 | The manifests are invalid or contradict each other; the message names the file, key or features. |
| `another dotfiles run holds ...apply.lock` (exit 70) | Another run is in progress (sync, or a manual run), and this one changed nothing. Wait, or raise `--lock-wait`. The lock is released when that process exits; never delete the file by hand. |
| `state ... has version N; this dotfiles build reads versions 1 to 4` | A newer engine wrote the state file (version 2 added the app settings' records, version 3 the teardown hooks, version 4 the installed features). This build stops rather than save over it and lose what it does not know. Update the checkout (`git pull`) and rebuild `dotfiles`. Never delete or hand-edit the file to get past it: it holds the values teardown puts back. |
| `state ... has no version; dotfiles did not write it` | Something other than dotfiles wrote `~/.local/state/dotfiles/applied.json`, or it was edited by hand. Restore it from a backup if there is one. Moving it aside makes the next apply treat every installed file as unknown (reported, never overwritten) and forget the app settings' earlier values. |
| ``<feature>: drift: …; run `dotfiles apply --sudo` `` (or `missing:`) | A feature whose hooks need an administrator, such as `agents.claude.bash`, found its state out of date: usually a pull changed a root-owned agent config. Sync never prompts, so run `dotfiles apply --sudo` in a terminal; `sudo` asks for the password. |
| ``<feature>: turned off, and its teardown needs administrator rights; run `dotfiles apply --sudo` `` | The feature was turned off or deleted and its recorded teardown must run as an administrator. Run `dotfiles apply --sudo`. Until then the record stays in `applied.json` and the file it removes stays in place. |
| `<feature>: hooks.apply ran, and the check still reports <state>: <detail>` | The hook exited 0 without fixing what the check reports. Its output is on the apply's standard error (in `logs/sync.log` for sync); run the feature's `hooks/check` and `hooks/apply` by hand with `DOTFILES_DIR` set to the repository to see both sides. |
| `<feature>: check.script printed "…", not one JSON object with state and detail` | The feature's check broke its contract ([MACHINE-FEATURES.md](MACHINE-FEATURES.md#hooks-and-checks)): it must exit 0 and print exactly `{"state": "ok\|drift\|missing\|error", "detail": "…"}`. Fix the script; diagnostics go to standard error. |
| `<feature>: check.script did not finish within 10s` (or `hooks.apply … 5m0s`) | The script hung or waited for input it cannot get. At the limit apply sent `SIGTERM` to the script and everything it started (its process group), and after `--hook-grace` (5 s) killed what was left. A hook that legitimately takes longer sets `[hooks] timeout` or `[check] timeout` in its `feature.toml`. |
| `hooks.apply: ending what it left running: sending SIGKILL to process group <n>: operation not permitted`, under a `did not finish within` line | The hook ran out of time while a process of another user was in its group, usually root's through `sudo`. apply never runs as root, so it could not end that process. `ps -axo pid,pgid,user,command \| awk '$2 == <n>'` lists what is left; end it with `sudo kill`. |
| `<feature>: hooks.apply exited, and something it started kept its output open for 5s more` | The script exited and left a process running that still writes to apply's output, such as a daemon started with `&`. apply stopped waiting after `--hook-grace` and left the process running. Start long-lived work with its output redirected (`nohup … >/dev/null 2>&1 &`), or as a LaunchAgent. |
| `<feature>: hooks.apply did not exit on its own: signal: killed` (or another signal) | A signal ended the script before its timeout: something outside apply sent it, or the script signalled itself. Run the feature's `hooks/apply` by hand with `DOTFILES_DIR` set to the repository to see which. |
| `dotfiles: <feature>: hooks.apply: interrupted at the terminal` (exit 70) | Ctrl-C or Ctrl-\ ended a hook that held the terminal under `dotfiles apply --sudo`. apply stopped there, saved what it had done, and put `apply did not finish: …` first in the attention file. Run `dotfiles apply --sudo` again. |
| `hooks.apply: taking the terminal back: …` or `restoring the terminal's modes: …` | After a sudo hook, apply could not become the terminal's foreground job again, or could not put back the modes the hook changed (a password prompt turns echo off). `stty sane` puts the modes back; the shell takes the terminal back when apply exits. |
| ``<feature>: <entry>: git tracks no file there; `git add` what it should install`` (exit 2) | A `link` or `copy` entry names a path that is in the checkout with no tracked file under it. `git add` the files it should install (staging is enough), or remove the entry. `no such file or directory` in its place means the path is not there at all. |
| `waiting <path>: not installed until git tracks it` (doctor), `note: <path> is not installed until git tracks it` (check) | Expected for a new file under a directory a feature installs: only tracked files are installed. `git add` it to install it with the next apply, or add it to `.gitignore` to keep it out for good. |
| `<path>: no longer generated, but edited since dotfiles wrote it, so it was left in place` | A file under `~/.config/dotfiles/generated/` that no enabled feature produces any more was changed by hand. Move out what you need and delete the file. |
| `<path>: no longer generated, and it could not be read, so it was left in place: …` | The same file, unreadable (the message has the reason, usually its permissions). apply keeps its record and removes it once it can read it; fix the permissions, or delete the file. |
| `... mas name "…" holds #{, which the Brewfile would run as Ruby` or `cannot hold a quote, a backslash or a line break` (exit 2) | The generated Brewfile is Ruby, and a `mas` entry's name goes into it as a string. Write the name without the character; the `id` alone selects the app. |
| `<feature>: turned off, and hooks.teardown exited with status N; the next apply runs it again` | The recorded teardown failed; its output is above. The next apply retries it. A teardown that can never succeed (what it removes is already gone some other way) still has to exit 0: fix it in the repository. |
| `<feature>: check.script hooks/check is not an executable file` (exit 2) | The script is missing or lost its executable bit: `chmod +x features/<id>/hooks/check` and commit. |
| `waiting <label>: installs once <path> exists` (doctor) | Expected until the agent's setup step runs: install the package, or run the step the [LaunchAgents table](#launchagents) names. The next apply installs and loads it; a sync applies again right after installing packages, so it is still waiting after a sync only when the package did not install (see `Installing missing packages` in `logs/sync.log`) or the path comes from another step. |
| `waiting <label>: reloads ...` or `unloads ...` (doctor) | Expected: the job is running, so apply left the reload or removal for a later run. If it stays for days, `launchctl print "gui/$(id -u)/<label>"` shows whether a run is stuck. |
| `<label>.plist: edited here since dotfiles last wrote it` | Someone changed the installed plist; launchd keeps running that version. Move the change into the template in `features/<id>/launchagents/` (every Mac gets it), or delete the installed file; the next apply writes the template and reloads the job. |
| `launchctl bootstrap gui/<uid> ...: ... Input/output error` | launchd refused the plist five times. `plutil -lint <plist>` checks it; a job that needs the GUI login (`LimitLoadToSessionType Aqua`, gpg-agent) loads only while someone is logged in at the screen. The next apply retries. |
| `launchctl ...: signal: killed` | launchctl took longer than `--launchctl-timeout`; the next apply retries. Raise the timeout only if `time launchctl print "gui/$(id -u)"` by hand takes longer than it. |

## Shell troubleshooting

| Symptom | Check and recovery |
| --------- | -------------------- |
| Shell starts without its config | `~/.zshrc`, `~/.zshenv`, `~/.zprofile` and `~/.zlogin` must be the one-line stubs and `~/.config/zsh/*.zsh` links into `features/shell.zsh/home/`. Run `dotfiles doctor`; if it says a stub is missing its line, add the line it names. |
| Slow first shell | First-run downloads are expected. Use repeated `time zsh -ic exit` for warm config load and `zinit times` in a real terminal for deferred plugins; config-load time is not full first-prompt latency. |
| Plugin load error | Inspect `zinit list` and `zinit times`, then repair/update the named plugin or cache rather than deleting unrelated plugin data. |
| Unexpected history key | Inspect `bindkey '^R'` after deferred plugins load. Atuin should own it when installed; otherwise FZF can own it. |
| Missing Rust toolchain | Run `rustup default stable` after a fresh Rustup install. |
| `gh auth status`: "The token in default is invalid" over SSH | gh found no token. It is usually in the login keychain, which SSH sessions can't read while it is locked (`security show-keychain-info` fails with "User interaction is not allowed"), and git's `osxkeychain` helper reports `failed to store: -25308` for the same reason. Log in once with file storage as shown in [Git identity and signing](#git-identity-and-signing). |
| A `gh` scope disappeared | `gh auth login` issues a new token with only the default scopes. Add scopes with `gh auth refresh -h github.com -s <scope>`, which keeps the existing ones; see [Git identity and signing](#git-identity-and-signing) for the set this setup uses. |

## Agent troubleshooting

| Symptom | Check and recovery |
| ------- | ------------------ |
| `claudemore: command not found` (or `gptmore`) | The launchers live in the generated zshrc fragment of `agents.claude` (`agents.codex` for the GPT ones, macOS only), which the dev profile enables. Run `dotfiles apply` (sync runs it) and open a new shell; `grep -c 'agents.claude' ~/.config/dotfiles/generated/zshrc.zsh` should be 1. |
| A session behaves as if it had no delegation policy (never uses `scout` or `reader`) | Claude Code: `/hooks` must list a managed `SessionStart` hook running `cat ~/.config/agent-delegation/policy.md`; Codex: `/hooks` must list it with source system. If either is missing, `dotfiles doctor` reports `agents.claude.bash` or `agents.codex.bash` with `drift` or `missing`: run `dotfiles apply --sudo`. If the hook is there, the `agents.delegation` link is missing or broken: `dotfiles doctor` names it and `dotfiles apply` restores it. The hook adds nothing when the file is absent. A running session gets the policy at its next compaction, `/clear` or resume. |
| `/agents` lists no `scout` or `reader` | `~/.claude/agents/scout.md` and `reader.md` must link into `features/agents.delegation/home/`. Run `dotfiles doctor`, then `dotfiles apply`; a running session picks new subagent files up only after a restart. |
| A Claude Code tool call fails with `PreToolUse:<tool> hook error: Claude Code here lets only these subagents work…` | Expected: the managed subagent gate refused an `Agent` call for a type other than `scout` or `reader`, a fork or `isolation`, or a call made inside such an agent (a skill with `context: fork` included). Do the work in the main session. If `scout` or `reader` itself is refused, check that `~/.claude/agents/<name>.md` still names it (`name:`) and that `/hooks` shows the managed `PreToolUse` hook with `--args scout reader`. |
| Every Claude Code or Codex tool call fails with `PreToolUse:<tool> hook error: …jq: command not found` or `jq: error`, or Codex reports every call `blocked by PreToolUse hook` with jq's error | Each harness's gate fails closed without a working `jq`. macOS ships `/usr/bin/jq`; elsewhere `brew.base` installs it and the Coder image has it. Run `command -v jq` in the session's shell; install it, or restore `PATH`. `jq --version` must be 1.6 or later (`IN` and `--args`). |
| Codex reports `Tool call blocked by PreToolUse hook: Codex here spawns only these roles…` | Expected: the managed gate in `/etc/codex/config.toml` refused a `spawn_agent` call for a role other than `scout` or `reader`, one with no role, or one without `fork_turns: "none"`. Do the work in the main session, or spawn `scout` or `reader` with `fork_turns: "none"` and a brief that stands alone. `sudo cat /etc/codex/config.toml` shows the hook; `dotfiles doctor` reports a copy that differs from the repository. |
| Codex's `spawn_agent` offers no `scout` or `reader` role | `~/.codex/agents/scout.toml` and `reader.toml` must be managed copies of the files in `features/agents.delegation/home/`. Run `dotfiles doctor`, then `dotfiles apply`. A malformed role file is skipped with a startup warning (`Ignoring malformed agent role definition`); `codex debug prompt-input hi \| grep -o -E '(scout\|reader): \{'` prints one line per role that loaded. |
| Codex's `spawn_agent` for `scout` or `reader` fails with `agent type is currently not available` | Codex could not apply the role, and logs why as `failed to apply role to config: …` in `~/.codex/logs_2.sqlite` (`sqlite3 ~/.codex/logs_2.sqlite "select feedback_log_body from logs where target='codex_core::agent::role' order by id desc limit 1"`). `Too many levels of symbolic links (os error 62)` means the role file is a symlink: Codex reads role files without following one. `ls -l ~/.codex/agents/` must show regular files; `dotfiles apply` replaces a link into the repository with a managed copy. |
| A launched session still shows `mcp__claude_ai_*` tools | It was started with `CLAUDE_CONNECTORS=1`, by plain `claude`, or before this launcher. Check with `ps -E -o command= -p <pid> \| tr ' ' '\n' \| grep ENABLE_CLAUDEAI`; restart it with `claudemore`. |
| Bash results end with `Shell cwd was reset to ...` after a `cd` into the session's scratch | Claude Code undoes a `cd` that ends outside the session's working directories. A `cd` elsewhere under `/tmp` is meant to be reset; use absolute paths there. For the session's own scratch, check its command line: `ps -o command= -p <pid> \| tr ' ' '\n' \| grep -A1 add-dir`. No `--add-dir`: it was started by plain `claude` or before this launcher, so restart it with `claudemore`; or `<base>/claude-<uid>` failed the launcher's check. `ls -ld /private/tmp/claude-$(id -u)` (or `<drive>/tmp/claude-$(id -u)`) must show a directory owned by you with no group or other write bit. Owned by you but writable by others: `chmod 700` it. Owned by someone else, or a link: read what it holds before removing it, since skills and subagents in its `.claude` would load into the session |
| A launched session cannot publish an artifact, or `/loop` without an interval does not pace itself | The launchers leave both out: artifacts unless `CLAUDE_ARTIFACTS=1`, `ScheduleWakeup` unless `CLAUDE_WAKEUPS=1`. Restart the session with the variable set, as `CLAUDE_ARTIFACTS=1 claudemore --resume <id>`. `ps -E -o command= -p <pid> \| tr ' ' '\n' \| grep -E 'DISABLE_ARTIFACT\|ScheduleWakeup'` shows what a running session was started with. |
| `gptmore` sessions run an older codex than `codex --version` | Run `~/.dotfiles/bin/codex-update --status`. `serving` behind `installed` with `active_threads` above 0: the restart waits for idle threads, up to 24 hours after the install (`forced_restart_after`); `tail ~/Library/Logs/CodexHomebrew/update.log` shows `deferring the app-server restart`. With no active threads, check that `launchctl print "gui/$(id -u)/com.ashtonian.codex-update"` shows the job (else `dotfiles doctor` says why it waits) and read `update.log` and `update.err` for the failing step. `serving: null`: the server is not answering; see the next row. |
| `codex` (or the Codex service) hangs at launch right after a codex upgrade | A Gatekeeper dialog ("codex" was downloaded from the Internet) is open on the Mac, and every launch of that release waits behind it: `log show --last 1h --predicate 'process == "syspolicyd" AND eventMessage CONTAINS "Prompt shown"'` names it. Answer it on the Mac; the queued launches then go ahead. Then find why the release was still flagged: `find /opt/homebrew/Caskroom/codex -type f -xattrname com.apple.quarantine \| head` lists flagged files, and `grep -E 'release check\|unquarantine' ~/Library/Logs/CodexHomebrew/update.log` shows whether `codex-update` refused the release (a file not notarized by OpenAI's team; left flagged on purpose) or has not run since the install (`launchctl print "gui/$(id -u)/com.ashtonian.codex-update"`). A service copy from before this check can still be flagged: if `find ~/.local/libexec/codex-stable -xattrname com.apple.quarantine \| head` prints anything, `launchctl kickstart -k "gui/$(id -u)/com.ashtonian.codex-remote-control"` replaces the copy (interrupts its sessions). |
| A `gptmore` session still has ChatGPT app tools | It was started with `CODEX_CONNECTORS=1`, by plain `codex`, or before this launcher. `ps -o command= -p <pid>` of the client shows `--disable apps` when the launcher left them out; restart it with `gptmore`. |
| `Background server has incompatible feature settings` / `This session requires apps to be disabled` | Check the client's `--remote` argument: `gptmore` and `gptmax` use the dedicated endpoint printed by `~/.dotfiles/bin/codex-app-server --print-endpoint`. A client using `unix://` is checking Codex's shared daemon settings. Run `dotfiles apply`, restart the Codex service when its sessions are idle, and open a new shell to load the updated launchers. |
| `dotfiles apply` reports `a file is in the way` for `~/.codex/AGENTS.md` | A hand-written Codex instructions file predates `agents.codex` rendering it. Every rule in it belongs in a source (README: Agent rules): every agent's in `features/agents.rules/home/.claude/CLAUDE.md`, Codex's own in `features/agents.codex/codex-rules.md`, a context's in its overlay's rules file. Move each one there, delete the file and apply. Then `codex debug prompt-input hi \| grep -c 'agents.codex'` prints 1 |
| `dotfiles apply` reports `a file is in the way` for `~/.claude/statusline-p10k.sh`, `~/.claude/output-styles/scannable.md`, `~/.codex/themes/dracula-stream.tmTheme` or a `~/.claude/mcp/*.sh` helper | The machine's untracked copy predates the feature. Compare it with the tracked file the message names, move it aside, and apply. |
| `dotfiles doctor` reports ``agents.claude.theme -> error: claude plugin <call>: …`` | The feature's hook installs the dracula-stream and prismantis plugins with `claude plugin`, from GitHub at the commit in `features/agents.claude.theme/plugins.json`. The detail names the call and the end of what claude printed. A failed `marketplace` or `install` usually means GitHub was unreachable: sync retries at its next run. `claude --version` older than 2.1.324 needs `claude update`. A JSON error names `~/.claude/settings.json`: fix the file. `no answer within the run's 45s` (check) or `270s` (apply) means claude hung and was stopped: run `claude plugin list --json` to see it. Rerun the hook by hand with `DOTFILES_DIR=~/.dotfiles python3 ~/.dotfiles/features/agents.claude.theme/hooks/plugins.py apply`, then `check`. |
| Codex prints `Theme "dracula-stream" not found. Using the default theme.` | `/etc/codex/config.toml` (`agents.codex.bash`, installed by `dotfiles apply --sudo`) names the theme, and Codex reads it from `$CODEX_HOME/themes`. `dotfiles doctor` names a missing `~/.codex/themes/dracula-stream.tmTheme` link and `dotfiles apply` restores it. A session with `CODEX_HOME` set elsewhere, or another account on the machine, needs the file in its own `themes` folder, or its own `[tui] theme` in its `config.toml`. |
| A script gets `No route to host` (`EHOSTUNREACH`, errno 65) to a LAN or IoT address that `ping` and `/usr/bin/curl` reach | macOS Local Network Privacy: only granted executables reach the local network, and Apple's own tools are exempt. Check the interpreter: `python3 -c 'import sys; print(sys.executable)'` must be Homebrew's, and `uv run python -c 'import sys; print(sys.executable)'` too (a uv build under `~/.local/share/uv/python` has no grant). If it is Homebrew's and still fails, a `brew upgrade` replaced Python and its ad-hoc signature no longer matches the grant: turn **Python** on again under System Settings → Privacy & Security → Local Network (`ps` shows the process as `…/Python.app/Contents/MacOS/Python`). Ansible runs modules in its own interpreter, Homebrew's Python, when a play sets `ansible_python_interpreter: "{{ ansible_playbook_python }}"`. |
| `claudemore` prints `all N replicas max_agents allows are in use` | Every replica of the workspace is running, claimed for a subagent, or holds unfinished work no run holds. `gitstead ws status <workspace>` shows which. Finish or end a session, `gitstead ws release <path>` a subagent's claim its agent has taken in, or publish or retire a replica's leftover work; never clone beside them. |
| `claudemore` in a replica prints that the agent is already running | Another session runs in that replica and holds its lease. Start the new one in the workspace's own folder to claim a free replica, or end the other (`gitstead ws stop <workspace> <agent>`). |
| A subagent with worktree isolation fails to start: `WorktreeCreate hook failed` | The hook is `gitstead ws claim --hook claude-worktree-create`, which fails at the ceiling (above) or when the session isn't under a lease: a session resumed by hand in a replica's shell. Check `echo $GITSTEAD_RUN` in its shell; restart it with `claudemore` from the workspace's folder. |
| A session started in a workspace's folder runs in place, without a replica | `gitstead ws where` in that folder must print the workspace (it fails before gitstead 0.8, outside a workspace and in a shared folder), and `DOTFILES_GITSTEAD_ROUTE_AGENTS` must not be `false`. Plain `claude` is routed only for `--resume <id>`: start new sessions with a launcher. A session started before this launcher keeps running where it is. |
| `kustomize build --enable-helm` or `helm pull oci://…` fails with `keychain cannot be accessed because the current session does not allow user interaction` | `echo $HELM_REGISTRY_CONFIG` must print the file `tool.helm` creates; a shell or agent session started before the feature applied lacks it, so start a new one. `dotfiles doctor` reports `tool.helm` when that file names no registry: add `"registry.invalid": {}` under `"auths"`, or delete it and run `dotfiles apply`. If the file is fine, the lookup came from Docker's config, which helm reads after its own (`~/.docker/config.json`, or `$DOCKER_CONFIG`): one that sets `credsStore`, or names no registry while `docker-credential-osxkeychain` is on PATH (OrbStack and Docker Desktop install it), sends helm to the keychain as well. `jq '{credsStore, credHelpers, auths: (.auths // {} \| keys)}' ~/.docker/config.json` shows which; `helm registry login <registry>` puts that registry in helm's own file, which helm reads first. Unlocking the keychain only lasts until it locks again. |

Before publishing, run the [validation commands](../README.md#validation) and
review `git diff`. Update configuration tables when defaults or interfaces change.
