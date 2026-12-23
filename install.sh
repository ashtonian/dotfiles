#!/usr/bin/env bash
#
# dotfiles installer - Bootstrap a new macOS machine
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/ashtonian/dotfiles/master/install.sh | bash -s -- --profiles base,dev,desktop
#
# Or clone first:
#   git clone https://github.com/ashtonian/dotfiles.git ~/.dotfiles
#   ~/.dotfiles/install.sh --profiles base,dev,desktop
#
# Profiles are used only for a new manifest. A repeat install keeps all of
# this machine's existing overlays, profiles and overrides.
#
# Exit status: 0 when every stage finished, 1 when a stage failed or was not
# run for want of one that did, 64 for a usage error.
#

set -euo pipefail

#=============================================================================
# CONFIGURATION
#=============================================================================
DOTFILES_DIR="${HOME}/.dotfiles"
DOTFILES_REPO="https://github.com/ashtonian/dotfiles.git"
SYNC_DIR="${HOME}/.sync"
MACHINE_FILE="$HOME/.config/dotfiles/machine.toml"
DOTFILES_BIN="${DOTFILES_BIN:-$HOME/.local/bin/dotfiles}"
PROFILES="${DOTFILES_PROFILES:-}"
# The keys whose commits sync installs on this machine (lib_sh/trusted-signers.sh).
TRUSTED_SIGNERS="$HOME/.config/dotfiles/trusted-signers"
# What the last `dotfiles apply` left for the owner, one item per line.
ATTENTION_FILE="${XDG_STATE_HOME:-$HOME/.local/state}/dotfiles/attention"
# The sudoers file and the directory it includes, which the passwordless-sudo
# step changes.
SUDOERS_FILE="${SUDOERS_FILE:-/etc/sudoers}"
SUDOERS_DIR="${SUDOERS_DIR:-/private/etc/sudoers.d}"
# How long to wait for the Xcode Command Line Tools' own installer, which
# downloads them once its dialog is confirmed.
XCODE_INSTALL_TIMEOUT="${XCODE_INSTALL_TIMEOUT:-3600}"

#=============================================================================
# COLORS & OUTPUT
#=============================================================================
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

info() { echo -e "${BLUE}[INFO]${NC} $*"; }
success() { echo -e "${GREEN}[OK]${NC} $*"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

#=============================================================================
# STAGES
#=============================================================================
# The install is a list of stages. One that fails is recorded, and the stages
# that do not need it still run; one that needs it is recorded as not run.
# main names both at the end and exits non-zero when there is either.
STAGES_FAILED=''
STAGES_NOT_RUN=''
STAGES_WAITING=''
# A stage's status when it finished and left something only the owner can do,
# which `dotfiles doctor` lists: reported, and not a failure.
STAGE_WAITING=3

# stage NAME NEEDS COMMAND...: run COMMAND as the stage NAME, unless a stage
# NEEDS names (space-separated) failed or was not run. COMMAND runs with
# errexit off, as the left side of any `||` does, so it returns non-zero
# itself where it fails.
stage() {
    local name="$1" needs="$2" need status=0
    shift 2
    for need in $needs; do
        if [[ " $STAGES_FAILED $STAGES_NOT_RUN " == *" $need "* ]]; then
            warn "Not running $name: it needs $need"
            STAGES_NOT_RUN+=" $name"
            return 0
        fi
    done
    "$@" || status=$?
    case $status in
        0) ;;
        "$STAGE_WAITING") STAGES_WAITING+=" $name" ;;
        *) error "$name failed (exit $status)"
           STAGES_FAILED+=" $name" ;;
    esac
}

#=============================================================================
# SUDO SETUP
#=============================================================================
setup_sudo() {
    local response
    info "Checking sudo access..."

    # Check if already passwordless
    if sudo -n true 2>/dev/null; then
        success "Sudo access OK"
        return 0
    fi

    # Request sudo
    if ! sudo -v; then
        error "sudo is not available to $LOGNAME; the steps that need administrator rights fail below"
        return 1
    fi

    # Keep sudo alive
    while true; do sudo -n true; sleep 60; kill -0 "$$" || exit; done 2>/dev/null &
    SUDO_PID=$!
    trap 'kill $SUDO_PID 2>/dev/null' EXIT

    echo ""
    read -r -p "Enable passwordless sudo? [y/N] " response </dev/tty || response=""
    [[ "$response" =~ ^[Yy]$ ]] || return 0
    enable_passwordless_sudo
}

# sudoers_candidate SOURCE CANDIDATE: copy SOURCE to CANDIDATE as root, readable
# by root and its group only from the moment it exists, and have visudo check
# it. One that does not pass is removed.
sudoers_candidate() {
    local source="$1" candidate="$2"
    if sudo install -m 0440 "$source" "$candidate" && sudo visudo -cf "$candidate" >/dev/null; then
        return 0
    fi
    sudo rm -f "$candidate"
    return 1
}

# enable_passwordless_sudo: let $LOGNAME run sudo without a password. A sudoers
# file that does not parse stops every later sudo, with no sudo left to repair
# it. So the rule, and the sudoers file when it lacks the line that includes
# the rule's directory, are each written beside their destination, checked by
# visudo, and renamed into place only once both pass. sudo reads no file in the
# included directory whose name has a dot, so a candidate is never a rule.
enable_passwordless_sudo() {
    local rule="$SUDOERS_DIR/$LOGNAME" include="#includedir $SUDOERS_DIR" draft current sudoers='' status=0
    if [[ ! "$LOGNAME" =~ ^[a-zA-Z0-9_-]+$ ]]; then
        error "Invalid username: $LOGNAME"
        return 1
    fi
    info "Enabling passwordless sudo..."
    draft=$(mktemp "${TMPDIR:-/tmp}/sudoers.XXXXXX") || return 1
    if ! sudo mkdir -p "$SUDOERS_DIR"; then
        rm -f "$draft"
        return 1
    fi
    printf 'Defaults:%s    !requiretty\n%s ALL=(ALL) NOPASSWD: ALL\n' "$LOGNAME" "$LOGNAME" > "$draft"
    if ! sudoers_candidate "$draft" "$rule.new"; then
        error "visudo rejected the rule for $rule; nothing was changed"
        rm -f "$draft"
        return 1
    fi
    if ! sudo grep -Eq "^[#@]includedir[[:space:]]+$SUDOERS_DIR/?[[:space:]]*\$" "$SUDOERS_FILE"; then
        sudoers="$SUDOERS_FILE.new"
        if ! { current=$(sudo cat "$SUDOERS_FILE") && printf '%s\n%s\n' "$current" "$include" > "$draft" &&
            sudoers_candidate "$draft" "$sudoers"; }; then
            error "visudo rejected $SUDOERS_FILE with the line \"$include\" added; nothing was changed"
            sudo rm -f "$rule.new"
            rm -f "$draft"
            return 1
        fi
    fi
    rm -f "$draft"
    # Renames within a directory: each destination is whole before and after.
    sudo mv -f "$rule.new" "$rule" || status=1
    if [[ $status -eq 0 && -n "$sudoers" ]]; then
        sudo mv -f "$sudoers" "$SUDOERS_FILE" || status=1
    fi
    if [[ $status -ne 0 ]]; then
        error "Installing the checked sudoers files failed"
        sudo rm -f "$rule.new" "$SUDOERS_FILE.new"
        return 1
    fi
    success "Passwordless sudo enabled"
}

#=============================================================================
# XCODE COMMAND LINE TOOLS
#=============================================================================
install_xcode_cli() {
    local waited=0
    if xcode-select --print-path &>/dev/null; then
        success "Xcode CLI tools already installed"
        return 0
    fi

    info "Installing Xcode Command Line Tools..."
    if ! xcode-select --install &>/dev/null; then
        error "xcode-select --install could not start the installer; finish or start it from Software Update, then run install.sh again"
        return 1
    fi

    # Wait for installation
    until xcode-select --print-path &>/dev/null; do
        if (( waited >= XCODE_INSTALL_TIMEOUT )); then
            error "The Xcode Command Line Tools were not installed within ${XCODE_INSTALL_TIMEOUT}s; run install.sh again once their installer has finished"
            return 1
        fi
        sleep 5
        waited=$((waited + 5))
    done

    sudo xcodebuild -license accept 2>/dev/null || true
    success "Xcode CLI tools installed"
}

#=============================================================================
# HOMEBREW
#=============================================================================
install_homebrew() {
    local brew_prefix installer environment
    [[ "$(uname -m)" == "arm64" ]] && brew_prefix="/opt/homebrew" || brew_prefix="/usr/local"
    export PATH="$brew_prefix/bin:$PATH"

    if command -v brew &>/dev/null; then
        success "Homebrew already installed"
        return 0
    fi

    info "Installing Homebrew..."
    if ! installer=$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh); then
        error "Downloading the Homebrew installer failed"
        return 1
    fi
    /bin/bash -c "$installer" || return 1
    environment=$("$brew_prefix/bin/brew" shellenv) || return 1
    eval "$environment"
    brew analytics off || warn "Could not turn Homebrew's analytics off; run: brew analytics off"
    success "Homebrew installed"
}

#=============================================================================
# DOTFILES
#=============================================================================
# A repeat install leaves the checkout at its commit. Sync is what receives:
# it merges only a commit a key this machine trusts signed.
clone_dotfiles() {
    if [[ -d "$DOTFILES_DIR/.git" ]]; then
        success "Dotfiles already cloned"
        return 0
    fi

    info "Cloning dotfiles..."
    git clone "$DOTFILES_REPO" "$DOTFILES_DIR" || return 1
    success "Dotfiles cloned to $DOTFILES_DIR"
}

#=============================================================================
# SYNC DIRECTORY & THEMES
#=============================================================================
setup_sync_dir() {
    local status=0
    info "Setting up ~/.sync directory..."
    mkdir -p "$SYNC_DIR" || return 1

    # Clone themes and resources
    local repos=(
        "dracula/colorls.git:colorls"
    )

    for repo_spec in "${repos[@]}"; do
        local repo="${repo_spec%:*}"
        local dir="${repo_spec#*:}"

        if [[ -d "$SYNC_DIR/$dir" ]]; then
            info "  $dir already exists, skipping"
        else
            info "  Cloning $dir..."
            if ! git clone "https://github.com/$repo" "$SYNC_DIR/$dir" 2>/dev/null; then
                error "Cloning $dir failed"
                status=1
            fi
        fi
    done

    [[ $status -ne 0 ]] || success "Sync directory ready"
    return "$status"
}

#=============================================================================
# FEATURES
#=============================================================================
# sync.sh owns building the engine and applying, so a fresh install and every
# later sync behave the same.
install_go() {
    if command -v go &>/dev/null; then
        success "Go already installed"
        return 0
    fi
    info "Installing Go..."
    brew install go
}

choose_profiles() {
    if [[ -e "$MACHINE_FILE" || -L "$MACHINE_FILE" ]]; then
        if [[ -n "$PROFILES" ]]; then
            info "Profiles are for first install. Edit $MACHINE_FILE to change this machine."
        fi
        PROFILES=""
        success "Keeping $MACHINE_FILE"
        return 0
    fi
    [[ -z "$PROFILES" ]] || return 0
    local file
    echo ""
    info "Profiles in $DOTFILES_DIR/profiles (later ones override earlier ones):"
    for file in "$DOTFILES_DIR"/profiles/*.toml; do
        printf '  %-10s %s\n' "$(basename "$file" .toml)" "$(sed -n '1s/^# *//p' "$file")"
    done
    read -r -p "Profiles for this machine, comma-separated (such as base,dev,desktop): " PROFILES </dev/tty || PROFILES=""
    if [[ -z "$PROFILES" ]]; then
        error "No profiles chosen; rerun with --profiles <names>"
        exit 64
    fi
}

setup_features() {
    local status=0
    "$DOTFILES_DIR/sync.sh" build || return 1
    if [[ -n "$PROFILES" ]]; then
        "$DOTFILES_BIN" init --repo "$DOTFILES_DIR" --profiles "$PROFILES" || return 1
    fi
    # Without the LaunchAgents: the sync job runs at load and would take the
    # sync lock from the package steps below, then install unattended, which
    # skips every package that needs root. start_launch_agents loads them last.
    info "Applying this machine's features..."
    "$DOTFILES_BIN" apply --repo "$DOTFILES_DIR" --launch-agents=false || status=$?
    # Exit 1 is a finished apply that left items for the owner.
    case $status in
        0) success "Features applied" ;;
        1) waiting_for_owner; return "$STAGE_WAITING" ;;
        *) return "$status" ;;
    esac
}

# waiting_for_owner: say that the last apply left items only the owner can do.
waiting_for_owner() {
    warn "dotfiles apply left items for you; '$DOTFILES_BIN doctor' lists them"
}

#=============================================================================
# PACKAGES
#=============================================================================
install_packages() {
    info "Installing the enabled features' packages..."
    "$DOTFILES_DIR/sync.sh" brewfile
}

install_tools() {
    info "Installing the tools mise's configuration names..."
    "$DOTFILES_DIR/sync.sh" mise
}

register_github_mcp() {
    info "Registering the GitHub MCP server with the agent CLIs..."
    "$DOTFILES_DIR/sync.sh" github-mcp
}

#=============================================================================
# LAUNCH AGENTS
#=============================================================================
# A full apply, now that the packages some agents wait for are installed
# (docs/OPERATIONS.md#launchagents). `dotfiles doctor` lists the ones still
# waiting for a setup step.
start_launch_agents() {
    info "Installing and loading the features' LaunchAgents..."
    "$DOTFILES_DIR/sync.sh" apply || return 1
    # sync.sh succeeds when apply finished, whatever it left for the owner.
    if [[ -s "$ATTENTION_FILE" ]]; then
        waiting_for_owner
        return "$STAGE_WAITING"
    fi
    success "LaunchAgents loaded"
}

#=============================================================================
# MACOS PREFERENCES
#=============================================================================
configure_macos() {
    local response
    echo ""
    read -r -p "Configure macOS preferences? (runs config.sh) [y/N] " response </dev/tty || response=""
    [[ "$response" =~ ^[Yy]$ ]] || return 0
    info "Configuring macOS preferences..."
    (cd "$DOTFILES_DIR" && zsh -c "./config.sh") || return 1
    success "macOS configured"
}

#=============================================================================
# MAIN
#=============================================================================
usage() {
    echo "usage: install.sh [--profiles base,dev,...]"
}

main() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --profiles) PROFILES="${2:-}"; shift 2 || { usage; exit 64; } ;;
            --profiles=*) PROFILES="${1#*=}"; shift ;;
            -h|--help) usage; return 0 ;;
            *) usage; exit 64 ;;
        esac
    done

    echo ""
    echo "======================================"
    echo "  dotfiles installer"
    echo "======================================"
    echo ""

    # Each stage, the stages it needs, and its command.
    stage sudo "" setup_sudo
    stage xcode "" install_xcode_cli
    stage homebrew "xcode" install_homebrew
    stage dotfiles "xcode" clone_dotfiles
    stage profiles "dotfiles" choose_profiles
    stage themes "xcode" setup_sync_dir
    stage go "homebrew" install_go
    stage features "dotfiles profiles go" setup_features
    stage packages "homebrew features" install_packages
    stage tools "features" install_tools
    stage github-mcp "features" register_github_mcp
    stage launch-agents "features" start_launch_agents
    stage macos-preferences "dotfiles" configure_macos

    echo ""
    echo "======================================"
    if [[ -n "$STAGES_FAILED$STAGES_NOT_RUN" ]]; then
        error "Installation incomplete"
        [[ -z "$STAGES_FAILED" ]] || error "  failed:$STAGES_FAILED"
        [[ -z "$STAGES_NOT_RUN" ]] || error "  not run, for want of those:$STAGES_NOT_RUN"
        echo "======================================"
        echo ""
        info "Each failed stage says why above, and sync.sh logs to $DOTFILES_DIR/logs/sync.log."
        info "Run install.sh again once that is fixed: it leaves what is installed as it is."
        exit 1
    fi
    success "Installation complete!"
    echo "======================================"
    echo ""
    if [[ -n "$STAGES_WAITING" ]]; then
        warn "Waiting for you:$STAGES_WAITING. '$DOTFILES_BIN doctor' lists what each needs."
    fi
    if [[ ! -f "$TRUSTED_SIGNERS" ]]; then
        warn "This machine trusts no signing key yet, so sync installs no commit it receives."
        warn "  List the keys you publish with in $TRUSTED_SIGNERS ($DOTFILES_DIR/docs/OPERATIONS.md, Trusted signers)."
    fi
    info "Next steps:"
    echo "  1. Restart your terminal"
    echo "  2. Run '~/.dotfiles/sync.sh' to start syncing"
    echo "  3. Follow the first-login checklist in $DOTFILES_DIR/README.md"
    echo ""
}

# Piped into bash (curl | bash) there is no BASH_SOURCE, which `set -u` rejects.
if [[ "${BASH_SOURCE[0]:-$0}" == "$0" ]]; then main "$@"; fi
