#!/usr/bin/env bash
#===============================================================================
# dotfiles-update.sh - Automated update script for dotfiles and system packages
#===============================================================================
#
# DESCRIPTION:
#   Updates Homebrew packages, uv tools, the Go pin (on the canary machine) and
#   Zinit plugins, then syncs dotfiles, which installs what mise's configuration
#   names.
#   Each stage runs whatever the others did and reports its own result; the run
#   fails when any stage failed. Upgrades that need root are left for a
#   terminal, with a warning, when the run cannot ask for a password.
#   The whole run holds the sync lock (lib_sh/sync-lock.sh), so no sync runs
#   while packages upgrade; it waits up to UPDATE_LOCK_WAIT seconds (default
#   1800) for a sync in progress, and fails without updating anything after.
#   Outside a terminal's foreground, the run is stopped, with everything it
#   started, after UPDATE_RUN_TIMEOUT seconds (default 14400), so the lock
#   always comes back (lib_sh/deadline.sh). Go, mise and uv cache in a
#   directory of the run's own, which its sync shares (lib_sh/run-caches.sh).
#   Designed to run weekly via LaunchAgent or manually.
#
# USAGE:
#   dotfiles-update.sh [options]
#
# OPTIONS:
#   --brew      Update Homebrew only
#   --uv        Upgrade uv tools only
#   --go        Move the Go pin to its minor's newest patch only (mise.canary)
#   --zinit     Update Zinit plugins only
#   --sync      Sync dotfiles only
#   --all       Update everything (default)
#   --quiet     Suppress non-error output
#   --help      Show this help
#
# LAUNCHAGENT:
#   Installed at: ~/Library/LaunchAgents/com.dotfiles.update.plist
#   Runs every Friday at 9:00 AM
#
#===============================================================================

set -euo pipefail

# shellcheck source=lib_sh/rotate-log.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib_sh/rotate-log.sh"
# shellcheck source=lib_sh/deadline.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib_sh/deadline.sh"
# shellcheck source=lib_sh/brew-root.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib_sh/brew-root.sh"
# shellcheck source=lib_sh/machine-setting.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib_sh/machine-setting.sh"
# shellcheck source=lib_sh/sync-lock.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib_sh/sync-lock.sh"
# shellcheck source=lib_sh/run-caches.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib_sh/run-caches.sh"

#===============================================================================
# CONFIGURATION
#===============================================================================
DOTFILES_DIR="${DOTFILES_DIR:-$HOME/.dotfiles}"
LOG_DIR="${DOTFILES_DIR}/logs"
LOG_FILE="${LOG_DIR}/update.log"
# Seconds to wait for a sync (or another update) in progress to release the
# sync lock before failing. A sync rarely takes more than a few minutes.
UPDATE_LOCK_WAIT="${UPDATE_LOCK_WAIT:-1800}"
# The bound on a whole run outside a terminal's foreground, its sync stage
# included (which stops itself after SYNC_RUN_TIMEOUT). A stage that never
# returned would hold the sync lock, and stop every scheduled sync, until
# someone ended it.
UPDATE_RUN_TIMEOUT="${UPDATE_RUN_TIMEOUT:-14400}"
QUIET=false
# Set by update_brew: the environment of every brew command after `brew
# update`, and whether this run can ask for a password.
BREW_ENV=()
UNATTENDED=false

# open_log: the log repeats what the commands print, so only its owner reads
# it, as with sync.log. Only the log: what the run installs keeps its own modes.
open_log() {
    (umask 077 && : >> "$LOG_FILE") && chmod 600 "$LOG_FILE"
}

mkdir -p "$LOG_DIR"
open_log

#===============================================================================
# LOGGING
#===============================================================================
log() {
    local timestamp
    timestamp="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[$timestamp] $*" >> "$LOG_FILE"
    if [[ "$QUIET" == false ]]; then printf '%s\n' "$*"; fi
}

log_warn() { log "WARN: $*"; }

log_error() {
    local timestamp
    timestamp="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[$timestamp] ERROR: $*" >> "$LOG_FILE"
    echo "ERROR: $*" >&2
}

#===============================================================================
# UPDATE FUNCTIONS
#===============================================================================

# run_command CMD...: run CMD with its output in the log (and on stdout unless
# --quiet) and return its status. Callers log what a failure means.
run_command() {
    if [[ "$QUIET" == true ]]; then
        "$@" >> "$LOG_FILE" 2>&1
    else
        "$@" 2>&1 | tee -a "$LOG_FILE"
    fi
}

# upgrade_outdated formula|cask: upgrade every outdated formula or cask in one
# brew run. When that run fails, each one still outdated is retried alone, so
# one that cannot build or install (a formula that needs a newer Xcode stops
# the whole run) does not hold back the others. Unattended, an item that fails
# for want of root (HOMEBREW_NO_SUDO, or a permission error) is left for a
# terminal with a warning; any other failure fails the step.
upgrade_outdated() {
    local kind=$1
    log "Running brew upgrade --$kind..."
    if run_command env "${BREW_ENV[@]}" brew upgrade --"$kind"; then
        return 0
    fi
    local outdated
    if ! outdated=$(env "${BREW_ENV[@]}" brew outdated --"$kind" --json=v2 2>>"$LOG_FILE" |
        jq -r '((.formulae // []) + (.casks // []))[] | select(.pinned != true) | .name'); then
        log_error "brew upgrade --$kind failed, and listing what is still outdated failed too; see $LOG_FILE"
        return 1
    fi
    if [[ -z "$outdated" ]]; then
        log_error "brew upgrade --$kind failed, though nothing is left outdated; see its output in $LOG_FILE"
        return 1
    fi

    local name status out root=() failed=()
    out=$(mktemp "${TMPDIR:-/tmp}/dotfiles-update.XXXXXX") || return
    while IFS= read -r name; do
        log "Retrying brew upgrade --$kind $name alone..."
        status=0
        env "${BREW_ENV[@]}" brew upgrade --"$kind" "$name" </dev/null >"$out" 2>&1 || status=$?
        cat "$out" >> "$LOG_FILE"
        if [[ "$QUIET" == false ]]; then cat "$out"; fi
        if [[ $status -eq 0 ]]; then
            continue
        fi
        if [[ $UNATTENDED == true ]] && grep -qE 'HOMEBREW_NO_SUDO|Permission denied' "$out"; then
            root+=("$name")
        else
            failed+=("$name")
        fi
    done <<<"$outdated"
    rm -f "$out"

    if [[ ${#root[@]} -gt 0 ]]; then
        log_warn "Left ${root[*]} for a terminal: upgrading them needs root and this run cannot ask for a password; run: brew upgrade --$kind ${root[*]}"
    fi
    if [[ ${#failed[@]} -gt 0 ]]; then
        log_error "brew upgrade --$kind failed for ${failed[*]}; see $LOG_FILE"
        return 1
    fi
}

update_brew() {
    log "=== Updating Homebrew ==="

    if ! command -v brew &>/dev/null; then
        log_error "Homebrew not found"
        return 1
    fi

    BREW_ENV=(HOMEBREW_NO_AUTO_UPDATE=1)
    UNATTENDED=false
    if ! brew_root_available; then
        UNATTENDED=true
        BREW_ENV+=(HOMEBREW_NO_SUDO=1)
        log "No terminal to ask for a password in and no passwordless sudo: upgrades that need root wait for a terminal"
    fi

    # Every step runs whatever the one before did: a failed fetch still leaves
    # the last one's upgrades, and cleanup is what bounds Homebrew's download
    # cache and old versions.
    local status=0
    log "Running brew update..."
    if ! run_command brew update; then
        log_error "brew update failed; upgrading against the formulae and casks fetched before"
        status=1
    fi
    upgrade_outdated formula || status=1
    upgrade_outdated cask || status=1

    log "Running brew cleanup..."
    if ! run_command env "${BREW_ENV[@]}" brew cleanup --prune=7; then
        log_error "brew cleanup failed; see $LOG_FILE"
        status=1
    fi

    # brew doctor exits 1 for any warning, such as an Xcode older than the one
    # Homebrew wants. Those need a person and never fail the update.
    log "Checking brew doctor..."
    if ! run_command env "${BREW_ENV[@]}" brew doctor; then
        log_warn "brew doctor reported problems (above); they need a person and do not fail the update"
    fi

    if [[ $status -ne 0 ]]; then
        log_error "Homebrew update finished with failures (above)"
        return "$status"
    fi
    log "Homebrew update complete"
}

# uv installs each tool (uv tool install) into an environment of its own that
# neither Homebrew nor mise upgrades. Each moves to its newest release within
# the version constraints it was installed with.
update_uv_tools() {
    log "=== Updating uv tools ==="
    if ! command -v uv >/dev/null; then
        log "uv is not installed, so there are no uv tools to update"
        return 0
    fi
    log "Running uv tool upgrade --all..."
    if ! run_command uv tool upgrade --all; then
        log_error "uv tool upgrade --all failed; see $LOG_FILE"
        return 1
    fi
    log "uv tools update complete"
}

# The Go release every machine builds with is pinned in the tracked mise
# config. On the canary machine (setting mise.canary), move the pin to the
# newest patch of its minor: install it, check that it runs, and commit the one
# line; the sync that follows publishes it, and every other machine's next sync
# installs it. A new minor changes the compiler and runtime under every
# benchmark, so it stays a deliberate edit.
update_go_pin() {
    log "=== Checking the Go pin ==="
    local canary host
    canary=$(machine_setting DOTFILES_MISE_CANARY)
    host=$(scutil --get LocalHostName 2>/dev/null || hostname -s)
    if [[ -z "$canary" || "$canary" != "$host" ]]; then
        log "The Go pin moves on the canary machine only (setting mise.canary: '$canary'; this is $host)"
        return 0
    fi
    if ! command -v mise >/dev/null; then
        log_error "mise is not installed; cannot check the Go pin"
        return 1
    fi

    local rel="features/tool.mise/home/.config/mise/conf.d/dotfiles.toml"
    local file="$DOTFILES_DIR/$rel" pin latest branch
    pin=$(sed -nE 's/^go = "([0-9]+\.[0-9]+\.[0-9]+)"$/\1/p' "$file")
    if [[ ! "$pin" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        log_error "No single go = \"X.Y.Z\" line in $file"
        return 1
    fi
    latest=$(mise latest "go@${pin%.*}") || { log_error "mise latest go@${pin%.*} failed"; return 1; }
    if [[ ! "$latest" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        log_error "mise latest go@${pin%.*} printed '$latest', not a Go release"
        return 1
    fi
    if [[ "$latest" == "$pin" || "$(printf '%s\n' "$pin" "$latest" | sort -V | tail -n 1)" != "$latest" ]]; then
        log "Go $pin is the newest ${pin%.*} release"
        return 0
    fi

    # Commit only onto a branch sync publishes, and never over an edit in progress.
    branch=$(git -C "$DOTFILES_DIR" symbolic-ref --quiet --short HEAD) || branch=""
    if [[ -z "$branch" || "$(git -C "$DOTFILES_DIR" rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null)" != "origin/$branch" ]]; then
        log "WARN: Go $latest is out, but $DOTFILES_DIR is not on a branch that tracks origin; leaving the pin at $pin"
        return 0
    fi
    if [[ -n "$(git -C "$DOTFILES_DIR" status --porcelain -- "$rel")" ]]; then
        log "WARN: Go $latest is out, but $rel has uncommitted edits; leaving the pin at $pin"
        return 0
    fi

    log "Installing Go $latest (pinned: $pin)..."
    if ! run_command mise install --yes "go@$latest"; then
        log_error "mise could not install Go $latest; leaving the pin at $pin"
        return 1
    fi
    local version
    # local: under auto, a go.mod in the working directory could switch toolchains.
    version=$(GOTOOLCHAIN=local mise exec "go@$latest" -- go version) || { log_error "Go $latest does not run"; return 1; }
    if [[ "$version" != "go version go$latest "* ]]; then
        log_error "mise's Go $latest reports '$version'; leaving the pin at $pin"
        return 1
    fi
    # Rewritten in place: the file keeps its mode, and ~/.config/mise links to it.
    local updated
    updated=$(sed -E "s/^go = \"${pin//./\\.}\"$/go = \"$latest\"/" "$file") || return
    if ! printf '%s\n' "$updated" > "$file"; then
        log_error "Could not write $file"
        git -C "$DOTFILES_DIR" checkout -- "$rel" || true
        return 1
    fi
    if ! run_command git -C "$DOTFILES_DIR" commit -S -m "mise: pin Go $latest" -- "$rel"; then
        # The file was clean before the edit, so this restores the old pin.
        git -C "$DOTFILES_DIR" checkout -- "$rel" || true
        log_error "Could not commit the Go $latest pin; left at $pin"
        return 1
    fi
    log "Pinned Go $latest; the next sync publishes it"
}

update_zinit() {
    log "=== Updating Zinit plugins ==="

    local zinit_home="${XDG_DATA_HOME:-$HOME/.local/share}/zinit/zinit.git"

    if [[ ! -d "$zinit_home" ]]; then
        log_error "Zinit not found at $zinit_home"
        return 1
    fi

    log "Updating zinit core..."
    if ! run_command git -C "$zinit_home" pull --ff-only --quiet; then
        log_error "Updating zinit itself failed; see $LOG_FILE"
        return 1
    fi

    log "Updating zinit plugins..."
    if ! run_command zsh -ic 'zinit update --all --quiet'; then
        log_error "zinit update --all failed; see $LOG_FILE"
        return 1
    fi

    log "Zinit update complete"
}

sync_dotfiles() {
    log "=== Syncing dotfiles ==="

    if [[ ! -d "$DOTFILES_DIR/.git" ]]; then
        log_error "Dotfiles directory is not a git repository"
        return 1
    fi

    if [[ ! -x "$DOTFILES_DIR/sync.sh" ]]; then
        log_error "Sync script is missing or not executable"
        return 1
    fi
    # sync.sh inherits this run's sync lock on descriptor 9 and runs inside it.
    if ! run_command "$DOTFILES_DIR/sync.sh" sync; then
        log_error "sync.sh sync failed; see $DOTFILES_DIR/logs/sync.log"
        return 1
    fi

    log "Dotfiles sync complete"
}

update_all() {
    log "======================================"
    log "Starting full system update"
    log "======================================"

    # Each stage runs whatever the others did; the run fails if any did.
    local failed=()
    without_sync_lock update_brew || failed+=(brew)
    without_sync_lock update_uv_tools || failed+=(uv)
    without_sync_lock update_go_pin || failed+=(go)
    without_sync_lock update_zinit || failed+=(zinit)
    sync_dotfiles || failed+=(sync)

    log "======================================"
    if [[ ${#failed[@]} -gt 0 ]]; then
        log_error "Full update finished; failed stages: ${failed[*]}"
        log "======================================"
        return 1
    fi
    log "Full update complete!"
    log "======================================"
}

# take_sync_lock: hold the sync lock for the rest of this run, waiting up to
# UPDATE_LOCK_WAIT seconds for a sync or another update in progress.
take_sync_lock() {
    if [[ ! "$UPDATE_LOCK_WAIT" =~ ^(0|[1-9][0-9]*)$ ]]; then
        log_error "UPDATE_LOCK_WAIT must be a whole number of seconds, not '$UPDATE_LOCK_WAIT'"
        return 1
    fi
    local status=0
    sync_lock_take "$LOG_DIR" 0 || status=$?
    if [[ $status -eq 75 && $UPDATE_LOCK_WAIT -gt 0 ]]; then
        log "Another sync or update is running; waiting up to ${UPDATE_LOCK_WAIT}s for it to finish"
        status=0
        sync_lock_take "$LOG_DIR" "$UPDATE_LOCK_WAIT" || status=$?
    fi
    case $status in
        0) return 0 ;;
        75) log_error "Another sync or update still held $LOG_DIR/sync.flock after ${UPDATE_LOCK_WAIT}s; nothing was updated. lsof $LOG_DIR/sync.flock names the holder" ;;
        *) log_error "Cannot take the sync lock $LOG_DIR/sync.flock (lockf exit $status); nothing was updated" ;;
    esac
    return 1
}

#===============================================================================
# HELP
#===============================================================================
show_help() {
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
}

#===============================================================================
# MAIN
#===============================================================================
main() {
    local action="all"

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --brew)     action="brew"; shift ;;
            --uv)       action="uv"; shift ;;
            --go)       action="go"; shift ;;
            --zinit)    action="zinit"; shift ;;
            --sync)     action="sync"; shift ;;
            --all)      action="all"; shift ;;
            --quiet)    QUIET=true; shift ;;
            --help|-h)  show_help; exit 0 ;;
            *)          log_error "Unknown option: $1"; show_help; exit 1 ;;
        esac
    done

    if ! is_deadline "$UPDATE_RUN_TIMEOUT"; then
        log_error "UPDATE_RUN_TIMEOUT must be a whole number of seconds, at least 1, not '$UPDATE_RUN_TIMEOUT'"
        return 1
    fi
    take_sync_lock || return 1
    rotate_log "$LOG_FILE"
    open_log
    if ! run_caches_open "$LOG_DIR"; then
        log_error "Cannot make this run's tool caches under ${TMPDIR:-/tmp}; nothing was updated"
        return 1
    fi
    # This shell holds the lock until it returns, and stops the run when
    # launchd stops the job; the stages run within UPDATE_RUN_TIMEOUT and
    # remove their caches as they end.
    local status=0
    supervise_with_deadline "$UPDATE_RUN_TIMEOUT" closing_run_caches run_action "$action" || status=$?
    if [[ $status -eq 124 ]]; then
        log_error "The update did not finish within ${UPDATE_RUN_TIMEOUT}s and was stopped with everything it started, which frees the sync lock; see $LOG_FILE for the stage it was in"
    fi
    return "$status"
}

# run_action ACTION: one run's stages. main's shell holds the lock until the run
# ends. Stages run without its descriptor, except sync, which runs inside it.
run_action() {
    case "$1" in
        brew)   without_sync_lock update_brew ;;
        uv)     without_sync_lock update_uv_tools ;;
        go)     without_sync_lock update_go_pin ;;
        zinit)  without_sync_lock update_zinit ;;
        sync)   sync_dotfiles ;;
        all)    update_all ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
