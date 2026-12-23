#!/usr/bin/env bash
# Sync dotfiles, this machine's overlays and auxiliary repositories; install
# missing shared packages.
set -euo pipefail
umask 077

# shellcheck source=lib_sh/rotate-log.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/rotate-log.sh"
# shellcheck source=lib_sh/deadline.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/deadline.sh"
# shellcheck source=lib_sh/brew-root.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/brew-root.sh"
# shellcheck source=lib_sh/sync-lock.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/sync-lock.sh"
# shellcheck source=lib_sh/private-names.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/private-names.sh"
# shellcheck source=lib_sh/machine-setting.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/machine-setting.sh"
# shellcheck source=lib_sh/run-caches.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/run-caches.sh"
# shellcheck source=lib_sh/agent-logs.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/agent-logs.sh"
# shellcheck source=lib_sh/trusted-signers.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib_sh/trusted-signers.sh"

DOTFILES_DIR=$(cd "${DOTFILES_DIR:-$HOME/.dotfiles}" && pwd -P)
SYNC_DIR="${SYNC_DIR:-$HOME/.sync}"
LOG_DIR="$DOTFILES_DIR/logs"
LOG_FILE="$LOG_DIR/sync.log"
# A repository with a tracked change newer than this is being edited; sync
# leaves it for a later run instead of committing half-finished work.
SYNC_QUIET_MINUTES="${SYNC_QUIET_MINUTES:-30}"
# Reachability check before any network step: a HEAD request, so a slow page
# body (github.com's is about 500 KB) never reads as no network.
SYNC_CONNECTIVITY_URL="${SYNC_CONNECTIVITY_URL:-https://github.com}"
SYNC_CONNECTIVITY_TIMEOUT="${SYNC_CONNECTIVITY_TIMEOUT:-15}"
# The feature engine (cmd/dotfiles): this machine's manifest, the binary sync
# builds from the checkout, and where apply writes the generated Brewfile.
MACHINE_FILE="$HOME/.config/dotfiles/machine.toml"
DOTFILES_BIN="${DOTFILES_BIN:-$HOME/.local/bin/dotfiles}"
GENERATED_DIR="$HOME/.config/dotfiles/generated"
# The keys whose commits this machine merges into the checkouts apply reads
# (lib_sh/trusted-signers.sh). It is the machine's own file, like the manifest
# beside it, so no incoming commit decides who is trusted.
TRUSTED_SIGNERS="$HOME/.config/dotfiles/trusted-signers"
# The engine's state: what apply installed, and beside it what a full sync
# leaves for the terminal notice and the host's metrics (record_run).
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/dotfiles"
APPLY_STATE="$STATE_DIR/applied.json"
# Past this size a LaunchAgent's stdout or stderr log is cut to its newest half
# (cap_agent_logs).
SYNC_AGENT_LOG_MAX_BYTES="${SYNC_AGENT_LOG_MAX_BYTES:-1048576}"
# How many of a failed run's errors record_run keeps, and how much of each.
SYNC_RECORDED_ERRORS=20
SYNC_RECORDED_ERROR_BYTES=500
# Claude Code comes from Anthropic's native installer, never Homebrew: the cask
# trails the releases, and the native install in ~/.local/bin updates itself.
CLAUDE_CODE_INSTALLER_URL="${CLAUDE_CODE_INSTALLER_URL:-https://claude.ai/install.sh}"
# The installer's own downloads have no timeout; this bounds the whole install.
CLAUDE_CODE_INSTALL_TIMEOUT="${CLAUDE_CODE_INSTALL_TIMEOUT:-900}"
# The bound on a whole run outside a terminal's foreground (lib_sh/deadline.sh).
# launchd starts no second instance of the job while one is running, so a run
# that never returned would stop every later sync, and hold the lock against
# the weekly update, without a line in the log.
SYNC_RUN_TIMEOUT="${SYNC_RUN_TIMEOUT:-7200}"
# The bound on one call to an agent CLI (claude, codex). Homebrew and the CLIs'
# own updaters replace these binaries outside the sync lock, and a launch that
# lands mid-replacement can hang before the program starts.
SYNC_AGENT_CLI_TIMEOUT="${SYNC_AGENT_CLI_TIMEOUT:-60}"
# The bound on one build of the engine, which can wait on a module download, or
# on a privacy prompt when the environment names Go caches on an external drive.
SYNC_BUILD_TIMEOUT="${SYNC_BUILD_TIMEOUT:-600}"

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" | tee -a "$LOG_FILE"; }
run_logged() { "$@" 2>&1 | tee -a "$LOG_FILE"; }

# acquire_lock: take the sync lock without waiting (lib_sh/sync-lock.sh). A
# scheduled sync that finds a run in progress has nothing to add to it.
acquire_lock() {
    local status=0
    sync_lock_take "$LOG_DIR" 0 || status=$?
    case $status in
        0) ;;
        75) log "INFO: Another sync or update is already running" ;;
        *) log "ERROR: Cannot acquire sync lock (exit $status)" ;;
    esac
    return "$status"
}

# check_connectivity's status when nothing answers. A run that stops there did
# no work: main exits 0 for it and records neither a completed sync nor a
# failed one, so a machine off the network shows as one whose last completed
# sync grows old.
SYNC_NO_NETWORK=69

check_connectivity() {
    if ! curl -sfI -o /dev/null --connect-timeout 5 -m "$SYNC_CONNECTIVITY_TIMEOUT" "$SYNC_CONNECTIVITY_URL" 2>/dev/null; then
        log "WARN: No network connectivity ($SYNC_CONNECTIVITY_URL did not answer within ${SYNC_CONNECTIVITY_TIMEOUT}s), skipping sync"
        return "$SYNC_NO_NETWORK"
    fi
}

# missing_root_entries FILE: the entries of a Brewfile that this Mac lacks and
# that install only as root, one per line: `cask NAME`, or `mas ID NAME` (mas 7
# installs every App Store app as root).
missing_root_entries() {
    local file=$1 listed installed name missing=() wanted have id
    listed=$(HOMEBREW_NO_AUTO_UPDATE=1 brew bundle list --cask --file="$file") || return
    installed=$(brew list --cask -1 2>/dev/null) || installed=""
    while IFS= read -r name; do
        [[ -n "$name" ]] || continue
        grep -qxF "${name##*/}" <<<"$installed" || missing+=("$name")
    done <<<"$listed"
    if [[ ${#missing[@]} -gt 0 ]]; then
        brew_casks_needing_root "${missing[@]}" | sed 's/^/cask /' || return
    fi
    wanted=$(sed -nE 's/^[[:space:]]*mas[[:space:]]+"([^"]*)".*id:[[:space:]]*([0-9]+).*/\2 \1/p' "$file")
    [[ -n "$wanted" ]] || return 0
    have=$(mas list 2>/dev/null | awk '{ print $1 }') || have=""
    while read -r id name; do
        grep -qxF "$id" <<<"$have" || printf 'mas %s %s\n' "$id" "$name"
    done <<<"$wanted"
}

# Whether this run's package steps installed anything: a LaunchAgent that waits
# for a program they provide, or a hook that runs one, needs an apply after
# them (run_mode).
PACKAGES_INSTALLED=false

# sync_brewfile: install what the Brewfiles list and this Mac lacks, never
# upgrading. A run that cannot ask for a password (a LaunchAgent has no
# terminal) leaves the entries that install only as root for a terminal, names
# them in a warning, and installs the rest; HOMEBREW_NO_SUDO stops Homebrew
# from trying sudo for anything the list missed.
sync_brewfile() {
    if ! command -v brew >/dev/null; then
        log "ERROR: Homebrew is not installed"
        return 1
    fi
    local file result=0 unattended=false
    brew_root_available || unattended=true
    # The enabled features' packages, generated by `dotfiles apply`, then this
    # machine's own.
    for file in "$GENERATED_DIR/Brewfile" "$DOTFILES_DIR/Brewfile.local"; do
        [[ -f "$file" ]] || continue
        if HOMEBREW_NO_AUTO_UPDATE=1 brew bundle check --no-upgrade --file="$file" >/dev/null 2>&1; then
            continue
        fi
        local env=(HOMEBREW_NO_AUTO_UPDATE=1)
        if [[ $unattended == true ]]; then
            local entries kind id rest casks="" mas_ids="" skipped=""
            if entries=$(missing_root_entries "$file"); then
                while read -r kind id rest; do
                    case $kind in
                        cask) casks+=" $id"; skipped+=", cask $id" ;;
                        mas) mas_ids+=" $id"; skipped+=", mas $rest ($id)" ;;
                    esac
                done <<<"$entries"
            else
                log "ERROR: Could not tell which of ${file##*/}'s missing casks need root; they fail below instead of waiting for a terminal"
                result=1
            fi
            env+=(HOMEBREW_NO_SUDO=1 "HOMEBREW_BUNDLE_CASK_SKIP=${casks# }" "HOMEBREW_BUNDLE_MAS_SKIP=${mas_ids# }")
            if [[ -n "$skipped" ]]; then
                log "WARN: Left ${skipped#, } for a terminal: they install as root and this run cannot ask for a password; run: brew bundle install --file=$file"
            fi
        fi
        log "INFO: Installing missing packages from ${file##*/}"
        PACKAGES_INSTALLED=true
        if ! run_logged env "${env[@]}" brew bundle install --no-upgrade --file="$file"; then
            log "ERROR: Package installation failed for ${file##*/}"
            result=1
        fi
    done
    return "$result"
}

# The tools mise's configuration names: the default Node LTS, and the pinned Go
# a pull may just have moved. Installed here, after the merge, so no build
# downloads one on its first `go`. From $HOME, so only the shared and
# machine-wide configuration count, not a project the job happens to run in.
sync_mise_tools() {
    command -v mise >/dev/null || return 0
    local missing
    # A listing that fails falls through to the install, which reports why.
    if missing=$(mise -C "$HOME" ls --missing --global 2>&1) && [[ -z "$missing" ]]; then
        return 0
    fi
    log "INFO: Installing the tools mise's configuration names"
    PACKAGES_INSTALLED=true
    if ! run_logged mise -C "$HOME" install --yes; then
        log "ERROR: mise could not install every tool; run: mise -C ~ install"
        return 1
    fi
}

# require_seconds NAME: the variable NAME holds a deadline run_with_deadline
# can enforce (lib_sh/deadline.sh).
require_seconds() {
    local name=$1
    if ! is_deadline "${!name}"; then
        log "ERROR: $name must be a whole number of seconds, at least 1, not '${!name}'"
        return 1
    fi
}

# sync_claude_code: install Claude Code where agents.claude is enabled and
# ~/.local/bin/claude is missing. The installer checks the binary against the
# release manifest's SHA-256. Claude Code updates itself from then on, so sync
# never upgrades it.
sync_claude_code() {
    local claude="$HOME/.local/bin/claude" enabled installer status=0
    [[ -x "$claude" ]] && return 0
    if ! command -v jq >/dev/null; then
        log "ERROR: jq is not installed, so sync cannot tell whether this machine wants Claude Code"
        return 1
    fi
    if ! enabled=$("$DOTFILES_BIN" status --json | jq -r '.features[] | select(.id == "agents.claude") | .enabled'); then
        log "ERROR: $DOTFILES_BIN status did not list this machine's features; Claude Code not checked"
        return 1
    fi
    [[ "$enabled" == true ]] || return 0
    installer=$(mktemp "${TMPDIR:-/tmp}/claude-install.XXXXXX") || return 1
    if ! curl -fsSL --connect-timeout 10 --max-time 120 -o "$installer" "$CLAUDE_CODE_INSTALLER_URL"; then
        log "ERROR: downloading the Claude Code installer from $CLAUDE_CODE_INSTALLER_URL failed; the next sync retries"
        rm -f "$installer"
        return 1
    fi
    log "INFO: Installing Claude Code with $CLAUDE_CODE_INSTALLER_URL"
    # With ~/.local/bin on PATH the installer has no shell edit to suggest.
    run_logged run_with_deadline "$CLAUDE_CODE_INSTALL_TIMEOUT" env PATH="$HOME/.local/bin:$PATH" bash "$installer" || status=$?
    rm -f "$installer"
    if [[ $status -eq 124 ]]; then
        log "ERROR: the Claude Code installer did not finish within ${CLAUDE_CODE_INSTALL_TIMEOUT}s and was stopped; the next sync retries"
        return 1
    fi
    if [[ $status -ne 0 || ! -x "$claude" ]]; then
        log "ERROR: the Claude Code installer failed (exit $status); run: curl -fsSL $CLAUDE_CODE_INSTALLER_URL | bash"
        return 1
    fi
}

repo_idle() {
    local state location conflicts
    for state in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-merge rebase-apply sequencer BISECT_LOG; do
        location=$(git rev-parse --git-path "$state") || return
        if [[ -e "$location" ]]; then
            log "ERROR: Git operation in progress ($state); leaving repository unchanged"
            return 1
        fi
    done
    conflicts=$(git ls-files -u) || return
    if [[ -n "$conflicts" ]]; then
        log "ERROR: Unresolved Git conflicts; leaving repository unchanged"
        return 1
    fi
}

# Succeeds, and names the reason, when someone is working in the repository.
repo_busy() {
    local lock file
    lock=$(git rev-parse --git-path index.lock) || return 1
    if [[ -e "$lock" ]]; then
        log "INFO: ${PWD##*/} has a Git index lock; leaving it for the next sync"
        return 0
    fi
    while IFS= read -r -d '' file; do
        [[ -e "$file" ]] || continue
        if [[ -n "$(find "$file" -prune -mmin "-$SYNC_QUIET_MINUTES" 2>/dev/null)" ]]; then
            log "INFO: ${PWD##*/} changed in the last $SYNC_QUIET_MINUTES minutes ($file); leaving it for the next sync"
            return 0
        fi
    done < <(git diff --name-only -z HEAD --)
    return 1
}

# An occupied index is a successful skip for the repository, including its push.
SYNC_INDEX_BUSY=76

require_clean_index() {
    local status=0
    git diff --cached --quiet --ita-visible-in-index -- || status=$?
    if [[ $status -eq 1 ]]; then
        log "INFO: ${PWD##*/} has staged changes; leaving it for the next sync"
        return "$SYNC_INDEX_BUSY"
    fi
    return "$status"
}

# Git reserves index.lock while it changes the index. Extend that reservation
# across staging, scanning and signing so all three see the same candidate.
# On a failed scan or commit the contributor's original index stays intact.
commit_tracked_edits() (
    local index lock sha status=0
    index=$(git rev-parse --path-format=absolute --git-path index) || return
    lock=$index.lock
    if ! (set -C; : > "$lock") 2>/dev/null; then
        if [[ -e "$lock" ]]; then
            log "INFO: ${PWD##*/} has a Git index lock; leaving it for the next sync"
            return "$SYNC_INDEX_BUSY"
        fi
        log "ERROR: Cannot reserve $lock"
        return 1
    fi
    trap 'rm -f -- "$lock"' EXIT
    trap 'exit 1' HUP INT TERM
    cp -p -- "$index" "$lock" || return
    export GIT_INDEX_FILE="$lock"
    require_clean_index || return
    git add -u -- . ':(exclude,glob)**/*.local' ':(exclude,glob)**/.env*' ':(exclude,glob)**/*.secret*' || return
    git diff --cached --quiet -- || status=$?
    case $status in
        0) return 0 ;;
        1) ;;
        *) return "$status" ;;
    esac
    scan_dotfiles --staged || return
    # The subject names no machine: the public checkout publishes it.
    run_logged git commit -S -m "auto: sync $(date '+%Y-%m-%d %H:%M')" || return

    # Once HEAD has moved the prepared index belongs with it. Leave the lock
    # for recovery if the rename fails, and never unlink a subsequent owner's.
    trap - EXIT
    mv -f -- "$lock" "$index" || return
    unset GIT_INDEX_FILE
    sha=$(git rev-parse HEAD) || return
    run_logged git verify-commit "$sha"
)

# signing_ready: the repository can make signed commits. Explicit -S signs them
# even where commit.gpgsign is unset or false.
signing_ready() {
    local name email key program
    name=$(git config --get user.name) || name=''
    email=$(git config --get user.email) || email=''
    key=$(git config --get user.signingkey) || key=''
    program=$(git config --get gpg.program) || program='gpg'
    [[ -n "$name" && -n "$email" && -n "$key" ]] && command -v "$program" >/dev/null
}

# publishes_dotfiles: this machine publishes the dotfiles checkout (setting
# sync.publish). The shell's value wins, then the one apply generated.
publishes_dotfiles() {
    [[ "${DOTFILES_SYNC_PUBLISH-$(machine_setting DOTFILES_SYNC_PUBLISH)}" != false ]]
}

# syncs_aux_repos: this machine syncs the repositories under SYNC_DIR (setting
# sync.aux_repos).
syncs_aux_repos() {
    [[ "${DOTFILES_SYNC_AUX_REPOS-$(machine_setting DOTFILES_SYNC_AUX_REPOS)}" != false ]]
}

# receive_only REPO_DIR BRANCH HAS_REMOTE GATE DEPLOYED NEED: sync a repository
# that publishes nothing from this machine, for want of NEED: a signing
# identity, or sync.publish for the dotfiles checkout. Receiving needs no
# identity, and a machine whose identity comes from an overlay gets it only by
# receiving that overlay first: a fast-forward brings it, and the apply after
# the merges installs it. Whatever needs a commit (local edits, local commits,
# a branch that diverged) waits for NEED and fails the run. GATE and DEPLOYED
# are sync_git_repo's.
receive_only() {
    local repo_dir="$1" branch="$2" has_remote="$3" gate="$4" deployed="$5" need="$6" result=0 incoming
    if [[ "$has_remote" == true ]]; then
        incoming=$(incoming_commit "$branch") || return
        if [[ "$deployed" == true ]]; then
            incoming_trusted "$repo_dir" "$incoming" "origin/$branch" || return
        fi
        if [[ -n "$gate" ]] && ! "$gate" "$repo_dir" "$incoming" "origin/$branch"; then return "$SYNC_HELD_BACK"; fi
        if ! run_logged git merge --ff-only "$incoming"; then
            log "ERROR: ${repo_dir##*/} cannot fast-forward to origin/$branch; merging needs $need"
            result=1
        elif [[ -n "$(git rev-list --max-count=1 "$incoming..HEAD")" ]]; then
            log "ERROR: ${repo_dir##*/} has local commits; publishing them needs $need"
            result=1
        fi
    fi
    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        log "ERROR: ${repo_dir##*/} has local edits; committing them needs $need"
        result=1
    fi
    return "$result"
}

# scan_dotfiles --staged | --commits BASE TIP: scan what the public checkout is
# about to publish, for secrets and for the names an overlay keeps private:
# the index a commit is made from, or every commit in BASE..TIP with its
# message, which is what pushing TIP publishes. Other repositories are not
# scanned.
scan_dotfiles() {
    [[ "$PWD" == "$DOTFILES_DIR" ]] || return 0
    local what="$1" found status=0 leaks=(--staged)
    [[ "$what" == --staged ]] || leaks=("--log-opts=$2..$3")
    if ! command -v gitleaks >/dev/null; then
        log "ERROR: Install gitleaks before automatically publishing dotfiles"
        return 1
    fi
    if ! run_logged gitleaks git --no-banner --redact=100 --ignore-gitleaks-allow "${leaks[@]}" .; then
        log "ERROR: Secret scan failed; no commit or push will be attempted"
        return 1
    fi
    # The public repository names nothing an overlay keeps private.
    [[ -f "$MACHINE_FILE" ]] || return 0
    if [[ "$what" == --staged ]]; then
        found=$(private_names_found . "$DOTFILES_BIN" --cached) || status=$?
    else
        found=$(private_names_in_commits . "$DOTFILES_BIN" "$2" "$3") || status=$?
    fi
    case $status in
        0) if [[ "$what" == --staged ]]; then
               log "ERROR: Tracked files name what an overlay keeps private; no commit or push will be attempted. Reword them or move them to the overlay:"
           else
               log "ERROR: Outgoing commits name what an overlay keeps private; nothing is pushed. Each line starts with its commit, and one marked \`message\` is that commit's message. Reword the commits (git rebase -i), or move what they name to the overlay:"
           fi
           printf '%s\n' "$found" | tee -a "$LOG_FILE"
           return 1 ;;
        1) ;;
        *) log "ERROR: The private-name check could not run (the overlays in $MACHINE_FILE could not be listed, or git could not read the checkout); no commit or push will be attempted"; return 1 ;;
    esac
}

# incoming_commit BRANCH: the commit the last fetch left at origin/BRANCH. A
# run reads the ref once and works with that commit from then on, so what it
# checks is what it merges, whatever fetches in the meantime.
incoming_commit() {
    local branch="$1" rev
    if ! rev=$(git rev-parse --quiet --verify "refs/remotes/origin/$branch^{commit}"); then
        log "ERROR: ${PWD##*/} has no origin/$branch to sync with" >&2
        return 1
    fi
    printf '%s\n' "$rev"
}

# incoming_trusted DIR REV NAME: REV, the commit fetched as NAME into the
# checkout at DIR, which apply reads, may be merged: the checkout already has
# it, or a key this machine trusts signed it (lib_sh/trusted-signers.sh). Sync
# builds and runs what such a checkout holds, as this user and unattended, so
# the check comes before anything reads REV's tree: no engine is built from
# it and no manifest is planned with it. One signature is enough: REV names
# every commit behind it, so whoever signed REV published them all.
incoming_trusted() {
    local dir="$1" rev="$2" name="$3" new why
    if ! new=$(git -C "$dir" rev-list --max-count=1 "HEAD..$rev"); then
        log "ERROR: ${dir##*/} stays at its current commit: cannot tell what $name (${rev:0:12}) would bring; skipping merge and push"
        return 1
    fi
    [[ -n "$new" ]] || return 0
    why=$(commit_trusted "$dir" "$rev" "$TRUSTED_SIGNERS") && return 0
    log "ERROR: ${dir##*/} stays at its current commit: $name (${rev:0:12}) $why; skipping merge and push"
    return 1
}

# integrate_remote REV NAME AUTO_RESOLVE: merge REV, the commit fetched as NAME.
integrate_remote() {
    local rev="$1" name="$2" auto_resolve="$3" before after
    before=$(git rev-parse HEAD) || return
    local options=(--no-edit --gpg-sign -m "Merge remote-tracking branch '$name'")
    [[ "$auto_resolve" == true ]] && options+=(-X ours)
    if ! run_logged git merge "${options[@]}" "$rev"; then
        log "ERROR: Remote integration failed; aborting merge and skipping push"
        git merge --abort 2>/dev/null || true
        return 1
    fi
    after=$(git rev-parse HEAD) || return
    if [[ "$after" != "$before" && "$after" != "$rev" ]]; then
        run_logged git verify-commit "$after" || return
    fi
}

# sync_git_repo's status when its gate held the incoming merge back: the
# checkout keeps its commit, and a later run tries again.
SYNC_HELD_BACK=75

# Overlay checkouts whose incoming commits overlay_ready held back this run,
# one per line, until sync_overlays tries them again.
HELD_OVERLAYS=''

# plans_machine ENGINE REPO [DIR REF]...: ENGINE plans machine.toml with REPO's
# features and the overlays machine.toml lists, each as its checkout is on
# disk except every DIR given, read as REF's tree. The overlays are laid out in
# a scratch --overlay-dir, so no checkout moves to be checked. dotfiles check's
# output is logged only when it cannot plan: on success it lists every app
# setting, which would fill the log on each run.
plans_machine() {
    local engine="$1" repo="$2" view dirs dir output status=0
    shift 2
    view=$(mktemp -d "${TMPDIR:-/tmp}/dotfiles-overlays.XXXXXX") || return
    if ! dirs=$("$engine" overlays --machine "$MACHINE_FILE" 2>&1); then
        output=$dirs
        status=1
    fi
    while [[ $status -eq 0 ]] && IFS= read -r dir; do
        [[ -z "$dir" ]] || ln -s "$dir" "$view/${dir##*/}" || status=1
    done <<< "$dirs"
    while [[ $status -eq 0 && $# -ge 2 ]]; do
        dir="$view/${1##*/}"
        if ! { rm -f -- "$dir" && mkdir "$dir" && git -C "$1" archive --format=tar "$2" | tar -x -f - -C "$dir"; }; then
            output="cannot read $2 from ${1##*/}"
            status=1
        fi
        shift 2
    done
    if [[ $status -eq 0 ]]; then
        output=$("$engine" check --repo "$repo" --machine "$MACHINE_FILE" --overlay-dir "$view" 2>&1) || status=$?
    fi
    if [[ $status -ne 0 ]]; then
        printf '%s\n' "$output" | tee -a "$LOG_FILE"
    fi
    rm -rf -- "$view"
    return "$status"
}

# upstream_ready DIR REV NAME: merging REV, the commit fetched as NAME, into
# the dotfiles checkout at DIR must leave this machine installable. When REV
# uses the feature engine, this machine needs its manifest, and REV's own
# engine has to build here and plan that manifest, before the merge. A merge
# that brought a layout the engine cannot install would leave every link the
# current layout made pointing at moved or changed files, with nothing to
# replace them: no shell config, no git identity for the next sync. The plan
# reads the overlays as they are on disk; when that fails and overlay_ready
# held some back this run, it is tried with their incoming commits too, since a
# change made in both (a feature renamed in dotfiles and in the profile that
# enables it) needs both merges. Those overlays follow in this run, once
# dotfiles has moved.
upstream_ready() {
    local dir="$1" rev="$2" ref="$3" profiles tree overlay incoming held=() status=0
    git -C "$dir" cat-file -e "$rev:features" 2>/dev/null || return 0
    [[ -n "$(git -C "$dir" rev-list --max-count=1 "HEAD..$rev")" ]] || return 0
    if [[ ! -f "$MACHINE_FILE" ]]; then
        profiles=$(git -C "$dir" ls-tree --name-only "$rev:profiles" 2>/dev/null | sed 's/\.toml$//' | tr '\n' ' ')
        log "ERROR: $ref installs machine features and this machine has no $MACHINE_FILE; skipping merge and push until it lists this machine's profiles, such as: profiles = [\"base\", \"dev\"] (available: ${profiles% })"
        return 1
    fi
    if ! command -v go >/dev/null; then
        log "ERROR: $ref installs machine features and Go is not installed to build its engine; skipping merge and push until Go is installed (brew install go)"
        return 1
    fi
    tree=$(mktemp -d "${TMPDIR:-/tmp}/dotfiles-upstream.XXXXXX") || return
    if ! { git -C "$dir" archive --format=tar "$rev" | tar -x -f - -C "$tree" &&
        go_build_engine "$tree" "$tree/.dotfiles-check"; }; then
        log "ERROR: $ref's engine does not build with this machine's Go (see above); skipping merge and push"
        rm -rf -- "$tree"
        return 1
    fi
    # A held overlay's commit passed incoming_trusted when it was held. Its
    # ref is read again here, and a fetch may have moved it since.
    while IFS= read -r overlay; do
        [[ -n "$overlay" ]] || continue
        if incoming=$(git -C "$overlay" rev-parse -q --verify '@{upstream}^{commit}') &&
            incoming_trusted "$overlay" "$incoming" "its upstream"; then
            held+=("$overlay" "$incoming")
        fi
    done <<< "$HELD_OVERLAYS"
    if plans_machine "$tree/.dotfiles-check" "$tree"; then
        status=0
    elif [[ ${#held[@]} -gt 0 ]] && plans_machine "$tree/.dotfiles-check" "$tree" "${held[@]}"; then
        log "INFO: $ref plans $MACHINE_FILE only with the overlay commits held back for it; merging, and those overlays follow"
        status=0
    else
        log "ERROR: $ref's engine cannot plan $MACHINE_FILE with this machine's overlays (see above); skipping merge and push"
        status=1
    fi
    rm -rf -- "$tree"
    return "$status"
}

# overlay_ready DIR REV: merging the commit REV into the overlay at DIR must
# leave this machine installable as well. The engine and features this run
# leaves on disk (the dotfiles checkout as it is, merged or held back) plan
# machine.toml with REV's tree in DIR's place. Otherwise the overlay keeps its
# commit: a commit that enables a feature this checkout of dotfiles lacks waits
# for dotfiles to have it, and sync_overlays tries it again once dotfiles moves.
overlay_ready() {
    local dir="$1" rev="$2"
    [[ -n "$(git -C "$dir" rev-list --max-count=1 "HEAD..$rev")" ]] || return 0
    plans_machine "$DOTFILES_BIN" "$DOTFILES_DIR" "$dir" "$rev" && return 0
    log "INFO: ${dir##*/}'s incoming commits cannot be planned with this checkout of dotfiles (see above); holding them back until dotfiles has synced"
    return 1
}

# sync_git_repo's status for a checkout `dotfiles apply` reads that is not on
# its remote's default branch: nothing in it was changed.
SYNC_OFF_BRANCH=77

# The checkouts this run found off their default branch, one per line. While
# there is one, the run applies nothing (converge_features).
OFF_BRANCH_CHECKOUTS=''

# default_branch: the branch origin calls its default, as this clone recorded
# it (refs/remotes/origin/HEAD). A clone with no record asks the remote once.
default_branch() {
    local ref
    if ! ref=$(git symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null); then
        git remote set-head origin --auto >/dev/null 2>&1 || return 1
        ref=$(git symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null) || return 1
    fi
    printf '%s\n' "${ref#origin/}"
}

# on_default_branch: the checkout in the current directory, one `dotfiles
# apply` reads, is on its remote's default branch. A branch left checked out
# there would otherwise be what an unattended run commits to, merges, pushes
# and installs, on this machine only. Anywhere else it names the branch and
# the way back, and the caller changes nothing.
on_default_branch() {
    local name="${PWD##*/}" default current
    git remote get-url origin >/dev/null 2>&1 || return 0
    if ! default=$(default_branch); then
        log "ERROR: Cannot tell which branch $name's remote calls its default, so sync changes nothing in $name; record it with: git -C $PWD remote set-head origin --auto"
        return "$SYNC_OFF_BRANCH"
    fi
    current=$(git symbolic-ref --quiet --short HEAD) || current=''
    [[ "$current" != "$default" ]] || return 0
    if [[ -n "$current" ]]; then
        current="on branch $current"
    else
        current="on no branch (a detached HEAD)"
    fi
    log "ERROR: $name is $current, and sync follows only $default, its remote's default branch, so it changes nothing in $name; return with: git -C $PWD switch $default"
    return "$SYNC_OFF_BRANCH"
}

github_repo() {
    local url
    url=$(git remote get-url --push origin) || return
    if [[ "$url" =~ ^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)([a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+)$ ]]; then
        printf '%s\n' "${BASH_REMATCH[2]%.git}"
    elif [[ "$url" == *github.com* ]]; then
        log "ERROR: Cannot determine GitHub repository for signature verification" >&2
        return 1
    fi
}

verify_github_commits() {
    local repo="$1" commits="$2" sha reason attempt
    [[ -n "$repo" ]] || return 0
    while IFS= read -r sha; do
        [[ -n "$sha" ]] || continue
        reason='verification unavailable'
        for attempt in 1 2 3; do
            reason=$(gh api "repos/$repo/commits/$sha" --jq '.commit.verification | if .verified then "verified" else .reason end') || reason='verification unavailable'
            [[ "$reason" == verified ]] && break
            [[ $attempt -eq 3 ]] || sleep 2
        done
        if [[ "$reason" != verified ]]; then
            log "ERROR: GitHub commit $sha is unverified: $reason"
            if [[ "$reason" == bad_email ]]; then
                log "ERROR: Git user.email must match a verified email on the signing key"
            fi
            return 1
        fi
    done <<< "$commits"
}

# sync_git_repo REPO_DIR [AUTO_RESOLVE] [GATE] [DEPLOYED]: publish the
# repository's tracked edits and merge its remote. GATE, a function given
# REPO_DIR, the incoming commit and the name of the ref it was fetched as, runs
# before each merge, so a commit fetched for a retried push is checked too;
# when it refuses, nothing is merged or pushed and the status is
# SYNC_HELD_BACK. DEPLOYED is true for a checkout `dotfiles apply` reads. It
# syncs only on its remote's default branch (SYNC_OFF_BRANCH otherwise), and
# merges only a commit a key this machine trusts signed (incoming_trusted),
# checked before GATE reads the commit. Any other repository syncs the branch
# it is on, and nothing runs what it holds.
sync_git_repo() (
    local repo_dir="$1" auto_resolve="${2:-false}" gate="${3:-}" deployed="${4:-false}"
    local branch changes untracked sha commits repo attempt incoming tip status=0
    cd "$repo_dir" || return
    git rev-parse --git-dir >/dev/null 2>&1 || { log "ERROR: Not a Git repository: $repo_dir"; return 1; }
    if [[ "$deployed" == true ]]; then
        on_default_branch || return
    fi
    repo_idle || return
    if repo_busy; then return 0; fi
    require_clean_index || status=$?
    [[ $status -ne $SYNC_INDEX_BUSY ]] || return 0
    [[ $status -eq 0 ]] || return "$status"
    branch=$(git symbolic-ref --quiet --short HEAD) || { log "ERROR: Detached HEAD; skipping sync"; return 1; }
    log "INFO: Syncing ${repo_dir##*/}"

    local has_remote=false
    if git remote get-url origin >/dev/null 2>&1; then
        has_remote=true
        if [[ "$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null)" != "origin/$branch" ]]; then
            log "ERROR: Set an origin tracking branch before automatic sync"
            return 1
        fi
        run_logged git fetch origin || return
    fi
    if [[ "$repo_dir" == "$DOTFILES_DIR" ]] && ! publishes_dotfiles; then
        log "INFO: ${repo_dir##*/} publishes nothing from this machine (sync.publish is false); receiving only"
        receive_only "$repo_dir" "$branch" "$has_remote" "$gate" "$deployed" 'sync.publish on this machine'
        return
    fi
    if ! signing_ready; then
        log "WARN: ${repo_dir##*/} has no signing identity (Git user.name, user.email, user.signingkey and a working gpg.program); receiving only"
        receive_only "$repo_dir" "$branch" "$has_remote" "$gate" "$deployed" 'a signing identity'
        return
    fi
    changes=$(git status --porcelain --untracked-files=no) || return
    untracked=$(git ls-files --others --exclude-standard | wc -l | tr -d ' ') || return
    if [[ "$untracked" -gt 0 ]]; then
        log "INFO: ${repo_dir##*/} has $untracked untracked file(s); sync never publishes new files, so commit them by hand"
    fi
    if [[ -n "$changes" ]]; then
        commit_tracked_edits || status=$?
        [[ $status -ne $SYNC_INDEX_BUSY ]] || return 0
        [[ $status -eq 0 ]] || return "$status"
    fi
    [[ "$has_remote" == true ]] || return 0
    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        log "ERROR: Excluded local changes remain; skipping merge and push"
        return 1
    fi
    repo=$(github_repo) || return
    if [[ -n "$repo" ]] && ! command -v gh >/dev/null; then
        log "ERROR: Install gh to verify GitHub commit signatures before publishing"
        return 1
    fi
    # Each attempt names its range once: the commit fetched and the commit to
    # publish. The signature checks, the scans, the push and GitHub's
    # verification all read those two, so what is pushed is exactly what
    # passed, whatever moves the branch or the remote-tracking ref meanwhile. A
    # retry fetches, and so checks its own range.
    for attempt in 1 2 3; do
        incoming=$(incoming_commit "$branch") || return
        if [[ "$deployed" == true ]]; then
            incoming_trusted "$repo_dir" "$incoming" "origin/$branch" || return
        fi
        if [[ -n "$gate" ]] && ! "$gate" "$repo_dir" "$incoming" "origin/$branch"; then return "$SYNC_HELD_BACK"; fi
        integrate_remote "$incoming" "origin/$branch" "$auto_resolve" || return
        tip=$(git rev-parse --verify 'HEAD^{commit}') || return
        commits=$(git rev-list "$incoming..$tip") || return
        [[ -n "$commits" ]] || return 0
        while IFS= read -r sha; do run_logged git verify-commit "$sha" || return; done <<< "$commits"
        scan_dotfiles --commits "$incoming" "$tip" || return
        if run_logged git push origin "$tip:refs/heads/$branch"; then
            verify_github_commits "$repo" "$commits" || return
            log "INFO: Pushed verified commits for ${repo_dir##*/}"
            return 0
        fi
        [[ $attempt -eq 3 ]] && break
        sleep "$((attempt * 5))"
        run_logged git fetch origin || return
    done
    log "ERROR: Push failed after three attempts"
    return 1
)

sync_auxiliary_repos() {
    local dir result=0
    if ! syncs_aux_repos; then
        log "INFO: Not syncing $SYNC_DIR: sync.aux_repos is false on this machine"
        return 0
    fi
    for dir in "$SYNC_DIR"/*/; do
        [[ -d "${dir}.git" || -f "${dir}.git" ]] || continue
        sync_git_repo "${dir%/}" true || result=1
    done
    return "$result"
}

# sync_dotfiles: the public checkout, which apply reads.
sync_dotfiles() {
    local status=0
    sync_git_repo "$DOTFILES_DIR" false upstream_ready true || status=$?
    if [[ $status -eq $SYNC_OFF_BRANCH ]]; then
        OFF_BRANCH_CHECKOUTS+="$DOTFILES_DIR"$'\n'
    fi
    return "$status"
}

# The overlay checkouts this run has handled, one per line.
SYNCED_OVERLAYS=''

# in_list LIST ENTRY: ENTRY is one of LIST's lines.
in_list() { [[ $'\n'"$1" == *$'\n'"$2"$'\n'* ]]; }

# sync_overlays: bring each overlay machine.toml lists (one private checkout per
# context this machine belongs to) up to date before apply reads it. The engine
# names them, so where overlays live is decided in one place. Each is handled
# once per run, however often the overlays are listed, except one whose
# incoming commits overlay_ready held back: the next listing tries it again
# (sync_checkouts lists them again once dotfiles has moved). HELD_OVERLAYS
# names the overlays this listing held back.
sync_overlays() {
    local dirs dir status retry=$HELD_OVERLAYS result=0
    [[ -f "$MACHINE_FILE" ]] || return 0
    build_engine || return
    if ! dirs=$("$DOTFILES_BIN" overlays --machine "$MACHINE_FILE"); then
        log "ERROR: Cannot list the overlays in $MACHINE_FILE"
        return 1
    fi
    HELD_OVERLAYS=''
    while IFS= read -r dir; do
        [[ -n "$dir" ]] || continue
        if in_list "$SYNCED_OVERLAYS" "$dir"; then
            in_list "$retry" "$dir" || continue
        else
            SYNCED_OVERLAYS+="$dir"$'\n'
        fi
        if [[ ! -d "$dir/.git" && ! -f "$dir/.git" ]]; then
            log "ERROR: $MACHINE_FILE lists overlay ${dir##*/}, which is not cloned at $dir; clone its repository there, or remove it from the list"
            result=1
            continue
        fi
        status=0
        sync_git_repo "$dir" false overlay_ready true || status=$?
        if [[ $status -eq $SYNC_HELD_BACK ]]; then
            HELD_OVERLAYS+="$dir"$'\n'
        elif [[ $status -eq $SYNC_OFF_BRANCH ]]; then
            OFF_BRANCH_CHECKOUTS+="$dir"$'\n'
            result=1
        elif [[ $status -ne 0 ]]; then
            result=1
        fi
    done <<< "$dirs"
    return "$result"
}

# report_held_overlays: an overlay still held back fails the run, naming it, and
# the next run tries it again.
report_held_overlays() {
    local dir
    [[ -n "$HELD_OVERLAYS" ]] || return 0
    while IFS= read -r dir; do
        [[ -z "$dir" ]] || log "ERROR: Overlay ${dir##*/} stays at its current commit: its incoming commits cannot be planned with this machine's dotfiles (see above); the next sync tries again"
    done <<< "$HELD_OVERLAYS"
    return 1
}

# sync_checkouts: the overlays, then dotfiles, then the overlays again if
# dotfiles moved, so every merge is planned against what apply will read.
# An overlay commit merges when the dotfiles on disk plan it (overlay_ready).
# The dotfiles merge is planned against the overlays as they then are, or with
# the overlay commits held back for it (upstream_ready). Once dotfiles has
# moved, the held overlays are tried again, along with any overlay the merged
# engine names that the earlier one did not. A merge still held back fails the
# run; the next run tries it again.
sync_checkouts() {
    local before after status=0
    sync_overlays || status=1
    before=$(git -C "$DOTFILES_DIR" rev-parse -q --verify HEAD 2>/dev/null) || before=''
    sync_dotfiles || status=1
    after=$(git -C "$DOTFILES_DIR" rev-parse -q --verify HEAD 2>/dev/null) || after=''
    if [[ "$after" != "$before" ]]; then
        sync_overlays || status=1
    fi
    report_held_overlays || status=1
    return "$status"
}

# build_engine: rebuild the binary when the checkout's engine sources are newer
# than it, which a pull that changes them makes them. GOTOOLCHAIN=local: a
# background job never downloads a Go toolchain.
build_engine() {
    local path stale="" sources=()
    for path in go.mod go.sum cmd internal; do
        [[ -e "$DOTFILES_DIR/$path" ]] && sources+=("$DOTFILES_DIR/$path")
    done
    if [[ -x "$DOTFILES_BIN" ]]; then
        [[ ${#sources[@]} -gt 0 ]] || return 0
        stale=$(find "${sources[@]}" -newer "$DOTFILES_BIN" -print -quit) || return
        [[ -n "$stale" ]] || return 0
    fi
    if ! command -v go >/dev/null; then
        log "ERROR: Go is not installed; cannot build $DOTFILES_BIN"
        return 1
    fi
    log "INFO: Building $DOTFILES_BIN"
    mkdir -p "${DOTFILES_BIN%/*}" || return
    if ! go_build_engine "$DOTFILES_DIR" "$DOTFILES_BIN.tmp"; then
        rm -f "$DOTFILES_BIN.tmp"
        log "ERROR: Building $DOTFILES_BIN failed"
        return 1
    fi
    mv -f "$DOTFILES_BIN.tmp" "$DOTFILES_BIN"
}

# go_build_engine SOURCE OUTPUT: build the engine (cmd/dotfiles) in the
# checkout SOURCE into OUTPUT, stopped once it has run for SYNC_BUILD_TIMEOUT.
go_build_engine() {
    local status=0
    (cd "$1" && run_logged run_with_deadline "$SYNC_BUILD_TIMEOUT" env GOTOOLCHAIN=local go build -trimpath -o "$2" ./cmd/dotfiles) || status=$?
    if [[ $status -eq 124 ]]; then
        log "ERROR: go build did not finish within ${SYNC_BUILD_TIMEOUT}s and was stopped; at 0% CPU it waits on a module download, or on a privacy prompt for Go caches the environment put on an external drive (docs/OPERATIONS.md, \"Sync never finishes\")"
    fi
    return "$status"
}

# converge_features: apply_features, unless a checkout apply reads is off its
# default branch: an unattended run installs only what every machine follows.
converge_features() {
    local dir names=''
    if [[ -z "$OFF_BRANCH_CHECKOUTS" ]]; then
        apply_features
        return
    fi
    while IFS= read -r dir; do
        [[ -z "$dir" ]] || names+=", ${dir##*/}"
    done <<< "$OFF_BRANCH_CHECKOUTS"
    log "ERROR: Not applying this machine's features: ${names#, } is not on its default branch (see above); \`$DOTFILES_BIN apply\` installs what is checked out when that is what you want"
    return 1
}

# apply_features: converge this machine on its features. The engine's own
# lock serializes it with a manual `dotfiles apply`. What apply could not do
# without the owner (exit 1) is not a failed sync: apply wrote each item to the
# attention file, which every new terminal shows and bin/host-metrics counts.
apply_features() {
    if [[ ! -f "$MACHINE_FILE" ]]; then
        log "ERROR: No machine manifest at $MACHINE_FILE; run: $DOTFILES_BIN init --profiles <names>"
        return 1
    fi
    build_engine || return
    local status=0
    run_logged "$DOTFILES_BIN" apply --repo "$DOTFILES_DIR" || status=$?
    case $status in
        0) return 0 ;;
        1)
            log "WARN: dotfiles apply left problems only you can resolve; see above, or run: $DOTFILES_BIN doctor"
            return 0
            ;;
    esac
    log "ERROR: dotfiles apply failed (exit $status)"
    return 1
}

# sync_otel_agent: a pull can move the telemetry collector's pinned release
# together with a config only that release reads, and the config is a link into
# the checkout. Converging right after apply installs the release and restarts
# the collector on it, before anything else restarts it on the old binary.
# Machines that never enrolled are skipped by the script itself.
sync_otel_agent() {
    if ! run_logged "$DOTFILES_DIR/bin/otel-agent" converge; then
        log "ERROR: the telemetry collector did not converge; see above, or run: $DOTFILES_DIR/bin/otel-agent status"
        return 1
    fi
}

# run_agent_cli COMMAND...: one call to an agent CLI, stopped once it has run
# for SYNC_AGENT_CLI_TIMEOUT. Its output is the command's own, for the caller
# to read, so the error goes to stderr as well as the log.
run_agent_cli() {
    local status=0
    run_with_deadline "$SYNC_AGENT_CLI_TIMEOUT" "$@" || status=$?
    if [[ $status -eq 124 ]]; then
        log "ERROR: $1 $2 $3 did not answer within ${SYNC_AGENT_CLI_TIMEOUT}s and was stopped; the next sync retries" >&2
    fi
    return "$status"
}

# Register through each client so it owns the locks and writes to its user config.
# OpenCode's global file belongs to the feature and is already linked by apply.
sync_github_mcp() (
    local launcher="$HOME/.local/bin/agent-mcp" helper="$HOME/.claude/mcp/github-headers.sh"
    local config="${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json" url='https://api.githubcopilot.com/mcp/' state
    local server servers
    local PATH="$HOME/.local/bin:${HOMEBREW_PREFIX:-/opt/homebrew}/bin:/usr/local/bin:/home/linuxbrew/.linuxbrew/bin:$PATH"
    [[ -x "$launcher" ]] || return 0
    # Exclude any project-scoped server named github from the registration check.
    cd / || return 1
    if command -v claude >/dev/null; then
        state=missing
        if [[ -e "$config" ]]; then
            state=$(jq -er --arg url "$url" --arg helper "$helper" '
                .mcpServers.github | if . == null then "missing"
                elif .type == "http" and .url == $url and .headersHelper == $helper then "managed"
                else "custom" end' "$config") || return 1
        fi
        case "$state" in
            missing)
                server=$(jq -cn --arg url "$url" --arg helper "$helper" \
                    '{type:"http", url:$url, headers:{"X-MCP-Readonly":"true"}, headersHelper:$helper}') || return 1
                run_agent_cli claude mcp add-json --scope user github "$server" || return 1 ;;
            custom) log "WARN: keeping the existing Claude user MCP server named github" ;;
        esac
    fi
    if command -v codex >/dev/null; then
        servers=$(run_agent_cli codex mcp list --json) || return 1
        state=$(jq -er --arg launcher "$launcher" '
            map(select(.name == "github")) | first | if . == null then "missing"
            elif .transport.command == $launcher and .transport.args == ["github"] then "managed"
            else "custom" end' <<< "$servers") || return 1
        case "$state" in
            missing) run_agent_cli codex mcp add github -- "$launcher" github || return 1 ;;
            custom) log "WARN: keeping the existing Codex user MCP server named github" ;;
        esac
    fi
)

# run_mode MODE: one sync run's work.
run_mode() {
    local status=0
    case "${1:-sync}" in
        check) log "INFO: Sync lock is available" ;;
        sync|all)
            check_connectivity || return "$SYNC_NO_NETWORK"
            # Apply right after the merges: a pull that moves tracked files
            # leaves links to their old paths until it runs, and apply reads
            # the overlays too. The telemetry collector converges on the files
            # apply linked. The Brewfile apply generates is installed next,
            # then mise's tools (mise is one of the packages). When they
            # installed anything, apply runs again, as install.sh does: a
            # feature this run turned on gets the LaunchAgents that wait for
            # its programs now, not at the next sync. Then Claude Code where
            # it is missing (jq, which reads the features, is a package).
            sync_checkouts || status=1
            converge_features || status=1
            sync_otel_agent || status=1
            sync_brewfile || status=1
            sync_mise_tools || status=1
            if [[ "$PACKAGES_INSTALLED" == true ]]; then
                log "INFO: Applying again for the packages this run installed"
                converge_features || status=1
                sync_otel_agent || status=1
            fi
            sync_claude_code || status=1
            sync_github_mcp || status=1
            sync_auxiliary_repos || status=1
            if [[ $status -eq 0 ]]; then log "INFO: Sync complete"; else log "ERROR: Sync completed with failures"; fi
            ;;
        dotfiles) check_connectivity || return "$SYNC_NO_NETWORK"; sync_dotfiles || status=$? ;;
        overlays) check_connectivity || return "$SYNC_NO_NETWORK"; sync_overlays || status=$?; report_held_overlays || status=1 ;;
        repos) check_connectivity || return "$SYNC_NO_NETWORK"; sync_auxiliary_repos || status=$? ;;
        build) build_engine || status=$? ;;
        apply) apply_features || status=$? ;;
        github-mcp) sync_github_mcp || status=$? ;;
        otel-agent) sync_otel_agent || status=$? ;;
        brewfile) sync_brewfile || status=$? ;;
        mise) sync_mise_tools || status=$? ;;
        claude-code) check_connectivity || return "$SYNC_NO_NETWORK"; sync_claude_code || status=$? ;;
        *) printf 'Usage: %s {sync|dotfiles|overlays|repos|build|apply|otel-agent|github-mcp|brewfile|mise|claude-code|all|check}\n' "$0"; return 1 ;;
    esac
    return "$status"
}

# cap_agent_logs: cut the stdout and stderr log of each LaunchAgent apply
# installed to its newest half once it is over SYNC_AGENT_LOG_MAX_BYTES
# (lib_sh/agent-logs.sh). launchd appends to them for as long as a job is
# loaded and nothing else trims them. The cap needs neither the network nor
# another job, so a full run does it before anything that can fail.
cap_agent_logs() {
    local logs file line status=0
    if ! logs=$(agent_logs "$APPLY_STATE"); then
        log "ERROR: Cannot read the installed LaunchAgents from $APPLY_STATE (jq), so their logs are not capped; \`$DOTFILES_BIN apply\` writes the file again"
        return 1
    fi
    while IFS= read -r file; do
        [[ -n "$file" ]] || continue
        if line=$(cap_log "$file" "$SYNC_AGENT_LOG_MAX_BYTES"); then
            [[ -z "$line" ]] || log "INFO: $line"
        else
            log "ERROR: Cannot cap the LaunchAgent log $file"
            status=1
        fi
    done <<< "$logs"
    return "$status"
}

# log_bytes: the size of the log, which tells a run's own lines from the ones
# before it.
log_bytes() {
    local bytes=0
    if [[ -f "$LOG_FILE" ]]; then
        bytes=$(wc -c < "$LOG_FILE") || return
    fi
    printf '%d\n' "$bytes"
}

# record_run STATUS LOG_START: leave a full sync's end where a new terminal
# (features/dotfiles.sync/zshrc.zsh) and the host's metrics (bin/host-metrics)
# read it. A run that completed writes its time, in seconds since the epoch, to
# sync-completed. One that failed writes its time to sync-failed, then the
# errors it logged after the log's byte LOG_START. Each file is replaced whole
# and holds at most 1 + SYNC_RECORDED_ERRORS lines, so neither grows.
record_run() {
    local status=$1 log_start=$2 file="$STATE_DIR/sync-completed" tmp
    [[ $status -eq 0 ]] || file="$STATE_DIR/sync-failed"
    if ! mkdir -p "$STATE_DIR" || ! tmp=$(mktemp "$file.XXXXXX"); then
        log "ERROR: Cannot record this run in $file"
        return 1
    fi
    {
        date +%s
        if [[ $status -ne 0 ]]; then
            # awk reads to the end: stopping at the last line it keeps would
            # end tail with a signal.
            tail -c "+$((log_start + 1))" "$LOG_FILE" | awk -v keep="$SYNC_RECORDED_ERRORS" -v width="$SYNC_RECORDED_ERROR_BYTES" '
                sub(/^\[[^]]*\] ERROR: /, "") && kept < keep { print substr($0, 1, width); kept++ }'
        fi
    } > "$tmp"
    if ! mv -f "$tmp" "$file"; then
        rm -f "$tmp"
        log "ERROR: Cannot record this run in $file"
        return 1
    fi
}

# run_under_lock MODE: the work of a run that holds the sync lock.
run_under_lock() {
    local status=0
    # Go, mise and uv cache in a directory of this run's own, never on an
    # external drive launchd's jobs cannot read (lib_sh/run-caches.sh).
    if ! run_caches_open "$LOG_DIR"; then
        log "ERROR: Cannot make this run's tool caches under ${TMPDIR:-/tmp}"
        return 1
    fi
    # This shell holds the lock until it returns, and stops the run when
    # launchd stops the job; the work runs without the lock, within
    # SYNC_RUN_TIMEOUT, and removes its caches as it ends.
    supervise_with_deadline "$SYNC_RUN_TIMEOUT" without_sync_lock closing_run_caches run_mode "$@" || status=$?
    if [[ $status -eq 124 ]]; then
        log "ERROR: the run did not finish within ${SYNC_RUN_TIMEOUT}s and was stopped with everything it started; the next sync starts over"
    fi
    return "$status"
}

main() {
    mkdir -p "$LOG_DIR"
    local status=0 ran=0 name full=false log_start
    for name in SYNC_RUN_TIMEOUT SYNC_AGENT_CLI_TIMEOUT SYNC_BUILD_TIMEOUT CLAUDE_CODE_INSTALL_TIMEOUT; do
        require_seconds "$name" || return 1
    done
    if [[ ! $SYNC_AGENT_LOG_MAX_BYTES =~ ^[1-9][0-9]*$ ]]; then
        log "ERROR: SYNC_AGENT_LOG_MAX_BYTES must be a whole number of bytes, at least 1, not '$SYNC_AGENT_LOG_MAX_BYTES'"
        return 1
    fi
    acquire_lock || status=$?
    [[ $status -ne 75 ]] || return 0
    [[ $status -eq 0 ]] || return "$status"
    rotate_log "$LOG_FILE"
    case "${1:-sync}" in
        sync|all) full=true ;;
    esac
    if [[ $full == true ]]; then
        log_start=$(log_bytes) || return 1
        cap_agent_logs || status=1
    fi
    run_under_lock "$@" || ran=$?
    if [[ $ran -eq $SYNC_NO_NETWORK ]]; then
        # Nothing ran, so there is no sync to record unless the cap failed.
        [[ $status -ne 0 ]] || return 0
    elif [[ $ran -ne 0 ]]; then
        status=$ran
    fi
    if [[ $full == true ]]; then
        record_run "$status" "$log_start" || status=1
    fi
    return "$status"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
